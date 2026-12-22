import numpy as np

from voice_gateway.echo_filter import EchoFilter


def pcm(samples):
    return np.clip(samples, -32768, 32767).astype("<i2").tobytes()


def synthetic_speech(seed, samples=4800):
    """Deterministic voiced harmonics with changing pitch, amplitude and noise."""
    rng = np.random.default_rng(seed)
    t = np.arange(samples) / 24000
    frequency = rng.uniform(100, 220) + 35 * np.sin(2 * np.pi * 7 * t)
    phase = 2 * np.pi * np.cumsum(frequency) / 24000
    amplitude = 0.6 + 0.4 * np.sin(2 * np.pi * 5 * t + rng.uniform(0, 6))
    return amplitude * (
        6000 * np.sin(phase)
        + 3000 * np.sin(2 * phase)
        + 1500 * np.sin(3 * phase)
        + 500 * rng.normal(size=samples)
    )


def feed(echo_filter, signal):
    for start in range(0, len(signal), EchoFilter.SAMPLES):
        echo_filter.reference(pcm(signal[start:start + EchoFilter.SAMPLES]))


def test_echo_across_reference_frame_boundary():
    echo_filter = EchoFilter()
    signal = synthetic_speech(42)
    feed(echo_filter, signal)
    # A non-frame-aligned delay must match across two output frames.
    microphone = pcm(-0.45 * signal[1973:2453] + 20)
    assert echo_filter.filter(microphone) == bytes(960)
    assert echo_filter.suppressed == 1


def test_unrelated_speech_is_preserved():
    echo_filter = EchoFilter()
    feed(echo_filter, synthetic_speech(42))
    microphone = pcm(synthetic_speech(9, 480))
    assert echo_filter.filter(microphone) == microphone
    assert echo_filter.suppressed == 0


def test_double_talk_preserves_independent_voice_even_under_loud_echo():
    echo_filter = EchoFilter()
    signal = synthetic_speech(42)
    feed(echo_filter, signal)
    voice = 0.12 * synthetic_speech(9, 480)
    microphone = pcm(0.9 * signal[1973:2453] + voice)
    filtered = np.frombuffer(echo_filter.filter(microphone), dtype="<i2")
    # The independent voice should retain most of its energy and shape.
    assert np.corrcoef(voice, filtered)[0, 1] > 0.9
    assert np.linalg.norm(filtered) > 0.8 * np.linalg.norm(voice)
    assert echo_filter.suppressed == 1


def test_echo_with_noise_removes_echo_but_keeps_noise():
    echo_filter = EchoFilter()
    signal = synthetic_speech(42)
    feed(echo_filter, signal)
    noise = np.random.default_rng(99).normal(0, 180, 480)
    microphone = pcm(0.45 * signal[1973:2453] + noise)
    filtered = np.frombuffer(echo_filter.filter(microphone), dtype="<i2")
    assert np.corrcoef(noise, filtered)[0, 1] > 0.9
    assert np.linalg.norm(filtered) > 0.8 * np.linalg.norm(noise)
    assert np.linalg.norm(filtered) < 0.3 * np.linalg.norm(
        np.frombuffer(microphone, dtype="<i2").astype(np.float32)
    )
    assert echo_filter.suppressed == 1


def test_silence_quiet_and_constant_frames_do_not_count_as_echo():
    echo_filter = EchoFilter()
    silence = bytes(960)
    constant = pcm(np.full(480, 2000))
    quiet = pcm(0.001 * synthetic_speech(8, 480))
    for microphone in (silence, constant, quiet):
        echo_filter.reference(microphone)
        assert echo_filter.filter(microphone) == microphone
    assert echo_filter.suppressed == 0


def test_history_expiry_and_limit(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("voice_gateway.echo_filter.time.monotonic", lambda: now[0])
    echo_filter = EchoFilter()
    signal = synthetic_speech(42, 480 * 31)
    feed(echo_filter, signal)
    assert len(echo_filter._history) == 30
    oldest = pcm(signal[:480])
    assert echo_filter.filter(oldest) == oldest

    newest = pcm(signal[-480:])
    assert echo_filter.filter(newest) == bytes(960)
    now[0] += 1.01
    assert echo_filter.filter(newest) == newest
    assert echo_filter.suppressed == 1
