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


def test_ignore_copies_opt_out_edits_and_removed_citations(live):
    vault, folder, state, run = live
    (folder / 'copy.md').write_bytes((folder / 'a.md').read_bytes())
    (folder / 'excluded.md').write_text('---\nai_review: false\n---\nСекрет.')
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['seen']['copy'] == 1
    assert Exchange().next()
    (folder / 'new.md').write_text('Другая запись.')
    worker_analysis.process(vault, state)
    assert run()['requests'] > 0
    assert 'открыты' not in Exchange().next()['question']
    (folder / 'new.md').unlink()
    worker_analysis.process(vault, state)
    assert run()['questions'] == 0
    assert not Exchange().next()


def test_no_automatic_paid_retry(live):
    vault, folder, state, run = live
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    with pytest.raises(ValueError, match='request_failed'):
        run(lambda req: httpx.Response(502))
    again = run()
    assert again['requests'] == 0 and again['seen']['failed'] == 1
    assert 'budget' not in again
    assert run(retry=True)['questions'] == 1


@pytest.mark.parametrize('metadata', ['ai_review: false', 'ai_review: no', 'ai_review: []'])
def test_privacy_flags(metadata):
    from .eligibility import ai_excluded
    assert ai_excluded(f'---\n{metadata}\n---\nbody')
    assert not ai_excluded('---\nprivate: false\n---\nbody')


def test_site_privacy_does_not_disable_ai():
    from .eligibility import ai_excluded
    assert not ai_excluded('---\nprivate: true\n---\nbody')
    assert ai_excluded('---\nprivate: true\nai_review: false\n---\nbody')


def test_edits_track_the_body_and_keep_evidence(live):
    vault, folder, state, run = live
    note = folder / 'new.md'
    note.write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['questions'] == 1
    note.write_text('---\ncategory: home\n---\nВорота дома открыты.')
    worker_analysis.process(vault, state)
    status = run()
    assert status['requests'] == 0 and status['questions'] == 1
    note.write_text('Теперь ворота дома закрыты.')
    worker_analysis.process(vault, state)
    assert run()['requests'] > 0
    assert run()['requests'] == 0
    with sqlite3.connect(state/'semantic.sqlite') as db:
        assert db.execute('SELECT COUNT(*) FROM live_claims').fetchone()[0] == 2


def test_failed_revision_not_retried_on_frontmatter_change(live):
    vault, folder, state, run = live
    note = folder / 'new.md'
    note.write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    with pytest.raises(ValueError):
        run(lambda req: httpx.Response(502))
    note.write_text('---\nprivate: true\n---\nВорота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['requests'] == 0
    note.write_text('Ворота открыты днём.')
    worker_analysis.process(vault, state)
    assert run()['requests'] > 0


def test_return_to_failed_body_requires_explicit_retry(live):
    vault, folder, state, run = live
    note = folder / 'new.md'
    def edit(text):
        note.write_text(text)
        worker_analysis.process(vault, state)
    edit('Ворота дома открыты.')
    with pytest.raises(ValueError):
        run(lambda req: httpx.Response(502))
    edit('Другая запись.')
    assert run()['requests']
    edit('---\ncategory: home\n---\nВорота дома открыты.')
    status = run()
    assert status['requests'] == status['pending'] == 0
    assert status['seen']['failed'] == 1
    assert run(retry=True)['questions'] == 1
    assert run()['requests'] == 0


def test_topic_after_legacy_links_keeps_evidence(live):
    from .maintenance import topic_block
    vault, folder, state, run = live
    previous = folder / 'a.md'
    previous.write_text(previous.read_text()+'\n\n'+topic_block(['Generated'])+'\n')
    (folder / 'new.md').write_text('Ворота дома открыты.')
    worker_analysis.process(vault, state)
    assert run()['questions'] == 1


def test_legacy_links_after_already_audited_preview():
    import json
    from .live_review import _prior, _sha, _SUFFIX
    from .maintenance import topic_block
    prefix = 'Author\n\n' + topic_block(['Generated']) + '\n'
    text = prefix + _SUFFIX + '\n> Links\n<!-- site-private:end -->'
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE audit_claims(record TEXT)')
        db.execute('CREATE TABLE live_claims(record TEXT)')
        claim = dict(path='a', quote='Author', claim='Author', sha256=_sha(prefix))
        db.execute('INSERT INTO audit_claims VALUES(?)', (json.dumps(claim),))
        item, = _prior(db, {'a': text}, {})
        assert item['sha256'] == _sha(text)
        edited = text + '\nNew author text'
        item, = _prior(db, {'a': edited}, {})
        assert item['sha256'] != _sha(edited)


def test_background_runs_both_jobs_without_voice(monkeypatch, tmp_path):
    import signal
    from . import live_review
    from .. import dialog_vectors
    from ..postgres import search
    from types import SimpleNamespace
    threads = []
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda sig, cb: handlers.update({sig: cb}))
    monkeypatch.setattr(dialog_vectors, "DialogVectors", lambda key: SimpleNamespace(indexed=True, _embed=None))
    monkeypatch.setattr(live_review, "Path", lambda _: tmp_path / "alive")

    def index(vault, embed, stop):
        threads.append("index")
        stop.wait(3)

    def review(key, stop):
        threads.append("review")
        stop.wait(3)

    def touch(path):
        handlers[signal.SIGTERM]()

    monkeypatch.setattr(type(tmp_path), "touch", touch)
    monkeypatch.setattr(search, "index_loop", index)
    monkeypatch.setattr(live_review, "review_loop", review)
    live_review.background("fake")
    assert sorted(threads) == ["index", "review"]
