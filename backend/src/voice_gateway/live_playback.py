"""Track the board's per-speaking PCM clock. No transcript or audio is logged."""
from collections import deque
import logging
import time

logger = logging.getLogger("uvicorn.error.realtime")


class Playback:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.inputs = deque(maxlen=3000)
        self.input_ms = 0
        self.key = None
        self.complete = set()
        self.blocked = set()
        self.sent = self.played = 0
        self.ended = False
        self.measured = set()
        self.pending = {}
        self.latencies = []

    def microphone(self):
        self.input_ms += 20
        self.inputs.append((self.input_ms, self.clock()))

    def queued(self, key):
        self.complete.discard(key)
        self.pending[key] = self.pending.get(key, 0) + 1

    def begin(self, key, end_ms):
        if self.key is not None and (not self.ended or self.played != self.sent):
            self.blocked.add(self.key)
        self.key = key
        self.sent = self.played = 0
        self.ended = False
        self.started = self.clock()
        self.question_end = next((t for pos, t in reversed(self.inputs)
                                  if end_ms <= pos < end_ms + 20), None)

    def wrote(self, key):
        if key != self.key:
            self.blocked.update((key, self.key))
        self.pending[key] -= 1
        self.sent += 20

    def ack(self, text):
        value = text.removeprefix('played:')
        if (self.key is None or value == text or not 1 <= len(value) <= 8
                or not value.isascii() or not value.isdigit()):
            return
        pos = int(value)
        if pos % 20 or not self.played < pos <= self.sent:
            return
        self.played = pos
        if self.key not in self.measured and self.question_end is not None:
            # First frame submitted to the audio driver, estimated from its cumulative report.
            start = self.clock() - (pos - 20) / 1000
            if start >= self.started >= self.question_end:
                total = round((start - self.question_end) * 1000)
                send = round((self.started - self.question_end) * 1000)
                self.latencies.append(total)
                self.measured.add(self.key)
                logger.info('Live latency question_to_play_ms=%d question_to_send_ms=%d send_to_play_ms=%d',
                            total, send, total - send)
        self.check()

    def check(self):
        if (self.ended and self.sent and self.sent == self.played
                and not self.pending.get(self.key) and self.key not in self.blocked):
            self.complete.add(self.key)

    def finish(self):
        self.ended = True
        self.check()
