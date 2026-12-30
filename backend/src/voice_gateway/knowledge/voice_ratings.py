"""Explicit, session-bound voice ratings. Only the gateway writes the voice page."""
from dataclasses import dataclass
import json
import re
import time

from . import cross_topics, feedback
from .review_exchange import _root
from .store import KnowledgeConflict
from .topic_pages import HEADER

DEVICE = 'system:voice-ratings'
NUMBERS = ('один', 'два', 'три', 'четыре', 'пять')
ORDINALS = ('первую', 'вторую', 'третью', 'четвертую', 'пятую')
START = 'Сначала скажите «Прочитай гипотезу».'
NO_PENDING = 'Нет оценки для подтверждения.'


DISCUSS = 'В карточках синтеза такой темы нет.'
SECTION = '\n## Из разговоров\n\n'


def dialog(text):
    """Live only. A conversational reaction can propose, never confirm, a rating."""
    t = ' '.join(text.lower().replace('ё', 'е').split()).rstrip('.!?')
    t = re.sub(r'^затея[, ]+', '', t)
    topic = re.fullmatch(
        r'(?:а )?(?:(?:какие|что|расскажи|покажи|прочитай|обсудим|давай обсудим|есть|ли|у нас|у тебя|расскажи мне) ){0,8}'
        r'гипотез[аыу]? (?:(?:есть|у нас|у тебя) ){0,2}(?:про|по теме|на тему|на ?счет|о|об|по) (.+)', t)
    if topic:
        from ..dialog_search import skip_notes
        if skip_notes(text):
            return None
        return 'topic', topic[1]
    if text.strip().endswith('?'):
        return command(text)
    t = re.sub(r'^(?:(?:да|нет)[, ]+)?(?:это |эта )?', '', t)
    for label, adj in [('полезно', 'полезн'), ('ошибка', 'ошибочн'), ('очевидно', 'очевидн')]:
        if t in (adj+'ая гипотеза', adj+'ое предположение', 'гипотеза '+adj+'ая'):
            return 'rate', label
    if t in ('гипотезу надо проверить', 'гипотезу стоит проверить', 'давай проверим эту гипотезу'):
        return 'rate', 'проверить'
    return command(text)


def matches(topic, items):
    def terms(text):
        words = re.findall(r'[а-яa-z0-9]+', text.lower().replace('ё', 'е'))
        return {re.sub(r'(ами|ями|ой|ом|ах|ях|[ауыеяи])$', '', w) if len(w) > 4 else w for w in words}
    wanted = terms(topic)
    return [i for i, (_, idea) in enumerate(items) if wanted and wanted <= terms(idea)]


def command(text):
    t = ' '.join(text.lower().replace('ё', 'е').split()).rstrip('.!?')
    t = re.sub(r'^затея[, ]+', '', t)
    if t in ('какие гипотезы', 'какие есть гипотезы', 'прочитай гипотезу', 'расскажи гипотезу'):
        return 'hypothesis', '1'
    if t in ('следующая гипотеза', 'прочитай следующую гипотезу'):
        return 'hypothesis', 'next'
    for i, (num, ordinal) in enumerate(zip(NUMBERS, ORDINALS), 1):
        if t in (f'прочитай {ordinal} гипотезу', f'прочитай гипотезу номер {num}',
                 f'прочитай гипотезу номер {i}', f'прочитай гипотезу {i}'):
            return 'hypothesis', str(i)
    match = re.fullmatch(
        r'(?:оценка гипотезы|поставь гипотезе оценку|оцени гипотезу как)[ ,:—–-]+'
        r'[«"]?(полезно|очевидно|ошибка|проверить|полезную|очевидную|ошибочную)[»"]?', t)
    if match:
        forms = {'полезную': 'полезно', 'очевидную': 'очевидно', 'ошибочную': 'ошибка'}
        return 'rate', forms.get(match[1], match[1])
    if t == 'подтверждаю оценку':
        return 'vote', ''
    if t == 'отмени оценку':
        return 'cancel_vote', ''


def cards(store):
    from .maintenance import _load
    directory = _root()
    reports = json.loads((directory / 'briefs.json').read_bytes())
    spans = json.loads((directory / 'topic-spans.json').read_bytes())
    result = []
    cross_topics.render(_load(store), spans, reports, result)
    items = []
    for card in result:
        idea, row = card.rsplit('\n\n', 1)
        items.append((feedback.LINE.fullmatch(row)[1], re.sub(r'\\(.)', r'\1', idea)))
    return items


def save(store, db, code, label, idea=''):
    from .maintenance import publish_locked
    manual = feedback._page(store.vault, feedback.PATH)
    if manual is None:
        return 'Не удалось прочитать ручные оценки.'
    if feedback.labels(manual).get(code, feedback.EMPTY) != feedback.EMPTY:
        return 'Для этой гипотезы уже есть ручная оценка. Измените её в Обсидиане.'
    row = db.execute("SELECT payload FROM commits WHERE device=? AND status='done' ORDER BY rowid DESC LIMIT 1",
                     (DEVICE,)).fetchone()
    before = json.loads(row[0])[0]['after'] if row else None
    path = feedback.VOICE_PATH
    if store._read(path) != (before.encode() if before is not None else None):
        return 'Страница голосовых оценок изменена вручную. Оценку не сохранила.'
    ratings = feedback.labels(before or '')
    _, _, discussions = (before or '').partition(SECTION)
    if code:
        ratings[code] = label
    else:
        from .review_page import _text
        subject = _text(idea)
        entries = [line for line in discussions.splitlines() if line.partition(' — ')[2] != subject]
        discussions = ''.join(line+'\n' for line in entries) + f'- {label} — {subject}\n'
    after = HEADER + '# Голосовые оценки\n\nРучные оценки имеют приоритет. [[Затея/Обзор/Оценки гипотез]]\n\n'
    after += ''.join(f'- {k} {v}\n' for k, v in sorted(ratings.items()))
    if discussions:
        after += SECTION + discussions
    if len(after.encode()) > 262144:
        return 'Страница оценок заполнена.'
    if after != before:
        publish_locked(store, db, [dict(path=path, before=before, after=after)], DEVICE)
    return f'Оценка «{label}» сохранена.'


@dataclass
class Selection:
    card: tuple
    expires: float
    label: str = ''


class VoiceRatings:
    def __init__(self):
        self.sessions = {}

    def handle(self, store, key, parsed, idea=''):
        kind, value = parsed
        selected = self.sessions.pop(key, None)
        if kind == 'cancel_vote':
            return 'Оценка отменена.'
        if selected and time.monotonic() >= selected.expires:
            selected = None
        if kind == 'vote' and not (selected and selected.label):
            return NO_PENDING
        if not selected and (kind == 'rate' or (kind == 'hypothesis' and value == 'next')):
            return START
        try:
            with store._locked() as db:
                store._recover(db)
                idea = ' '.join(idea.split())
                if selected and kind == 'rate' and idea and idea != selected.card[1]:
                    # A spoken revision no longer represents the cited pair.
                    selected = Selection(('', idea), selected.expires)
                if selected and not selected.card[0] and kind in ('vote', 'rate'):
                    if kind == 'vote':
                        return save(store, db, '', selected.label, selected.card[1])
                    subject = selected.card[1]
                    if not subject or len(subject) > 400:
                        return 'Не удалось выделить одну гипотезу. Спросите о ней ещё раз.'
                    self.sessions[key] = Selection(('', subject), time.monotonic()+60, value)
                    return (f'Из разговора: «{subject}». Оценка «{value}». '
                            'Скажите «Подтверждаю оценку» или «Отмена».')
                try:
                    items = cards(store)
                except FileNotFoundError:
                    if kind != 'topic':
                        raise
                    items = []
                if kind == 'topic':
                    indices = matches(value, items)
                    if not indices:
                        self.sessions[key] = Selection(('', ''), time.monotonic()+300)
                        return DISCUSS
                    if len(indices) > 1:
                        return 'Уточните номер гипотезы: ' + ', '.join(str(i+1) for i in indices)
                    kind, value = 'hypothesis', str(indices[0]+1)
                if kind == 'hypothesis' and value != 'next':
                    index = int(value) - 1
                else:
                    if selected.card not in items:
                        return 'Гипотеза изменилась. ' + START
                    index = items.index(selected.card)
                    if kind == 'vote':
                        return save(store, db, selected.card[0], selected.label)
                    if kind == 'rate':
                        self.sessions[key] = Selection(selected.card, time.monotonic()+60, value)
                        return f'Гипотеза номер {index+1}. {selected.card[1]} Оценка «{value}». Скажите «Подтверждаю оценку» или «Отмена».'
                    index += 1
                if index >= len(items):
                    return 'Такой гипотезы сейчас нет.'
                self.sessions[key] = Selection(items[index], time.monotonic()+300)
                return (f'Гипотеза номер {index+1} из {len(items)}. {items[index][1]} '
                        'Скажите «Оценка гипотезы» и вариант — полезно, очевидно, ошибка или проверить.')
        except (OSError, ValueError, KnowledgeConflict):
            return 'Не удалось проверить гипотезу. Попробуйте позже.'
