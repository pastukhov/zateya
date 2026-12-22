import asyncio
from pathlib import Path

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
    assert report['spent_micro_usd'] == 0


def test_live_requires_existing_shared_budget(tmp_path):
    with pytest.raises(ValueError, match='shared budget'):
        asyncio.run(run_realtime(b'\x00\x00' * 4800, live=True, api_key='dummy',
                                 ledger_path=tmp_path / 'semantic.sqlite', synthetic_pcm=True))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('bad', [b'', b'a', b'\0' * 100])
def test_bad_pcm(bad):
    with pytest.raises(ValueError, match='PCM'):
        asyncio.run(run_realtime(bad))


def test_exhausted_budget_prevents_connection(tmp_path):
    import sqlite3
    from backend.src.voice_gateway.knowledge.audit_budget import Budget
    ledger = tmp_path / "semantic.sqlite"
    with Budget(tmp_path / "vault", ledger, 100_000_000, None) as budget:
        budget.reserve(100_000_000)
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE audit_imports (source TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO audit_imports VALUES (?)", [("17419889297",), ("17420819763",)])
    with pytest.raises(ValueError, match="budget_exhausted"):
        asyncio.run(run_realtime(bytes(4800), live=True, api_key="fixture",
                                 ledger_path=ledger, synthetic_pcm=True))


def test_zero_usage_after_audio_is_not_a_free_turn():
    from .realtime import _upper_cost
    valid = dict(input_tokens=2, output_tokens=3, total_tokens=5)
    assert _upper_cost([valid, valid]) == 512
    for invalid in [None, dict(input_tokens=0, output_tokens=0, total_tokens=0),
                    dict(input_tokens=1, output_tokens=0, total_tokens=1)]:
        with pytest.raises(ValueError):
            _upper_cost([valid, invalid])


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
    assert report["spent_micro_usd"] == 0
    evidence = report["retrieval"]
    assert evidence["citation_verified"]
    assert any(item["path"] == "Встреча.md" and item["quote"] == "Решили провести встречу в пятницу."
               for item in evidence["citations"])


def test_live_cannot_enable_synthetic_retrieval():
    with pytest.raises(ValueError, match="only in the emulator"):
        asyncio.run(run_realtime(bytes(9600), live=True, retrieval=True))
