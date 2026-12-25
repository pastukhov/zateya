import json
from unittest.mock import Mock

import pytest

from .server_wake import WakeDetector

PCM = bytes(3200)


def detector():
    decoder = Mock()
    decoder.AcceptWaveform.return_value = False
    return WakeDetector(recognizer=decoder)


def partial(wake, text):
    wake.recognizer.PartialResult.return_value = json.dumps({"partial": text})
    return wake.feed(PCM)


def final(wake, text, confidence=1.):
    wake.recognizer.AcceptWaveform.return_value = True
    wake.recognizer.Result.return_value = json.dumps({
        "text": text, "result": [{"word": word, "conf": confidence} for word in text.split()]})
    return wake.feed(PCM)


@pytest.mark.parametrize("prefix", ["затея", "привет затея", "эй затея", "слушай затея"])
def test_stable_address_once_before_endpoint(prefix):
    wake = detector()
    assert not partial(wake, prefix)
    assert not partial(wake, prefix)
    assert partial(wake, prefix + " расскажи")
    assert not partial(wake, prefix + " расскажи мне")
    assert not final(wake, prefix + " расскажи мне")
    assert final(wake, prefix)


@pytest.mark.parametrize("text", ["затем", "это затея", "затеяла дело", "идея", "затеял"])
def test_revised_partial_and_background(text):
    wake = detector()
    assert not partial(wake, "затея")
    assert not any(partial(wake, text) for _ in range(4))
    assert not final(wake, text)
    assert wake.counts["unstable"] == 1


def test_final_checks_address_confidence_and_counters_only():
    wake = detector()
    assert not final(wake, "затея секрет", .4)
    assert final(wake, "эй затея секрет")
    assert wake.counts["weak"] == 1
    assert "секрет" not in repr(wake.counts)


def test_no_endpoint_bounds_state():
    wake = detector()
    for _ in range(150):
        assert not partial(wake, "")
    wake.recognizer.Reset.assert_called_once()
    assert wake.counts["reset"] == 1


def test_address_at_reset_boundary_gets_time_to_stabilize():
    wake = detector()
    for _ in range(149):
        assert not partial(wake, "шум")
    assert not partial(wake, "затея")
    assert not partial(wake, "затея")
    assert partial(wake, "затея")
