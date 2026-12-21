"""Conservative local indicators of possible discrepancies in source quotes."""

from decimal import Decimal
import re


def _matches(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


def _opposed(left: str, right: str, first: str, second: str) -> bool:
    return (
        _matches(first, left) and _matches(second, right)
        or _matches(second, left) and _matches(first, right)
    )


def _words(text: str) -> set[str]:
    return {word[:5] for word in re.findall(r'[а-яa-z]{5,}', text)}


def signals(left: str, right: str) -> list[str]:
    """Return possible discrepancies, requiring shared context in both quotes."""
    left, right = (quote.lower().replace('ё', 'е') for quote in (left, right))
    overlap = len(_words(left) & _words(right))
    if left == right or overlap < 2:
        return []
    if any(_matches(r'пересмотр|взамен|перенес|переносим|отменяем|вместо .* теперь|больше не действует', quote)
           for quote in (left, right)):
        return []

    reasons = []
    if _different_settings(left, right):
        reasons.append('different_setting')
    # Comparable quantities require local units and overlapping context.
    quantities = {
        'different_time': r'\b((?:[01]?\d|2[0-3]):[0-5]\d)\b',
        'different_amount': r'\b(\d[\d ]*)\s*(рубл|евро|доллар)',
        'different_count': r'\b(\d+)\s+(?:пассажирск\w+\s+)?(мест[ао]?\b|кресел|кресла|экземпляр|заняти|участник)',
    }
    different_groups = _opposed(left, right, r'детск\w+ групп', r'взросл\w+ групп')
    years = [set(re.findall(r'\b20\d{2}\b', quote)) for quote in (left, right)]
    separate_years = all(years) and not years[0] & years[1]

    # Normalize written and numeric dates when comparing time statements.
    months = 'январ февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
    def days(quote: str) -> set[tuple[int, int]]:
        found = {(int(day), int(month)) for day, month in re.findall(r'\b(\d{1,2})\.(\d{2})\.20\d{2}', quote)}
        for month, word in enumerate(months, 1):
            found.update((int(day), month) for day in re.findall(r'\b(\d{1,2})\s+' + word + r'\w*', quote))
        return found

    dates = [days(quote) for quote in (left, right)]
    same_date = bool(dates[0] & dates[1])
    identifiers = [set(re.findall(r'\b[а-яa-z]{1,8}-\d+\b', quote)) for quote in (left, right)]
    same_identifier = bool(identifiers[0] & identifiers[1])
    for reason, pattern in quantities.items():
        if reason == 'different_time':
            values = [{int(hour) * 60 + int(minute) for hour, minute in
                       (value.split(':') for value in re.findall(pattern, quote))} for quote in (left, right)]
        else:
            units = [{('seat' if unit.startswith(('мест', 'крес')) else unit)
                      for _, unit in re.findall(pattern, quote)} for quote in (left, right)]
            if len(units[0]) != 1 or units[0] != units[1]:
                continue
            values = [{int(value.replace(' ', '')) for value, _ in re.findall(pattern, quote)}
                      for quote in (left, right)]
        if not all(values) or values[0] & values[1] or different_groups or separate_years:
            continue
        if reason == 'different_time':
            if same_date and overlap >= 3 and any(
                _matches(marker, left) and _matches(marker, right)
                for marker in ('открыти', 'начина|начало', 'старт', 'закрыти', 'отправлен')
            ):
                reasons.append(reason)
        elif same_identifier:
            reasons.append(reason)

    if not different_groups and not separate_years and not any(
        _matches(r'не связан[аоы]? с|не распространяется на', quote) for quote in (left, right)
    ):
        if any(
            len(_words(a) & _words(b)) >= 2
            and _opposed(
                a, b,
                r'(?<!не )разрешен[аоы]?\b|(?<!не )допустимо|(?<!не )имеют право|обязательно включать|(?<!не )вносим',
                r'(?<!не )запрещен[аоы]?\b|\bзапрет\b|не разрешен[аоы]?\b|права .* отсутствуют|исключаем',
            )
            for a in re.split(r'[.!?]\s+', left)
            for b in re.split(r'[.!?]\s+', right)
        ):
            reasons.append('opposite_policy')
        if _opposed(left, right, r'не пропуска\w+|вход .* только', r'пуска\w+ .* даже без|не является условием'):
            reasons.append('opposite_access')
        if _opposed(left, right, r'\bмоно\b', r'\bстерео\b'):
            reasons.append('different_format')
        if any(
            _opposed(left, right, r'\b(?:кажд\w*|все)\b.*' + inside, outside)
            for inside, outside in (
                (r'внутри', r'за пределами|снаружи'),
                (r'в помещении', r'на улице|под открытым небом'),
                (r'внутри леса|под пологом деревьев', r'открытого поля|вне леса'),
            )
        ):
            reasons.append('possible_counterexample')

    # A documented birth date can conflict with a universal age threshold.
    for rule, case in ((left, right), (right, left)):
        if different_groups:
            continue
        age = re.search(r'\b(?:всем|все)\b.*?\b(восемнадцать|\d{1,2}) (?:лет|год\w*)', rule)
        if not age:
            continue
        birthday = re.search(r'(?:рожден|родил)\w* .*?\b(20\d{2})\b', case)
        event = re.search(r'\b(20\d{2})\b', rule)
        threshold = 18 if age[1] == 'восемнадцать' else int(age[1])
        if birthday and event and 0 <= int(event[1]) - int(birthday[1]) < threshold:
            reasons.append('possible_age_counterexample')
    return reasons


# Compare explicit setting assignments only. A matching parameter name alone
# is insufficient: require the same surrounding subject and unit.
_SETTING = re.compile(
    r'\b(?P<key>таймаут|timeout|порт|port|частота|напряжение|мощность|'
    r'лимит памяти|размер буфера|интервал опроса|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)'
    r'\s*(?:[:=—–]|равен|составляет)\s*'
    r'(?P<value>\d{1,9}(?:[.,]\d{1,6})?)\s*'
    r'(?P<unit>мс|секунд[ыа]?|сек|с|ms|s|мгц|кгц|гц|mhz|khz|hz|'
    r'мв|в|вт|v|w|мб|гб|кб|mb|gb|kb|mib|gib|kib)?'
    r'(?=\s*(?:$|[.;,!](?!\d)))', re.MULTILINE,
)


def _settings(text):
    values = {}
    for match in _SETTING.finditer(text):
        key, value, unit = match.groups()
        if not unit and key not in ('порт', 'port') and '_' not in key:
            continue
        if unit in ('сек', 'секунда', 'секунд', 'секунды', 's'):
            unit = 'с'
        values.setdefault((key, unit), set()).add(Decimal(value.replace(',', '.')))
    return values


def _different_settings(left, right):
    a, b = _settings(left), _settings(right)
    if not a or not b:
        return False
    # Distinct deployments or device labels are frequently legitimate.
    def context(text):
        return set(re.findall(r'[а-яa-z0-9_-]+', _SETTING.sub(' ', text)))
    first, second = context(left), context(right)
    if not first or first != second:
        return False
    return any(len(a[key]) == len(b[key]) == 1 and a[key] != b[key] for key in a.keys() & b.keys())
