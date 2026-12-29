import json
from unittest.mock import Mock

from . import synthesis
from .desk import build
from .maintenance import parse_note, _load
from .store import digest
from .test_desk import sample, answer
from .topic_pages import discover


def test_large_named_series_requires_title_and_current_pair():
    notes, pairs = {}, []
    for i in range(22):
        p = f'ideas/{i}.md'
        raw = f'---\ntitle: Каталог {i}\ntags: [общее, каталог]\n---\nСтатья {i}'.encode()
        notes[p] = parse_note(p, raw)
        if i:
            pairs.append(('ideas/0.md', digest(notes['ideas/0.md']['raw']), p, digest(raw), .71))
    assert discover(notes, pairs, {}) == {'каталог': set(notes)}
    notes[p]['raw'] = b'changed'
    assert p not in discover(notes, pairs, {})['каталог']


def test_outside_groups(tmp_path):
    store, _, spans, _ = sample(tmp_path)
    store._write('wiki/concepts/star.md', b'# Star')
    notes = _load(store)
    notes['ideas/1.md']['meta']['category'] = 'wiki/concepts/star'
    notes['ideas/2.md']['meta']['type'] = 'test'
    _, pages = build(notes, {}, spans, {}, [])
    text = '\n'.join(pages['За пределами тем'])
    assert 'star.md' in text and '1.md' in text and '0.md' in text and '2.md' not in text
    assert 'версии 1' in text


def test_repair_only_missing_and_do_not_repeat(tmp_path):
    store, pairs, spans, texts = sample(tmp_path)
    key, _, _ = synthesis.inputs('проект', sorted(_load(store)), _load(store), spans)
    report = answer()
    report['answer'] = dict(text='', refs=[])
    output = tmp_path / 'briefs.json'
    output.write_text(json.dumps({key: report}))
    client = Mock(state=tmp_path, stop=None)
    def fake(stage, model, prompt, payload, schema, check):
        if 'period' in payload:
            return dict(summary=dict(text='Вывод периода', refs=[1]))
        assert schema['required'] == ['answer']
        return dict(answer=dict(kind='option', refs=[1, 2], text='Аппарат Орион собран на плате.'))
    client.call.side_effect = fake
    for _ in range(6):
        synthesis.run(client, tmp_path, texts, pairs, spans)
    current = json.loads(output.read_text())[key]
    assert current['answer']['proof'] and current['summary'] == report['summary']
    assert len([c for c in client.call.call_args_list if 'period' not in c.args[3]]) == 2


def test_rejected_supplement_never_replaces_existing_evidence(tmp_path):
    store, pairs, spans, texts = sample(tmp_path)
    notes = _load(store)
    key, _, _ = synthesis.inputs('проект', sorted(notes), notes, spans)
    report = answer()
    report['summary'] = dict(text='', refs=[])
    output = tmp_path / 'briefs.json'
    output.write_text(json.dumps({key: report}))
    client = Mock(state=tmp_path, stop=None)
    def fake(stage, model, prompt, payload, schema, check):
        if 'period' in payload:
            return dict(summary=dict(text='Вывод периода', refs=[1]))
        return dict(summary=dict(kind='confirmed', refs=[1], text='Аппарат Орион оплачен.'))
    client.call.side_effect = fake
    for _ in range(5):
        synthesis.run(client, tmp_path, texts, pairs, spans)
    current = json.loads(output.read_text())[key]
    assert not current['summary']['text'] and current['answer'] == report['answer']
    assert len([c for c in client.call.call_args_list if 'period' not in c.args[3]]) == 2


def test_outside_index_preserves_manual_changes(tmp_path):
    from datetime import date
    from .maintenance import maintain
    store, _, spans, _ = sample(tmp_path)
    path = 'Обзор/За пределами тем.md'
    maintain(store, date.today(), pairs=[], spans=spans)
    assert b'0.md' in store._read(path)
    store._write(path, b'mine')
    maintain(store, date.today(), pairs=[], spans=spans)
    assert store._read(path) == b'mine'


def test_named_series_does_not_inherit_parent_plan():
    notes = {'wiki/concepts/star.md': parse_note('star', b'# Star\nChosen plan')}
    spans = {}
    paths = []
    for i in range(16):
        path = f'ideas/{i}.md'
        quote = f'Обзор острова Орион {i}.'
        raw = f'---\ntitle: Каталог {i}\ntags: [каталог]\ncategory: wiki/concepts/star\n---\n{quote}'
        notes[path] = parse_note(path, raw.encode())
        spans[digest(raw.encode())] = [(raw.index(quote), len(quote), -1, 0)]
        paths.append(path)
    _, payload, refs = synthesis.inputs('каталог', paths, notes, spans)
    assert set(refs) == set(paths) and payload['series']
    data = dict(payload, sources=synthesis.quote_rows(payload))
    data['sources'][1]['source'] = 1
    item = dict(kind='summary', text='Обзор острова Орион.', refs=[1, 2])
    assert not synthesis.topic_field('answer', item, data)['text']
    assert synthesis.topic_field('summary', dict(item, refs=[1, 3]), data)['text']


def test_semantic_window_keeps_lexical_passage(tmp_path):
    from ..dialog_search import dialog_search
    body = '# Орион\nНа прогулку стоит выделить три ночи. Помимо площади интересен канал.\n' + 'Лес. ' * 500
    offset = len(body)
    (tmp_path/'guide.md').write_text(body + 'Подпись к фото площади Орион.')
    def semantic(query, samples):
        return {p: (.81, offset) for p in samples}
    pages = dialog_search(tmp_path, 'Сколько ночей стоит выделить на Орион и что помимо площади?',
                          semantic=semantic)['retrieved_pages']
    assert any('три ночи' in q['quote'] for q in pages[0]['quotes'])
