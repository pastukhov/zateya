import asyncio

import pytest

from .realtime import run_realtime


def test_realtime_duplex():
    pytest.importorskip('websockets')
    pcm = b'\x11\x00' * 4800
    report = asyncio.run(run_realtime(pcm))
    assert report['mode'] == 'emulator'
    assert report['interrupted'] and report['duplex']
    assert report['input_bytes'] == len(pcm) * 2
    assert report['output_bytes'] > 0
    assert report['completed_responses'] == 1
    assert "spent_micro_usd" not in report


def test_live_requires_explicit_synthetic_pcm():
    with pytest.raises(ValueError, match='synthetic PCM'):
        asyncio.run(run_realtime(bytes(9600), live=True, api_key='fixture'))


@pytest.mark.parametrize('bad', [b'', b'a', b'\0' * 100])
def test_bad_pcm(bad):
    with pytest.raises(ValueError, match='PCM'):
        asyncio.run(run_realtime(bad))


def test_incomplete_usage_preserves_known_tokens():
    from .realtime import _usage_summary
    valid = dict(input_tokens=2, output_tokens=3, total_tokens=5)
    assert _usage_summary([valid, None]) == dict(input_tokens=2, output_tokens=3, unknown_usage_requests=1)


def test_no_success_when_second_response_is_silent(monkeypatch):
    pytest.importorskip("websockets")
    from .realtime import Emulator
    original = Emulator._respond

    async def silent_second(self, pcm):
        await original(self, pcm if self.turn == 1 else b"")

    monkeypatch.setattr(Emulator, "_respond", silent_second)
    from websockets.exceptions import ConnectionClosedError
    with pytest.raises((ConnectionClosedError, RuntimeError)):
        asyncio.run(run_realtime(bytes(4800)))


def test_duplex_with_synthetic_decision():
    pytest.importorskip("websockets")
    report = asyncio.run(run_realtime(bytes(9600), retrieval=True))
    assert report["interrupted"] and report["duplex"]
    assert report["completed_responses"] == 1
    assert "spent_micro_usd" not in report
    evidence = report["retrieval"]
    assert evidence["citation_verified"]
    assert any(item["path"] == "Встреча.md" and item["quote"] == "Решили провести встречу в пятницу."
               for item in evidence["citations"])


def test_live_cannot_enable_synthetic_retrieval():
    with pytest.raises(ValueError, match="only in the emulator"):
        asyncio.run(run_realtime(bytes(9600), live=True, retrieval=True))
