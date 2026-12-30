from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from . import realtime_service as service

HEADERS = {"Authorization": "Bearer synthetic", "X-Device-Id": "recorder"}
WAKE_HEADERS = {**HEADERS, "X-Zateya-Wake": "1"}
PATH = "/api/voice/realtime"
AUDIO_TEST_PATH = "/api/voice/audio-test"


@pytest.fixture
def stubs(monkeypatch):
    auth = AsyncMock(return_value=True)
    opened = []

    @asynccontextmanager
    async def connect(url, **options):
        opened.append((url, options))
        yield object()

    async def exchange(socket, provider, stats, vault, *, history=(), remember=None, semantic=None):
        await socket.send_text("ready")
        assert await socket.receive_bytes() == bytes(960)

    monkeypatch.setattr(service, "authorize", auth)
    monkeypatch.setattr(service, "connect", connect)
    monkeypatch.setattr(service, "ModelUsage", Mock())
    monkeypatch.setattr(service, "bridge", exchange)
    return auth, opened


def test_realtime_denies_before_provider(stubs):
    auth, opened = stubs
    with TestClient(service.create_app("synthetic")) as client:
        for headers in ({}, {**HEADERS, "Origin": "https://example.org"}):
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers=headers):
                pytest.fail("accepted invalid device")
        auth.assert_not_awaited()
        auth.return_value = False
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers=HEADERS):
            pytest.fail("accepted incorrect token")
        assert not opened


def test_audio_test_denies_unauthorized_devices(stubs):
    auth, opened = stubs
    with TestClient(service.create_app(None)) as client:
        for path, headers in (
            (AUDIO_TEST_PATH, {}),
            (AUDIO_TEST_PATH, {**HEADERS, "Origin": "https://example.org"}),
            (AUDIO_TEST_PATH + "?secret=1", HEADERS),
        ):
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=headers):
                pytest.fail("accepted invalid device")
        auth.assert_not_awaited()
        auth.return_value = False
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(AUDIO_TEST_PATH, headers=HEADERS):
            pytest.fail("accepted incorrect token")
        assert not opened


def test_audio_test_echo_and_drain_without_provider_or_stats(stubs, monkeypatch):
    auth, opened = stubs
    stats = Mock(side_effect=AssertionError("Audio test opened ledger"))
    monkeypatch.setattr(service, "ModelUsage", stats)
    auth.return_value = True
    with TestClient(service.create_app(None)) as client:
        with client.websocket_connect(AUDIO_TEST_PATH, headers=HEADERS) as socket:
            assert socket.receive_text() == "ready"
            assert socket.receive_text() == "speaking"
            for frame in (bytes(range(240)) * 4, bytes(960), b"\x01" * 960):
                socket.send_bytes(frame)
                assert socket.receive_bytes() == frame
            socket.send_text("played:20")
            socket.send_text("end")
            assert socket.receive_text() == "listening"
            socket.send_text("played:60")
            socket.send_text("done")
            assert socket.receive_text() == "done"
            assert socket.receive()["type"] == "websocket.close"
    auth.assert_awaited_once_with("recorder", "Bearer synthetic")
    stats.assert_not_called()
    assert not opened


def test_audio_test_timing_summary_uses_frame_numbers(monkeypatch):
    import asyncio

    now_ms = 0
    pcm = bytes(960)
    events = iter([
        (0, {"type": "websocket.receive", "bytes": pcm}),
        (10, {"type": "websocket.receive", "text": "played:1"}),
        (20, {"type": "websocket.receive", "bytes": pcm}),
        (90, {"type": "websocket.receive", "bytes": pcm}),
        (500, {"type": "websocket.receive", "text": "end"}),
        (900, {"type": "websocket.receive", "text": "done"}),
    ])
    delays = iter([1, 35, 2])

    async def receive():
        nonlocal now_ms
        now_ms, event = next(events)
        return event

    async def send_bytes(frame):
        nonlocal now_ms
        assert frame == pcm
        now_ms += next(delays)

    socket = Mock(receive=receive, send_bytes=send_bytes, send_text=AsyncMock())
    metric_logger = Mock()
    monkeypatch.setattr(service, "audio_test_logger", metric_logger)
    monkeypatch.setattr(service, "monotonic_ns", lambda: now_ms * 1_000_000)
    asyncio.run(service.audio_test(socket))
    metric_logger.info.assert_called_once()
    fmt, *values = metric_logger.info.call_args.args
    assert fmt % tuple(values) == (
        "Audio test ended outcome=done ended=True received_frames=3 sent_frames=3 "
        "receive_interval_max_ms=70.000 receive_interval_max_frame=3 "
        "send_interval_max_ms=54.000 send_interval_max_frame=2 "
        "send_duration_max_ms=35.000 send_duration_max_frame=2"
    )


@pytest.mark.parametrize("disconnect", [True, False])
def test_audio_test_timing_summary_on_disconnect_or_failed_send(monkeypatch, disconnect):
    import asyncio

    now_ms = 0
    pcm = bytes(960)
    second_event = ({"type": "websocket.disconnect", "code": 1006} if disconnect
                    else {"type": "websocket.receive", "bytes": pcm})
    events = iter([
        (0, {"type": "websocket.receive", "bytes": pcm}),
        (100, second_event),
    ])

    async def receive():
        nonlocal now_ms
        now_ms, event = next(events)
        return event

    async def send_bytes(frame):
        nonlocal now_ms
        if now_ms == 0:
            now_ms = 3
            return
        now_ms += 120
        raise TimeoutError

    socket = Mock(receive=receive, send_bytes=send_bytes, send_text=AsyncMock())
    metric_logger = Mock()
    monkeypatch.setattr(service, "audio_test_logger", metric_logger)
    monkeypatch.setattr(service, "monotonic_ns", lambda: now_ms * 1_000_000)
    with pytest.raises(WebSocketDisconnect if disconnect else TimeoutError):
        asyncio.run(service.audio_test(socket))
    metric_logger.info.assert_called_once()
    fmt, *values = metric_logger.info.call_args.args
    if disconnect:
        assert fmt % tuple(values) == (
            "Audio test ended outcome=peer_disconnected ended=False received_frames=1 sent_frames=1 "
            "receive_interval_max_ms=0.000 receive_interval_max_frame=0 "
            "send_interval_max_ms=0.000 send_interval_max_frame=0 "
            "send_duration_max_ms=3.000 send_duration_max_frame=1"
        )
    else:
        assert fmt % tuple(values) == (
            "Audio test ended outcome=timeout ended=False received_frames=2 sent_frames=1 "
            "receive_interval_max_ms=100.000 receive_interval_max_frame=2 "
            "send_interval_max_ms=0.000 send_interval_max_frame=0 "
            "send_duration_max_ms=120.000 send_duration_max_frame=2"
        )


def test_audio_test_allowed_while_realtime_standby(stubs, monkeypatch):
    _, opened = stubs
    detector = Mock(feed=Mock(return_value=False))
    monkeypatch.setattr(service, "WakeDetector", Mock(return_value=detector))
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=WAKE_HEADERS) as standby_socket:
            assert standby_socket.receive_text() == "standby"
            with client.websocket_connect(AUDIO_TEST_PATH, headers=HEADERS) as audio_socket:
                assert audio_socket.receive_text() == "ready"
                assert audio_socket.receive_text() == "speaking"
                audio_socket.send_bytes(bytes(960))
                assert audio_socket.receive_bytes() == bytes(960)
                audio_socket.send_text("end")
                assert audio_socket.receive_text() == "listening"
                # Leaving the connection after listening must not send another frame.
            standby_socket.send_text("done")
            assert standby_socket.receive_text() == "done"
    assert not opened


@pytest.mark.parametrize("event", ["wrong_frame", "wrong_command", "limit", "after_end", "timeout"])
def test_audio_test_protocol_errors(stubs, monkeypatch, event):
    _, opened = stubs
    monkeypatch.setattr(service, "AUDIO_TEST_FRAMES", 2)
    if event == "timeout":
        monkeypatch.setattr(service, "AUDIO_TEST_SECONDS", 0.1)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(AUDIO_TEST_PATH, headers=HEADERS) as socket:
            assert socket.receive_text() == "ready"
            assert socket.receive_text() == "speaking"
            if event == "wrong_frame":
                socket.send_bytes(bytes(640))
            elif event == "wrong_command":
                socket.send_text("paused")
            elif event == "limit":
                for _ in range(2):
                    socket.send_bytes(bytes(960))
                    assert socket.receive_bytes() == bytes(960)
                socket.send_bytes(bytes(960))
            elif event == "after_end":
                socket.send_text("end")
                assert socket.receive_text() == "listening"
                socket.send_bytes(bytes(960))
            assert socket.receive_text() == "error"
            assert socket.receive()["code"] == 1011
    assert not opened


def test_realtime_is_exclusive_and_releases_session(stubs):
    auth, opened = stubs
    with TestClient(service.create_app("synthetic")) as client:
        for _ in range(2):
            with client.websocket_connect(PATH, headers=HEADERS) as socket:
                assert socket.receive_text() == "ready"
                with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers=HEADERS):
                    pytest.fail("second connection accepted")
                socket.send_bytes(bytes(960))
                assert socket.receive_text() == "done"
                assert socket.receive()["type"] == "websocket.close"
        assert len(opened) == 2
        assert opened[0][1]["additional_headers"] == {"Authorization": "Bearer synthetic"}
        assert auth.await_count == 2


def test_realtime_memory_isolated_by_authorized_device_and_app(stubs, monkeypatch):
    from .dialog_memory import DialogTurn

    observations = []

    async def exchange(socket, provider, stats, vault, *, history, remember, semantic=None):
        device = socket.headers["x-device-id"]
        observations.append((device, history))
        remember(DialogTurn("question " + device, "answer " + device, ("route.md",)))
        await socket.send_text("ready")

    monkeypatch.setattr(service, "bridge", exchange)

    def session(client, device):
        headers = {**HEADERS, "X-Device-Id": device}
        with client.websocket_connect(PATH, headers=headers) as socket:
            assert socket.receive_text() == "ready"
            assert socket.receive_text() == "done"

    with TestClient(service.create_app("synthetic")) as client:
        session(client, "a")
        session(client, "b")
        session(client, "a")
    with TestClient(service.create_app("synthetic")) as client:
        session(client, "a")
    assert observations == [
        ("a", ()),
        ("b", ()),
        ("a", (DialogTurn("question a", "answer a", ("route.md",)),)),
        ("a", ()),
    ]


def test_realtime_peer_disconnect_never_sends_after_disconnect(stubs, monkeypatch, caplog):
    import asyncio
    import json
    from .realtime_bridge import bridge

    class Provider:
        def __init__(self):
            self.events = asyncio.Queue()
            self.events.put_nowait({"type": "session.created"})
            self.events.put_nowait({"type": "session.updated"})

        async def recv(self):
            return json.dumps(await self.events.get())

        async def send(self, raw):
            pass

    @asynccontextmanager
    async def connect(*args, **kwargs):
        yield Provider()

    monkeypatch.setattr(service, "bridge", bridge)
    monkeypatch.setattr(service, "connect", connect)
    async def scenario():
        sent = []
        disconnected = False
        events = asyncio.Queue()
        await events.put({"type": "websocket.connect"})

        async def receive():
            nonlocal disconnected
            event = await events.get()
            if event["type"] == "websocket.disconnect":
                disconnected = True
            return event

        async def send(message):
            assert not disconnected, "Attempted ASGI send after peer disconnected"
            sent.append(message)
            if message.get("text") == "ready":
                await events.put({"type": "websocket.receive", "bytes": bytes(960)})
                await events.put({"type": "websocket.disconnect", "code": 1006})

        scope = {
            "type": "websocket", "path": PATH, "query_string": b"",
            "headers": [(key.lower().encode(), value.encode()) for key, value in HEADERS.items()],
            "scheme": "wss", "server": ("testserver", 443), "client": ("testclient", 1234),
            "root_path": "", "subprotocols": [],
        }
        await service.create_app("synthetic")(scope, receive, send)
        assert [event["type"] for event in sent] == ["websocket.accept", "websocket.send"]
        assert disconnected

    # Earlier live-server tests configure uvicorn with propagation disabled.
    import logging
    logger = logging.getLogger("uvicorn.error.realtime")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    with caplog.at_level("INFO", logger=logger.name):
        asyncio.run(asyncio.wait_for(scenario(), 2))
    assert "outcome=peer_disconnected stage=ready input_frames=1 output_frames=0" in caplog.text
    assert "synthetic" not in caplog.text


def test_realtime_transport_close_race_during_final_send():
    import asyncio
    from starlette.websockets import WebSocketState

    socket = Mock(client_state=WebSocketState.CONNECTED,
                  application_state=WebSocketState.CONNECTED)
    socket.send_text = AsyncMock()
    socket.close = AsyncMock(side_effect=RuntimeError(
        "Unexpected ASGI message 'websocket.close', after sending 'websocket.close'"
    ))
    asyncio.run(service.finish(socket, "done", 1000))
    socket.send_text.assert_awaited_once_with("done")
    socket.close.assert_awaited_once_with(code=1000)

    socket.close.side_effect = RuntimeError(
        "Expected ASGI message 'websocket.send' or 'websocket.close', but got 'websocket.close'."
    )
    asyncio.run(service.finish(socket, "done", 1000))

    socket.close.side_effect = RuntimeError("unrelated failure")
    with pytest.raises(RuntimeError, match="unrelated failure"):
        asyncio.run(service.finish(socket, "done", 1000))


def test_standby_wake_boundary(stubs, monkeypatch):
    _, opened = stubs
    detector = Mock(feed=Mock(return_value=True))
    monkeypatch.setattr(service, "WakeDetector", Mock(return_value=detector))
    stats = Mock()
    monkeypatch.setattr(service, "ModelUsage", stats)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=WAKE_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            stats.assert_not_called()
            assert not opened
            for _ in range(5):
                socket.send_bytes(b"\x05" * 640)
            assert socket.receive_text() == "wake"
            detector.feed.assert_called_once_with(b"\x05" * 3200)
            stats.assert_not_called()
            assert not opened
            socket.send_bytes(b"\x07" * 640)
            socket.send_text("paused")
            assert socket.receive_text() == "ready"
            stats.assert_called_once()
            assert len(opened) == 1
            socket.send_bytes(bytes(960))
            assert socket.receive_text() == "done"


def test_standby_renews_until_revoked_without_cloud(stubs, monkeypatch):
    auth, opened = stubs
    auth.side_effect = [True, True, False]
    monkeypatch.setattr(service, "WakeDetector", Mock(return_value=Mock(feed=Mock(return_value=False))))
    monkeypatch.setattr(service, "STANDBY_SECONDS", 0)
    monkeypatch.setattr(service, "KEEPALIVE_SECONDS", 0)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=WAKE_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            for _ in range(5):
                socket.send_bytes(bytes(640))
            assert socket.receive_text() == "waiting"
            for _ in range(5):
                socket.send_bytes(bytes(640))
            assert socket.receive_text() == "done"
    assert auth.await_count == 3
    assert not opened


@pytest.mark.parametrize("failure", ["wrong_frame", "premature_paused", "pause_timeout", "frame_timeout"])
def test_standby_failures_stay_local(stubs, monkeypatch, failure):
    _, opened = stubs
    monkeypatch.setattr(service, "WakeDetector", Mock(return_value=Mock(feed=Mock(return_value=True))))
    monkeypatch.setattr(service, "FRAME_TIMEOUT", 0.05)
    monkeypatch.setattr(service, "PAUSE_TIMEOUT", 0.05)
    stats = Mock(side_effect=AssertionError("standby opened ledger"))
    monkeypatch.setattr(service, "ModelUsage", stats)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=WAKE_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            if failure == "wrong_frame":
                socket.send_bytes(bytes(960))
            elif failure == "premature_paused":
                socket.send_text("paused")
            elif failure == "pause_timeout":
                for _ in range(5):
                    socket.send_bytes(bytes(640))
                assert socket.receive_text() == "wake"
            assert socket.receive_text() == "error"
            assert socket.receive()["type"] == "websocket.close"
    stats.assert_not_called()
    assert not opened


def test_standby_heartbeat_and_no_fallback(stubs, monkeypatch, caplog):
    monkeypatch.setattr(service.audio_test_logger, "handlers", [caplog.handler])
    monkeypatch.setattr(service.audio_test_logger, "propagate", False)
    caplog.set_level("INFO", logger=service.audio_test_logger.name)
    _, opened = stubs
    counts = dict(partial=0, final=0, weak=1, other=2, unstable=3, reset=4, secret="synthetic")
    detector = Mock(feed=Mock(return_value=False), counts=counts)
    monkeypatch.setattr(service, "WakeDetector", Mock(return_value=detector))
    monkeypatch.setattr(service, "KEEPALIVE_SECONDS", 0)
    with TestClient(service.create_app("synthetic")) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(PATH, headers={**HEADERS, "X-Zateya-Wake": "2"}):
                pytest.fail("unknown mode must never fall back to direct cloud")
        with client.websocket_connect(PATH, headers=WAKE_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            for _ in range(5):
                socket.send_bytes(bytes(640))
            assert socket.receive_text() == "waiting"
            socket.send_text("done")
            assert socket.receive_text() == "done"
    assert "Standby audio frames=5" in caplog.text
    assert "Standby wake partial=0 final=0 weak=1 other=2 unstable=3 reset=4" in caplog.text
    assert "receive_max_ms=" in caplog.text and "detector_max_ms=" in caplog.text
    assert "synthetic" not in caplog.text
    assert not opened


def test_reconnect_after_provider_loss_preserves_device_history(stubs, monkeypatch):
    from .dialog_memory import DialogTurn
    _, opened = stubs
    seen = []

    async def exchange(socket, provider, stats, vault, *, history, remember, **kwargs):
        seen.append(history)
        if not history:
            remember(DialogTurn("первый", "ответ"))
            raise ConnectionResetError("sensitive")
        await socket.send_text("ready")

    monkeypatch.setattr(service, "bridge", exchange)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=HEADERS) as ws:
            assert ws.receive_text() == "clear"
            assert ws.receive_text() == "ready"
            assert ws.receive_text() == "done"
    assert seen == [(), (DialogTurn("первый", "ответ"),)]
    assert len(opened) == 2


def test_provider_recovery_is_bounded_and_discards_old_audio(stubs, monkeypatch):
    _, opened = stubs
    samples = []

    async def exchange(socket, provider, stats, vault, **kwargs):
        await socket.send_text("ready")
        samples.append(await socket.receive_bytes())
        raise ConnectionResetError

    monkeypatch.setattr(service, "bridge", exchange)
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=HEADERS) as ws:
            for i in range(3):
                if i:
                    assert ws.receive_text() == "clear"
                    ws.send_bytes(b"old")
                assert ws.receive_text() == "ready"
                ws.send_bytes(bytes([i]))
            assert ws.receive_text() == "error"
    assert samples == [b'\x00', b'\x01', b'\x02'] and len(opened) == 3


def test_live_reconnect_sends_ready_once(stubs, monkeypatch):
    _, opened = stubs

    async def exchange(socket, provider, stats, vault, *, key, **kwargs):
        assert key == "synthetic"
        await socket.send_text("ready")
        if len(opened) == 1:
            raise ConnectionResetError

    monkeypatch.setattr(service, "live_bridge", exchange)
    with TestClient(service.create_app("synthetic", live=True)) as client:
        with client.websocket_connect(PATH, headers=HEADERS) as ws:
            assert [ws.receive_text() for _ in range(4)] == ["ready", "clear", "listening", "done"]
    assert [url for url, _ in opened] == ["wss://api.openai.com/v1/live/sessions"] * 2


RESUME_HEADERS = {**WAKE_HEADERS, "X-Zateya-Resume": "1"}


async def short_live(socket, *args, **kwargs):
    from time import monotonic
    await socket.send_text("ready")
    assert await socket.receive_bytes() == bytes(960)
    return monotonic()


def activate(socket):
    for _ in range(5):
        socket.send_bytes(b"s" * 640)
    assert socket.receive_text() == "wake"
    socket.send_text("paused")
    assert socket.receive_text() == "ready"
    socket.send_bytes(bytes(960))


def test_two_live_sessions_one_socket(stubs, monkeypatch, caplog):
    _, opened = stubs
    detector = Mock(feed=Mock(return_value=True))
    monkeypatch.setattr(service, "WakeDetector", lambda: detector)
    import json
    from .test_realtime_bridge import Provider, Ledger

    ledger = Ledger()

    class OneTurn(Provider):
        async def send(self, raw):
            message = json.loads(raw)
            if message["type"] == "session.start":
                await self.input.put({"type": "session.started"})
            elif message["type"] == "session.input_audio.append":
                await self.input.put({"type": "session.closed", "usage": {"seconds": 2}})

    @asynccontextmanager
    async def connect(*args, **kwargs):
        provider = OneTurn()
        opened.append(provider)
        yield provider

    monkeypatch.setattr(service, "connect", connect)
    monkeypatch.setattr(service, "ModelUsage", lambda: ledger)
    monkeypatch.setattr(service.audio_test_logger, "handlers", [caplog.handler])
    caplog.set_level("INFO", logger=service.audio_test_logger.name)
    with TestClient(service.create_app("synthetic", live=True)) as client:
        with client.websocket_connect(PATH, headers=RESUME_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            for n in (1, 2):
                activate(socket)
                assert socket.receive_text() == "resume"
                assert len(opened) == n
                socket.send_bytes(b"x" * 960)
                socket.send_text("played:20")
            socket.send_text("done")
            assert socket.receive_text() == "done"
    assert ledger.events == [("live", {"seconds": 2})] * 2
    assert [c.args for c in detector.feed.call_args_list] == [(b"s" * 3200,)] * 2
    assert "return_ms=" in caplog.text and "first_pcm_ms=" in caplog.text


@pytest.mark.parametrize("legacy,revoked", [(True, False), (False, True)])
def test_resume_requires_capability_and_access(stubs, monkeypatch, legacy, revoked):
    auth, opened = stubs
    if revoked:
        auth.side_effect = [True, False]
    monkeypatch.setattr(service, "WakeDetector", lambda: Mock(feed=Mock(return_value=True)))
    monkeypatch.setattr(service, "live_bridge", short_live)
    with TestClient(service.create_app("synthetic", live=True)) as client:
        with client.websocket_connect(PATH, headers=WAKE_HEADERS if legacy else RESUME_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            activate(socket)
            assert socket.receive_text() == "done"
    assert len(opened) == 1


def test_resume_rejects_late_dialogue_pcm(stubs, monkeypatch):
    monkeypatch.setattr(service, "WakeDetector", lambda: Mock(feed=Mock(return_value=True)))
    monkeypatch.setattr(service, "live_bridge", short_live)
    with TestClient(service.create_app("synthetic", live=True)) as client:
        with client.websocket_connect(PATH, headers=RESUME_HEADERS) as socket:
            assert socket.receive_text() == "standby"
            activate(socket)
            assert socket.receive_text() == "resume"
            socket.send_bytes(bytes(640))
            socket.send_bytes(bytes(960))
            assert socket.receive_text() == "error"


def test_resume_cannot_fall_back_to_direct_live(stubs):
    _, opened = stubs
    with TestClient(service.create_app("synthetic", live=True)) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(PATH, headers={**HEADERS, "X-Zateya-Resume": "1"}):
                pytest.fail("resume requires a wake connection")
    assert not opened


@pytest.mark.parametrize("live", [True, False])
def test_mobile_history_isolated_by_owner_and_conversation(stubs, monkeypatch, live):
    from .dialog_memory import DialogTurn
    from uuid import uuid4

    seen = []
    a, b = str(uuid4()), str(uuid4())

    async def exchange(socket, provider, stats, vault, *, history, remember, **options):
        seen.append([turn.question for turn in history])
        remember(DialogTurn(str(len(seen)), "answer"))

    fetch = AsyncMock(return_value=(DialogTurn("source", "ok"),))
    monkeypatch.setattr(service, "mobile_history", fetch)
    monkeypatch.setattr(service, "live_bridge" if live else "bridge", exchange)
    with TestClient(service.create_app("key", live=live)) as client:
        for bad in ["", "invalid", a.replace("-", "")]:
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(
                    PATH, headers={**HEADERS, "X-Conversation-Id": bad}):
                pytest.fail("accepted invalid chat")
        for device, chat in [("one", a), ("one", b), ("two", a), ("one", None), ("one", a)]:
            headers = {**HEADERS, "X-Device-Id": device}
            if chat:
                headers["X-Conversation-Id"] = chat
            with client.websocket_connect(PATH, headers=headers) as socket:
                assert socket.receive_text() == "done"
    assert seen == [["source"], ["source"], ["source"], [], ["source", "1"]]
    fetch.assert_awaited_with("one", "Bearer synthetic", a)


def test_mobile_live_can_reconnect_during_firmware_standby(stubs, monkeypatch):
    from uuid import uuid4

    _, opened = stubs
    mobile = {**HEADERS, "X-Device-Id": "phone", "X-Conversation-Id": str(uuid4())}
    other = {**HEADERS, "X-Device-Id": "other", "X-Conversation-Id": str(uuid4())}
    monkeypatch.setattr(service, "WakeDetector", lambda: Mock(feed=Mock(return_value=True)))
    monkeypatch.setattr(service, "mobile_history", AsyncMock(return_value=()))
    monkeypatch.setattr(service, "live_bridge", short_live)
    with TestClient(service.create_app("key", live=True)) as client:
        with client.websocket_connect(PATH, headers=RESUME_HEADERS) as board:
            assert board.receive_text() == "standby"
            for _ in range(2):
                with client.websocket_connect(PATH, headers=mobile) as phone:
                    assert phone.receive_text() == "ready"
                    for headers in (HEADERS, other):
                        with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers=headers):
                            pytest.fail("accepted a second session of the same kind")
                    activate(board)
                    assert board.receive_text() == "resume"
                    phone.send_bytes(bytes(960))
                    assert phone.receive_text() == "done"
                    assert phone.receive()["type"] == "websocket.close"
            board.send_text("done")
            assert board.receive_text() == "done"
    assert len(opened) == 4
