import asyncio

import sqlite3

import httpx
import pytest

from ..test_text_turns import make_request, QueryAgent
from ..text_turns import TextTurnProcessor
from . import worker_analysis, full_audit
from .live_review import cycle
from .review_exchange import Exchange
from .review_page import PAGE, publish_current
from .store import KnowledgeStore
from .test_full_audit import successful


@pytest.fixture
def live(tmp_path, monkeypatch):
    folder = tmp_path / 'vault/Затея/ideas'
    folder.mkdir(parents=True)
    state = tmp_path / 'state'
    state.mkdir()
    exchange = tmp_path / 'exchange'
    exchange.mkdir()
    monkeypatch.setenv('ZATEYA_REVIEW_DIR', str(exchange))
    previous = folder / 'a.md'
    previous.write_text('Ворота дома закрыты.')
    vault = tmp_path / 'vault'
    worker_analysis.process(vault, state)
    full_audit.run(vault, state, execute=True, key='key', transport=httpx.MockTransport(successful))
    previous.write_text(previous.read_text()+'<!-- site-private:start -->\n\n> [!info]- Связи Затеи\n> Личное\n<!-- site-private:end -->')
    worker_analysis.process(vault, state)

    def run(handler=successful, **kwargs):
        return cycle(vault, state, 'key', transport=httpx.MockTransport(handler), **kwargs)
    assert run()['requests'] == 0
    return vault, folder, state, run


def test_new_conflict_voice_resolution_and_delivery(live, tmp_path):
    vault, folder, state, run = live
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['requests'] == 3
    assert run()['requests'] == 0
    exchange = Exchange()
    question = exchange.next()
    assert 'открыты' in question['question'] and 'закрыты' in question['question']
    store = KnowledgeStore(vault, tmp_path / 'work')
    assert publish_current(store)
    assert not publish_current(store)
    assert 'Что считать верным' in store._read(PAGE).decode()
    processor = TextTurnProcessor(QueryAgent(), knowledge=store)

    async def resolve():
        for i, text in enumerate(['Какие есть противоречия?', 'Решение по противоречию: ворота закрыты.']):
            result = await processor.process(make_request(i+1, text=text, archive_dir=tmp_path/'audio'/str(i)))
            assert result.receipt['operation'] == 'query'
            assert ('сохранено' if i else 'открыты') in result.reply
    asyncio.run(resolve())
    assert exchange.next() is None
    assert not exchange.resolve(question['id'], 'resolved', 'другое', 'other')
    assert run()['questions'] == 0
    assert not exchange.pending()
    assert publish_current(store)
    assert 'ворота закрыты.' in store._read(PAGE).decode().replace('\\', '')
    assert not publish_current(store)
    with sqlite3.connect(state/'semantic.sqlite') as db:
        assert db.execute('SELECT status,author FROM question_review').fetchone() == ('resolved','manual')
        assert db.execute('SELECT COUNT(*) FROM question_review_history').fetchone()[0] == 2


def test_ignore_copies_private_edits_and_removed_citations(live):
    vault, folder, state, run = live
    (folder / 'copy.md').write_bytes((folder / 'a.md').read_bytes())
    (folder / 'excluded.md').write_text('---\nprivate: true\n---\nСекрет.')
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['seen']['copy'] == 1
    assert Exchange().next()
    (folder / 'new.md').write_text('Другая запись.')
    worker_analysis.process(vault, state)
    assert run()['requests'] == 0
    assert not Exchange().next()


def test_no_automatic_paid_retry(live):
    vault, folder, state, run = live
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    with pytest.raises(ValueError, match='request_failed'):
        run(lambda req: httpx.Response(502))
    again = run()
    assert again['requests'] == 0 and again['seen']['failed'] == 1
    assert again['budget']['reserved_micro_usd'] > 0
    assert run(retry=True)['questions'] == 1


@pytest.mark.parametrize('metadata', ['private: "true"', 'ai_review: false', '"private": yes', 'private: []'])
def test_privacy_flags(metadata):
    from .live_review import _private
    assert _private(f'---\n{metadata}\n---\nbody')
    assert not _private('---\nprivate: false\n---\nbody')
