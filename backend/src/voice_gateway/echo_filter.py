"""Remove confidently matched delayed speaker audio from microphone frames."""

from collections import deque
import time

import numpy as np


class EchoFilter:
    """Session-local acoustic echo filter for 20 ms, 24 kHz mono PCM16 frames."""

    SAMPLES = 480
    FRAME_BYTES = SAMPLES * 2
    HISTORY_FRAMES = 30  # 600 ms
    MAX_AGE_SECONDS = 1.0

    # Compare AC energy, so silence and DC offset cannot produce a match.
    MIN_RMS = 60.0 / 32768
    MIN_CORRELATION = 0.65
    SILENCE_CORRELATION = 0.98
    MIN_DETAIL_CORRELATION = 0.35
    # Silence only when the residual has negligible AC energy.
    MAX_RESIDUAL_RMS = 80.0 / 32768

    def __init__(self) -> None:
        self._history: deque[tuple[float, np.ndarray]] = deque(
            maxlen=self.HISTORY_FRAMES
        )
        self.suppressed = 0

    def _expire(self, now: float) -> None:
        while self._history and now - self._history[0][0] > self.MAX_AGE_SECONDS:
            self._history.popleft()

    @staticmethod
    def _samples(pcm: bytes) -> np.ndarray:
        return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0

    def reference(self, pcm: bytes) -> None:
        """Retain a frame successfully sent for speaker playback."""
        now = time.monotonic()
        self._expire(now)
        if len(pcm) == self.FRAME_BYTES:
            self._history.append((now, self._samples(pcm)))

    def filter(self, pcm: bytes) -> bytes:
        """Remove matched echo, with silence for a negligible residual."""
        self._expire(time.monotonic())
        if len(pcm) != self.FRAME_BYTES or not self._history:
            return pcm

        mic = self._samples(pcm)
        mic_mean = mic.mean()
        mic -= mic_mean
        mic_energy = float(np.dot(mic, mic))
        minimum_energy = self.SAMPLES * self.MIN_RMS**2
        if mic_energy < minimum_energy:
            return pcm

        reference = np.concatenate([frame for _, frame in self._history])

        # Center each candidate window without allocating the matrix of all
        # overlapping windows. Prefix sums in float64 preserve local variance.
        sums = np.concatenate(([0.0], np.cumsum(reference, dtype=np.float64)))
        squares = np.concatenate(
            ([0.0], np.cumsum(reference * reference, dtype=np.float64))
        )
        window_sums = sums[self.SAMPLES:] - sums[:-self.SAMPLES]
        window_energy = (
            squares[self.SAMPLES:] - squares[:-self.SAMPLES]
            - window_sums**2 / self.SAMPLES
        )
        valid = window_energy >= minimum_energy
        if not np.any(valid):
            return pcm

        # The centered microphone is orthogonal to the mean of every
        # candidate, so correlating the raw reference gives the numerator.
        correlation = np.correlate(reference, mic, mode="valid")
        scores = np.zeros_like(correlation)
        scores[valid] = np.abs(correlation[valid]) / np.sqrt(
            mic_energy * window_energy[valid]
        )
        best = int(np.argmax(scores))
        if scores[best] < self.MIN_CORRELATION:
            return pcm

        # Fit a signed gain and remove only the component explained by the
        # reference. Preserve independent speech and acoustic residual.
        match = reference[best:best + self.SAMPLES].copy()
        match -= match.mean()
        # Voiced speech can have a similar pitch without being the same
        # utterance. Check sample-to-sample detail at the selected delay as
        # well, before subtracting independent speech with similar harmonics.
        mic_detail = np.diff(mic)
        reference_detail = np.diff(match)
        detail_energy = float(np.dot(mic_detail, mic_detail) * np.dot(
            reference_detail, reference_detail
        ))
        if detail_energy <= 0:
            return pcm
        detail_correlation = float(np.dot(mic_detail, reference_detail)) / np.sqrt(
            detail_energy
        )
        gain = float(np.dot(mic, match) / np.dot(match, match))
        if np.sign(gain) * detail_correlation < self.MIN_DETAIL_CORRELATION:
            return pcm
        residual = mic - gain * match
        self.suppressed += 1
        if (
            scores[best] >= self.SILENCE_CORRELATION
            and np.sqrt(np.mean(residual * residual)) <= self.MAX_RESIDUAL_RMS
        ):
            return bytes(self.FRAME_BYTES)

        return np.clip(
            np.rint((residual + mic_mean) * 32768.0), -32768, 32767
        ).astype("<i2").tobytes()
