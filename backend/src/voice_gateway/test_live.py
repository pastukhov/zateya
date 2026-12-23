import asyncio
import base64

import pytest

from .live import live_bridge, Transcript, voice_cost, luna_cost
from .test_realtime_bridge import Device, Provider, Ledger


def test_usage():
    assert voice_cost(0) == 12500
    assert voice_cost(61) == 50834
    assert luna_cost({"input_tokens": 1000, "output_tokens": 100}) == 175
    assert luna_cost({}) is None


def test_overlapping_transcripts():
    text = Transcript()
    text.append("output", "Да", 100, 400)
    text.append("input", "Где", 0, 100)
    text.append("input", " сервер?", 130, 500)
    assert text.latest() == "Где сервер?"
    assert text.context() == [("input", "Где сервер?"), ("output", "Да")]


def test_simultaneous_pcm_and_final_usage(tmp_path):
    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        task = asyncio.create_task(live_bridge(d, p, ledger, tmp_path, key="fake"))
        start = await p.output.get()
        assert start["type"] == "session.start"
        assert start["session"]["model"] == "gpt-live-1.2"
        assert start["session"]["audio"]["output"]["voice"] == "shimmer"
        assert d.output.empty()
        await p.input.put({"type": "session.started"})
        assert await d.output.get() == "ready"
        pcm = b"\x00\x10" * 480
        await p.input.put({"type": "session.output_audio.delta",
                           "delta": base64.b64encode(pcm * 3).decode()})
        assert await d.output.get() == "speaking"
        assert await d.output.get() == pcm
        await d.input.put({"bytes": bytes(960)})
        assert (await p.output.get())["type"] == "session.input_audio.append"
        await p.input.put({"type": "session.usage.updated", "usage": {"seconds": 12}})
        await d.input.put({"text": "done"})
        assert (await p.output.get())["type"] == "session.close"
        assert not ledger.settled
        await p.input.put({"type": "session.closed", "usage": {"seconds": 18}})
        await task
        assert ledger.settled == [(1, 15000)]
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_incomplete_close_does_not_restart_or_bill_as_zero(tmp_path):
    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        await p.input.put({"type": "session.started"})
        await d.input.put({"text": "done"})
        original = p.recv

        async def receive():
            if p.input.empty():
                await asyncio.sleep(.01)
                raise ConnectionResetError
            return await original()

        p.recv = receive
        await live_bridge(d, p, ledger, tmp_path, key="fake")
        assert ledger.reserved == [50000] and not ledger.settled
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_no_budget_no_start(tmp_path):
    p, ledger = Provider(), Ledger()
    ledger.reserve = lambda amount: (None, "budget_exhausted")
    with pytest.raises(ValueError):
        asyncio.run(live_bridge(Device(), p, ledger, tmp_path, key="fake"))
    assert p.output.empty()


def test_stop_during_lookup(tmp_path, monkeypatch):
    from . import live

    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        waiting = asyncio.Event()
        stopped = asyncio.Event()

        async def lookup(*args):
            try:
                waiting.set()
                await asyncio.Future()
            finally:
                stopped.set()

        monkeypatch.setattr(live, "delegate", lookup)
        for event in [{"type": "session.started"},
                      {"type": "session.input_transcript.delta", "delta": "Где?", "start_ms": 1, "end_ms": 9},
                      {"type": "session.delegation.created", "delegation": {"id": "d"}}]:
            await p.input.put(event)
        task = asyncio.create_task(live_bridge(d, p, ledger, tmp_path, key="fake"))
        await waiting.wait()
        await d.input.put({"text": "done"})
        while (await p.output.get())["type"] != "session.close":
            pass
        await p.input.put({"type": "session.closed", "usage": {"seconds": 1}})
        await task
        assert stopped.is_set() and ledger.settled == [(1, 12500)]
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_all_spoken_profiles_match_live():
    from .live import SESSION
    from .tts import marin_profile, marin_speech
    assert SESSION["audio"]["output"]["voice"] == marin_speech.VOICE == "shimmer"
    for codec in ("pcm", "mp3"):
        assert marin_profile.profile(codec).voice == "shimmer"


def test_recover_short_delivery_delay_without_burst_or_permanent_lag():
    from .live import FrameClock
    clock = FrameClock()
    assert clock.advance(.98) == pytest.approx(1.0)
    now = 1.1
    for _ in range(10):
        following = clock.advance(now)
        assert following - now >= .00999
        now = following
    assert now == pytest.approx(1.2)
    assert clock.advance(now) == pytest.approx(1.22)
    # A long idle interval must not make a new sentence play at twice the rate.
    assert clock.advance(20.) == pytest.approx(20.02)
