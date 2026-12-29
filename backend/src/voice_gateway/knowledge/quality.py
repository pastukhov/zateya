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
        generic = r'что|ставить|запланировано|где|с|на|не|еще|пока|ночь|ночи|ночевк\w*|размещени\w*|подтвержден\w*'
        return ('night', *span.groups(), tuple(w for w in context if not re.fullmatch(generic, w)))
    return ('text', ' '.join(lower.split()).strip('.?'))


def check_statement(text, kind, sources):
    def numbers(value):
        months = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
        value = re.sub(r'\b(\d{1,2})\s+(' + '|'.join(months) + r')\b',
                       lambda m: f'{m[1]}.{months.index(m[2])+1}', value.lower())
        dates = set()
        def extract(m):
            dates.add((int(m[1]), int(m[2])))
            return ' '
        value = re.sub(r'\b([0-3]?\d)\.(0?[1-9]|1[012])\b', extract, value)
        return dates | {n.lstrip('0') or '0' for n in re.findall(r'\d+(?:[:,]\d+)?', value)}

    def related(rows):
        evidence = ' '.join(q for row in rows for q in row['excerpts'])
        return (bool(set(terms(text)) & set(terms(evidence)))
                and numbers(text) <= numbers(evidence))
    if not related(sources):
        return False
    positive = r'(?i)\b(?:подтвержд[её]н\w*|забронирован\w*|утвержд[её]н\w*|оплачен\w*)\b'
    negative = r'(?i)\bне\s+(?:(?:был[аио]?|были|будет|быть|ещё|еще)\s+)*(?:подтвержд|заброни|оплачен|утвержд|оформлен|принят|решил|решен|решён|выбра|найден)\w*'
    assertion = re.sub(negative, '', text)
    if kind == 'question' and text.rstrip().endswith('?'):
        assertion = re.sub(positive + r'\s+ли\b', '', assertion)
    if kind in ('confirmed', 'decision') or re.search(positive, assertion):
        if re.search(negative, text):
            return False
        trusted = [r for r in sources if r.get('status') in ('confirmed', 'primary', 'decision', 'concept')]
        core = {t for t in terms(text) if len(t) >= 3 and not re.match(
            'подтвержд|заброни|оплачен|утвержд|решени|принят|январ|феврал|март|апрел|мая|июн|июл|август|сентябр|октябр|ноябр|декабр', t)}

        def supports(row):
            quote = row['excerpts'][0]
            if not core.intersection(terms(quote)) or re.search(negative + r'|пока не', quote):
                return False
            heading = row.get('heading', '')
            if kind == 'decision' and not re.search(positive, assertion):
                if (row.get('status') == 'decision'
                        or re.match(r'(?i)^(принятое|актуальное) решение\b', heading)
                        or re.search(r'(?i)\b(решил[аи]?|решено|выбрал[аи]?|принято решение|принял[аи]? решение)\b', quote)):
                    return True
            return (row.get('status') == 'confirmed'
                    or re.match(r'(?i)^(подтвержд[её]нные|утвержд[её]нный)\b', heading)
                    or re.search(positive + r'|оформлен|по .*подтверждениям', quote))

        evidence = [row for row in trusted if supports(row)]
        if not related(evidence):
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
