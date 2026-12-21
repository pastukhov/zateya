"""Conservative, local classification of saved assessments."""

from pathlib import PurePosixPath
import re


_ROUTE = re.compile(r'^.+ — маршрут через .+ \(.+\)\.md$', re.I)
_GUIDE = re.compile(r'^.+ \(путеводитель \d{4}\)\.md$', re.I)
_VARIANT = re.compile(r'предварительные программы|варианты маршрутов|это варианты, а не подтверждённые', re.I)
_FIELD = re.compile(r'^\s*>\s*(?:[-*]\s*)?\**(?:status|checked_at)\**\s*:', re.I)
_PRIMARY = re.compile(r'^\s*(?:[-*>#]\s*)*\**Первичные проверки\**\s*:', re.I)
_PLAN = re.compile(
    r'\b(?:маршрут\w*|перел[её]т\w*|переезд\w*|день|дня|дней|ночь|ночи|'
    r'ночей|выезд\w*|прибытие|отправление|расписание|план\w*)\b', re.I
)
_PERIOD = re.compile(r'\b(?:по состоянию на|на дату|на момент|на период|в период|'
                     r'сезон\w*|в \d{4} году|на \d{4} год)\b', re.I)


def classify(assessment, texts):
    """Return a review status and an explanation based on current source evidence."""
    left, right = assessment['citations']
    classification = assessment['classification']
    paths = [citation['path'] for citation in (left, right)]
    quotes = [citation['quote'] for citation in (left, right)]
    names = [PurePosixPath(path).name for path in paths]

    if classification == 'consistent':
        return 'false_positive', 'Утверждения совместимы по сохранённой оценке.'
    if classification == 'context':
        return 'false_positive', 'Сохранённая оценка установила разные условия или область применения.'

    # Each destination guide maintains its own verification metadata.
    if names[0] != names[1] and all(_GUIDE.fullmatch(name) for name in names):
        if all(_FIELD.match(q) or _PRIMARY.match(q) or q.startswith((
                '> [!site-check]', '- Данные и ориентиры проверялись',
                '> Страница источника доступна', '> Страница не открылась',
                'Прямое открытие страницы')) for q in quotes):
            return 'false_positive', 'Служебные сведения о проверке относятся к разным объектам путеводителя.'

    # Restrict the alternative-route rule to known itinerary documents and itinerary claims.
    if names[0] != names[1] and all(
            _ROUTE.fullmatch(name) or _VARIANT.search(texts[path][:3000])
            for name, path in zip(names, paths)):

        if all(_PLAN.search(q) or re.match(
                r'^(?:#{1,6} |[-|] |\d+\. )?\**\d{1,2}(?:[–-]\d{1,2})?\** (?:января|янв|\|)|'
                r'^\*\*(?:Утро|День|Вечер|Дорога|Места дня|Ночь):', q) for q in quotes):
            return 'alternative', 'Это параметры разных вариантов маршрута.'

    dates = [re.search(r'по состоянию на (\d{4}-\d{2}-\d{2})\b', q, re.I) for q in quotes]
    if all(dates) and dates[0][1] != dates[1][1]:
        return 'false_positive', 'Указаны разные даты наблюдений. Ни одна запись не объявлена устаревшей.'

    if classification == 'changed':
        return 'obsolete', 'Сохранённая оценка установила изменение решения или сведений со временем.'

    if all(_PERIOD.search(quote) for quote in quotes):
        return 'open', 'В обеих цитатах обозначены периоды. Нужно сверить их границы и условия применения.'

    return 'open', 'Нужно сопоставить исходные утверждения и определить, какое решение актуально.'
