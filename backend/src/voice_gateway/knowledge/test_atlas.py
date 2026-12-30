from datetime import date

import pytest

from .atlas import ATLAS, render
from .maintenance import maintain, _load
from .store import KnowledgeStore, KnowledgeConflict, digest


def test_atlas(tmp_path):
    vault = tmp_path / 'vault'
    vault.mkdir()
    store = KnowledgeStore(vault, tmp_path / 'state')
    a, b = 'ideas/old.md', 'Материалы/new.md'
    raw = b'---\ncreated: 2025-01-01\ndevices: [CoreS3]\n---\nFirst thought'
    store._write(a, raw)
    store._write(b, b'---\ncreated: 2026-12-20\nsource: https://example.org/article\ndevices: [CoreS3]\n---\nNew source')
    store._write('ideas/hidden.md', b'---\nai_review: false\n---\nsecret')
    notes = _load(store)
    today = date(2026, 12, 29)
    pairs = [[a, digest(raw), b, digest(store._read(b)), .88]]
    text = render(notes, today, pairs, [])
    assert '88%' in text and 'CoreS3' in text and 'example' in text
    assert '2025-W01' in text and '2026-12' in text and 'secret' not in text
    assert 'old.md' in text.split('## Вернуться к идеям')[1].split('##')[0]
    pairs[0][1] = 'stale'
    assert '88%' not in render(notes, today, pairs, [])
    maintain(store, today)
    assert store._read(a) == raw
    assert not maintain(store, today)['written']
    store._write(ATLAS, store._read(ATLAS).replace(b'CoreS3', b'EDIT'))
    with pytest.raises(KnowledgeConflict):
        maintain(store, today)


def test_decision_link_and_evidence():
    today = date(2026, 12, 29)
    notes = {'ideas/a.md': dict(meta={}, title='A', raw=b'a', plain_raw='', preview='A'),
             'ideas/b.md': dict(meta={'created': today, 'supersedes': '[[Затея/ideas/a]]'},
                                title='B', raw=b'b', plain_raw='', preview='B')}
    decision = dict(status='resolved', reason='выбрали B', decided_at='2026-12-29',
                    question='Выбор', citations=[dict(path='Затея/ideas/b.md')])
    text = render(notes, today, [], [decision])
    assert 'выбрали B' in text and 'заменяет' in text.split('## Решения')[1].split('##')[0]
    del notes['ideas/b.md']
    assert 'выбрали B' not in render(notes, today, [], [decision])


def test_neighbors_independent_of_new_embeddings(monkeypatch):
    from unittest.mock import Mock
    from ..postgres import search
    stop = Mock()
    stop.is_set.side_effect = [False, True]
    monkeypatch.setattr(search, 'refresh', Mock(side_effect=TimeoutError()))
    monkeypatch.setattr(search, 'share_neighbors', Mock())
    search.index_loop(None, None, stop)
    search.share_neighbors.assert_called_once()


def test_mentions_are_bounded():
    words = ' '.join('Device' + str(i) for i in range(50))
    notes = {f'ideas/{i}.md': dict(meta={}, title='name', raw=b'a', plain_raw=words, preview='')
             for i in range(10)}
    page = render(notes, date.today(), [], [])
    assert page.count('### Device') == 12
    assert page.count('](../ideas/') == 36


def test_topic_navigation():
    def note(title, **meta):
        return dict(title=title, meta=meta, raw=b'a', plain_raw='', preview='')
    topic = 'wiki/concepts/t.md'
    notes = {topic: note('Тема'),
             'ideas/a.md': note('Раньше', category=topic, created='2025-01-01'),
             'ideas/b.md': note('Позже', topics=[topic, topic], category=topic,
                                created='2026-01-01', supports='ideas/a.md')}
    page = render(notes, date.today(), [], [])
    assert '[[#По темам]]' in page and '[[#Дневник]]' in page
    assert '[[#Люди]]' not in page
    group = page.split('## По темам\n')[1].split('## ')[0]
    assert '> [!abstract]- [Тема](../wiki/concepts/t.md) · 2' in group
    assert group.index('Позже') < group.index('Раньше')
    assert group.count('Позже') == 1 and 'тема, категория' in group
    assert '→ подтверждает →' in page
    del notes[topic]
    assert 'По темам' not in render(notes, date.today(), [], [])


def test_incomplete_heads_keep_last_complete_exchange(monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from ..postgres import search
    from . import review_exchange
    session = MagicMock()
    monkeypatch.setattr(search.db, 'session', lambda: session)
    monkeypatch.setattr(review_exchange, '_root', lambda: tmp_path)
    rows = session.__enter__.return_value.execute.return_value.fetchall
    rows.side_effect = [[(None,) * 5], [], [('Затея/ideas/a.md', 'a', 'Затея/ideas/b.md', 'b', .8)]]
    path = tmp_path / 'neighbors.json'
    path.write_text('previous')
    search.share_neighbors()
    assert path.read_text() == 'previous'
    search.share_neighbors()
    assert path.read_text() == '[]'
    search.share_neighbors()
    assert 'ideas/b.md' in path.read_text()


def test_index_rejects_partial_scan_before_database_changes(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import pytest
    from ..postgres import search
    from .retrieval import VaultRetrieval
    (tmp_path / 'a.md').write_text('alpha')
    (tmp_path / 'b.md').write_text('beta')
    reader = VaultRetrieval(tmp_path, max_files=1)
    assert len(reader.scan()) == 1
    monkeypatch.setattr(search, 'VaultRetrieval', lambda *args, **kwargs: reader)
    session = Mock(side_effect=AssertionError('partial scan reached DB'))
    monkeypatch.setattr(search.db, 'session', session)
    with pytest.raises(TimeoutError):
        search.refresh(tmp_path, None)
    session.assert_not_called()


def test_index_scan_deadline_and_exclusions(tmp_path):
    import pytest
    from .retrieval import VaultRetrieval
    (tmp_path / 'a.md').write_text('alpha')
    (tmp_path / 'b.md').write_text('---\nai_review: false\n---\nbeta')
    reader = VaultRetrieval(tmp_path, respect_ai_review=True)
    assert list(reader.scan(require_complete=True)) == ['a.md']
    reader.max_scan_seconds = 0
    with pytest.raises(TimeoutError):
        reader.scan(require_complete=True)
