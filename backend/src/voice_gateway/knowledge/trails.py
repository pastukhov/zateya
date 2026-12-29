"""Private navigation derived only from existing evidence and reviewed answers."""
from collections import defaultdict
import json
import re

from .atlas import created, values
from .eligibility import ai_excluded
from .review_page import _text
from .quality import noise
from .store import digest

MAPS = ('Обзор/Связи тем.canvas', 'Обзор/Общие источники.canvas')


def verified_paths(row, notes):
    refs = set()
    for c in row['citations']:
        path = c['path'].removeprefix('Затея/')
        if path not in notes or not c.get('quote') or c['quote'] not in notes[path]['plain_raw']:
            return set()
        refs.add(path)
    return refs


def revisit(notes, links, pairs, today, decisions):
    dates = {p: created(n['meta']) for p, n in notes.items()}
    old = sorted(p for p, d in dates.items() if not noise(notes[p]) and p.startswith('ideas/') and d
                 and (today-d).days >= 60 and notes[p]['meta'].get('status') not in ('done', 'archived'))
    fresh = {}
    for a, va, b, vb, score in pairs:
        if (a not in notes or b not in notes or digest(notes[a]['raw']) != va
                or digest(notes[b]['raw']) != vb):
            continue
        for p, q in ((a, b), (b, a)):
            if p in old and not noise(notes[q]) and dates[q] and 0 <= (today-dates[q]).days <= 30:
                fresh[p] = max(fresh.get(p, (0, '')), (score, q))
    ranked = sorted(fresh, key=lambda p: fresh[p], reverse=True)[:3]
    pending = {}
    for row in decisions:
        if row['status'] == 'open':
            for p in verified_paths(row, notes):
                if p in old:
                    pending[p] = row['question']
    ranked.extend(sorted(p for p in pending if p not in ranked)[:2])
    rest = [p for p in old if p not in ranked]
    if rest:
        start = (today.toordinal() // 7) % len(rest)
        ranked.extend((rest[start:]+rest[:start])[:3])
    lines = ['Идеи старше 60 дней. Дата записи не показывает, когда ты открывал её в последний раз.']
    for p in ranked:
        lines.extend(['', f'### {dates[p]} · {links[p]}', '', _text(notes[p]['preview'])])
        if p in fresh:
            lines.append('- Свежая перекличка · ' + links[fresh[p][1]])
        if p in pending:
            lines.append('- Открытый вопрос · ' + _text(pending[p]))
        elif p not in fresh:
            lines.append('- Подборка недели · Что с тех пор изменилось?')
    if not ranked:
        lines.append('Пока нет подходящих идей.')
    return lines


def originals(store, notes):
    from .live_compare import _clean
    roots = defaultdict(set)
    for p, n in notes.items():
        for key in ('sources', 'evidence_sources'):
            for sid in values(n['meta'], key):
                if re.fullmatch('[a-f0-9]{32}', sid):
                    roots[sid].add(p)
    result = {}
    remaining = 16000000
    for sid, refs in sorted(roots.items()):
        source = 'sources/' + sid + '.md'
        file = store._path(source)
        if not file.is_file():
            continue
        info = file.stat()
        if info.st_nlink != 1 or info.st_size > min(remaining, 524288):
            continue
        remaining -= info.st_size
        text = file.read_text()
        if ai_excluded(text):
            continue
        prose = _clean(source, text).strip()
        result[source] = (refs, prose, digest(' '.join(prose.casefold().split()).encode()))
    return result


def rules(notes, links, decisions, sources):
    lines = ['Это предложения. Без подтверждения автора они не применяются.']
    groups = defaultdict(dict)

    def add(identity, reason, refs):
        if not re.search(r'\b(всегда|никогда|только|не надо|нужно|следует|должн\w*|используй\w*|не считай\w*)\b',
                         reason, re.I):
            return
        key = ' '.join(reason.casefold().split()).rstrip('.!')
        groups[key][identity] = (reason, refs)

    for path, (refs, prose, fingerprint) in sources.items():
        for match in re.finditer(r'(?im)^\s*(?:поправка|исправление|запомни|новое правило)[:,]\s*([^\n]{8,300})$', prose):
            add(('source', fingerprint), match[1].strip(), {path})
    for row in decisions:
        reason = (row.get('reason') or '').strip()
        if row['status'] not in ('resolved', 'false_positive', 'alternative', 'obsolete') or not row.get('id'):
            continue
        refs = verified_paths(row, notes)
        if refs:
            add(('review', row['id']), reason, refs)
    for key in sorted(groups):
        events = groups[key]
        if len(events) >= 2:
            reason = next(iter(events.values()))[0]
            paths = sorted(set().union(*(refs for _, refs in events.values())))
            lines.extend(['', '### ' + _text(reason), '', f'Разных исправлений · {len(events)}',
                          ' · '.join(links.get(p) or f'[Поправка](../{p})' for p in paths)])
    if len(lines) == 1:
        lines.extend(['', 'Пока нет одинаковых указаний в двух разных ответах или записях. Для явной поправки начни строку со слова «Поправка:».'])
    return lines


def provenance(notes, links, spans, sources):
    quotes = defaultdict(set)
    for p, n in notes.items():
        raw = n['raw'].decode()
        for start, size, _, _ in spans.get(digest(n['raw']), ()):
            text = raw[start:start+size]
            if len(text) >= 45 and text in n['plain_raw']:
                quotes[text].add(p)
    lines = ['Число заметок не равно числу независимых подтверждений. '
             'Здесь показаны ссылки на исходные записи и дословные совпадения.', '', '## Общие исходные записи']
    branches = []
    origins = defaultdict(set)
    for source, (refs, _, fingerprint) in sources.items():
        for p in refs:
            origins[p].add(fingerprint)
        if len(refs) < 2:
            continue
        paths = sorted(refs)
        lines.append(f'- [Запись {source[8:16]}](../{source}) → ' + ' · '.join(links[p] for p in paths))
        branches.append((source, paths))
    if not branches:
        lines.append('Общих записей не найдено.')
    lines.extend(['', '## Повторяющиеся выдержки', '',
                  'Совпадение текста требует проверки. Оно не доказывает заимствование.'])
    matches = defaultdict(list)
    for text, refs in quotes.items():
        if len(refs) > 1:
            matches[tuple(sorted(refs))].append(text)
    for paths, texts in sorted(matches.items(), key=lambda item: (-len(item[1]), item[0]))[:20]:
        common = set.intersection(*(origins[p] for p in paths))
        if common:
            status = 'У заметок общий источник или копия одной записи.'
        elif all(origins[p] for p in paths):
            status = 'Исходные записи различаются. Независимость факта не установлена.'
        else:
            status = 'Для части заметок нет привязки к исходной записи.'
        lines.extend(['', status, '', f'**Совпадений · {len(texts)}**', '',
                      '«' + _text(max(texts, key=lambda t: (len(t), t))) + '»', '',
                      ' · '.join(links[p] for p in paths)])
    if not matches:
        lines.append('Дословных совпадений не найдено.')
    return lines, branches


def canvas(title, branches):
    nodes, edges = [], []

    def node(key, x, y, width, height, color, **data):
        identity = digest(key.encode())[:16]
        nodes.append(dict(id=identity, x=x, y=y, width=width, height=height, color=color, **data))
        return identity

    node('title', 0, -180, 1180, 120, '5', type='text',
         text='# ' + title + '\n[[Затея/Обзор/Карта знаний]] · Двойной щелчок открывает запись.')
    columns = max((len(children) for _, children in branches), default=2)
    stride = columns * 510 + 40
    for i, (parent, children) in enumerate(branches):
        x, y = (i % 3)*stride, (i // 3)*840
        root = node(parent, x+(len(children)*510-580)//2, y, 520, 265, '4', type='file', file='Затея/'+parent)
        for j, p in enumerate(children):
            child = node(parent+'\n'+p, x+510*j, y+390, 450, 365, '6', type='file', file='Затея/'+p)
            edges.append(dict(id=digest((root+child).encode())[:16], fromNode=root,
                              fromSide='bottom', toNode=child, toSide='top', toEnd='none'))
    return json.dumps(dict(nodes=nodes, edges=edges), ensure_ascii=False, indent=2)+'\n'


def build(store, notes, pairs, spans, decisions, today):
    from .maintenance import _link
    links = {p: _link(p, n) for p, n in notes.items()}
    sources = originals(store, notes)
    origins, branches = provenance(notes, links, spans, sources)
    return {'Забытые идеи': revisit(notes, links, pairs, today, decisions),
            'Правила': rules(notes, links, decisions, sources), 'Происхождение': origins}, branches
