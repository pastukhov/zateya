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
    assert 'old.md' in text.split('Вернуться')[1].split('##')[0]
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
