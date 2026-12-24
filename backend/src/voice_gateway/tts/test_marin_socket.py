import os
import socket
import stat
import threading
import time

import httpx
import pytest

from .marin_profile import MODEL, STYLE, VOICE
from .marin_socket import serve_speech


@pytest.fixture
def path(tmp_path_factory):
    return tmp_path_factory.mktemp("speech") / "s.sock"


def payload(response_format="pcm"):
    return {"model": MODEL, "voice": VOICE, "instructions": STYLE,
            "input": "Привет", "response_format": response_format}


def client(path):
    return httpx.Client(transport=httpx.HTTPTransport(uds=os.fspath(path)),
                        base_url="http://speech", timeout=2)


class Audio:
    def __init__(self):
        self.calls = []

    def render(self, text, response_format):
        self.calls.append((text, response_format))
        yield b"ab"
        yield b"cd"


def test_private_socket_streams_both_formats_and_cleans_up(path):
    audio = Audio()
    with serve_speech("unused", socket_path=path, audio=audio):
        assert stat.S_ISSOCK(path.stat().st_mode)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        with client(path) as http:
            for fmt, media in (("pcm", "audio/pcm"), ("mp3", "audio/mpeg")):
                response = http.post("/audio/speech", json=payload(fmt))
                assert response.status_code == 200
                assert response.headers["content-type"] == media
                assert response.headers["transfer-encoding"] == "chunked"
                assert response.content == b"abcd"
    assert audio.calls == [("Привет", "pcm"), ("Привет", "mp3")]
    assert not path.exists()


def test_rejects_mismatched_profile_input_and_path(path):
    audio = Audio()
    with serve_speech("unused", socket_path=path, audio=audio), client(path) as http:
        for field, value in (("model", "other"), ("voice", "other"),
                             ("instructions", "other"), ("response_format", "wav"),
                             ("response_format", []), ("input", " "), ("input", "x" * 4097)):
            assert http.post("/audio/speech", json={**payload(), field: value}).status_code == 400
        assert http.post("/audio/speech", json={**payload(), "extra": 1}).status_code == 400
        assert http.post("/wrong", json=payload()).status_code == 404
        assert http.post("/audio/speech", content=b"x").status_code == 415
        assert http.post("/audio/speech", content=b"x" * 65537,
                         headers={"Content-Type": "application/json"}).status_code == 413
        assert http.post("/audio/speech", content=b"{",
                         headers={"Content-Type": "application/json"}).status_code == 400
    assert audio.calls == []


def test_stale_owned_socket_is_replaced(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(os.fspath(path))
    with serve_speech("unused", socket_path=path, audio=Audio()), client(path) as http:
        assert http.post("/audio/speech", json=payload()).status_code == 200
    assert not path.exists()


def test_regular_file_symlink_and_live_socket_are_preserved(path):
    path.write_text("data")
    with pytest.raises(FileExistsError), serve_speech("unused", socket_path=path, audio=Audio()):
        pass
    assert path.read_text() == "data"
    path.unlink()
    target = path.with_name("target")
    target.write_text("data")
    path.symlink_to(target)
    with pytest.raises(FileExistsError), serve_speech("unused", socket_path=path, audio=Audio()):
        pass
    assert path.is_symlink() and target.read_text() == "data"
    path.unlink()
    with serve_speech("unused", socket_path=path, audio=Audio()):
        inode = path.stat().st_ino
        with pytest.raises(FileExistsError), serve_speech("unused", socket_path=path, audio=Audio()):
            pass
        assert path.stat().st_ino == inode


def test_stream_failure_ends_without_terminal_chunk(path):
    closed = threading.Event()

    class Broken:
        def render(self, text, response_format):
            try:
                yield b"ab"
                raise RuntimeError("private provider details")
            finally:
                closed.set()

    with serve_speech("unused", socket_path=path, audio=Broken()), client(path) as http:
        with http.stream("POST", "/audio/speech", json=payload()) as response:
            assert response.status_code == 200
            blocks = response.iter_raw()
            assert next(blocks) == b"ab"
            with pytest.raises(httpx.RemoteProtocolError):
                next(blocks)
        assert closed.wait(1)


def test_capacity_is_bounded_and_disconnect_closes_iterator(path):
    release = threading.Event()
    occupied = threading.Event()
    closed = threading.Event()

    class Slow:
        def render(self, text, response_format):
            try:
                yield b"ab"
                # Keep the slot occupied until the second HTTP request finishes.
                # Its client timeout bounds the wait and finally always releases it.
                occupied.set()
                release.wait()
                for _ in range(512):
                    yield b"cd" * 32768
            finally:
                closed.set()

    with serve_speech("unused", socket_path=path, audio=Slow(), max_workers=1):
        try:
            with client(path) as first, first.stream("POST", "/audio/speech", json=payload()) as response:
                # Destroying a temporary generator can close the socket while
                # the server is still sending the first chunk delimiter.
                stream = response.iter_raw()
                assert next(stream) == b"ab"
                assert occupied.wait(2)
                with client(path) as second:
                    assert second.post("/audio/speech", json=payload()).status_code == 503
        finally:
            release.set()
        assert closed.wait(2)


def test_error_before_first_audio_is_generic(path):
    class Empty:
        def render(self, text, response_format):
            raise RuntimeError("private provider details")
            yield b""

    with serve_speech("unused", socket_path=path, audio=Empty()), client(path) as http:
        response = http.post("/audio/speech", json=payload())
        assert response.status_code == 502
        assert response.content == b""


def test_total_timeout_closes_trickling_headers(path):
    with serve_speech("unused", socket_path=path, audio=Audio(), timeout=0.15):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as slow:
            slow.settimeout(1)
            slow.connect(os.fspath(path))
            for part in b"POST /audio/speech HTTP/1.1":
                try:
                    slow.sendall(bytes([part]))
                except BrokenPipeError:
                    break
                time.sleep(0.03)
            assert slow.recv(1) == b""
        with client(path) as http:
            assert http.post("/audio/speech", json=payload()).status_code == 200


def test_busy_socket_accepts_in_flight_body_after_early_response(path):
    audio = Audio()
    with serve_speech("unused", socket_path=path, audio=audio, max_workers=1) as server:
        with server.slots, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(2)
            peer.connect(os.fspath(path))
            peer.sendall(b"POST /audio/speech HTTP/1.1\r\nContent-Length: 2\r\n\r\n")
            assert peer.recv(512).startswith(b"HTTP/1.1 503 ")
            # A POST client may still be writing when the server rejects it.
            peer.sendall(b"{}")
            assert peer.recv(1) == b""
    assert audio.calls == []
