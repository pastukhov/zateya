"""Track the board's per-speaking PCM clock. No transcript or audio is logged."""
import asyncio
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
        self.goals = {}
        self.drained = asyncio.Event()
        self.latencies = []

    def microphone(self):
        self.input_ms += 20
        self.inputs.append((self.input_ms, self.clock()))

    def queued(self, key):
        self.complete.discard(key)
        self.pending[key] = self.pending.get(key, 0) + 1

    async def restart(self, key, end_ms):
        # The board resets its cumulative counter on "speaking". Leave time
        # for prefill (320 ms), one report period (200 ms) and network jitter.
        if self.ended and self.sent > self.played:
            try:
                await asyncio.wait_for(self.drained.wait(), .75)
            except TimeoutError:
                logger.warning("Live playback acknowledgement missing before next interval")
        self.begin(key, end_ms)

    def begin(self, key, end_ms):
        self.drained.clear()
        if self.key is not None and (not self.ended or self.played != self.sent):
            self.blocked.add(self.key)
        self.blocked.update(k for k, end in self.goals.items() if end > self.played)
        self.goals.clear()
        self.sent = self.played = 0
        self.ended = False
        self.start_turn(key, end_ms)

    def start_turn(self, key, end_ms):
        self.key = key
        self.offset = self.sent
        self.started = self.clock()
        self.question_end = next((t for pos, t in reversed(self.inputs)
                                  if end_ms <= pos < end_ms + 20), None)

    def wrote(self, key, end_ms=0):
        if key != self.key:
            # The board resets played only on speaking. Keep its absolute
            # cursor when two answers share one continuous PCM interval.
            self.goals[self.key] = self.sent
            self.check()
            self.start_turn(key, end_ms)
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
        if pos > self.offset and self.key not in self.measured and self.question_end is not None:
            # First frame submitted to the audio driver, estimated from its cumulative report.
            start = self.clock() - (pos - self.offset - 20) / 1000
            if start >= self.started >= self.question_end:
                total = round((start - self.question_end) * 1000)
                send = round((self.started - self.question_end) * 1000)
                self.latencies.append(total)
                self.measured.add(self.key)
                logger.info('Live latency question_to_play_ms=%d question_to_send_ms=%d send_to_play_ms=%d',
                            total, send, total - send)
        self.check()

    def check(self):
        if self.ended and self.played == self.sent:
            self.drained.set()
        for key, end in self.goals.items():
            if end and self.played >= end and not self.pending.get(key) and key not in self.blocked:
                self.complete.add(key)

    def finish(self):
        self.ended = True
        self.goals[self.key] = self.sent
        self.check()
