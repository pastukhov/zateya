import os
from pathlib import Path

import pytest

from backend.src.voice_gateway.server_wake import WakeDetector
from .speech import Speech, wav_pcm


@pytest.mark.skipif(not os.getenv("VOICE_LAB_MODELS"), reason="requires local speech models")
def test_russian_wake_phrases():
    root = Path(os.environ["VOICE_LAB_MODELS"])
    speech = Speech(root)
    detector = WakeDetector(root / "vosk-model-small-ru-0.22")
    for phrase, expected in [
        ("Идея!", False), ("Затем.", False), ("Затеял.", False),
        ("Какая хорошая затея!", False), ("Привет, Затея!", True),
        ("Затея!", True), ("Эй, Затея!", True),
    ]:
        pcm = wav_pcm(speech.wav(phrase, 16000), 16000)
        pcm += bytes(48000 + (-len(pcm)) % 3200)
        hits = sum(detector.feed(pcm[i:i + 3200]) for i in range(0, len(pcm), 3200))
        assert hits == int(expected), phrase


@pytest.mark.skipif(not os.getenv("VOICE_LAB_MODELS"), reason="requires local speech models")
def test_address_with_noise_and_following_words():
    from array import array
    from random import Random

    root = Path(os.environ["VOICE_LAB_MODELS"])
    speech = Speech(root)
    detector = WakeDetector(root / "vosk-model-small-ru-0.22")
    rng = Random(55)
    for phrase, expected in [
        ("Затем я пошёл домой.", False), ("Это затея плохая.", False),
        ("Затея, как дела?", True), ("Слушай, Затея!", True),
        ("Привет, Затея, сколько времени?", True),
    ]:
        samples = array("h", wav_pcm(speech.wav(phrase, 16000), 16000))
        pcm = array("h", (s // 2 + rng.randint(-50, 50) for s in samples)).tobytes()
        pcm += bytes(48000 + (-len(pcm)) % 3200)
        hits = sum(detector.feed(pcm[i:i + 3200]) for i in range(0, len(pcm), 3200))
        assert hits == int(expected), phrase
