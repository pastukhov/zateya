"""Private, derived Obsidian navigation. Similarity is never evidence of a fact."""
from collections import Counter, defaultdict
from datetime import date
import re
from urllib.parse import urlsplit

from .review_page import _text, LABELS
from .quality import noise
from .store import digest

ATLAS = 'Обзор/Карта знаний.md'
START = '<!-- zateya:atlas:start -->'
END = '<!-- zateya:atlas:end -->'
RELATIONS = {'topics': 'тема', 'category': 'категория', 'concepts': 'понятие',
             'part_of': 'часть', 'depends_on': 'зависит от', 'extends': 'развивает',
             'supersedes': 'заменяет', 'supports': 'подтверждает', 'contradicts': 'противоречит'}
ENTITIES = {'people': 'Люди', 'places': 'Места', 'devices': 'Устройства',
            'projects': 'Проекты', 'organizations': 'Организации', 'technologies': 'Технологии'}


def values(meta, key):
    raw = meta.get(key)
    for value in raw[:64] if isinstance(raw, list) else [raw]:
        if isinstance(value, str) and value.strip():
            yield value.strip().removeprefix('[[').removesuffix(']]').split('|')[0][:256]


def created(meta):
    for key in ('created', 'date', 'updated'):
        try:
            return date.fromisoformat(str(meta.get(key))[:10])
        except ValueError:
            continue


def render(notes, today, pairs, decisions, collections=()):
    from .maintenance import _link
    links = {p: _link(p, n, ATLAS) for p, n in notes.items()}
    revisions = {p: digest(n['raw']) for p, n in notes.items()}
    dates = {p: created(n['meta']) for p, n in notes.items()}
    entities = defaultdict(set)
    groups = defaultdict(lambda: defaultdict(dict))
    edges, sources, history = [], [], []
    calendar = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for p, n in sorted(notes.items()):
        meta = n['meta']
        replaces = []
        for field, label in RELATIONS.items():
            for value in values(meta, field):
                target = value.removeprefix('Затея/').removesuffix('.md') + '.md'
                if target in links and target != p:
                    if field in ('category', 'topics', 'concepts') and target.startswith('wiki/concepts/'):
                        groups[target][p][label] = None
                        continue
                    if field == 'supersedes':
                        replaces.append(links[target])
                    edges.append(f'{links[p]} → {label} → {links[target]}')
                elif field == 'category' and '/' not in value:
                    entities['Категории', value].add(p)
        for key, label in ENTITIES.items():
            for name in values(meta, key):
                entities[label, name].add(p)
        for name in re.findall(r'\b[A-Z][A-Za-z0-9-]{2,30}\b', n['title'] + ' ' + n['plain_raw'][:12000]):
            entities['Повторные упоминания', name].add(p)
        when = dates[p]
        if when and not p.startswith('wiki/'):
            calendar[when.year][when.strftime('%Y-%m')][when.strftime('%G-W%V')].append(p)
        if meta.get('type') == 'decision' or meta.get('supersedes'):
            prior = ' · заменяет ' + ', '.join(replaces) if replaces else ''
            history.append((str(when or ''), links[p] + prior + ' — ' + _text(n['preview'])))
        if p.startswith('Материалы/'):
            url = next(values(meta, 'source'), '')
            try:
                parsed = urlsplit(url)
                host = parsed.hostname if parsed.scheme in ('http', 'https') else None
            except ValueError:
                host = None
            sources.append(links[p] + ' · ' + _text(host or 'уточнить источник') + ' — ' + _text(n['preview']))
    for row in decisions:
        if row['status'] in LABELS:
            refs = [links[c['path'].removeprefix('Затея/')] for c in row['citations']
                    if c['path'].startswith('Затея/') and c['path'].removeprefix('Затея/') in links]
            if refs and len(refs) == len(row['citations']):
                history.append((row['decided_at'][:10], LABELS[row['status']] + ' · ' +
                                _text(row['question']) + ' — ' + _text(row.get('reason') or '') +
                                ' · ' + ', '.join(refs)))
    suggestions, revisit = [], []
    neighbors = defaultdict(list)
    for a, va, b, vb, score in pairs:
        if a not in notes or b not in notes or revisions[a] != va or revisions[b] != vb:
            continue
        if noise(notes[a]) or noise(notes[b]):
            continue
        neighbors[a].append(links[b])
        neighbors[b].append(links[a])
        suggestions.append(f'{links[a]} ↔ {links[b]} · {score:.0%}')
        for old, new in ((a, b), (b, a)):
            if (old.startswith('ideas/') and dates[old] and dates[new]
                    and (today - dates[old]).days >= 60 and 0 <= (today - dates[new]).days <= 30):
                revisit.append(f'{links[old]} — похожа на свежую запись {links[new]}')
    if not revisit:
        old = sorted(p for p, d in dates.items() if not noise(notes[p]) and p.startswith('ideas/') and d and (today-d).days >= 60)
        if old:
            revisit.append('Идея недели · ' + links[old[(today.toordinal() // 7) % len(old)]])
    lines = [START, '[[Затея/Обзор/Актуальные вопросы]]']
    def section(title, rows):
        lines.extend(['', '## ' + title, ''])
        lines.extend('- ' + item for item in (rows or ['Пока нет записей.']))
    if collections:
        section("Тематические страницы", collections)
    section('Вернуться к идеям', revisit[:3])
    section('Решения', [f'{d} · {item}' for d, item in sorted(history, reverse=True)])
    section('Внешние материалы', sources)
    for p in sorted(neighbors):
        if p.startswith('Материалы/'):
            lines.append('- ' + links[p] + ' · сравнить с ' + ', '.join(neighbors[p][:3]))
    if groups:
        lines.extend(['', '## По темам'])
        for topic, members in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
            lines.extend(['', f'> [!abstract]- {links[topic]} · {len(members)}'])
            for path in sorted(members, key=lambda p: (dates[p] or date.min, p), reverse=True):
                labels = ', '.join(members[path])
                lines.append(f'> - {links[path]} · {labels}')
    if edges or not groups:
        section('Явные связи', edges)
    section('Похожи по смыслу · проверить', suggestions[:40])
    for label in [*ENTITIES.values(), 'Категории', 'Повторные упоминания']:
        rows = []
        mentions = label == 'Повторные упоминания'
        entries = sorted(entities.items(), key=lambda item: (-len(item[1]), item[0]))
        for (kind, name), paths in entries:
            if mentions and len(rows) == 12:
                break
            if kind != label or (len(paths) == 1 and label == 'Повторные упоминания'):
                continue
            ordered = sorted(paths, key=lambda p: (dates[p] or date.min, p), reverse=True)
            overview = f'### {_text(name)}\n\n' + ', '.join(links[p] for p in ordered)
            if mentions:
                overview = f'### {_text(name)} · {len(paths)}\n\n' + ', '.join(links[p] for p in ordered[:3])
            elif label != 'Категории':
                for p in ordered[:2]:
                    if notes[p]['preview']:
                        overview += '\n- ' + str(dates[p] or 'Без даты') + ' · ' + _text(notes[p]['preview'])
            rows.append(overview)
        if rows:
            lines.extend(['', '## ' + label, '', '\n\n'.join(rows)])
    def summary(paths):
        tags = Counter(tag for p in paths for tag in values(notes[p]['meta'], 'tags'))
        topics = ', '.join(_text(t) for t, _ in tags.most_common(3))
        return f'Записей {len(paths)}' + (' · ' + topics if topics else '')
    lines.extend(['', '## Дневник'])
    for year, months in sorted(calendar.items(), reverse=True):
        lines.append(f'\n### {year} · ' + summary([p for m in months.values() for w in m.values() for p in w]))
        for month, weeks in sorted(months.items(), reverse=True):
            lines.append(f'\n#### {month} · ' + summary([p for w in weeks.values() for p in w]))
            for week, paths in sorted(weeks.items(), reverse=True):
                lines.append(f'\n- **{week}** · ' + summary(paths))
                for p in sorted(paths, key=dates.get, reverse=True):
                    lines.append(f'  - {dates[p]} · {links[p]} — ' + _text(notes[p]['preview']))
    contents = ' · '.join(f'[[#{line[3:]}]]' for line in lines if line.startswith('## '))
    lines[2:2] = ['', contents]
    return '\n'.join([*lines, END])
