"""Prioritize explicit decisions and their cited evidence within a permitted scan."""
import re
from itertools import islice

from .retrieval import terms, evidence_years

PAST = {'draft', 'superseded', 'archived', 'obsolete', 'cancelled', 'rejected'}
FINAL = {'approved', 'confirmed', 'accepted', 'final'}
HISTORY = re.compile(r'(?i)\b(?:сравн|альтернатив|вариант|историч|архив|чернов|прежн|стар(?:ый|ая|ые|ом)|раньше)')
CURRENT = re.compile(r'(?i)\b(?:маршрут|(?:за)?план|решени|решил|принят|утвержд|подтвержд|актуальн|действующ|итог|выбра|основн|согласован|брон(?:ь|и|ей|я)|забронир|заказан|оплачен)')
SECTION = re.compile(r'(?im)^#{1,6} (?:основн|принят|утвержд|окончательн|согласован|подтвержд|актуальн|итог)\w*[^\n]*')
OUTDATED = re.compile(r'(?im)^[> *#]*(?:историческая версия|устаревшая версия|архивная версия|черновик\b|альтернативный вариант)')
BOOKING = re.compile(r'(?i)\b(?:забронир\w*|брон(?:ь|и\w*|ей|я\w*))\b')
HOTEL = re.compile(r'(?i)\b(?:отел(?:ей|ями|ях|я|и|ь|е|ю|ям)|гостиниц\w*)\b')
FILLER = set(terms('у нас наш наша наши мои мне есть расскажи напомни пожалуйста какой какое какие известно покажи ещё'))
MONTH_YEAR = re.compile(
    r'(?i)\b(январ|феврал|март|апрел|ма(?=[йяе])|июн|июл|август|сентябр|октябр|ноябр|декабр)'
    r'[а-яёь]*\s+((?:19|20)\d{2})\b')


def period_filter(question):
    years = set(re.findall(r'\b(?:в|на|за)\s+((?:19|20)\d{2})\b(?=\s*(?:год|г\.|[?!]|$))', question, re.I))
    periods = {(m[1].casefold(), m[2]) for m in MONTH_YEAR.finditer(question)
               if not re.search(r'(?i)\b(?:до|после|с|раньше|позже)\s*$', question[:m.start()])}
    # A comparison may share one month between multiple years.
    if len(evidence_years(question)) > 1:
        return lambda row: True
    years.update(year for _, year in periods)

    def matches(row):
        if not years:
            return True
        title_years = evidence_years(row[3])
        if title_years and not years.intersection(title_years):
            return False
        if periods:
            for text in ([row[3]] if title_years else row[3:5]):
                explicit = {(month.lower(), year) for month, year in MONTH_YEAR.findall(text)}
                if explicit:
                    return bool(periods & explicit)
        return bool(years & (title_years or evidence_years(row[4])))

    return matches


def anchors(text):
    text = re.sub(r'(?i)\bзапланир\w*', 'план', text)
    text = HOTEL.sub('отели', text)
    return set(terms(BOOKING.sub('бронь', text))) - FILLER


def sections(text):
    for match in SECTION.finditer(text):
        level = match.group().index(" ")
        section = text[match.start():match.start()+1600]
        boundary = re.compile(r"(?m)^#{1,%d}\s" % level).search(section, len(match.group()))
        yield match.group(), section[:boundary.start()] if boundary else section


def historical(row, status):
    if status in PAST or OUTDATED.search(row[3]):
        return True
    # A version warning in the introduction applies to the whole document.
    intro = re.split(r"(?m)^#{2,6} ", row[4][:1600], maxsplit=1)[0]
    return bool(OUTDATED.search(intro))


def prioritize(question, rows, documents, statuses, resolve, prior_paths, matches):
    """Return labels and preferred exact passages. Follow one hop from the best decision."""
    labels, passages = {}, {}
    if HISTORY.search(question) or not (CURRENT.search(question) or prior_paths):
        return labels, passages
    focus = anchors(question)
    confirmed = {}
    for path, row in list(rows.items()):
        status = statuses.get(path, '')
        title, text = row[3:5]
        if historical(row, status):
            labels[path] = 'historical'
            rows[path] = (row[0] * .18, *row[1:])
            continue
        overlap = focus & anchors(title)
        best = max(sections(text), key=lambda s: len(focus & anchors(s[0])), default=None)
        heading = focus & anchors(best[0]) if best else set()
        if not (heading or overlap or path in prior_paths):
            continue
        boost = 0
        main_plan = best and overlap and 'план' in focus and best[0].lstrip('# ').lower().startswith('основн')
        reservation = BOOKING.search(question) and BOOKING.search(title)
        if status in FINAL or (best and (heading or main_plan or (reservation and status == 'active'))):
            boost = 38 + 12 * len(heading | overlap)
            labels[path] = 'decision'
            if best and (heading or main_plan or reservation):
                confirmed[path] = passages[path] = best[1]
        elif status == 'active':
            boost = 12
        if path in prior_paths and (heading or overlap):
            boost += 15
        rows[path] = (row[0]+boost, *row[1:])

    if confirmed:
        source = max(confirmed, key=lambda p: rows[p][0])
        for match in islice(re.finditer(r'\[\[([^\]\n]+)\]\]', confirmed[source]), 8):
            target = resolve(source, match[1])
            if not target or target == source:
                continue
            row = rows.get(target, documents[target])
            status = statuses.get(target, '')
            if not matches(row):
                continue
            if historical(row, status):
                continue
            if status not in FINAL and not (status == 'active' and SECTION.search(row[4])):
                continue
            labels[target] = 'linked_source'
            linked = max(sections(row[4]), key=lambda s: len(focus & anchors(s[0])), default=None)
            if linked and focus & anchors(linked[0]) and target not in passages:
                passages[target] = linked[1]
            rows[target] = (max(row[0], rows[source][0]-1), *row[1:])
    # Fill the second window only with evidence for a distinct requested subject.
    for path, first in list(passages.items()):
        remaining = focus - anchors(first.splitlines()[0])
        extra = [(len(remaining & anchors(title)), section)
                 for title, section in sections(rows[path][4])
                 if section not in first and first not in section]
        score, second = max(extra, key=lambda pair: pair[0], default=(0, None))
        if not score and len(first) == 1600:
            text = rows[path][4]
            start = text.index(first) + len(first)
            level = first.index(" ")
            end = re.compile(r"(?m)^#{1,%d} " % level).search(text, start)
            tail = text[start:end.start() if end else None]
            missing = focus - anchors(first)
            chunks = (tail[i:i+1600] for i in range(0, len(tail), 1360))
            score, second = max(((len(missing & anchors(chunk)), chunk) for chunk in chunks),
                                key=lambda pair: pair[0], default=(0, None))
        passages[path] = [first, second] if score else [first]
    return labels, passages
