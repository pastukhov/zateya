"""Local, endpointed Russian wake phrases. Never persist PCM or recognition results."""
from functools import lru_cache
import json
from pathlib import Path

MODEL = Path("/opt/vosk-model-small-ru-0.22")
GREETINGS = {"эй", "привет", "слушай", "здравствуй"}
STABLE_BYTES = 32000 * 3 // 10  # Three 100 ms batches, across decoder updates.


def address(words):
    index = 1 if words and words[0] in GREETINGS else 0
    if len(words) > index and words[index] == "затея":
        return index
    return None


@lru_cache(maxsize=1)
def _model(path):
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    return Model(str(path))


class WakeDetector:
    def __init__(self, path=MODEL, *, recognizer=None):
        if recognizer is None:
            from vosk import KaldiRecognizer

            recognizer = KaldiRecognizer(_model(path), 16000)
        self.recognizer = recognizer
        self.recognizer.SetWords(True)
        self.counts = dict(partial=0, final=0, weak=0, other=0, unstable=0, reset=0)
        self._clear()

    def _clear(self):
        self.pending = self.stable = 0
        self.triggered = False

    def feed(self, pcm: bytes) -> bool:
        if not pcm or len(pcm) % 640:
            raise ValueError("Expected 20 ms frames of mono PCM16 at 16 kHz")
        self.pending += len(pcm)
        if self.recognizer.AcceptWaveform(pcm):
            result = json.loads(self.recognizer.Result())
            triggered = self.triggered
            self._clear()
            words = result.get("result") or []
            if triggered or not words:
                return False
            index = address([item["word"] for item in words])
            if index is None:
                self.counts["other"] += 1
            elif words[index]["conf"] < 0.6:
                self.counts["weak"] += 1
            else:
                self.counts["final"] += 1
                return True
            return False

        hit = False
        if not self.triggered:
            words = json.loads(self.recognizer.PartialResult()).get("partial", "").split()
            if address(words) is None:
                if self.stable:
                    self.counts["unstable"] += 1
                self.stable = 0
            else:
                self.stable += min(len(pcm), 3200)
                if self.stable >= STABLE_BYTES:
                    self.counts["partial"] += 1
                    self.triggered = hit = True
        # Give an in-flight candidate time to settle, even at the reset boundary.
        if self.pending >= 32000 * 15 and (not self.stable or self.pending >= 32000 * 16):
            self.recognizer.Reset()
            self.counts["reset"] += 1
            self._clear()
        return hit
