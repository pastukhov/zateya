import pytest

from .store import KnowledgeStore, KnowledgeConflict, metadata
from backend.src.voice_gateway.models.hermes_response import HermesNote


def job(number=1):
    return dict(device_id='mic',request_id=f'r{number}',turn_id=f't{number}',created_at='2026-11-04',channel='recorder',client_id='mic')


def hashes(vault):
    return {str(p.relative_to(vault)):p.read_bytes() for p in vault.rglob('*.md')}


def test_first_query_never_creates_markdown_and_evidence_survives_restart(tmp_path):
    vault=tmp_path/'vault';vault.mkdir();(vault/'Personal.md').write_text('Моя заметка')
    before=hashes(vault);store=KnowledgeStore(vault,tmp_path/'state')
    sid=store.capture(job(),'Вопрос про отпуск?',defer=True)
    context=store.context('mic',sid,'Вопрос про отпуск?')
    receipt=store.publish(sid,'mic',HermesNote(knowledge={'operation':'query'}),context,'Не знаю')
    assert receipt['operation']=='query'
    assert hashes(vault)==before
    reloaded=KnowledgeStore(vault,tmp_path/'state')
    assert reloaded.context('mic',sid,'')['recent_sources'][0]['transcript']=='Вопрос про отпуск?'
    assert reloaded.receipt(sid)['operation']=='query'
    with pytest.raises(KnowledgeConflict):reloaded.capture(job(),'Другой вопрос',defer=True)


def test_later_note_materializes_original_clarification_evidence_atomically(tmp_path):
    vault=tmp_path/'vault';vault.mkdir();store=KnowledgeStore(vault,tmp_path/'state')
    first=store.capture(job(),'Неясная мысль об отпуске',defer=True)
    second=store.capture(job(2),'Да, поездка в январе',defer=True)
    context=store.context('mic',second,'да')
    note=HermesNote(create=True,title='Отпуск',content='Поездка в январе.',knowledge=dict(operation='capture',evidence_sources=[first,second]))
    receipt=store.publish(second,'mic',note,context,'готово')
    assert receipt['operation']=='capture'
    original=(store.root/f'sources/{first}.md').read_bytes()
    assert metadata(original)['request_id']=='r1'
    assert metadata(original)['audio_turn_id']=='t1'
    assert b'2026-11-04' in original
    assert 'Неясная мысль' in original.decode()
    assert first in (store.root/'ideas/Отпуск.md').read_text()


def test_explicit_capture_without_note_is_durable_without_publishing(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    state = tmp_path / "state"
    store = KnowledgeStore(vault, state)
    job = dict(device_id="mic", request_id="request", turn_id="turn",
               created_at="2026-12-16T10:00:00+00:00")
    source = store.capture(job, "Проверка", defer=True)
    context = store.context("mic", source, "Проверка")
    proposal = HermesNote(create=False, knowledge={"operation": "capture"})
    receipt = store.publish(source, "mic", proposal, context, "Слышу")
    assert receipt == {"reply": "Слышу", "source_id": source, "operation": "none", "pages": []}
    restarted = KnowledgeStore(vault, state)
    assert restarted.publish(source, "mic", proposal, context, "Другой ответ") == receipt
    assert restarted.completed_operation("mic", "request") == "none"
    assert restarted.completed_operation("other", "request") is None
    assert not restarted.note_saved("mic", "request")
    assert not list(vault.rglob("*.md"))
    assert not list(vault.rglob("*.json"))


@pytest.mark.parametrize(
    ("fields", "proposal_fields", "context", "awaiting_clarification"),
    [
        ({}, {}, {}, False),
        ({"create": True}, {}, {}, False),
        ({"create": False, "title": "Идея"}, {}, {}, False),
        ({"create": False, "content": "Идея"}, {}, {}, False),
        ({"create": False}, {"target_id": "0" * 32}, {}, False),
        ({"create": False}, {"organization": {}}, {}, False),
        ({"create": False}, {"evidence_sources": ["source"]}, {}, False),
        ({"create": False}, {"pages": [
            {"path": "wiki/concepts/test.md", "title": "Тема", "content": "Тема",
             "sources": ["source"]},
        ]}, {}, False),
        ({"create": False}, {}, {"pending_clarification": {"sources": []}}, False),
        ({"create": False}, {}, {}, True),
    ],
)
def test_incomplete_capture_does_not_get_a_receipt(
    tmp_path, fields, proposal_fields, context, awaiting_clarification,
):
    vault = tmp_path / "vault"
    vault.mkdir()
    store = KnowledgeStore(vault, tmp_path / "state")
    source = store.capture(job(), "Проверка", defer=True)
    note = HermesNote(**fields, knowledge={"operation": "capture", **proposal_fields})
    with pytest.raises(KnowledgeConflict, match="empty idea"):
        store.publish(source, "mic", note, context, "Слышу",
                      awaiting_clarification=awaiting_clarification)
    assert store.receipt(source) is None
