from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from ..knowledge.store import KnowledgeStore
from ..models.hermes_response import HermesNote
from .api import install_voice_job_routes
from .store import VoiceJobStore
from .worker import VoiceJobWorker


@pytest.mark.parametrize(
    ("status", "operation", "follow_up", "clarification", "processed", "saved"),
    [
        ("ready", "capture", None, False, True, True),
        ("ready", "query", None, False, True, False),
        ("ready", "none", None, False, True, False),
        ("ready", "plan", None, False, True, False),
        ("ready", "query", {"listen": True}, False, False, False),
        ("ready", "query", None, True, False, False),
        ("ready", None, None, False, False, False),
        ("failed", "capture", None, False, False, False),
        ("interrupted", "capture", None, False, False, False),
        ("running", "capture", None, False, False, False),
    ],
)
def test_note_status_uses_committed_receipt_and_durable_request_identity(
    tmp_path, status, operation, follow_up, clarification, processed, saved
):
    async def scenario():
        vault = tmp_path / "vault"
        vault.mkdir()
        state = tmp_path / "knowledge"
        db = tmp_path / "voice-jobs.sqlite"
        archive = tmp_path / "archive"
        jobs = VoiceJobStore(db, archive)
        jobs.initialize()
        request_id = str(uuid.uuid4())
        request_url = f"/api/voice/requests/{request_id}"
        pcm = b"\x00\x00" * 50
        headers = {
            "X-Request-Id": request_id,
            "X-Device-Id": "mic",
            "Authorization": "Bearer secret",
        }

        def make_client(store, knowledge):
            app = FastAPI()
            worker = VoiceJobWorker(store, processor=None)
            install_voice_job_routes(
                app, store, worker, {"mic": "secret", "other": "other-secret"},
                knowledge=knowledge,
            )
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )

        knowledge = KnowledgeStore(vault, state)
        async with make_client(jobs, knowledge) as client:
            assert (await client.get(request_url, headers=headers)).status_code == 404
            accepted = await client.post("/api/voice/turns", headers=headers, content=pcm)
            assert accepted.status_code == 202
            assert "note_saved" not in accepted.json()
            turn_id = accepted.json()["turn_id"]

        assert jobs.mark_running(turn_id)
        if operation:
            transcript = "Хочу вести идеи"
            source = knowledge.capture(jobs.get(turn_id), transcript, defer=True)
            create = operation in {"capture", "plan"}
            note = HermesNote(
                create=create, title="Идеи" if create else "",
                content="Вести идеи." if create else "",
                knowledge={"operation": "capture" if operation == "none" else operation},
            )
            receipt = knowledge.publish(
                source, "mic", note, knowledge.context("mic", source, transcript), "Готово",
                awaiting_clarification=clarification,
            )
            assert receipt["operation"] == operation
        if status != "running":
            jobs.finish(
                turn_id, status, follow_up=follow_up, answer={"text": "Готово"},
            )
        restarted = VoiceJobStore(db, archive)
        restarted.initialize()
        if status != "running":
            restarted.recover_after_restart()
        async with make_client(restarted, KnowledgeStore(vault, state)) as client:
            assert (await client.get(request_url)).status_code == 401
            foreign = {"X-Device-Id": "other", "Authorization": "Bearer other-secret"}
            assert (await client.get(request_url, headers=foreign)).status_code == 404
            compact_url = f"{request_url}?receipt=1"
            unauthorized = await client.get(compact_url)
            assert unauthorized.status_code == 401
            assert unauthorized.json() == {"detail": {"error": "unauthorized"}}
            missing = await client.get(compact_url, headers=foreign)
            assert missing.status_code == 404
            assert missing.json() == {"detail": {"error": "not_found"}}
            compact = await client.get(compact_url, headers=headers)
            expected = {"turn_id": turn_id, "status": status}
            if processed:
                expected["processed"] = True
            if saved:
                expected["note_saved"] = True
            assert compact.status_code == 200
            assert compact.json() == expected
            for url in (request_url, f"/api/voice/turns/{turn_id}"):
                result = await client.get(url, headers=headers)
                assert result.status_code == 200
                payload = result.json()
                assert payload["turn_id"] == turn_id
                assert payload["request_id"] == request_id
                assert payload["status"] == status
                if status == "ready":
                    assert payload.get("follow_up") == follow_up
                    assert payload["answer_url"] == f"/api/voice/turns/{turn_id}/answer"
                if processed:
                    assert payload["processed"] is True
                else:
                    assert "processed" not in payload
                if saved:
                    assert payload["note_saved"] is True
                else:
                    assert "note_saved" not in payload
            duplicate = await client.post("/api/voice/turns", headers=headers, content=pcm)
            assert duplicate.status_code == 202
            assert duplicate.json()["turn_id"] == turn_id
            assert duplicate.json()["status"] == status
            assert "note_saved" not in duplicate.json()
            assert "processed" not in duplicate.json()
            conflict = await client.post("/api/voice/turns", headers=headers, content=b"\x01\x00")
            assert conflict.status_code == 409
        assert not restarted.queued()
        assert len(list((knowledge.root / "ideas").glob("*.md"))) == (operation == "capture")

    asyncio.run(scenario())
