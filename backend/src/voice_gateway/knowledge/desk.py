"""Derived Obsidian pages. Every statement links back to a current source."""
from collections import defaultdict
from datetime import date
import re

from .atlas import ATLAS, created, values, ENTITIES
from .review_page import _text, LABELS
from .store import digest
from .synthesis import inputs, periods, question, validate

TITLES = ('Сущности', 'Постоянные вопросы', 'Пробелы', 'Итоги', 'На чём остановились')


def cited(report, key, links):
    item = report[key]
    if not item['text']:
        return ''
    refs = ' · '.join(links[i-1] for i in dict.fromkeys(item['refs']))
    return _text(item['text']) + ' — ' + refs


def cards(notes, spans, links):
    names = defaultdict(dict)
    for p in sorted(links):
        n = notes[p]
        for field in ENTITIES:
            for name in values(n['meta'], field):
                names[name][p] = n['preview']
        raw = n['raw'].decode()
        for start, size, offset, length in spans.get(digest(n['raw']), ()):
            if offset < 0:
                continue
            text = raw[start:start+size]
            name = text[offset:offset+length]
            if (not re.fullmatch(r'[A-ZА-ЯЁ][\w -]{2,45}', name) or text not in n['plain_raw']
                    or name in ('Связи Затеи', 'EPUB', 'URL', 'PDF', 'HTML', 'Пользователь', 'Интернет-проверки')):
                continue
            names[name].setdefault(p, text)
    lines = []
    uncovered = set(links)
    pending = {name for name, entries in names.items() if len(entries) >= 2}
    for _ in range(min(24, len(pending))):
        name = min(pending, key=lambda x: (-len(uncovered.intersection(names[x])), -len(names[x]), x))
        pending.remove(name)
        uncovered.difference_update(names[name])
        entries = names[name]
        ordered = sorted(entries, key=lambda p: (created(notes[p]['meta']) or date.min, p), reverse=True)
        lines.extend(['', f'## {_text(name)} · {len(entries)}', ''])
        for p in ordered[:2]:
            lines.append(f"- {created(notes[p]['meta']) or 'Без даты'} · {_text(entries[p])} — {links[p]}")
        if len(ordered) > 2:
            lines.append('- Ещё упоминания · ' + ', '.join(links[p] for p in ordered[2:]))
    return lines


def diary(notes, links, spans, reports):
    from .topic_pages import excerpt
    summaries = {}
    for period, key, _, refs in periods(notes, spans, reports):
        if key in reports:
            sources = [', '.join(links[p] for p in paths) for paths in refs]
            summaries[period] = cited(reports[key], 'summary', sources)
    calendar = defaultdict(list)
    for p in sorted(links):
        day = created(notes[p]['meta'])
        if day:
            calendar[(str(day.year), day.strftime('%Y-%m'), day.strftime('%G-W%V'))].append(p)

    def highlights(paths, limit):
        picked = []
        seen = set()
        for p in sorted(paths, key=lambda p: (notes[p]['meta'].get('type') == 'decision',
                                              created(notes[p]['meta']), p), reverse=True):
            tag = next(values(notes[p]['meta'], 'tags'), '')
            if tag and tag in seen:
                continue
            picked.append(p)
            seen.add(tag)
            if len(picked) == limit:
                break
        return picked

    def line(p):
        tag = next(values(notes[p]['meta'], 'tags'), '')
        text, _ = excerpt(notes[p], spans, tag)
        return '- ' + links[p] + (' — ' + text if text else '')

    weeks, months, years = {}, defaultdict(list), defaultdict(list)
    for key, paths in sorted(calendar.items()):
        selected = highlights(paths, 3)
        weeks[key] = [f'#### {key[2]} · Записей {len(paths)}', '',
                      summaries.get(key) or '\n'.join(map(line, selected))]
        months[key[:2]].extend(selected)
    for key, paths in months.items():
        selected = highlights(paths, 2)
        months[key] = [f'### {key[1]}', '', summaries.get(key) or '\n'.join(map(line, selected))]
        years[key[0]].extend(selected)
    lines = ['Недельные подборки собраны по датам заметок. На границе месяцев неделя разделена. '
             'Итог месяца выбран из недель, года — из месяцев.']
    for year in sorted(years, reverse=True):
        selected = highlights(years[year], 3)
        lines.extend(['', '## ' + year, '', summaries.get((year,)) or '\n'.join(map(line, selected))])
        for k in sorted(months, reverse=True):
            if k[0] == year:
                lines.extend(['', *months[k]])
                for w in sorted(weeks, reverse=True):
                    if w[:2] == k:
                        lines.extend(['', *weeks[w]])
    return lines


def build(notes, groups, spans, reports, decisions):
    from .maintenance import _link
    from .topic_pages import ROOT
    links = {p: _link(p, n, ATLAS) for p, n in notes.items() if p.startswith('ideas/')}
    articles = {}
    pages = {name: [] for name in TITLES}
    if groups:
        pages['Постоянные вопросы'].append('Ответы обновляются при изменении выдержек. Даты — по исходным записям.')
        pages['Пробелы'].append('Вопросы для проверки по доступным материалам. Не каждый пробел требует действия.')
        pages['На чём остановились'].append('Предложения автоматически составлены по записям. Решения отмечены отдельно.')
    pages['Сущности'] = cards(notes, spans, links)
    pages['Итоги'] = diary(notes, links, spans, reports)
    for tag, members in sorted(groups.items()):
        key, _, paths = inputs(tag, members, notes, spans)
        report = reports.get(key)
        latest = max(members, key=lambda p: (created(notes[p]['meta']) or date.min, p))
        heading = ['', '## ' + _text(tag), '']
        resume = pages['На чём остановились']
        resume.extend([*heading, 'Последняя запись · ' + links[latest], ''])
        questions = pages['Постоянные вопросы']
        questions.extend(['', '## ' + _text(question(tag)), ''])
        if report:
            validate(report, len(paths))
            refs = [_link(p, notes[p], ATLAS) for p in paths]
            nested = [_link(p, notes[p], ROOT + tag + '.md') for p in paths]
            articles[tag] = [cited(report, k, nested) for k in ('summary', 'details') if report[k]['text']]
            questions.append(cited(report, 'answer', refs) or 'Недостаточно данных.')
            dates = sorted(d for p in paths if (d := created(notes[p]['meta'])))
            if dates:
                questions.extend(['', f'По записям до {dates[-1]}.'])
            if report['gap']['text']:
                resume.extend(['**Уточнить** · ' + cited(report, 'gap', refs), ''])
                pages['Пробелы'].extend([*heading, cited(report, 'gap', refs)])
            for label, field in [('Состояние', 'state'), ('Предложение', 'next_step')]:
                if report[field]['text']:
                    resume.extend([f'**{label}** · ' + cited(report, field, refs), ''])
        else:
            questions.append('Нет актуального синтеза. Последняя запись · ' + links[latest])
        for p in sorted(members):
            meta = notes[p]['meta']
            if meta.get('type') == 'decision':
                resume.append('- Решение · ' + links[p])
                if not meta.get('reason') and not meta.get('sources'):
                    pages['Пробелы'].extend([*heading, 'Проверить основание решения · ' + links[p]])
        for row in decisions:
            citations = row['citations']
            related = [c['path'].removeprefix('Затея/') for c in citations]
            if not members.intersection(related) or not all(
                    p in links and c.get('quote') and c['quote'] in notes[p]['plain_raw']
                    for p, c in zip(related, citations)):
                continue
            evidence = ' · '.join(links[p] for p in related)
            if row['status'] == 'open':
                pages['Пробелы'].extend([*heading, _text(row['question']) + ' · ' + evidence])
            elif row['status'] in LABELS:
                resume.append('- ' + LABELS[row['status']] + ' · ' + _text(row.get('reason') or row['question'])
                              + ' · ' + evidence)
    return articles, pages
