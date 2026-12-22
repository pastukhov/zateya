from contextlib import asynccontextmanager, nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from . import realtime_service as service

HEADERS = {"Authorization": "Bearer synthetic", "X-Device-Id": "recorder"}
PATH = "/api/voice/realtime"


@pytest.fixture
def stubs(monkeypatch):
    auth = AsyncMock(return_value=True)
    opened = []

    @asynccontextmanager
    async def connect(url, **options):
        opened.append((url, options))
        yield object()

    async def exchange(socket, provider, budget, vault):
        await socket.send_text("ready")
        assert await socket.receive_bytes() == bytes(960)

    monkeypatch.setattr(service, "authorize", auth)
    monkeypatch.setattr(service, "connect", connect)
    monkeypatch.setattr(service, "shared_budget", lambda _: nullcontext(Mock()))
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


def test_realtime_fails_closed_without_ledger(stubs, monkeypatch, tmp_path):
    _, opened = stubs
    monkeypatch.setattr(service, "shared_budget", Mock(side_effect=ValueError("private")))
    with TestClient(service.create_app("synthetic")) as client:
        with client.websocket_connect(PATH, headers=HEADERS) as socket:
            assert socket.receive_text() == "error"
        assert not opened
