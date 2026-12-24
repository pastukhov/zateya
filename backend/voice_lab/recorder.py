"""In-process recorder client exercising the production durable voice routes.

The lab constructs only the voice-job components, with explicitly supplied
providers. No production app singleton, environment configuration, Git sync,
review exchange, device connections, or HTTP listener are involved.
"""
from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import FastAPI

from backend.src.voice_gateway.jobs.api import install_voice_job_routes
from backend.src.voice_gateway.jobs.store import VoiceJobStore
from backend.src.voice_gateway.jobs.worker import VoiceJobWorker
from backend.src.voice_gateway.knowledge.store import KnowledgeStore
from backend.src.voice_gateway.pipeline import VoicePipeline
from backend.src.voice_gateway.text_turns import TextTurnProcessor


class _LabTextProcessor(TextTurnProcessor):
    def _review_exchange(self):
        # The production processor normally discovers the exchange through
        # environment configuration. Never use that discovery in this lab.
        return getattr(self, "exchange", None)


@dataclass(frozen=True)
class RecorderResult:
    request_id: str
    turn_id: str
    receipt: dict
    audio: bytes
    answer: dict | None
    timings: dict[str, float]


class RecorderLab:
    def __init__(self, root: Path, *, stt, agent, tts,
                 knowledge: KnowledgeStore | None = None, live_commands=False):
        from backend.src.voice_gateway.postgres.db import enabled
        if enabled():
            raise RuntimeError("Run the recorder lab outside the production database environment")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if knowledge is None:
            vault = self.root / "vault"
            vault.mkdir(exist_ok=True)
            knowledge = KnowledgeStore(vault, self.root / "knowledge-state")
        if not (knowledge.vault.is_relative_to(self.root)
                and knowledge.state.resolve().is_relative_to(self.root)):
            raise ValueError("lab knowledge and state must be inside the lab root")
        if stt is None or agent is None or tts is None:
            raise ValueError("explicit lab speech and agent providers are required")
        self.knowledge = knowledge
        self.store = VoiceJobStore(self.root / "jobs.sqlite3", self.root / "archive")
        processor = _LabTextProcessor(agent, knowledge=knowledge)
        self.pipeline = VoicePipeline(stt, agent, None, tts, knowledge=knowledge,
                                      text_processor=processor)
        self.worker = VoiceJobWorker(self.store, self.pipeline.run)
        self.app = FastAPI(title="Recorder lab")
        self.device_id = "voice-lab-recorder"
        self.token = secrets.token_urlsafe(24)
        if live_commands:
            from backend.src.voice_gateway.knowledge.review_exchange import Exchange
            from backend.src.voice_gateway.live_knowledge import install_commands
            self.exchange = Exchange(self.root)
            processor.exchange = self.exchange
            install_commands(self.app, processor, {self.device_id: self.token}, self.root)
        install_voice_job_routes(self.app, self.store, self.worker,
                                 {self.device_id: self.token}, knowledge=knowledge)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://voice-lab.invalid",
        )

    async def __aenter__(self):
        await self.worker.start()
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        try:
            await self.worker.close()
        finally:
            try:
                await self.pipeline.close()
            finally:
                await self.client.aclose()

    async def record(self, pcm: bytes, *, request_id: str | None = None,
                     answer_to: str | None = None, timeout: float = 180.0) -> RecorderResult:
        """Upload PCM16 mono 16 kHz, poll the durable receipt and fetch the reply."""
        request_id = str(uuid.UUID(request_id)) if request_id else str(uuid.uuid4())
        if not pcm or len(pcm) % 2:
            raise ValueError("recording must contain whole PCM16 samples")

        headers = {
            "X-Device-Id": self.device_id,
            "Authorization": "Bearer " + self.token,
            "X-Request-Id": request_id,
            "Content-Type": "application/octet-stream",
        }
        if answer_to is not None:
            headers["X-Answer-To"] = answer_to

        async def chunks():
            for offset in range(0, len(pcm), 4096):
                yield pcm[offset:offset + 4096]

        started = time.perf_counter()
        async with asyncio.timeout(timeout):
            accepted = await self.client.post("/api/voice/turns", headers=headers, content=chunks())
            accepted.raise_for_status()
            turn_id = accepted.json()["turn_id"]
            uploaded = time.perf_counter()
            request_url = f"/api/voice/requests/{request_id}"
            while True:
                response = await self.client.get(request_url, headers=headers)
                response.raise_for_status()
                receipt = response.json()
                status = receipt["status"]
                if status == "ready":
                    break
                if status in ("failed", "interrupted", "cancelled", "upload_failed"):
                    raise RuntimeError(f"voice turn {status}: {receipt.get('error', 'unknown')}")
                await asyncio.sleep(0.01)
            ready = time.perf_counter()

            response = await self.client.get(f"/api/voice/turns/{turn_id}/audio", headers=headers)
            response.raise_for_status()
            audio = response.content
            downloaded = time.perf_counter()
            answer = None
            if receipt.get("answer_url"):
                response = await self.client.get(receipt["answer_url"], headers=headers)
                response.raise_for_status()
                answer = response.json()
        return RecorderResult(
            request_id=request_id, turn_id=turn_id, receipt=receipt, audio=audio, answer=answer,
            timings={
                "upload_ms": (uploaded - started) * 1000,
                "wait_ms": (ready - uploaded) * 1000,
                "audio_ms": (downloaded - ready) * 1000,
                "total_ms": (time.perf_counter() - started) * 1000,
            },
        )
