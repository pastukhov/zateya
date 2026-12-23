"""Private, bounded HTTP speech transport over the shared Unix socket."""
from __future__ import annotations

import errno
import json
import os
import socket
import socketserver
import stat
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from .marin_audio import MarinAudio
from .marin_profile import MODEL, SOCKET, STYLE, VOICE

_MAX_BODY = 64 * 1024
_MAX_INPUT = 4096
_MAX_RESPONSE = 16 * 1024 * 1024
_FIELDS = {"model", "voice", "instructions", "input", "response_format"}
_TYPES = {"pcm": "audio/pcm", "mp3": "audio/mpeg"}


class _RequestError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _remove_stale(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise FileExistsError("speech socket path is occupied")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(os.fspath(path))
        except OSError as exc:
            if exc.errno != errno.ECONNREFUSED:
                raise
        else:
            raise FileExistsError("speech socket is already serving")
    # Refuse to unlink a path replaced while we were probing the old socket.
    current = path.lstat()
    if (_identity(current) != _identity(info) or not stat.S_ISSOCK(current.st_mode)
            or current.st_uid != os.geteuid()):
        raise FileExistsError("speech socket changed during startup")
    path.unlink()


class _SpeechServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, path: Path, audio, max_workers: int, timeout: float):
        self.audio = audio
        self.timeout_seconds = timeout
        self.slots = threading.BoundedSemaphore(max_workers)
        self.connections: set[socket.socket] = set()
        self.connections_lock = threading.Lock()
        super().__init__(os.fspath(path), _SpeechHandler, bind_and_activate=False)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                deadline = time.monotonic() + 0.1
                request.settimeout(0.1)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\n"
                                b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                # Closing during a POST write can mask the 503 with a broken
                # pipe. Signal EOF, then discard in-flight bytes until close.
                request.shutdown(socket.SHUT_WR)
                remaining = _MAX_BODY + 8192
                while remaining and (wait := deadline - time.monotonic()) > 0:
                    request.settimeout(wait)
                    chunk = request.recv(min(remaining, 4096))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        with self.connections_lock:
            self.connections.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(request)
            raise

    def _release(self, request) -> None:
        with self.connections_lock:
            self.connections.discard(request)
        self.slots.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(request)

    def handle_error(self, request, client_address):
        # Tracebacks and HTTP logs can contain provider or request details.
        pass

    def close_connections(self) -> None:
        with self.connections_lock:
            connections = tuple(self.connections)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class _SpeechHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.request.settimeout(self.server.timeout_seconds)
        self.deadline = time.monotonic() + self.server.timeout_seconds
        super().setup()
        self.timer = threading.Timer(self.server.timeout_seconds, self._abort)
        self.timer.daemon = True
        self.timer.start()

    def _abort(self):
        try:
            self.request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        self.timer.cancel()
        super().finish()

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def _payload(self) -> tuple[str, str]:
        if self.path != "/audio/speech":
            raise _RequestError(404)
        if self.headers.get_content_type() != "application/json":
            raise _RequestError(415)
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                or len(lengths[0]) > 10 or self.headers.get("Transfer-Encoding") is not None):
            raise _RequestError(400)
        size = int(lengths[0])
        if size > _MAX_BODY:
            raise _RequestError(413)
        body = bytearray()
        while len(body) < size:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise _RequestError(408)
            self.connection.settimeout(remaining)
            try:
                part = self.rfile.read1(min(size - len(body), 4096))
            except TimeoutError:
                raise _RequestError(408) from None
            if not part:
                raise _RequestError(400)
            body.extend(part)
        self.connection.settimeout(self.server.timeout_seconds)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise _RequestError(400) from None
        if not isinstance(payload, dict) or set(payload) != _FIELDS:
            raise _RequestError(400)
        if (payload["model"] != MODEL or payload["voice"] != VOICE
                or payload["instructions"] != STYLE):
            raise _RequestError(400)
        text, response_format = payload["input"], payload["response_format"]
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_INPUT:
            raise _RequestError(400)
        if not isinstance(response_format, str) or response_format not in _TYPES:
            raise _RequestError(400)
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise _RequestError(400) from None
        return text, response_format

    def do_POST(self):
        self.close_connection = True
        try:
            text, response_format = self._payload()
        except _RequestError as exc:
            self.send_error(exc.status)
            return

        iterator = None
        started = False
        length = 0
        try:
            iterator = iter(self.server.audio.render(text, response_format))
            for block in iterator:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if not isinstance(block, bytes):
                    raise ValueError
                if not block:
                    continue
                length += len(block)
                if length > _MAX_RESPONSE:
                    raise ValueError
                self.connection.settimeout(remaining)
                if not started:
                    self.send_response(200)
                    self.send_header("Content-Type", _TYPES[response_format])
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    started = True
                    self.end_headers()
                self.wfile.write(f"{len(block):X}\r\n".encode("ascii"))
                self.wfile.write(block)
                self.wfile.write(b"\r\n")
            if not started or time.monotonic() >= self.deadline or (response_format == "pcm" and length % 2):
                raise ValueError
            self.wfile.write(b"0\r\n\r\n")
        except Exception:
            # After the first chunk, EOF without a terminal chunk signals an
            # incomplete response to HTTP clients. Never complete failed PCM.
            if not started:
                self.send_error(502)
        finally:
            if iterator is not None:
                close = getattr(iterator, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass


@contextmanager
def serve_speech(key, *, socket_path=SOCKET, audio=None, max_workers=4, timeout=60):
    """Serve the fixed speech profile until the caller's lifespan ends."""
    if max_workers < 1 or timeout <= 0:
        raise ValueError("invalid speech server limits")
    path = Path(socket_path)
    _remove_stale(path)
    renderer = audio if audio is not None else MarinAudio(key, Path("/data/index/speech-cues"))
    server = _SpeechServer(path, renderer, max_workers, timeout)
    bound = None
    thread = None
    try:
        server.server_bind()
        bound = _identity(path.lstat())
        # No client can connect before listen(), including during chmod.
        os.chmod(path, 0o600, follow_symlinks=False)
        server.server_activate()
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        yield server
    finally:
        if thread is not None and thread.is_alive():
            server.shutdown()
            thread.join()
        server.close_connections()
        server.server_close()
        if bound is not None:
            try:
                info = path.lstat()
                if _identity(info) == bound and stat.S_ISSOCK(info.st_mode):
                    path.unlink()
            except FileNotFoundError:
                pass
