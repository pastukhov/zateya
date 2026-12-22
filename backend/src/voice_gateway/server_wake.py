"""Local, endpointed Russian wake phrases. Never persist PCM or recognition results."""
from functools import lru_cache
import json
from pathlib import Path

MODEL = Path("/opt/vosk-model-small-ru-0.22")
PHRASES = {"затея", "эй затея", "привет затея"}


@lru_cache(maxsize=1)
def _model(path):
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    return Model(str(path))


class WakeDetector:
    def __init__(self, path=MODEL):
        from vosk import KaldiRecognizer

        self.recognizer = KaldiRecognizer(_model(path), 16000)
        self.recognizer.SetWords(True)
        self.pending = 0

    def feed(self, pcm: bytes) -> bool:
        if not pcm or len(pcm) % 640:
            raise ValueError("Expected 20 ms frames of mono PCM16 at 16 kHz")
        self.pending += len(pcm)
        if self.recognizer.AcceptWaveform(pcm):
            self.pending = 0
            result = json.loads(self.recognizer.Result())
            words = result.get("result") or []
            return (result.get("text") in PHRASES and bool(words)
                    and words[-1]["word"] == "затея" and words[-1]["conf"] >= 0.6)
        # Bound decoder state even in a room with continuous background speech.
        if self.pending >= 32000 * 15:
            self.recognizer.Reset()
            self.pending = 0
        return False
