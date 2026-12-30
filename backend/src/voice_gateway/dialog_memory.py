"""Short-lived, device-local conversation context held only in RAM."""
from dataclasses import dataclass
import time

Scope = str | tuple[str, str]
TTL_SECONDS = 30 * 60
MAX_TURNS = 3
MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 1200
MAX_PATHS = 8


@dataclass(frozen=True)
class DialogTurn:
    question: str
    answer: str
    paths: tuple[str, ...] = ()
    simple_chat: bool = False


class DialogMemory:
    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._entries: dict[Scope, tuple[float, tuple[DialogTurn, ...]]] = {}

    def prune(self):
        now = self._clock()
        for device, (last_activity, _) in list(self._entries.items()):
            if now - last_activity >= TTL_SECONDS:
                del self._entries[device]

    def history(self, device: Scope) -> tuple[DialogTurn, ...]:
        self.prune()
        if device not in self._entries:
            return ()
        _, turns = self._entries[device]
        self._entries[device] = self._clock(), turns
        return turns

    def remember(self, device: Scope, turn: DialogTurn):
        previous = self.history(device)
        bounded = DialogTurn(
            turn.question[:MAX_QUESTION_CHARS],
            turn.answer[:MAX_ANSWER_CHARS],
            tuple(path[:512] for path in turn.paths[:MAX_PATHS]),
            turn.simple_chat,
        )
        self._entries[device] = self._clock(), (*previous, bounded)[-MAX_TURNS:]

    def clear(self):
        self._entries.clear()
