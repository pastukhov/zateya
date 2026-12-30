"""Private reading lists from existing vectors and exact audit excerpts."""
from collections import defaultdict
from datetime import date
import re
from urllib.parse import quote

from .atlas import created, values
from .retrieval import terms
from .review_page import LABELS, _text
from .quality import noise
from .store import digest

ROOT = 'Обзор/Темы/'
HEADER = '---\nprivate: true\npublish: false\nai_review: false\n---\n\n[[Затея/Обзор/Карта знаний]]\n\n'


def evidence(claims, texts):
    """Pass offsets, never copies of the original prose, across the exchange."""
    hashes = {p: digest(t.encode()) for p, t in texts.items() if p.startswith('Затея/ideas/')}
    result = defaultdict(set)
    for item in claims:
        path, excerpt = item['path'], item['quote']
        if path not in hashes or hashes[path] != item['sha256'] or not 8 <= len(excerpt) <= 300:
            continue
        start = texts[path].find(excerpt)
        if start >= 0:
            entity = item.get('entity', '')
            offset = excerpt.find(entity) if isinstance(entity, str) and entity else -1
            result[hashes[path]].add((start, len(excerpt), offset, len(entity) if offset >= 0 else 0))
    return {h: sorted(rows) for h, rows in result.items()}


def discover(notes, pairs, spans):
    hashes = {p: digest(n['raw']) for p, n in notes.items() if p.startswith('ideas/') and not noise(n)}
    tags = {p: {t.casefold() for t in values(notes[p]['meta'], 'tags')
                if re.fullmatch(r'[\w-]{2,48}', t) and not t.isdecimal()} for p in hashes}
    for p, sha in hashes.items():
        note = notes[p]
        raw = note['raw'].decode()
        for start, size, offset, length in spans.get(sha, ()):
            if offset < 0:
                continue
            text = raw[start:start+size]
            name = text[offset:offset+length].casefold()
            if (re.fullmatch(r'[^\W\d_][\w-]{2,40}', name) and text in note['plain_raw']
                    and re.search(r'\b' + re.escape(name) + r'\b', note['title'].casefold())):
                tags[p].add(name)
    groups = defaultdict(set)
    for a, va, b, vb, score in pairs:
        if a not in hashes or b not in hashes or hashes[a] != va or hashes[b] != vb or score < .56:
            continue
        for tag in tags[a] & tags[b]:
            groups[tag].update((a, b))
    selected = {}
    from .quality import balanced
    ranking = sorted(groups, key=lambda t: (-len(groups[t]), t))
    # A two-note subject can represent a small domain. Require a complete
    # pair, not what remains after another revision has gone stale.
    from collections import Counter
    counts = Counter(t for names in tags.values() for t in names)
    for tag in balanced(ranking, groups, notes):
        paths = groups[tag]
        small = len(paths) == counts[tag] == 2 and all(
            tag in {t.casefold() for t in values(notes[p]['meta'], 'tags')} for p in paths)
        if not small and not 3 <= len(paths) <= max(15, len(hashes) // 3):
            continue
        if any(len(paths & other) >= .8 * len(paths | other) for other in selected.values()):
            continue
        selected[tag] = paths
        if len(selected) == 16:
            break
    # Keep recurring named series without admitting broad category tags.
    for tag in ranking:
        if len(groups[tag]) <= max(15, len(hashes) // 3):
            break
        title = re.compile(r'\b' + re.escape(tag) + r'\b', re.I)
        series = {p for p in groups[tag] if title.search(notes[p]['title'])
                  and tag in {t.casefold() for t in values(notes[p]['meta'], 'tags')}}
        if (len(series) == len(groups[tag]) and len(series) <= 48
                and not any(len(series & other) >= .8 * len(series | other) for other in selected.values())):
            selected[tag] = series
            if len(selected) >= 20:
                break
    return selected


def excerpt(note, spans, tag):
    raw = note['raw'].decode()
    candidates = []
    for pos, size, _, _ in spans.get(digest(note['raw']), ()):
        text = raw[pos:pos+size]
        if text and text in note['plain_raw']:
            candidates.append(text)
    if not candidates:
        return _text(note['preview']), False
    subject = re.compile(r'\b' + re.escape(tag.replace('-', ' ')) + r'\b', re.I)
    stems = terms(tag)

    def matches(s):
        return bool(subject.search(s) or (len(stems) == 1 and len(stems[0]) >= 4 and stems[0] in terms(s)))

    best = min(candidates, key=lambda s: (not matches(s), abs(len(s)-110), s))
    return '«' + _text(best) + '»', matches(best)


def page(path, tag, members, notes, spans, decisions, article=()):
    from .maintenance import _link
    links = {p: _link(p, notes[p], path) for p in members}
    dates = {p: created(notes[p]['meta']) for p in members}
    ordered = sorted(members, key=lambda p: (dates[p] or date.max, p))
    quotes = {p: excerpt(notes[p], spans, tag) for p in ordered}
    lines = [HEADER + '# ' + _text(tag), '',
             'Записи связаны по смыслу и общей метке или упоминанию в заголовке. '
             'В кавычках — выдержки из источников.']
    if article:
        lines.extend(['', '## Синтез по источникам', '', '\n\n'.join(article)])
    comparable = [p for p in ordered if dates[p] and quotes[p][1]]
    highlighted = set()
    if comparable:
        first = comparable[0]
        for last in reversed(comparable):
            if dates[last] != dates[first] and quotes[last] != quotes[first]:
                lines.extend(['', '## Сопоставить записи', '',
                              'Разные даты сами по себе не означают смену решения.', ''])
                for p in (first, last):
                    lines.append(f'- **{dates[p]}** · {links[p]} — {quotes[p][0]}')
                    highlighted.add(p)
                break
    lines.extend(['', '## История записей'])
    events = []
    previous_date = None
    for p in ordered:
        when = str(dates[p] or 'Без даты')
        if when != previous_date:
            lines.extend(['', '### ' + when, ''])
            previous_date = when
        lines.append('- ' + links[p])
        text = quotes[p][0]
        if text and p not in highlighted:
            lines.append('  - ' + text)
        meta = notes[p]['meta']
        if meta.get('type') == 'decision':
            events.append((when, links[p] + ' · ' + text))
        for ref in values(meta, 'supersedes'):
            target = ref.split('#')[0].removeprefix('Затея/').removesuffix('.md') + '.md'
            if target != p and target in notes:
                events.append((when, links[p] + ' заменяет ' + _link(target, notes[target], path)))
    for row in decisions:
        if row['status'] not in LABELS:
            continue
        refs = {c['path'].removeprefix('Затея/') for c in row['citations']}
        if not refs & members or not refs <= notes.keys():
            continue
        if not all(c.get('quote') and c['quote'] in notes[c['path'].removeprefix('Затея/')]['plain_raw']
                   for c in row['citations']):
            continue
        sources = ', '.join(_link(p, notes[p], path) for p in sorted(refs))
        events.append((row['decided_at'][:10], LABELS[row['status']] + ' · ' + _text(row['question'])
                       + ' — ' + _text(row.get('reason') or '') + ' · ' + sources))
    if events:
        lines.extend(['', '## Решения и замены', ''])
        lines.extend(f'- {when} · {event}' for when, event in sorted(events))
    return '\n'.join(lines) + '\n'


def updates(store, previous, notes, pairs, spans, decisions, reports, today):
    from . import trails
    from .desk import build
    groups = discover(notes, pairs, spans)
    from . import feedback
    cards = []
    articles, pages = build(notes, groups, spans, reports, decisions, cards)
    extra, branches = trails.build(store, notes, pairs, spans, decisions, today)
    pages.update(extra)
    from .grounding import overview
    pages["Домашний сервер"] = overview()
    topics = []
    active = {ROOT + tag + '.md': (tag, paths) for tag, paths in groups.items()}
    changes, index = [], []
    if cards and feedback.PATH not in previous and store._read(feedback.PATH) is None:
        changes.append(dict(path=feedback.PATH, before=None, after=feedback.template(cards)))
    for title, lines in pages.items():
        path = 'Обзор/' + title + '.md'
        before = previous.get(path)
        if store._read(path) != (before.encode() if before is not None else None):
            continue
        if not lines and before is None:
            continue
        after = HEADER + '# ' + title + '\n\n' + '\n'.join(lines or ['Пока нет записей.']) + '\n'
        if after != before:
            changes.append(dict(path=path, before=before, after=after))
        index.append(f'[{title}]({quote(title)}.md)')
    for path in sorted(active.keys() | {p for p in previous if p.startswith(ROOT)}):
        raw = store._read(path)
        before = previous.get(path)
        if raw != (before.encode() if before is not None else None):
            continue  # Never take ownership of an existing, edited or deleted file.
        if path in active:
            tag, paths = active[path]
            after = page(path, tag, paths, notes, spans, decisions, articles.get(tag))
            ordered = sorted(paths, key=lambda p: (created(notes[p]['meta']) or date.min, p))
            topics.append((path, [ordered[0], ordered[-1]]))
            index.append(f'[{_text(tag)}]({quote(path.removeprefix("Обзор/"))}) · {len(paths)}')
        else:
            after = HEADER + 'Подборка больше не актуальна.\n'
        if before != after:
            changes.append(dict(path=path, before=before, after=after))
    for path, groups in zip(trails.MAPS, (topics, branches), strict=True):
        before = previous.get(path)
        if store._read(path) != (before.encode() if before is not None else None):
            continue
        if not groups and before is None:
            continue
        title = path.removeprefix('Обзор/').removesuffix('.canvas')
        after = trails.canvas(title, groups)
        if after != before:
            changes.append(dict(path=path, before=before, after=after))
        index.append(f'[{title} · Canvas]({quote(title)}.canvas)')
    return changes, index
