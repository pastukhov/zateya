from datetime import date
from unittest.mock import Mock
import json

from . import cross_topics as cross, synthesis
from .maintenance import _load, maintain
from .store import KnowledgeStore, digest


def sample(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path / 'state')
    texts, spans = {}, {}
    for i, subject in enumerate(['lamp', 'alarm', 'lamp']):
        quote = f'Таймер включает сигнал устройства номер {i}.'
        raw = f'---\ncategory: wiki/concepts/{subject}\n---\n{quote}'
        path = f'ideas/{i}.md'
        store._write(path, raw.encode())
        store._write(f'wiki/concepts/{subject}.md', subject.encode())
        texts['Затея/' + path] = raw
        texts[f'Затея/wiki/concepts/{subject}.md'] = subject
        spans[digest(raw.encode())] = [(raw.index(quote), len(quote), -1, 0)]
    return store, texts, spans


def item(a, b):
    return dict(left=a, right=b, against='Сигнал не слышен.', idea='Перенести сигнал таймера между устройствами.',
                limit='Устройства различаются.', trial='Сравнить сигнал на стенде.')


def test_cross_checks(tmp_path):
    store, _, spans = sample(tmp_path)
    notes = _load(store)
    key, payload, _ = cross.inputs(notes, spans)
    result = dict(links=[item(1, 1), item(1, 2), item(2, 1), item(1, 3), item(2, 999)])
    lines = cross.render(notes, spans, {key: result})
    assert '\n'.join(lines).count('устройства номер') == 2
    notes['ideas/0.md']['raw'] = b'changed'
    assert not cross.render(notes, spans, {key: result})


def test_cache_and_ownership(tmp_path):
    store, texts, spans = sample(tmp_path)
    client = Mock(state=tmp_path, stop=None)
    client.call.return_value = dict(links=[item(1, 2)])
    for _ in range(2):
        synthesis.run(client, tmp_path, texts, [], spans)
    assert client.call.call_count == 2
    reports = json.loads((tmp_path / 'briefs.json').read_text())
    path = 'Обзор/Между темами.md'
    maintain(store, date.today(), pairs=[], spans=spans, reports=reports)
    assert 'Сравнить' in store._read(path).decode()
    assert 'Сигнал не слышен' in store._read(path).decode()
    store._write(path, b'mine')
    maintain(store, date.today(), pairs=[], spans=spans, reports={})
    assert store._read(path) == b'mine'


def test_exclude_noise_and_shared_secondary_category(tmp_path):
    store, _, spans = sample(tmp_path)
    notes = _load(store)
    notes['ideas/1.md']['meta']['type'] = 'test'
    assert cross.inputs(notes, spans)[0] is None
    notes = _load(store)
    notes['ideas/1.md']['meta']['topics'] = ['wiki/concepts/lamp']
    key, _, _ = cross.inputs(notes, spans)
    assert not cross.render(notes, spans, {key: dict(links=[item(1, 2)])})


def test_limit_and_no_markup(tmp_path):
    store, _, spans = sample(tmp_path)
    notes = _load(store)
    key, payload, _ = cross.inputs(notes, spans)
    link = dict(item(1, 2), idea='[[injected]]')
    assert '[[' not in str(cross.render(notes, spans, {key: dict(links=[link])}))
    assert not cross.render(notes, spans, {key: dict(links=[dict(link, trial='x'*321)])})


def test_quotes_have_opaque_source_ids(tmp_path):
    store, _, spans = sample(tmp_path)
    notes = _load(store)
    path = 'ideas/0.md'
    spans[digest(notes[path]['raw'])].append((notes[path]['raw'].decode().index('сигнал'), 16, -1, 0))
    _, payload, paths = cross.inputs(notes, spans)
    ids = [row['source'] for row in payload['sources']]
    assert len(ids) == 4 and len(set(ids)) == 3
    assert len({i for i, p in zip(ids, paths) if p == path}) == 1
    assert all(type(i) is int for i in ids)


def test_review_requires_a_counterexample_and_original_pair():
    draft = dict(links=[item(1, 2)])
    good = dict(item(1, 2), against='Критерий одинаков для обоих вариантов.')
    reviewed = dict(links=[good, dict(good, against=''), dict(good, left=3),
                           dict(good, trial='Найти 30 повторов.')])
    assert cross.reviewed(draft, reviewed)['links'] == [good]


def test_counterexample_compares_completed_trials():
    draft = dict(links=[item(1, 2)])
    good = dict(item(1, 2), against='В обоих вариантах сигнал пропущен одинаково часто.')
    skipped = dict(good, against='Если забыть включить таймер, то сигнал пропущен.')
    assert cross.reviewed(draft, dict(links=[good, skipped]))['links'] == [good]
