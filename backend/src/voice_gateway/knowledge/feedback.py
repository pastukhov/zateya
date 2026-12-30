"""Private, user-owned ratings. Only allowlisted signals leave the vault."""
import re

from .store import digest

TITLE = 'Оценки гипотез'
PATH = 'Обзор/' + TITLE + '.md'
VOICE_PATH = 'Обзор/Голосовые оценки.md'
EMPTY = 'без-оценки'
POSITIVE = ('проверить', 'полезно')
INSTRUCTIONS = """
В feedback — оценки владельца для пар цитат left и right в этой выборке.
Не повторяй оценённые пары. «полезно» — ищи аналогичный перенос на другие задачи.
«проверить» — предпочитай похожие проверяемые опыты. «очевидно» — избегай таких
поверхностных аналогий. «ошибка» — не воспроизводи это сопоставление.
Оценка относится к связи, она не подтверждает и не опровергает факты в цитатах."""
LINE = re.compile(r'^- ([a-f0-9]{12}-[a-f0-9]{12}) (полезно|проверить|очевидно|ошибка|без-оценки|снять)$')


def _page(vault, path):
    from .audit import _directory, _read_markdown, _ReadError
    try:
        with _directory(vault, ('Затея', 'Обзор')) as parent:
            return _read_markdown(parent, path.split('/')[-1], 262144).decode()
    except FileNotFoundError:
        return ''
    except (OSError, UnicodeError, _ReadError):
        return None


def labels(text):
    result = {}
    for line in text.splitlines():
        match = LINE.fullmatch(line.strip().casefold())
        if match:
            result[match[1]] = match[2]
    return result


def read(vault):
    manual = _page(vault, PATH)
    voice = _page(vault, VOICE_PATH)
    if manual is None or voice is None:
        return None
    explicit = labels(manual)
    additions = [f'- {code} {value}' for code, value in labels(voice).items()
                 if explicit.get(code, EMPTY) == EMPTY]
    return '\n'.join([manual, *additions])


def token(row, path):
    return digest((path + '\0' + row['quote']).encode())[:12]


def code(payload, paths, a, b):
    return '-'.join(sorted(token(payload['sources'][i-1], paths[i-1]) for i in (a, b)))


def votes(text, payload, paths):
    ids = {token(row, p): row['id'] for row, p in zip(payload['sources'], paths, strict=True)}
    result = {}
    for line in text.splitlines():
        match = LINE.fullmatch(line.strip().casefold())
        if not match:
            continue
        a, b = match[1].split('-')
        if a not in ids or b not in ids:
            continue
        i, j = sorted((ids[a], ids[b]))
        rows = payload['sources']
        if set(rows[i-1]['groups']) & set(rows[j-1]['groups']):
            continue
        result[i, j] = match[2]
    return [dict(left=i, right=j, rating=v) for (i, j), v in sorted(result.items()) if v not in (EMPTY, 'снять')]


def template(cards):
    from .topic_pages import HEADER
    return HEADER + """# Оценки гипотез

Откройте [[Затея/Обзор/Между темами]]. Замените последнее слово в строке с кодом.

- **полезно** — сохранить и искать похожие связи
- **проверить** — оставить в начале списка для опыта
- **очевидно** — убрать и искать менее очевидные аналогии
- **ошибка** — исключить это сопоставление
- **без-оценки** — использовать голосовую оценку, если она есть
- **снять** — отключить оценку, включая голосовую

Для новой гипотезы скопируйте сюда строку с кодом. Действует последняя корректная
строка для пары цитат. Комментарии пишите отдельными строками. Страница остаётся
под вашим управлением. В синтез передаются только оценки и номера актуальных цитат.

""" + '\n\n'.join(cards) + '\n'


def apply(result, previous, key, payload, paths):
    """Rebind saved cards to current quote IDs, never to a display position."""
    votes = payload.get('feedback', [])
    labels = {(v['left'], v['right']): v['rating'] for v in votes}
    history = active_history(previous, payload, paths)
    pins, saved = [], {}
    for (a, b), rating in sorted(labels.items(), key=lambda entry: entry[1] != 'проверить'):
        identity = code(payload, paths, a, b)
        if identity in history:
            saved[identity] = dict(history[identity], left=a, right=b)
            if rating in POSITIVE:
                pins.append(saved[identity])
    fresh = [l for l in result['links'] if tuple(sorted((l['left'], l['right']))) not in labels]
    return dict(links=pins + fresh, feedback=votes, rated_cards=saved)

def active_history(previous, payload, paths):
    ids = {token(row, p) for row, p in zip(payload['sources'], paths, strict=True)}
    return {code: link for report in previous.values()
            for code, link in report.get('rated_cards', {}).items()
            if all(part in ids for part in code.split('-'))}


def remember(reports, previous, key, payload, paths):
    """Index the displayed generation even before its first rating."""
    if key not in reports:
        # A cycle can exhaust its three jobs before reaching this report.
        history = active_history(previous, payload, paths)
        if history:
            reports[key] = dict(links=[], rated_cards=history, pending=True)
        return
    report = reports[key]
    cards = active_history(previous, payload, paths)
    cards.update(report.get('rated_cards', {}))
    for link in report['links']:
        a, b = link['left'], link['right']
        if 1 <= a <= len(paths) and 1 <= b <= len(paths):
            cards[code(payload, paths, a, b)] = link
    reports[key] = dict(report, rated_cards=cards)
