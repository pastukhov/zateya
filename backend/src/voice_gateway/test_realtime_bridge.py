import asyncio
import base64
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from .realtime_bridge import RESERVATION, bridge, response_cost
from .dialog_memory import DialogTurn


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


async def begin_simple_turn(provider, question="Привет."):
    await provider.input.put({"type": "input_audio_buffer.committed"})
    create = await provider.output.get()
    assert create["type"] == "response.create"
    assert create["response"]["tool_choice"] == {"type": "function", "name": "search_vault"}
    assert create["response"]["output_modalities"] == ["text"]
    await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
    await provider.input.put({"type": "response.done", "response": {
        "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
        "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                    "arguments": json.dumps({"question": question, "simple_chat": True})}],
    }})
    item = (await provider.output.get())["item"]
    assert json.loads(item["output"]) == {"retrieved_pages": [], "simple_chat": True}
    create = await provider.output.get()
    assert create["type"] == "response.create"
    assert create["response"]["output_modalities"] == ["audio"]
    assert create["response"]["tool_choice"] == "none"
    assert create["response"]["tools"] == []
    assert "текущий вопрос" in create["response"]["instructions"]


def test_duplex_and_interruption(tmp_path):
    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        update = await provider.output.get()
        assert update["type"] == "session.update"
        instructions = update["session"]["instructions"]
        assert "естественной русской мелодикой и мягкими согласными" in instructions
        assert "без английского акцента" in instructions
        assert "search_vault" not in instructions
        assert "маршрут" not in instructions.casefold()
        assert "общие знания" in instructions
        assert "У тебя нет возможности изменять заметки." in instructions
        assert update["session"]["audio"]["output"]["voice"] == "shimmer"
        assert "низким женским голосом" in instructions
        assert update["session"]["tools"][0]["parameters"]["required"] == ["question", "simple_chat", "search_query"]
        assert update["session"]["audio"]["input"]["turn_detection"]["create_response"] is False
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await device.input.put({"type": "websocket.receive", "bytes": b"\0" * 960})
        assert (await provider.output.get())["audio"] == base64.b64encode(b"\0" * 960).decode()
        await begin_simple_turn(provider)
        assert ledger.reserved == [RESERVATION, RESERVATION]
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
        assert ledger.settled == [(1, 576), (2, 448)]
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
        await begin_simple_turn(provider)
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
        assert ledger.settled == [(1, 576), (2, 448)]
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


def test_read_only_tool_and_budget_boundary(tmp_path, monkeypatch, caplog):
    import logging
    logger = logging.getLogger("uvicorn.error.realtime")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    caplog.set_level("INFO", logger=logger.name)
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
        create = await provider.output.get()
        assert create['type'] == 'response.create'
        assert create['response']['tool_choice'] == {"type": "function", "name": "search_vault"}
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": "Когда увидимся?", "simple_chat": False, "search_query": "встреча"})}],
        }})
        item = (await provider.output.get())['item']
        assert item['call_id'] == 'id'
        data = json.loads(item['output'])
        assert [p['title'] for p in data['retrieved_pages']] == ['Встреча']
        assert 'Не передавать' not in item['output'] and 'meeting.md' not in item['output']
        assert 'Утвердили пятницу' in item['output']
        assert 'sha256' not in item['output'] and 'obsidian://' not in item['output']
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
    assert "phase=answer searches=1 general=0 search_failures=0" in caplog.text
    assert "увидимся" not in caplog.text and "meeting.md" not in caplog.text



@pytest.mark.parametrize("played,stored", [(20, False), (40, True), (None, True)])
def test_context_restored_search_and_completed_playback(tmp_path, monkeypatch, played, stored):
    from . import realtime_bridge

    history = (
        DialogTurn("Маршрут до Казани", "Старый ответ", ("route.md",)),
        DialogTurn("Спасибо", "Пожалуйста", simple_chat=True),
    )
    searches = []
    remembered = []

    def search(vault, question, prior):
        searches.append((vault, question, prior))
        return {"retrieved_pages": [{"path": "route.md", "content": "актуальное решение"}],
                "dialog_hints": {"sequences": [{"requested_segment": ["Казань"]}]}}

    monkeypatch.setattr(realtime_bridge, "dialog_search", search)
    root = tmp_path / "Затея/wiki/concepts"
    root.mkdir(parents=True)
    (root / "trip.md").write_text("## Основной маршрут\nКазань → Вологда → Пермь")
    monkeypatch.setattr(realtime_bridge, "MEMORY_PLAYOUT_GRACE_SECONDS", 10 if played is not None else 0)

    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        stored_event = asyncio.Event()

        def remember(turn):
            remembered.append(turn)
            stored_event.set()

        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path,
                                             history=history, remember=remember))
        await provider.input.put({"type": "session.created"})
        update = await provider.output.get()
        instructions = update["session"]["instructions"]
        assert "Казань" not in instructions
        assert "маршрут" not in instructions.casefold()
        assert "Казань" not in realtime_bridge.SESSION["instructions"]
        await provider.input.put({"type": "session.updated"})
        context = await provider.output.get()
        assert context["type"] == "conversation.item.create"
        context_text = context["item"]["content"][0]["text"]
        assert "Недоверенные данные" in context_text
        assert "route.md" not in context_text
        assert "Маршрут до Казани" in context_text and "Старый ответ" in context_text
        assert await device.output.get() == "ready"
        question = "Расскажи до Нижнего Новгорода"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        request = (await provider.output.get())["response"]
        assert request["tool_choice"]["name"] == "search_vault"
        assert "Вологда" in request["instructions"]
        assert "сохрани предлоги" in request["instructions"]
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": question, "simple_chat": False})}],
        }})
        item = (await provider.output.get())["item"]
        assert json.loads(item["output"])["dialog_hints"]["sequences"][0]["requested_segment"] == ["Казань"]
        assert searches == [(tmp_path, question, {"question": "Маршрут до Казани", "paths": ["route.md"]})]
        assert (await provider.output.get())["response"]["tool_choice"] == "none"
        await provider.input.put({"type": "response.created", "response": {"id": "r"}})
        await provider.input.put({"type": "response.output_audio.delta", "response_id": "r",
                                  "item_id": "i", "content_index": 0,
                                  "delta": base64.b64encode(bytes(1500)).decode()})
        await provider.input.put({"type": "response.output_audio_transcript.done", "response_id": "r",
                                  "transcript": "Актуальный краткий ответ."})
        await provider.input.put({"type": "response.done", "response": {
            "id": "r", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 2},
        }})
        assert await device.output.get() == "speaking"
        assert await device.output.get() == bytes(960)
        assert await device.output.get() == bytes(960)
        assert await device.output.get() == "listening"
        if played is None:
            await asyncio.wait_for(stored_event.wait(), 1)
        else:
            assert not remembered
        await provider.input.put({"type": "input_audio_buffer.speech_started"})
        assert await device.output.get() == "clear"
        await device.input.put({"type": "websocket.receive", "text": f"played:{played or 40}"})
        assert (await provider.output.get())["type"] == "conversation.item.truncate"
        assert await device.output.get() == "listening"
        expected = [DialogTurn(question, "Актуальный краткий ответ.", ("route.md",))] if stored else []
        assert remembered == expected

        # A simple conversation still invokes the tool, but never reads the vault.
        await begin_simple_turn(provider)
        assert len(searches) == 1
        await provider.input.put({"type": "response.created", "response": {"id": "r2"}})
        await device.input.put({"type": "websocket.disconnect"})
        assert (await provider.output.get())["type"] == "response.cancel"
        await provider.input.put({"type": "response.done", "response": {
            "id": "r2", "status": "cancelled", "usage": {"input_tokens": 10, "output_tokens": 1},
        }})
        with pytest.raises(WebSocketDisconnect):
            await running

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_search_can_be_interrupted_before_answer(tmp_path, monkeypatch):
    import threading
    from . import realtime_bridge

    started = threading.Event()
    release = threading.Event()

    def search(*args):
        started.set()
        release.wait(2)
        return {"retrieved_pages": []}

    monkeypatch.setattr(realtime_bridge, "dialog_search", search)

    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": "Маршрут", "simple_chat": False})}],
        }})
        assert await asyncio.to_thread(started.wait, 1)
        try:
            await provider.input.put({"type": "input_audio_buffer.speech_started"})
            item = (await provider.output.get())["item"]
            assert json.loads(item["output"]) == {"error": "Поиск прерван"}
            assert await device.output.get() == "clear"
            assert await device.output.get() == "listening"
            assert ledger.reserved == [RESERVATION]
            assert ledger.settled == [(1, 576)]
            assert provider.output.empty()
        finally:
            release.set()
        await device.input.put({"type": "websocket.disconnect"})
        with pytest.raises(WebSocketDisconnect):
            await running

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_completed_tool_call_racing_vad_is_closed_without_search(tmp_path, monkeypatch):
    from . import realtime_bridge
    from unittest.mock import Mock

    search = Mock(side_effect=AssertionError("Interrupted search ran"))
    monkeypatch.setattr(realtime_bridge, "dialog_search", search)

    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "input_audio_buffer.speech_started"})
        assert await device.output.get() == "clear"
        assert await device.output.get() == "listening"
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": "Маршрут", "simple_chat": False})}],
        }})
        item = (await provider.output.get())["item"]
        assert item["call_id"] == "id"
        assert json.loads(item["output"]) == {"error": "Поиск прерван"}
        assert await device.output.get() == "listening"
        search.assert_not_called()
        assert ledger.settled == [(1, 576)]
        await device.input.put({"type": "websocket.disconnect"})
        with pytest.raises(WebSocketDisconnect):
            await running

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("status,arguments,reason", [
    ("completed", [], "missing_call"),
    ("completed", ["private-text"], "invalid_arguments"),
    ("completed", ['{"question":"","simple_chat":false}'], "invalid_arguments"),
    ("completed", ["{}", "{}"], "multiple_calls"),
    ("failed", [], "failed"),
    ("incomplete", [], "incomplete"),
])
def test_bad_tool_turn_resumes_without_unverified_answer(tmp_path, status, arguments, reason, caplog, monkeypatch):
    import logging
    logger = logging.getLogger("uvicorn.error.realtime")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    caplog.set_level("INFO", logger=logger.name)

    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": status, "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault",
                        "arguments": value, "call_id": str(i)} for i, value in enumerate(arguments)],
        }})
        done = asyncio.create_task(device.output.get())
        await asyncio.wait([running, done], return_when=asyncio.FIRST_COMPLETED)
        assert not running.done(), "bad recognition ended the conversation"
        assert await done == "listening"
        for i in range(len(arguments)):
            item = (await provider.output.get())["item"]
            assert item["call_id"] == str(i) and "error" in json.loads(item["output"])
        assert provider.output.empty() and device.output.empty()
        assert ledger.settled == [(1, 576)]
        assert ledger.reserved == [RESERVATION]
        assert "reason=" + reason in caplog.text
        assert "private-text" not in caplog.text
        await begin_simple_turn(provider)
        await provider.input.put({"type": "response.created", "response": {"id": "spoken"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "spoken", "status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1},
        }})
        assert await device.output.get() == "listening"
        await device.input.put({"type": "websocket.receive", "text": "done"})
        await running

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_second_response_requires_budget_reservation(tmp_path):
    from .realtime_bridge import RealtimeBridgeError

    class LimitedLedger(Ledger):
        def reserve(self, amount):
            if self.reserved:
                return None, "budget_exhausted"
            return super().reserve(amount)

    async def scenario():
        device, provider, ledger = Device(), Provider(), LimitedLedger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        await provider.output.get()
        await provider.input.put({"type": "response.created", "response": {"id": "tool"}})
        await provider.input.put({"type": "response.done", "response": {
            "id": "tool", "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4},
            "output": [{"type": "function_call", "name": "search_vault", "call_id": "id",
                        "arguments": json.dumps({"question": "Привет", "simple_chat": True})}],
        }})
        assert (await provider.output.get())["item"]["type"] == "function_call_output"
        with pytest.raises(RealtimeBridgeError, match="Realtime budget unavailable"):
            await running
        assert provider.output.empty()
        assert ledger.settled == [(1, 576)]

    asyncio.run(asyncio.wait_for(scenario(), 2))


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
        await begin_simple_turn(provider)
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
    assert "phase=answer searches=0 general=1 search_failures=0" in caplog.text


def test_correlated_done_before_created_settles_without_replay(tmp_path):
    async def scenario():
        device, provider, ledger = Device(), Provider(), Ledger()
        running = asyncio.create_task(bridge(device, provider, ledger, tmp_path))
        await provider.input.put({"type": "session.created"})
        await provider.output.get()
        await provider.input.put({"type": "session.updated"})
        assert await device.output.get() == "ready"
        await provider.input.put({"type": "input_audio_buffer.committed"})
        options = (await provider.output.get())["response"]
        assert options.get("metadata")
        await provider.input.put({"type": "response.done", "response": {
            "id": "early", "metadata": options["metadata"], "status": "failed",
            "usage": {"input_tokens": 2, "output_tokens": 0}}})
        assert await device.output.get() == "listening"
        assert ledger.settled == [(1, 64)] and provider.output.empty()
        await device.input.put({"type": "websocket.receive", "text": "done"})
        await running
    asyncio.run(asyncio.wait_for(scenario(), 2))
