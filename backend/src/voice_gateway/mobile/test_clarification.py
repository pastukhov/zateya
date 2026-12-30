import asyncio

import pytest

from .test_store import turn
from .test_worker import setup


@pytest.mark.parametrize("include_recording", [True, False])
def test_recording_receipt_across_replacement_question(tmp_path, include_recording):
    store, processor, worker = setup(tmp_path)
    recording = store.accept("a", turn(), b"00")
    chat = recording.turn.conversation_id
    first = asyncio.run(worker.process(recording))
    original = processor.agent.requests[0].knowledge_context["source_id"]
    middle = store.accept("a", turn("text", chat, first.question["id"]), b"yes")
    second = asyncio.run(worker.process(middle))
    assert second.question["id"] != first.question["id"]
    assert not second.resolution["note_saved"]
    intermediate = processor.agent.requests[1].knowledge_context["source_id"]

    def publish(request):
        pending = request.knowledge_context["pending_clarification"]
        assert {item["source_id"] for item in pending["sources"]} == {original, intermediate}
        return dict(reply="Да", note=dict(create=True, title="План", content="План поездки.",
                    knowledge=dict(operation="capture", evidence_sources=[
                        original if include_recording else intermediate])),
                    dialogue_resolution=dict(question_id=second.question["id"], action="answered"))

    processor.agent.callback = publish
    last = store.accept("a", turn("text", chat, second.question["id"]), b"yes")
    result = asyncio.run(worker.process(last))
    assert result.note_saved
    assert result.resolution == dict(question_id=second.question["id"],
                                     source_request_id=recording.turn.request_id,
                                     note_saved=include_recording)
