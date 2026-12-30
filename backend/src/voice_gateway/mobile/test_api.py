import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.src.voice_gateway.app import create_app
from backend.src.voice_gateway.test_pipeline import FakeAgent, FakeSTT, FakeTTS

BASE = "/api/voice/mobile"
AUTH = {"X-Device-Id": "phone", "Authorization": "Bearer token"}
OTHER = {"X-Device-Id": "other", "Authorization": "Bearer other-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_DEVICE_TOKENS", '{"phone":"token","other":"other-token"}')
    with TestClient(create_app(archive_root=tmp_path, stt=FakeSTT(), agent=FakeAgent(),
                               tts=FakeTTS())) as client:
        yield client


def headers(kind):
    return {**AUTH, "X-Request-Id": str(uuid4()), "X-Conversation-Id": str(uuid4()),
            "X-Kind": kind, "Content-Type": "application/octet-stream" if kind != "text" else "application/json"}


def test_upload_auth_limits_duplicate_and_owner(client):
    assert client.get(BASE+"/profile", headers=AUTH).json() == dict(
        device_id="phone", api_version=1, max_audio_bytes=19200000, max_text_chars=4000)
    h = headers("recording")
    post = BASE + "/turns"
    assert client.post(post, headers={**h, "Authorization": "Bearer wrong"}, content=b"").status_code == 401
    assert client.post(post, headers=h, content=b"x"*19200001).status_code == 413
    for invalid in [b"", b"x"]:
        assert client.post(post, headers=h, content=invalid).status_code == 400
    first = client.post(post, headers=h, content=b"00")
    second = client.post(post, headers=h, content=b"00")
    assert first.status_code == second.status_code == 202
    assert first.json()["turn_id"] == second.json()["turn_id"]
    conflict = client.post(post, headers=h, content=b"01")
    assert conflict.status_code == 409 and conflict.json()["detail"]["error"] == "idempotency_conflict"
    path = BASE + "/requests/" + h["X-Request-Id"]
    for _ in range(100):
        body = client.get(path, headers=AUTH).json()
        if body["status"] == "ready":
            break
        time.sleep(.02)
    assert body["audio_ready"] and body["reply"] == "ответ"
    assert client.get(path+"/audio", headers=AUTH).content.startswith(b"RIFF")
    for route in [path, path+"/audio"]:
        assert client.get(route, headers=OTHER).status_code == 404
        assert client.get(route).status_code == 401


def test_text_limits_and_uuid(client):
    h = headers("text")
    post = BASE + "/turns"
    for payload in [{}, {"text": " "}, {"text": 1}, {"text": "x", "extra": True}]:
        assert client.post(post, headers=h, json=payload).status_code == 400
    assert client.post(post, headers={**h, "X-Request-Id": "../"}, json={"text":"x"}).status_code == 400
    assert client.post(post, headers=h, json={"text":"я"*4001}).status_code == 413
    assert client.post(post, headers=h, json={"text":"я"*4000}).status_code == 202


def test_question_conflicts_include_public_question(tmp_path):
    from fastapi import FastAPI
    from .api import install_mobile_routes
    from .test_worker import setup
    from .test_store import turn
    import asyncio

    store, processor, worker = setup(tmp_path)
    initial = store.accept("phone", turn(), b"00")
    question = asyncio.run(worker.process(initial)).question
    app = FastAPI()
    install_mobile_routes(app, store, worker, {"phone": "token"})
    with TestClient(app) as client:
        h = {**headers("text"), "X-Conversation-Id": initial.turn.conversation_id}
        conflict = client.post(BASE+"/turns", headers=h, json={"text":"да"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == {"error": "question_pending", "question": question}
        processor.dialogue.clock = lambda: question["expires_at"] + 1
        h["X-Answer-To"] = question["id"]
        expired = client.post(BASE+"/turns", headers=h, json={"text":"да"})
        assert expired.status_code == 409
        assert expired.json()["detail"]["error"] == "question_expired"


def test_live_history(client):
    h = headers("recording")
    path = BASE + "/history"
    assert client.post(BASE+"/turns", headers={**h, "X-Kind": "voice"}, content=b"00").status_code == 400
    assert client.get(path).status_code == 401
    assert client.get(path, headers=AUTH).status_code == 400
    assert client.post(BASE+"/turns", headers=h, content=b"00").status_code == 202
    for _ in range(100):
        turns = client.get(path, headers=h).json()
        if turns:
            break
        time.sleep(.02)
    assert turns == [{"question": client.get(BASE+"/requests/"+h["X-Request-Id"],
                                            headers=h).json()["transcript"], "answer": "ответ"}]
    assert client.get(path, headers={**h, **OTHER}).json() == []
    assert client.get(path, headers=headers("text")).json() == []
