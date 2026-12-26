"""Offline discriminative template model for the Russian keyword. No audio files."""
from statistics import median

import numpy as np


def features(x):
    # 20 ms frames, 16 spectral bands. Remove the noise floor and normalize gain.
    spectrum = np.fft.rfft(x.reshape(-1, 320) * np.hanning(320), axis=1)
    bands = np.abs(spectrum[:, 1:]).reshape(-1, 16, 10).mean(axis=2)
    peak = bands.max()
    if peak < 200:
        return np.zeros_like(bands)
    return np.log1p(np.maximum(bands / peak - .012, 0) * 100)


def unit(x):
    return x / max(float(np.linalg.norm(x)), 1e-8)


def templates(pcm):
    x = np.frombuffer(pcm, "<i2")
    f = features(x[:len(x) // 320 * 320])
    end = np.flatnonzero(f.max(axis=1) > 1)[-1] + 1
    for extra in range(5):
        yield unit(np.pad(f[:end], ((40, extra), (0, 0)))[-40:].ravel())


class Keyword:
    def __init__(self, positives, negatives):
        self.positive = np.stack([t for clip in positives for t in templates(clip)])
        self.negative = np.stack([t for clip in negatives for t in templates(clip)])
        self.window = bytes(25600)

    def feed(self, pcm):
        if len(pcm) != 3200:
            raise ValueError("Expected 100 ms of 16 kHz PCM16")
        self.window = self.window[len(pcm):] + pcm
        query = unit(features(np.frombuffer(self.window, "<i2")).ravel())
        score = (self.positive @ query).max()
        return bool(score >= .72 and score > (self.negative @ query).max() + .04)


def metrics(rows):
    hits = [t for target, t in rows if target and t is not None]
    return dict(hits=len(hits), misses=sum(a and b is None for a, b in rows),
                false=sum(not a and b is not None for a, b in rows),
                correct_rejections=sum(not a and b is None for a, b in rows),
                median_ms=median(hits) if hits else None)
