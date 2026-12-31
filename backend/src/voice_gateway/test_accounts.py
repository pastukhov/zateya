from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts
from .jobs.auth import owns_device


def test_login_is_bounded_and_never_echoes_credentials(monkeypatch):
    app = FastAPI()
    accounts.install_login(app)
    client = TestClient(app)
    url = "/api/voice/mobile/login"
    parsed = {"login": "artem", "password": "private"}
    monkeypatch.setattr(accounts, "login", lambda name, password: "session" if name == "artem" else None)
    assert client.post(url, content=b"test").status_code == 415
    for invalid in [[], {}, {**parsed, "password": 3}, {**parsed, "login": "a" * 257}]:
        assert client.post(url, json=invalid).status_code == 400
    assert client.post(url, json={"password": "x" * 4096}).status_code == 413
    result = client.post(url, json=parsed)
    assert result.json() == {"device_id": "android-artem", "token": "session"}
    assert result.headers["cache-control"] == "no-store"
    for i in range(4):
        result = client.post(url, json={**parsed, "login": str(i)})
        assert result.status_code == 401 and "private" not in result.text
    assert client.post(url, json=parsed).status_code == 429


def test_verifier_exclusive(monkeypatch):
    monkeypatch.setenv("VOICE_DEVICE_TOKENS", '{"phone":"old"}')
    assert not owns_device("phone", "Bearer old", lambda *_: False)
    assert owns_device("phone", "Bearer new", lambda device, token: (device, token) == ("phone", "new"))
