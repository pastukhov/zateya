from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest

from .store import Conflict, MobileStore, Turn


def turn(kind="recording", conversation=None, answer=None):
    return Turn(str(uuid4()), conversation or str(uuid4()), kind, answer)


def test_durable_race_and_conflicts(tmp_path):
    def reopen():
        return MobileStore(tmp_path/"queue", tmp_path)

    store = reopen()
    request = turn()
    with ThreadPoolExecutor(2) as pool:
        first, duplicate = pool.map(lambda _: store.accept("a", request, b"00"), range(2))
    assert first.turn_id == duplicate.turn_id
    assert len(store.pending()) == 1
    assert store.get("b", request.request_id) is None
    other = store.accept("b", request, b"00")
    assert other.context_id != first.context_id
    for changed, body in [(replace(request, kind="text"), b"00"),
                          (replace(request, conversation_id=str(uuid4())), b"00"),
                          (replace(request, answer_to=str(uuid4())), b"00"),
                          (request, b"11")]:
        with pytest.raises(Conflict, match="idempotency_conflict"):
            store.accept("a", changed, body)
    with pytest.raises(Conflict):
        store.accept("a", turn(conversation=request.conversation_id), b"00")
    store.save(first, status="processing", transcript="partial")
    assert reopen().pending()[0].transcript == "partial"
    assert (store.directory(first)/"input.pcm").read_bytes() == b"00"


def test_live_history_pins_recording_and_excludes_unfinished(tmp_path):
    store = MobileStore(tmp_path/"queue", tmp_path)
    chat = str(uuid4())
    for i in range(6):
        request = turn("text" if i else "recording", chat)
        job = store.accept("a", request, b"00")
        store.save(job, status="ready" if i < 5 else "processing", transcript=str(i), reply="ok")
    assert [row["question"] for row in store.history("a", chat)] == ["0", "2", "3", "4"]
