import numpy as np
import pytest

from .keyword import Keyword, metrics


def test_binary_template_classifier_and_frame_boundary():
    samples = np.arange(9600)
    def tone(freq):
        return (9000 * np.sin(samples * freq)).astype("<i2").tobytes()
    model = Keyword([tone(.19)], [tone(.95)])
    assert model.feed(tone(.19)[-3200:]) is False
    assert any(model.feed(bytes(3200)) for _ in range(6)) is False
    for _ in range(6):
        assert not model.feed(tone(.95)[:3200])
    assert any(model.feed(tone(.19)[i:i+3200]) for i in range(0, 19200, 3200))
    with pytest.raises(ValueError):
        model.feed(b"bad")


def test_metrics_treat_zero_as_hit_and_include_misses():
    assert metrics([(True, 0), (False, 100), (True, None), (False, None)]) == {
        "hits": 1, "misses": 1, "false": 1, "correct_rejections": 1, "median_ms": 0}
