import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from backend.src.voice_gateway.knowledge.store import KnowledgeStore
from backend.src.voice_gateway.test_pipeline import FakeSTT, FakeTTS
from backend.src.voice_gateway.test_recorder_dialogue import DialogueAgent, question
from backend.src.voice_gateway.text_turns import TextTurnError, TextTurnProcessor

from .store import Conflict, MobileStore
from .test_store import turn
from .worker import MobileWorker


def setup(tmp_path, callback=question):
    vault = tmp_path / "vault"
    vault.mkdir()
    processor = TextTurnProcessor(DialogueAgent(callback), knowledge=KnowledgeStore(vault, tmp_path/"state"))
    store = MobileStore(tmp_path/"queue", tmp_path, processor.dialogue)
    stt = Mock(wraps=FakeSTT())
    return store, processor, MobileWorker(store, processor, stt, FakeTTS(rate=16000))


def no_note(request):
    return dict(reply="Готово", note=dict(create=False, knowledge=dict(operation="capture")))


def test_durable_stt_and_result_despite_tts_failure(tmp_path):
    store, processor, worker = setup(tmp_path, no_note)
    job = store.accept("a", turn(), b"00")
    result = asyncio.run(worker.process(job))
    assert result.reply == "Готово" and result.processed and not result.note_saved
    assert not result.audio_ready and result.status == "ready"
    store.save(result, status="processing")
    asyncio.run(worker.process(job))
    asyncio.run(worker.process(job))
    assert worker.stt.transcribe.call_count == len(processor.agent.requests) == 1


def test_prequeued_yes_cannot_answer_or_cross_context(tmp_path):
    store, processor, worker = setup(tmp_path)
    job = store.accept("a", turn(), b"00")
    chat = job.turn.conversation_id
    early = store.accept("a", turn("text", chat), b"yes")
    first = asyncio.run(worker.process(job))
    q = first.question["id"]
    assert not first.processed and not first.note_saved
    assert asyncio.run(worker.process(early)).error == "question_pending"
    with pytest.raises(Conflict, match="question_pending"):
        store.accept("a", turn("text", chat), b"yes")
    other = store.accept("a", turn("text"), b"yes")
    assert asyncio.run(worker.process(other)).question["id"] != q
    assert processor.agent.requests[1].knowledge_context["pending_clarification"] is None
    with pytest.raises(Conflict, match="question_expired"):
        store.accept("a", turn("text", other.turn.conversation_id, q), b"yes")

    def answer(request):
        source = request.knowledge_context["pending_clarification"]["source_ids"][0]
        return dict(reply="Да", note=dict(create=True, title="План", content="План поездки.",
                    knowledge=dict(operation="capture", evidence_sources=[source])),
                    dialogue_resolution=dict(question_id=q, action="answered"))

    processor.agent.callback = answer
    late = store.accept("a", turn("text", chat, q), b"yes")
    result = asyncio.run(worker.process(late))
    assert result.resolution == dict(question_id=q, source_request_id=job.turn.request_id, note_saved=True)
    assert store.accept("a", late.turn, b"yes") == result
    assert len(processor.agent.requests) == 3


def test_question_expires_in_queue(tmp_path):
    store, processor, worker = setup(tmp_path)
    job = store.accept("a", turn(), b"00")
    q = asyncio.run(worker.process(job)).question
    answer = store.accept("a", turn("text", job.turn.conversation_id, q["id"]), b"yes")
    processor.dialogue.clock = lambda: q["expires_at"] + 1
    assert asyncio.run(worker.process(answer)).error == "question_expired"
    assert len(processor.agent.requests) == 1


def test_recording_survives_history_eviction(tmp_path):
    store, processor, worker = setup(tmp_path, no_note)
    job = store.accept("a", turn(), b"00")
    store.save(job, transcript="Поездка " + "слово " * 4000 + "маяк Алтай")
    asyncio.run(worker.process(job))
    for _ in range(10):
        follow = store.accept("a", turn("text", job.turn.conversation_id), "Где маяк?".encode())
        asyncio.run(worker.process(follow))
    sources = processor.agent.requests[-1].knowledge_context["recent_sources"]
    assert sum(len(s["transcript"]) for s in sources) <= 12000
    assert "маяк Алтай" in sources[0]["transcript"] and sources[0]["truncated"]


def test_restart_after_transcription_and_pending_recovery(tmp_path):
    async def scenario():
        store, processor, worker = setup(tmp_path, no_note)
        job = store.accept("phone", turn(), b"00")
        real_process = processor.process
        started = asyncio.Event()

        async def pause(request):
            started.set()
            await asyncio.Event().wait()

        processor.process = pause
        await worker.start()
        await asyncio.wait_for(started.wait(), timeout=3)
        await worker.close()
        assert store.pending()[0].transcript == "тестовая фраза"
        processor.process = real_process
        recovered = MobileWorker(store, processor, worker.stt, FakeTTS())
        await recovered.start()
        try:
            async with asyncio.timeout(3):
                while store.pending():
                    await asyncio.sleep(.01)
            ready = store.get(job.owner, job.turn.request_id)
            assert ready.reply == "Готово" and ready.audio_ready
            assert worker.stt.transcribe.call_count == len(processor.agent.requests) == 1
        finally:
            await recovered.close()

    asyncio.run(scenario())


def test_unlinked_receipt_never_marks_source_saved(tmp_path):
    store, processor, worker = setup(tmp_path)
    job = store.accept("a", turn(), b"00")
    first = asyncio.run(worker.process(job))
    q = first.question["id"]
    processor.agent.callback = lambda request: dict(
        reply="Готово", note=dict(create=True, title="Другое", content="Отдельный план.",
                                    knowledge=dict(operation="capture")),
        dialogue_resolution=dict(question_id=q, action="superseded"))
    answer = store.accept("a", turn("text", job.turn.conversation_id, q), b"other")
    result = asyncio.run(worker.process(answer))
    assert result.note_saved and not result.resolution["note_saved"]
    assert result.resolution["source_request_id"] == job.turn.request_id


def test_history_does_not_duplicate_recording(tmp_path):
    store, processor, worker = setup(tmp_path, no_note)
    job = store.accept("a", turn(), b"00")
    first = asyncio.run(worker.process(job))
    processor.agent.sessions = Mock()
    processor.agent.sessions.history.return_value = [{"role": "user", "content": first.transcript}]
    follow = store.accept("a", turn("text", job.turn.conversation_id), b"next")
    asyncio.run(worker.process(follow))
    sources = processor.agent.requests[-1].knowledge_context["recent_sources"]
    assert all(s["transcript"] != first.transcript for s in sources)
    assert sources[0]["source_id"] == first.source_id
    assert sources[0]["publication_state"] == "done"


def test_backoff_survives_restart_without_blocking_other_chats(tmp_path):
    async def scenario():
        store, processor, worker = setup(tmp_path, no_note)
        first = store.accept("a", turn(), b"00")
        second = store.accept("a", turn("text", first.turn.conversation_id), b"later")
        worker.stt.transcribe.side_effect = OSError("down")
        waiting = await worker.process(first)
        assert waiting.status == "queued" and waiting.retry_at > 0
        worker.stt.transcribe.side_effect = None
        other = store.accept("a", turn("text"), b"other")
        recovered = MobileWorker(store, processor, worker.stt, None)
        recovered.clock = lambda: waiting.retry_at - 1
        await recovered.start()
        try:
            async with asyncio.timeout(3):
                while store.get("a", other.turn.request_id).status != "ready":
                    await asyncio.sleep(.01)
                assert store.pending() == [waiting, second]
                recovered.clock = lambda: waiting.retry_at
                recovered.wake.set()
                while store.pending():
                    await asyncio.sleep(.01)
            assert [r.transcript for r in processor.agent.requests] == ["other", "тестовая фраза", "later"]
        finally:
            await recovered.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("code", ["agent_unavailable", "agent_rate_limited", "agent_timeout",
                                  "knowledge_sync_failed"])
def test_transient_failures_keep_transcript_and_use_bounded_delays(tmp_path, code):
    store, processor, worker = setup(tmp_path, no_note)
    job = store.accept("a", turn(), b"00")
    process = processor.process
    processor.process = AsyncMock(side_effect=TextTurnError(code))
    for delay in (5, 10, 20, 40, 80, 160, 300, 300):
        now = job.retry_at
        worker.clock = lambda: now
        job = asyncio.run(worker.process(job))
        assert job.status == "queued" and job.retry_at == now + delay
    worker.clock = lambda: job.retry_at
    processor.process = process
    ready = asyncio.run(worker.process(job))
    assert ready.status == "ready" and ready.error is None
    assert worker.stt.transcribe.call_count == 1


@pytest.mark.parametrize("code,outcome,retries", [
    ("agent_timeout", "timeout", 8),
    ("agent_unavailable", "error", 8),
    ("agent_auth_required", "error", 0),
    ("question_expired", "error", 0),
    ("stt_failed", "error", 0),
])
def test_failure_finishes_usage_once_after_last_attempt(tmp_path, code, outcome, retries):
    store, processor, worker = setup(tmp_path)
    job = store.accept("a", turn(), b"00")
    processor.usage_recorder = AsyncMock()
    finish = processor.usage_recorder.finish_turn_async
    if code == "question_expired":
        store.check_question = Mock(side_effect=Conflict(code))
    elif code == "stt_failed":
        worker.stt.transcribe.return_value = Mock(text=" ")
    else:
        processor.process = AsyncMock(side_effect=TextTurnError(code))
    worker.clock = lambda: job.retry_at
    for _ in range(retries):
        job = asyncio.run(worker.process(job))
        assert job.status == "queued"
        finish.assert_not_awaited()
    failed = asyncio.run(worker.process(job))
    assert failed.status == "failed" and failed.error == code
    assert asyncio.run(worker.process(job)) == failed
    finish.assert_awaited_once_with(
        job.turn_id, channel="mobile", outcome=outcome, operation="none", note_saved=False,
    )


def test_recover_after_publication_never_repeats_model_or_write(tmp_path):
    from unittest.mock import AsyncMock
    store, processor, worker = setup(tmp_path, no_note)
    job = store.accept("a", turn(), b"00")
    processor.knowledge.publish = Mock(wraps=processor.knowledge.publish)
    processor.agent.record_turn = AsyncMock(side_effect=[OSError("temporarily unavailable"), True])
    waiting = asyncio.run(worker.process(job))
    assert waiting.status == "queued"
    worker.clock = lambda: waiting.retry_at
    assert asyncio.run(worker.process(job)).processed
    assert processor.knowledge.publish.call_count == len(processor.agent.requests) == 1


def test_timer_retries_without_new_upload_and_stops_at_limit(tmp_path, monkeypatch):
    from . import worker as worker_module

    async def scenario():
        monkeypatch.setattr(worker_module, "RETRY_DELAYS", (.025, .05))
        store, processor, worker = setup(tmp_path, no_note)
        worker.stt.transcribe.side_effect = OSError("down")
        job = store.accept("a", turn(), b"00")
        await worker.start()
        try:
            async with asyncio.timeout(3):
                while store.pending():
                    await asyncio.sleep(.01)
            failed = store.get(job.owner, job.turn.request_id)
            assert failed.status == "failed" and failed.error == "stt_failed"
            assert worker.stt.transcribe.call_count == 3 and not processor.agent.requests
        finally:
            await worker.close()
    asyncio.run(scenario())
