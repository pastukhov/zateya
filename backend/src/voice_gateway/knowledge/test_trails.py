import json
from datetime import date

from .maintenance import maintain
from .store import KnowledgeStore, digest
from .topic_pages import evidence
from .trails import MAPS


def test_trails(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path / 'state')
    shared = 'Совпавшая выдержка из нескольких записей с проверяемым утверждением.'
    sid = 'a' * 32
    store._write('sources/'+sid+'.md', b'original')
    paths, hashes, texts, claims, decisions = [], [], {}, [], []
    for i, d in enumerate(['2025-01-01', '2026-12-20', '2026-12-21']):
        p = f'ideas/{i}.md'
        raw = f'---\ncreated: {d}\nsources: [{sid}]\ntags: [проект]\n---\n{shared}\nВерсия {i}'
        store._write(p, raw.encode())
        paths.append(p)
        hashes.append(digest(raw.encode()))
        texts['Затея/'+p] = raw
        claims.append(dict(path='Затея/'+p, sha256=hashes[-1], quote=shared))
        decisions.append(dict(id=str(i), status='resolved', reason='Всегда указывать дату проверки',
                              question='Когда?', decided_at=d, citations=[dict(path='Затея/'+p, quote=shared)]))
    pairs = [[paths[0], hashes[0], paths[i], hashes[i], .85] for i in [1, 2]]
    def cycle(rows):
        return maintain(store, date(2026, 12, 29), pairs=pairs, decisions=rows, spans=evidence(claims, texts))
    def read(name):
        return store._read('Обзор/'+name+'.md').decode()
    cycle(decisions[:1]*2)
    assert 'Всегда указывать' not in read('Правила')
    cycle(decisions)
    assert 'Всегда указывать' in read('Правила') and 'предложен' in read('Правила').lower()
    assert '0.md' in read('Забытые идеи') and '2.md' in read('Забытые идеи')
    assert shared[:32] in read('Происхождение') and sid in read('Происхождение')
    assert not cycle(decisions)['written']
    for path in MAPS:
        canvas = json.loads(store._read(path))
        ids = {n['id'] for n in canvas['nodes']}
        assert len(ids) == len(canvas['nodes']) and canvas['edges']
        for edge in canvas['edges']:
            assert {edge['fromNode'], edge['toNode']} <= ids
    store._write(MAPS[0], b'mine')
    store._write(paths[0], b'---\nai_review: false\n---\nprivate')
    cycle(decisions)
    assert store._read(MAPS[0]) == b'mine'
    assert '0.md' not in read('Забытые идеи') + read('Происхождение')
    assert store._read(paths[1]).decode() == texts['Затея/'+paths[1]]


def test_corrections_from_originals_do_not_count_copies(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path/'state')
    raw = '# Голосовая запись\n\nПоправка: всегда указывай дату проверки.'
    for letter in 'abc':
        sid = letter*32
        store._write(f'ideas/{letter}.md', f'---\nsources: [{sid}]\n---\nЗапись'.encode())
        store._write(f'sources/{sid}.md', raw.encode())
    def check():
        maintain(store, date.today())
        return store._read('Обзор/Правила.md').decode()
    assert 'указывай дату' not in check()
    store._write('sources/'+'b'*32+'.md', (raw+'\nДругая запись.').encode())
    assert 'указывай дату' in check()
    store._write('sources/'+'b'*32+'.md', ('---\nai_review: false\n---\n'+raw).encode())
    assert 'указывай дату' not in check()


def test_unresolved_question_resurfaces_only_for_current_evidence(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path/'state')
    store._write('ideas/a.md', b'---\ncreated: 2025-01-01\n---\nA recurring issue')
    row = dict(status='open', question='Вернуться к выбору', citations=[
        dict(path='Затея/ideas/a.md', quote='A recurring issue')])
    def check():
        maintain(store, date(2026, 12, 29), decisions=[row])
        return store._read('Обзор/Забытые идеи.md').decode()
    assert row['question'] in check()
    row['citations'][0]['quote'] = 'Outdated'
    assert row['question'] not in check()
