"""Explicit, context-bound voice interaction with the local question exchange."""

from dataclasses import dataclass
import hashlib
import re
import time

from .audit import _directory, _read_markdown, _ReadError, _relative_parts
from .worker_analysis import _MAX_FILE_BYTES


_PROMPT_TTL = 15 * 60
_QUERY = re.compile(r'(?:какие(?: есть)?|есть ли|покажи)\s+(?:у нас\s+)?противоречия[?!.,]*', re.I)
_ANSWER = re.compile(r'решение\s+по\s+противоречию(?:\s*[:—–,.-]\s*|\s+|$)(.*)', re.I | re.S)
_OPTIONS = {
    'alternative': re.compile(r'(?:альтернатив[аы]|варианты|оба варианта)\b', re.I),
    'false_positive': re.compile(r'(?:ложное срабатывание|нет противоречия)\b', re.I),
    'obsolete': re.compile(r'(?:устарело|устаревшее|неактуально)\b', re.I),
}


def command(text):
    text = text.strip()
    if _QUERY.fullmatch(text):
        return ('query', '')
    match = _ANSWER.fullmatch(text)
    if match:
        return ('resolve', match[1].strip())
    return None


def current(vault, question):
    try:
        if not isinstance(question['question'], str) or not question['question'].strip():
            return False
        left, right = question['citations']
        for citation in (left, right):
            path, quote = citation['path'], citation['quote']
            parts = _relative_parts(path)
            if (len(parts) < 3 or parts[0] != 'Затея'
                    or parts[1] not in {'ideas', 'wiki', 'builds'} or not parts[-1].endswith('.md')):
                return False
            if not isinstance(quote, str) or not quote.strip():
                return False
            with _directory(vault, parts[:-1]) as parent:
                raw = _read_markdown(parent, parts[-1], _MAX_FILE_BYTES)
            if 'sha256' in citation and hashlib.sha256(raw).hexdigest() != citation['sha256']:
                return False
            if quote not in raw.decode('utf-8'):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, _ReadError):
        return False


@dataclass(frozen=True)
class Prompt:
    question: dict
    expires: float
    turn_id: str


class VoiceReview:
    def __init__(self, vault):
        self.vault = vault
        self.prompts = {}

    @staticmethod
    def _key(request):
        return (request.channel, request.client_id, request.context_id)

    def still_current(self, exchange, question):
        return exchange is not None and exchange.get(question['id']) == question and current(self.vault, question)

    def offered(self, request):
        prompt = self.prompts.get(self._key(request))
        return prompt.question if prompt and prompt.turn_id == request.turn_id else None

    def offer(self, request, exchange):
        question = exchange.next()
        if question is None or not current(self.vault, question):
            return None
        self.prompts[self._key(request)] = Prompt(question, time.monotonic() + _PROMPT_TTL, request.turn_id)
        return question['question']

    def handle(self, request, exchange, parsed, *, replay=False):
        kind, reason = parsed
        key = self._key(request)
        if kind == 'query':
            self.prompts.pop(key, None)
            return self.offer(request, exchange) or 'Нет актуальных вопросов по противоречиям.'
        saved = exchange.receipt(request.turn_id) if replay else None
        if saved is not None:
            return f'Решение сохранено. {saved}'
        prompt = self.prompts.get(key)
        if prompt is None or time.monotonic() >= prompt.expires:
            self.prompts.pop(key, None)
            return 'Сначала спросите, какие есть противоречия.'
        if not reason.strip(' .!?'):
            return 'Назовите решение по этому противоречию.'
        question = exchange.get(prompt.question['id'])
        if question != prompt.question or not current(self.vault, question):
            self.prompts.pop(key, None)
            return 'Вопрос изменился. Спросите, какие есть противоречия.'
        status = next((name for name, pattern in _OPTIONS.items() if pattern.match(reason)), 'resolved')
        if not exchange.resolve(question['id'], status, reason, request.turn_id):
            self.prompts.pop(key, None)
            return 'Вопрос изменился. Спросите, какие есть противоречия.'
        self.prompts.pop(key, None)
        return f'Решение сохранено. {reason}'


def parse_command(text):
    text = text.strip()
    from . import voice_ratings
    review = voice_ratings.command(text) or command(text)
    if review:
        return review
    if re.fullmatch(r"подтверждаю запись[.!]?", text, re.I):
        return "confirm", ""
    if re.fullmatch(r"отмена[.!]?", text, re.I):
        return "cancel", ""
    match = re.fullmatch(r"(запомни|дополни предыдущую мысль)(?:\s*[:,—–-]\s*|\s+)(.+)", text, re.I)
    if match and match[2].strip(" .?!,"):
        return ("capture" if match[1].lower() == "запомни" else "append", match[2].strip())
