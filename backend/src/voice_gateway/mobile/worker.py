"""Recover from durable checkpoints and run one turn per conversation at a time."""
import asyncio
import logging
import time
from uuid import uuid4

from backend.src.voice_gateway.pipeline import VoicePipeline
from backend.src.voice_gateway.stt.client import OpenAICompatibleSTT
from backend.src.voice_gateway.text_turns import TextTurnRequest, TextTurnError
from backend.src.voice_gateway.tts.openai_compatible import OpenAICompatibleTTS
from backend.src.voice_gateway.usage.models import CallContext

from .store import Conflict

logger = logging.getLogger(__name__)

RETRY_DELAYS = (5, 10, 20, 40, 80, 160, 300, 300)
TRANSIENT = {"agent_unavailable", "agent_rate_limited", "agent_timeout", "knowledge_sync_failed"}


def internal_request(job):
    return "mobile:" + job.turn_id


class MobileWorker:
    def __init__(self, store, processor, stt, tts):
        self.store, self.processor, self.stt, self.tts = store, processor, stt, tts
        self.clock = time.time
        self.active = {}
        self.wake = asyncio.Event()
        self.scheduler = None

    async def start(self):
        if not self.scheduler:
            self.scheduler = asyncio.create_task(self._run())
            self.wake.set()

    async def close(self):
        if self.scheduler:
            self.scheduler.cancel()
            await asyncio.gather(self.scheduler, return_exceptions=True)
            self.scheduler = None
        tasks = list(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            try:
                # A deferred head blocks only its own conversation. Never occupy
                # an execution slot while waiting for the persisted deadline.
                seen = set()
                next_retry = None
                for job in await asyncio.to_thread(self.store.pending):
                    if len(self.active) >= 4:
                        break
                    if job.context_id in seen or job.context_id in self.active:
                        continue
                    seen.add(job.context_id)
                    if job.retry_at > self.clock():
                        if next_retry is None or job.retry_at < next_retry:
                            next_retry = job.retry_at
                        continue
                    self.active[job.context_id] = asyncio.create_task(self._handle(job))
                if next_retry is not None:
                    try:
                        await asyncio.wait_for(self.wake.wait(), max(0, next_retry - self.clock()))
                    except TimeoutError:
                        self.wake.set()
            except Exception:
                logger.warning("Mobile queue unavailable")
                await asyncio.sleep(2)
                self.wake.set()

    async def _handle(self, job):
        try:
            await self.process(job)
        except Exception:
            logger.warning("Mobile turn checkpoint unavailable %s", job.turn_id)
            await asyncio.sleep(2)
        finally:
            self.active.pop(job.context_id)
            self.wake.set()

    async def _save(self, job, **changes):
        return await asyncio.to_thread(self.store.save, job, **changes)

    async def _fail(self, job, code, **changes):
        if self.processor.usage_recorder is not None:
            await self.processor.usage_recorder.finish_turn_async(
                job.turn_id, channel="mobile",
                outcome="timeout" if code == "agent_timeout" else "error",
                operation="none", note_saved=False,
            )
        return await self._save(job, status="failed", error=code, **changes)

    async def _retry(self, job, code):
        if job.retries >= len(RETRY_DELAYS):
            return await self._fail(job, code)
        return await self._save(job, status="queued", error=code, retries=job.retries + 1,
                                retry_at=self.clock() + RETRY_DELAYS[job.retries])

    async def process(self, job):
        job = await asyncio.to_thread(self.store.get, job.owner, job.turn.request_id)
        if job.status in ("ready", "failed") or job.retry_at > self.clock():
            return job
        archive = self.store.directory(job)
        if job.reply is None:
            try:
                # A crash after publication may already have changed the dialogue.
                # TextTurnProcessor replays the receipt and saved input in that case.
                if not (archive / "knowledge-proposal.json").exists():
                    await asyncio.to_thread(self.store.check_question, job)
                job = await self._save(job, status="processing", retry_at=0, error=None)
                if job.transcript is None:
                    try:
                        transcript = await self._transcribe(job, archive)
                    except Exception:
                        return await self._retry(job, "stt_failed")
                    if not transcript.strip():
                        return await self._fail(job, "stt_failed")
                    job = await self._save(job, transcript=transcript)
                original = await asyncio.to_thread(self.store.recording, job)
                recording = None
                if original:
                    recording = (original.source_id or internal_request(original), original.transcript)
                request = TextTurnRequest(
                    internal_request(job), job.turn_id, job.context_id, job.owner, "mobile",
                    job.transcript, job.created_at, archive, answer_to=job.turn.answer_to,
                    recording=recording, mobile_request_id=job.turn.request_id,
                )
                result = await self.processor.process(request)
            except Conflict as exc:
                return await self._fail(job, str(exc), question=exc.question)
            except TextTurnError as exc:
                if exc.code in TRANSIENT:
                    return await self._retry(job, exc.code)
                return await self._fail(job, exc.code)
            receipt = result.receipt or {}
            question = result.clarification
            if job.turn.answer_to and not result.resolution:
                question = await asyncio.to_thread(self.store.dialogue.pending, job.context_id)
            processed = bool(receipt and receipt.get("status") != "needs_review"
                             and not receipt.get("awaiting_clarification") and not question)
            saved = processed and receipt.get("operation") in {"capture", "amend"}
            if question:
                question = await asyncio.to_thread(self.store.dialogue.public_question, question)
            job = await self._save(job, reply=result.reply, processed=processed, note_saved=saved,
                                   question=question, resolution=result.resolution,
                                   source_id=receipt.get("source_id"))
        audio = False
        if job.turn.kind != "text" and self.tts:
            try:
                await self._synthesize(job, archive)
                audio = True
            except Exception:
                logger.warning("Mobile speech unavailable %s", job.turn_id)
        if self.processor.usage_recorder:
            # The processor recorded the operation as pending. Finish only after
            # synthesis so usage includes all provider calls, even on restart.
            await self.processor.usage_recorder.finish_turn_async(
                job.turn_id, channel="mobile", outcome="success",
                operation="none", note_saved=job.note_saved,
            )
        return await self._save(job, status="ready", audio_ready=audio)

    async def _transcribe(self, job, archive):
        wav = archive / "input.wav"
        await asyncio.to_thread(VoicePipeline._pcm_to_wav, archive / "input.pcm", wav)
        if isinstance(self.stt, OpenAICompatibleSTT):
            context = CallContext(job.turn_id, "mobile", "stt", self.stt._config.model)
            transcript = await self.stt.transcribe_async(wav, context=context)
        else:
            transcript = await asyncio.to_thread(self.stt.transcribe, wav)
        return transcript.text

    async def _synthesize(self, job, archive):
        target = archive / "reply.wav"
        if target.exists():
            VoicePipeline._validate_reply_wav(target)
            return
        part = archive / f"{uuid4()}.part"
        options = {}
        if isinstance(self.tts, OpenAICompatibleTTS):
            options["context"] = CallContext(job.turn_id, "mobile", "tts", self.tts._config.model)
        try:
            await asyncio.to_thread(self.tts.synthesize, job.reply, part, **options)
            VoicePipeline._validate_reply_wav(part)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
