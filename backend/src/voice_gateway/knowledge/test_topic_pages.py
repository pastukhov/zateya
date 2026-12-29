from datetime import date

from .atlas import ATLAS
from .maintenance import maintain
from .store import KnowledgeStore, digest
from .topic_pages import evidence


def test_topic_journal(tmp_path):
    store = KnowledgeStore(tmp_path, tmp_path / 'state')
    paths = ['ideas/' + x + '.md' for x in 'abcd']
    data = {}
    for i, p in enumerate(paths):
        extra = ['', 'supersedes: "[[Затея/ideas/a]]"', '', 'ai_review: false'][i]
        data[p] = f'---\ncreated: 2026-01-0{i+1}\ntags: [чай]\n{extra}\n---\nЗаметка {i}.\nЧай номер {i}.'.encode()
        store._write(p, data[p])
    sha = [digest(data[p]) for p in paths]
    pairs = [[paths[0], sha[0], p, h, .8] for p, h in zip(paths[1:], sha[1:])]
    texts = {'Затея/'+paths[0]: data[paths[0]].decode()}
    claim = dict(path=next(iter(texts)), sha256=sha[0], quote='Чай номер 0.')
    assert not evidence([dict(claim, sha256='old')], texts)
    spans = evidence([claim], texts)
    decision = dict(status='resolved', decided_at='2026-02-01', question='Выбор',
                    reason='Зелёный', citations=[dict(path=claim['path'], quote=claim['quote'])])

    def cycle():
        return maintain(store, date.today(), pairs=pairs, decisions=[decision], spans=spans)

    file = 'Обзор/Темы/чай.md'
    cycle()
    text = store._read(file).decode()
    assert 'Чай номер 0' in text and 'Зелёный' in text and 'заменяет' in text
    assert text.index('2026-01-01') < text.index('2026-01-02')
    assert 'd.md' not in text and 'ai_review: false' in text
    assert 'чай' in store._read(ATLAS).decode()
    assert not cycle()['written']
    assert all(store._read(p) == raw for p, raw in data.items())
    pairs[0][3] = 'stale'
    cycle()
    assert 'Чай номер' not in store._read(file).decode()
    store._write(file, b'mine')
    pairs[0][3] = sha[1]
    cycle()
    assert store._read(file) == b'mine'


def test_unmarked_subject_from_audited_entities():
    from .topic_pages import discover, page
    notes, claims, texts, pairs = {}, [], {}, []
    for i in range(3):
        p = f'ideas/{i}.md'
        title = f'Планетарий {i}'
        text = f'Я решил посетить Планетарий {i}.'
        raw = text.encode()
        notes[p] = dict(raw=raw, meta={'created': '2026-01-01'}, title=title,
                        plain_raw=text, preview='')
        texts['Затея/'+p] = text
        claims.append(dict(path='Затея/'+p, sha256=digest(raw), quote=text, entity='Планетарий'))
        if i:
            pairs.append(['ideas/0.md', claims[0]['sha256'], p, digest(raw), .85])
    spans = evidence(claims, texts)
    assert discover(notes, pairs, spans) == {'планетарий': set(notes)}
    text = page('Обзор/Темы/планетарий.md', 'планетарий', notes, notes, spans, [])
    assert text.count('2026-01-01') == 1
    assert 'Решения и замены' not in text
    notes['ideas/0.md']['raw'] = b'changed'
    assert not discover(notes, pairs, spans)


def test_compare_only_distinct_dated_quotes_on_same_subject():
    from .topic_pages import page
    notes, spans = {}, {}
    for i, t in enumerate(['План: маршрут дома', 'План: маршруты в кафе', 'Совсем о другом']):
        raw = t.encode()
        notes[f'ideas/{i}.md'] = dict(title='Запись', meta={'created': f'2026-03-0{i+1}'},
                                     raw=raw, preview='', plain_raw=t)
        spans[digest(raw)] = [(0, len(t), -1, 0)]
    text = page('Обзор/Темы/чай.md', 'маршруты', notes, notes, spans, [])
    section = text.split('## Сопоставить записи')[1].split('## История')[0]
    assert 'дома' in section and 'кафе' in section and 'другом' not in section
    assert 'заменяет' not in text
    assert 'Сопоставить записи' not in page('t.md', 'чай', notes, notes, {}, [])
