"""Run with VOICE_LAB_MODELS set, using python -m backend.voice_lab.compare_wake."""
import io
import json
import os
from pathlib import Path
import wave

import numpy as np

from backend.src.voice_gateway.server_wake import WakeDetector
from .keyword import Keyword, metrics
from .speech import Speech, convert, wav_pcm


def main():
    from piper import SynthesisConfig

    root = Path(os.environ["VOICE_LAB_MODELS"])
    speech = Speech(root)
    rng = np.random.default_rng(56)

    def render(text, speed):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as stream:
            speech.voice.synthesize_wav(text, stream, SynthesisConfig(
                length_scale=speed, noise_scale=0., noise_w_scale=0.))
        rate = speech.voice.config.sample_rate
        return wav_pcm(convert(wav_pcm(buf.getvalue(), rate), rate, 16000), 16000)

    model = Keyword([render("Затея.", speed) for speed in (.8, 1., 1.2)],
                    [render(t, 1.) for t in ("Затем", "Затеял", "Идея", "Затеяла", "Задея")])
    variants = [
        (True, ["Затея!", "Привет, Затея!", "Эй, Затея!", "Затея, как дела?",
                "Слушай, Затея!", "Затея расскажи про докер"]),
        (False, ["Затем я пошёл домой.", "Хорошая затея.", "Что за идея?",
                 "Затеяла дело.", "Затеял ремонт.", "Алиса, скажи время.",
                 "Это плохая затея.", "За те годы.", "Сколько времени?", "Привет!"])]
    results = {"keyword": [], "vosk": []}
    for target, phrases in variants:
        for text in phrases:
            for speed in (.91, 1.09):
                clean = render(text, speed)
                for noise in (0, 80):
                    samples = np.frombuffer(clean, "<i2").astype(float) * .5
                    samples += rng.normal(0, noise, len(samples))
                    pcm = samples.clip(-32768, 32767).astype("<i2").tobytes()
                    pcm += bytes(48000 + (-len(pcm)) % 3200)
                    model.window = bytes(25600)
                    for name, detector in (("keyword", model),
                                           ("vosk", WakeDetector(root / "vosk-model-small-ru-0.22"))):
                        hit = next((i // 32 + 100 for i in range(0, len(pcm), 3200)
                                    if detector.feed(pcm[i:i+3200])), None)
                        results[name].append((target, hit))
    print(json.dumps({k: metrics(v) for k, v in results.items()}, indent=2))


if __name__ == "__main__":
    main()
