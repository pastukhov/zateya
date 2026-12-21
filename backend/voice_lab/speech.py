"""Offline speech adapters. All sound stays in memory or the temporary lab."""
import io
import json
import subprocess
import time
import wave
from pathlib import Path

from backend.src.voice_gateway.agents.base import AgentReply
from backend.src.voice_gateway.models import Transcript, TTSResult


def convert(pcm: bytes, source: int, target: int) -> bytes:
    if not pcm or len(pcm) % 2:
        raise ValueError("invalid PCM16")
    frames = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "s16le", "-ar", str(source), "-ac", "1",
         "-i", "pipe:0", "-ar", str(target), "-f", "s16le", "pipe:1"],
        input=pcm, capture_output=True, timeout=30, check=True,
    ).stdout
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setparams((1, 2, target, 0, "NONE", "not compressed"))
        w.writeframes(frames)
    return data.getvalue()


def wav_pcm(data: bytes, rate: int) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as w:
        if w.getparams()[:3] != (1, 2, rate):
            raise ValueError("unexpected WAV format")
        pcm = w.readframes(w.getnframes())
        if len(pcm) != 2 * w.getnframes() or not any(pcm):
            raise ValueError("empty or incomplete WAV")
        return pcm


class Speech:
    def __init__(self, models: Path):
        from piper import PiperVoice
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        self.model = Model(str(models / "vosk-model-small-ru-0.22"))
        self.voice = PiperVoice.load(str(models / "ru_RU-irina-medium.onnx"))
        self.events = []

    def wav(self, text, rate):
        data = io.BytesIO()
        with wave.open(data, "wb") as w:
            self.voice.synthesize_wav(text, w)
        source = self.voice.config.sample_rate
        return convert(wav_pcm(data.getvalue(), source), source, rate)

    def transcribe(self, path):
        from vosk import KaldiRecognizer
        started = time.monotonic()
        pcm = wav_pcm(Path(path).read_bytes(), 16000)
        recognizer = KaldiRecognizer(self.model, 16000)
        parts = []
        for i in range(0, len(pcm), 8000):
            if recognizer.AcceptWaveform(pcm[i:i+8000]):
                parts.append(json.loads(recognizer.Result())["text"])
        parts.append(json.loads(recognizer.FinalResult())["text"])
        text = " ".join(parts).strip()
        if not text:
            raise ValueError("empty recognition")
        self.events.append({"stage": "stt", "ms": elapsed(started), "text": text})
        return Transcript(text=text, language="ru")

    def synthesize(self, text, output):
        started = time.monotonic()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(self.wav(text, 24000))
        self.events.append({"stage": "tts", "ms": elapsed(started)})
        return TTSResult(wav_path=output, sample_rate=24000)


def elapsed(started):
    return round((time.monotonic() - started) * 1000, 2)


class LabAgent:
    """Narrow fixture policy: save a meeting or quote its retrieved evidence."""
    def __init__(self):
        self.events = []

    async def complete(self, request):
        started = time.monotonic()
        text = request.transcript.lower()
        if "встреч" not in text:
            raise ValueError("unrecognized scenario")
        if "когда" in text:
            for page in request.knowledge_context.get("retrieved_pages", []):
                for q in page["quotes"]:
                    if "пятниц" in q["quote"].lower():
                        self.events.append({"stage": "query", "ms": elapsed(started)})
                        return AgentReply(q["quote"], {"knowledge": {"operation": "query"}},
                                          "lab", "rules", "offline", answer={
                                              "status": "found", "citations": [{"ref": q["id"]}]})
            raise ValueError("missing evidence")
        if "пятниц" not in text:
            raise ValueError("missing meeting date")
        self.events.append({"stage": "capture", "ms": elapsed(started)})
        return AgentReply("Сохранила встречу.", {
            "create": True, "title": "Встреча", "content": request.transcript,
            "knowledge": {"operation": "capture"},
        }, "lab", "rules", "offline")

    async def record_turn(self, *args, **kwargs):
        return True

    async def cancel(self, request_id):
        pass
