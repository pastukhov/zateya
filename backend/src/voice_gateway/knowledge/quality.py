"""Conservative local checks on retrieval and generated material."""
import re

from .retrieval import terms


def noise(note):
    meta = note['meta']
    return (meta.get('type') in ('test', 'service', 'system') or
            bool(re.fullmatch(r'(?i)(тестовая (запись|заметка)|проверка связи|благодарность за просмотр|test recording)[.! ]*',
                              note['title'].strip())))


def expansion(question):
    q = question.casefold().replace('ё', 'е')
    if 'ноч' in q and 'подтвер' in q:
        return 'основной маршрут ночевка размещение', r'(?i)ноч\w*[^\n]{0,80}не подтвержд'
    if re.search('вылет|прилет|перелет', q) and re.search('когда|обратн|дат|время', q):
        return 'подтвержденные перелеты билеты расписание', r'\b\d{1,2}:\d{2}\b'
    if re.search('пирс|причал', q):
        return 'пирс прибытие pier пристань логистика', r'(?i)\b[\w-]+ Pier\b|(?:пирс|причал)\w*\s+[А-ЯA-Z][\w-]+'
    return '', ''


def period_supported(text, months):
    present = {int(m[5:7]) for m in months}
    for phrase, allowed in [('начале года', {1, 2, 3}), ('конце года', {10, 11, 12}),
                            ('весной', {3, 4, 5}), ('летом', {6, 7, 8}), ('осенью', {9, 10, 11})]:
        if phrase in text.lower() and present.isdisjoint(allowed):
            return False
    return True


def gap_key(text):
    lower = text.lower().replace('ё', 'е')
    span = re.search(r'\b(\d{1,2})(?:\s*[-–—]\s*|\s+на\s+)(\d{1,2})\s+([а-я]+)', lower)
    if span and re.search('ноч|размещен', lower):
        context = re.findall(r'\w+', lower[:span.start()] + ' ' + lower[span.end():])
        generic = r'где|с|на|не|еще|пока|ночь|ночевк\w*|размещени\w*|подтвержден\w*'
        return ('night', *span.groups(), tuple(w for w in context if not re.fullmatch(generic, w)))
    return ('text', ' '.join(lower.split()).strip('.?'))


def check_statement(text, kind, sources):
    def related(rows):
        evidence = ' '.join(q for row in rows for q in row['excerpts'])
        numbers = r'\d+(?:[:,]\d+)?'
        return (bool(set(terms(text)) & set(terms(evidence)))
                and set(re.findall(numbers, text)) <= set(re.findall(numbers, evidence)))
    if not related(sources):
        return False
    positive = r'(?i)\b(?:подтвержд[её]н\w*|забронирован\w*|утвержд[её]н\w*|оплачен\w*)\b'
    negative = r'(?i)\bне\s+(?:(?:был[аио]?|были|будет|быть|ещё|еще)\s+)*(?:подтвержд|заброни|оплачен|утвержд|оформлен|принят|выбра|найден)\w*'
    if kind in ('confirmed', 'decision') or re.search(positive, re.sub(negative, '', text)):
        if re.search(negative, text):
            return False
        trusted = [r for r in sources if r.get('status') in ('confirmed', 'primary', 'decision')]
        core = {t for t in terms(text) if len(t) >= 3 and not re.match(
            'подтвержд|заброни|оплачен|утвержд|решени|принят|январ|феврал|март|апрел|мая|июн|июл|август|сентябр|октябр|ноябр|декабр', t)}
        if not any(related([row]) and core.intersection(terms(row['excerpts'][0]))
                   and not re.search(negative + r'|пока не', row['excerpts'][0])
                   and (row.get('status') in ('confirmed', 'decision')
                        or re.match(r'(?i)^(подтвержд[её]нные|утвержд[её]нный|принятое решение)\b',
                                    row.get('heading', ''))
                        or re.search(positive + r'|принято решение|оформлен|по .*подтверждениям', row['excerpts'][0]))
                   for row in trusted):
            return False
    if kind in ('confirmed', 'decision') and any(
            row.get('status') in ('draft', 'archived', 'obsolete') for row in sources):
        return False
    return True


def balanced(items, members, notes):
    """Round-robin by dominant category, preserving rank inside each domain."""
    from collections import Counter, defaultdict
    buckets = defaultdict(list)
    for item in items:
        counts = Counter()
        for p in sorted(members[item]):
            meta = notes[p]['meta']
            category = meta.get('category')
            tags = meta.get('tags')
            if not category and isinstance(tags, list) and tags:
                category = tags[0]
            counts[str(category or 'other')] += 1
        buckets[counts.most_common(1)[0][0]].append(item)
    return [bucket[i] for i in range(max(map(len, buckets.values()), default=0))
            for bucket in buckets.values() if len(bucket) > i]


LABELS = {'confirmed': 'Подтверждение', 'decision': 'Решение', 'option': 'Вариант',
          'proposal': 'Предложение', 'archive': 'Архив', 'summary': 'Обобщение',
          'question': 'Вопрос'}


def supported(item, rows):
    """Plan a safe rendering from exact quote IDs, never from model-supplied URLs."""
    selected = [rows[i-1] for i in dict.fromkeys(item['refs'])]
    kind = item['kind']
    if not selected:
        return dict(text='', refs=[])
    if kind == 'summary' and all(r.get('status') in ('draft', 'archived', 'obsolete') for r in selected):
        kind = 'archive' if all(r.get('status') in ('archived', 'obsolete') for r in selected) else 'option'
    if not check_statement(item['text'], kind, selected):
        return dict(text='', refs=[])
    return dict(text=item['text'], kind=kind, refs=[r['source'] for r in selected],
                proof=[(r.get('heading') + '\n' if r.get('heading') else '') + r['excerpts'][0] for r in selected])
