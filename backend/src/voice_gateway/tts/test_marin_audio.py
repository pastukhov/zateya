from __future__ import annotations

import math
import struct
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.src.voice_gateway.cues.cache import CUE_TEXTS
from backend.src.voice_gateway.cues.mp3_decode import validate_mp3
from backend.src.voice_gateway.tts.base import TTSProviderError
from backend.src.voice_gateway.tts import marin_audio
from backend.src.voice_gateway.tts.marin_audio import MarinAudio


CUE = CUE_TEXTS["listening"]
PERSONAL = "Личный вопрос"
PCM = b"".join(
    struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * i / 24000)))
    for i in range(12000)
)


class Source:
    def __init__(self):
        self.calls = []
        self.closed = 0

    def __call__(self, text, key):
        self.calls.append((text, key))
        try:
            # Arbitrary audio chunk boundaries, including odd lengths.
            yield PCM[:123]
            yield PCM[123:6000]
            yield PCM[6000:]
        finally:
            self.closed += 1


def test_cue_cache_reuses_pcm_and_converts_to_device_mp3(tmp_path):
    source = Source()
    audio = MarinAudio("key", tmp_path, source=source)
    assert b"".join(audio.render(CUE, "pcm")) == PCM
    data = b"".join(audio.render(CUE, "mp3"))
    assert validate_mp3(data)["sample_rate"] == 44100
    assert b"Xing" not in data[:512]
    assert b"Info" not in data[:512]
    assert source.calls == [(CUE, "key")]

    # Reuse across service restart, and recover damaged records.
    restarted = MarinAudio("key", tmp_path, source=source)
    assert b"".join(restarted.render(CUE, "pcm")) == PCM
    assert len(source.calls) == 1
    cache, = tmp_path.glob("*.pcm-cache")
    record = bytearray(cache.read_bytes())
    record[-1] ^= 1
    cache.write_bytes(record)
    assert b"".join(restarted.render(CUE, "pcm")) == PCM
    assert len(source.calls) == 2


def test_cache_key_includes_voice_model_and_style(tmp_path, monkeypatch):
    source = Source()
    audio = MarinAudio("key", tmp_path, source=source)
    for constant in ("MODEL", "VOICE", "STYLE"):
        assert b"".join(audio.render(CUE, "pcm")) == PCM
        monkeypatch.setattr(marin_audio, constant, "new-" + constant)
    assert b"".join(audio.render(CUE, "pcm")) == PCM
    assert len(source.calls) == 4


def test_concurrent_formats_share_one_synthesis(tmp_path):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def source(text, key):
        calls.append(text)
        started.set()
        assert release.wait(5)
        yield PCM

    audio = MarinAudio("key", tmp_path, source=source)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(lambda: b"".join(audio.render(CUE, "pcm")))
        assert started.wait(5)
        second = pool.submit(lambda: b"".join(audio.render(CUE, "mp3")))
        release.set()
        assert first.result(timeout=10) == PCM
        assert validate_mp3(second.result(timeout=10))["channels"] == 1
    assert calls == [CUE]


def test_personal_text_is_never_cached_and_pcm_stream_closes(tmp_path):
    source = Source()
    audio = MarinAudio("key", tmp_path, source=source)
    stream = audio.render(PERSONAL, "pcm")
    assert next(stream) == PCM[:122]
    stream.close()
    assert source.closed == 1
    assert b"".join(audio.render(PERSONAL, "pcm")) == PCM
    assert source.calls == [(PERSONAL, "key"), (PERSONAL, "key")]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("data", [b"", b"odd"])
def test_invalid_pcm_rejected_and_not_cached(tmp_path, data):
    audio = MarinAudio("key", tmp_path, source=lambda text, key: iter((data,)))
    with pytest.raises(TTSProviderError):
        list(audio.render(CUE, "pcm"))
    assert not list(tmp_path.iterdir())


def test_large_stream_does_not_wait_for_source_eof_and_cancel_closes(tmp_path, monkeypatch):
    closed = []
    supplied = []
    processes = []
    popen = marin_audio.subprocess.Popen

    def track_process(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(marin_audio.subprocess, "Popen", track_process)

    def source(text, key):
        try:
            for i in range(1000):
                supplied.append(i)
                yield PCM
        finally:
            closed.append(True)

    audio = MarinAudio("key", tmp_path, source=source)
    stream = audio.render(PERSONAL, "mp3")
    assert next(stream)
    assert len(supplied) < 1000
    stream.close()
    assert closed == [True]
    assert len(processes) == 1 and processes[0].poll() is not None
    assert not list(tmp_path.iterdir())


def test_large_complete_mp3_stream(tmp_path):
    # Both input and output exceed typical pipe capacity.
    audio = MarinAudio("key", tmp_path, source=lambda text, key: (PCM for _ in range(50)))
    result = b"".join(audio.render(PERSONAL, "mp3"))
    assert len(result) > 250000
    assert not list(tmp_path.iterdir())


def test_repeated_bad_cue_stops_paid_attempts(tmp_path):
    calls = []

    def fail(text, key):
        calls.append(text)
        return []

    audio = MarinAudio("fake", tmp_path, source=fail)
    for fmt in ("pcm", "mp3") * 3:
        with pytest.raises(TTSProviderError):
            list(audio.render(CUE, fmt))
    assert calls == [CUE] * 3


def test_gateway_formats_share_one_socket_and_recording(tmp_path, monkeypatch):
    import tempfile
    import wave
    from . import openai_compatible
    from .marin_profile import profile
    from .marin_socket import serve_speech

    source = Source()
    audio = MarinAudio("fake", tmp_path, source=source)
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = directory + "/speech.sock"
        monkeypatch.setattr(openai_compatible, "SOCKET", path)
        with serve_speech("fake", socket_path=path, audio=audio):
            for fmt in ("pcm", "mp3"):
                with openai_compatible.OpenAICompatibleTTS(profile(fmt)) as client:
                    client.synthesize(CUE, tmp_path / fmt)
    with wave.open(str(tmp_path / "pcm")) as stream:
        assert stream.readframes(stream.getnframes()) == PCM
    assert validate_mp3((tmp_path / "mp3").read_bytes())["sample_rate"] == 44100
    assert source.calls == [(CUE, "fake")]
