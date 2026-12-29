import json
from datetime import date
from unittest.mock import Mock

import pytest

from . import synthesis
from .atlas import ATLAS
from .maintenance import maintain, _load
from .store import KnowledgeStore, digest
from .topic_pages import evidence


def sample(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path / 'state')
    texts, claims, pairs = {}, [], []
    for i, day in enumerate(['2025-12-31', '2026-01-01', '2026-02-02']):
        path = f'ideas/{i}.md'
        quote = f'Аппарат Орион собран на плате версии {i}.'
        raw = f'---\ncreated: {day}\ntags: [проект]\n---\n{quote}'
        store._write(path, raw.encode())
        texts['Затея/'+path] = raw
        sha = digest(raw.encode())
        claims.append(dict(path='Затея/'+path, sha256=sha, quote=quote, entity='Орион'))
        if i:
            pairs.append(['ideas/0.md', claims[0]['sha256'], path, sha, .8])
    return store, pairs, evidence(claims, texts), texts


def answer():
    return {k: dict(text='Обзор Ориона', refs=[1, 2], kind='summary') for k in synthesis.FIELDS}


def test_desk(tmp_path):
    store, pairs, spans, texts = sample(tmp_path)
    client = Mock(state=tmp_path, stop=None)
    def fake(stage, model, prompt, payload, schema, check):
        if 'period' in payload:
            return dict(summary=dict(text='Вывод периода', refs=[1]))
        return answer()
    client.call.side_effect = fake
    for _ in range(5):
        synthesis.run(client, tmp_path, texts, pairs, spans)
    assert client.call.call_count == 10
    assert client.call.call_args_list[1].args[0] == 'verify-topic'
    reports = json.loads((tmp_path / 'briefs.json').read_text())

    def update():
        return maintain(store, date.today(), pairs=pairs, spans=spans, reports=reports)
    update()
    def read(name):
        return store._read('Обзор/'+name+'.md').decode()
    for name in ['Постоянные вопросы', 'Пробелы', 'На чём остановились', 'Темы/проект']:
        assert 'Обзор Ориона' in read(name)
    assert 'Орион' in read('Сущности')
    diary = read('Итоги')
    assert diary.count('Вывод периода') == 8
    assert all(x in diary for x in ('2026-W01', '2026-01', '2025-12', '2026-02'))
    assert 'Итоги' in store._read(ATLAS).decode()
    assert not update()['written']
    assert all(store._read(p[6:]).decode() == t for p, t in texts.items())
    store._write('Обзор/Итоги.md', b'mine')
    store._write('ideas/0.md', b'---\nai_review: false\n---\nprivate')
    update()
    assert store._read('Обзор/Итоги.md') == b'mine'
    assert 'Обзор Ориона' not in read('Постоянные вопросы')
    assert '0.md' not in read('Сущности')


def test_failed_brief_and_bogus_sources(tmp_path):
    store, pairs, spans, texts = sample(tmp_path)
    client = Mock(state=tmp_path, stop=None)
    client.call.side_effect = ValueError('request_failed')
    for _ in range(5):
        synthesis.run(client, tmp_path, texts, pairs, spans)
    assert client.call.call_count == 4
    bad = answer()
    bad['summary']['refs'] = [0, 4]
    with pytest.raises(ValueError):
        synthesis.validate(bad, 3)


def test_periods_use_child_summaries_only(tmp_path):
    store, _, spans, _ = sample(tmp_path)
    reports = {}
    seen = []
    for period, key, payload, refs in synthesis.periods(_load(store), spans, reports):
        seen.append(period)
        if len(period) > 2:
            assert all('excerpts' in item for item in payload['sources'])
        else:
            assert all(item['conclusion'] == 'Вывод' for item in payload['sources'])
        reports[key] = {'summary': dict(text='Вывод', refs=[1])}
    assert ('2025', '2025-12', '2026-W01') in seen
    assert ('2026', '2026-01', '2026-W01') in seen
    assert ('2026',) in seen


def test_synthesis_drops_changed_sources_and_excludes_opt_out(tmp_path):
    store, pairs, spans, texts = sample(tmp_path)
    client = Mock(state=tmp_path, stop=None)
    client.call.side_effect = lambda *a: (answer() if 'period' not in a[3] else
                                          dict(summary=dict(text='Вывод', refs=[1])))
    synthesis.run(client, tmp_path, texts, pairs, spans)
    key = next(iter(json.loads((tmp_path / 'briefs.json').read_text())))
    texts['Затея/ideas/0.md'] = '---\nai_review: false\n---\nsecret'
    client.reset_mock()
    synthesis.run(client, tmp_path, texts, pairs, spans)
    assert key not in json.loads((tmp_path / 'briefs.json').read_text())
    assert 'secret' not in str(client.call.call_args_list)


def test_topic_uses_current_concept_and_distinguishes_drafts(tmp_path):
    store, _, spans, _ = sample(tmp_path)
    notes = _load(store)
    paths = sorted(notes)
    for n in notes.values():
        n['meta'].update(category='[[Затея/wiki/concepts/orion]]', status='draft')
    old, _, _ = synthesis.inputs('проект', paths, notes, spans)
    concept = 'wiki/concepts/orion.md'
    store._write(concept, 'Утверждена версия Б.\npassword: hidden'.encode())
    notes[concept] = _load(store)[concept]
    new, data, refs = synthesis.inputs('проект', paths, notes, spans)
    assert old != new and refs[-1] == concept
    assert data['sources'][0]['status'] == 'draft'
    assert 'версия Б' in str(data) and 'hidden' not in str(data)
    assert concept not in synthesis.inputs('', paths, notes, spans)[2]


def test_primary_heading_excludes_old_alternatives(tmp_path):
    store, _, spans, _ = sample(tmp_path)
    notes = _load(store)
    paths = sorted(notes)
    for n in notes.values():
        n['meta'].update(category='wiki/concepts/orion', status='draft')
    concept = 'wiki/concepts/orion.md'
    store._write(concept, ('## Основной вариант\nУтверждена версия Б.\npassword: hidden\n'
                           '## Варианты\nВыбор не сделан.').encode())
    notes[concept] = _load(store)[concept]
    _, data, _ = synthesis.inputs('проект', paths, notes, spans)
    assert 'Утверждена версия Б' in str(data)
    assert 'Выбор не сделан' not in str(data) and 'hidden' not in str(data)
    assert data['sources'][-1]['status'] == 'primary'
