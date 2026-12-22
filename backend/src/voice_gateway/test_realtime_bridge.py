import asyncio
import base64
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from .realtime_bridge import RESERVATION, bridge, response_cost


class Device:
    def __init__(self):
        self.input = asyncio.Queue()
        self.output = asyncio.Queue()

    async def receive(self):
        return await self.input.get()

    async def send_text(self, text):
        await self.output.put(text)

    async def send_bytes(self, pcm):
        await self.output.put(pcm)


class Provider:
    def __init__(self):
        self.input = asyncio.Queue()
        self.output = asyncio.Queue()

    async def recv(self):
        return json.dumps(await self.input.get())

    async def send(self, raw):
        await self.output.put(json.loads(raw))


class Ledger:
    def __init__(self):
        self.reserved = []
        self.settled = []

    def expired(self):
        return False

    def reserve(self, amount):
        self.reserved.append(amount)
        return len(self.reserved), None

    def settle(self, reservation, actual):
        self.settled.append((reservation, actual))


def test_duplex_and_interruption(tmp_path):
    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        update = await provider.output.get()
        assert update["type"] == "session.update"
        instructions = update["session"]["instructions"]
        assert "естественной русской интонацией и правильными ударениями" in instructions
        assert "названия по-русски, без английского акцента" in instructions
        assert "используй search_vault" in instructions
        assert "У тебя нет возможности изменять заметки." in instructions
        assert update["session"]["audio"]["output"]["voice"] == "marin"
        assert "низким женским голосом" in instructions
        assert update["session"]["audio"]["input"]["turn_detection"]["create_response"] is False
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await device.input.put({"type": "websocket.receive", "bytes": b"\0" * 960})
        assert (await provider.output.get())["audio"] == base64.b64encode(b"\0" * 960).decode()
        await provider.input.put({"type": "input_audio_buffer.committed"})
        assert (await provider.output.get())["type"] == "response.create"
        assert ledger.reserved == [RESERVATION]
        await provider.input.put({"type": "response.created", "response": {"id": "r"}})
        await provider.input.put({"type": "response.output_audio.delta", "response_id": "r",
                                  "item_id": "i", "content_index": 0, "delta": base64.b64encode(b"\0" * 1920).decode()})
        assert await device.output.get() == "speaking"
        assert await device.output.get() == b"\0" * 960
        await provider.input.put({"type": "input_audio_buffer.speech_started"})
        assert await device.output.get() == "clear"
        await device.input.put({"type": "websocket.receive", "text": "played:10"})
        assert await provider.output.get() == {"type": "conversation.item.truncate", "item_id": "i",
                                              "content_index": 0, "audio_end_ms": 10}
        assert await device.output.get() == "listening"
        await provider.input.put({"type": "response.done", "response": {"id": "r", "status": "cancelled",
                                  "usage": {"input_tokens": 10, "output_tokens": 2}}})
        assert await device.output.get() == "listening"
        assert ledger.settled == [(1, 448)]
        await device.input.put({"type": "websocket.disconnect"})
        with pytest.raises(WebSocketDisconnect):
            await running

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": -1, "output_tokens": 20}])
def test_missing_usage_retains_full_reservation(usage):
    assert response_cost(usage) == RESERVATION


def test_audio_framing_and_clear_after_response_done(tmp_path):
    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "r"}})
        for size in (500, 1000):
            await provider.input.put({
                "type": "response.output_audio.delta", "response_id": "r", "item_id": "i",
                "content_index": 0, "delta": base64.b64encode(b"a" * size).decode(),
            })
        await provider.input.put({"type": "response.done", "response": {
            "id": "r", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 2},
        }})
        assert await device.output.get() == "speaking"
        assert await device.output.get() == b"a" * 960
        first = asyncio.get_running_loop().time()
        assert await device.output.get() == b"a" * 540 + b"\0" * 420
        assert asyncio.get_running_loop().time() - first >= 0.015
        assert await device.output.get() == "listening"
        assert ledger.settled == [(1, 448)]
        await provider.input.put({"type": "input_audio_buffer.speech_started"})
        assert await device.output.get() == "clear"
        await device.input.put({"type": "websocket.receive", "text": "played:20"})
        assert await provider.output.get() == {"type": "conversation.item.truncate", "item_id": "i",
                                               "content_index": 0, "audio_end_ms": 20}
        assert await device.output.get() == "listening"
        await device.input.put({"type": "websocket.disconnect"})
        with pytest.raises(WebSocketDisconnect):
            await running

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_read_only_tool_and_budget_boundary(tmp_path):
    (tmp_path / 'meeting.md').write_text('# Встреча\nУтвердили пятницу.')
    (tmp_path / 'private.md').write_text('---\nprivate: true\n---\n# Встреча\nНе передавать.')

    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == 'ready'
        await provider.input.put({"type": "input_audio_buffer.committed"})
        assert (await provider.output.get())['type'] == 'response.create'
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": "Когда встреча?"})}],
        }})
        item = (await provider.output.get())['item']
        assert item['call_id'] == 'id'
        data = json.loads(item['output'])
        assert [p['path'] for p in data['retrieved_pages']] == ['meeting.md']
        assert 'Утвердили пятницу' in item['output']
        assert (await provider.output.get())['response']['tool_choice'] == 'none'
        assert ledger.reserved == [RESERVATION, RESERVATION]
        await provider.input.put({"type": "response.created", "response": {"id": "spoken"}})
        await device.input.put({"type": "websocket.disconnect"})
        assert (await provider.output.get())['type'] == 'response.cancel'
        await provider.input.put({"type": "response.done", "response": {
            "id": "spoken", "status": "cancelled", "usage": {"input_tokens": 11, "output_tokens": 5},
        }})
        with pytest.raises(WebSocketDisconnect):
            await running
        assert ledger.settled == [(1, 576), (2, 672)]

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_audio_clock_absorbs_send_latency_and_does_not_burst(tmp_path, monkeypatch, caplog):
    import logging

    class TimedDevice(Device):
        def __init__(self):
            super().__init__()
            self.starts = []
            self.finishes = []

        async def send_bytes(self, pcm):
            clock = asyncio.get_running_loop().time
            self.starts.append(clock())
            await asyncio.sleep(0.060 if len(self.starts) == 13 else 0.012)
            self.finishes.append(clock())
            await super().send_bytes(pcm)

    async def scenario():
        device, provider, ledger = TimedDevice(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "r"}})
        await provider.input.put({
            "type": "response.output_audio.delta", "response_id": "r", "item_id": "i",
            "content_index": 0, "delta": base64.b64encode(bytes(15 * 960)).decode(),
        })
        await provider.input.put({"type": "response.done", "response": {
            "id": "r", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 10},
        }})
        assert await device.output.get() == "speaking"
        for _ in range(15):
            assert await device.output.get() == bytes(960)
        assert await device.output.get() == "listening"

        # A regular 12 ms transport send is included in the 20 ms period.
        normal_mean = (device.starts[11] - device.starts[0]) / 11
        assert 0.018 <= normal_mean < 0.028
        assert device.starts[13] - device.finishes[12] >= 0.015
        assert all(b - a >= 0.015 for a, b in zip(device.starts, device.starts[1:]))

        await provider.input.put({"type": "input_audio_buffer.speech_started"})
        assert await device.output.get() == "clear"
        await device.input.put({"type": "websocket.receive", "text": "played:300"})
        assert (await provider.output.get())["type"] == "conversation.item.truncate"
        assert await device.output.get() == "listening"
        await device.input.put({"type": "websocket.disconnect"})
        with pytest.raises(WebSocketDisconnect):
            await running

    logger = logging.getLogger("uvicorn.error.realtime")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    with caplog.at_level("INFO", logger=logger.name):
        asyncio.run(asyncio.wait_for(scenario(), 3))
    assert "speech_started_during_playback=1" in caplog.text
