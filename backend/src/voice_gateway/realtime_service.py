"""Authenticated voice socket in the semantic worker, never in the recorder."""
import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import threading
import uuid
from time import monotonic, monotonic_ns

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState
from websockets.asyncio.client import connect

from .live import live_bridge, URL as LIVE_URL
from .model_usage import ModelUsage
from .realtime_bridge import bridge, ProviderLost, FRAME_BYTES
from websockets.exceptions import ConnectionClosed, InvalidStatus
from .dialog_memory import DialogMemory, DialogTurn
from .dialog_vectors import DialogVectors
from .tts.marin_profile import MODEL
from .server_wake import WakeDetector

logger = logging.getLogger(__name__)
audio_test_logger = logging.getLogger("uvicorn.error.realtime")
provider_logger = logging.Logger("dialog_transport", level=logging.CRITICAL + 1)
STANDBY_SECONDS = 300
KEEPALIVE_SECONDS = 30
STANDBY_FRAME_BYTES = 640
FRAME_TIMEOUT = 5
PAUSE_TIMEOUT = 5
AUDIO_TEST_SECONDS = 35
AUDIO_TEST_FRAMES = 500
AUDIO_TEST_FRAME_BYTES = 960


async def authorize(device, authorization):
    port = int(os.environ.get("VOICE_BIND_PORT", "8080"))
    async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
        response = await client.get(
            f"http://backend:{port}/api/voice/auth",
            headers={"Authorization": authorization, "X-Device-Id": device},
        )
        return response.status_code == 204


async def mobile_history(device, authorization, conversation):
    port = int(os.environ.get("VOICE_BIND_PORT", "8080"))
    async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
        response = await client.get(
            f"http://backend:{port}/api/voice/mobile/history",
            headers={"Authorization": authorization, "X-Device-Id": device,
                     "X-Conversation-Id": conversation},
        )
        response.raise_for_status()
        return tuple(DialogTurn(**turn) for turn in response.json())


def live_submitter(device, authorization):
    session = uuid.uuid4().hex
    port = int(os.environ.get("VOICE_BIND_PORT", "8080"))

    async def submit(sequence, text, idea=""):
        async with httpx.AsyncClient(trust_env=False, timeout=12) as client:
            response = await client.post(
                f"http://backend:{port}/api/voice/live/command",
                headers={"Authorization": authorization, "X-Device-Id": device},
                json={"session": session, "sequence": sequence, "text": text, "idea": idea},
            )
            response.raise_for_status()
            return response.json()["reply"]

    return submit


async def finish(ws, message, code):
    if (ws.client_state != WebSocketState.CONNECTED
            or ws.application_state != WebSocketState.CONNECTED):
        return
    try:
        await ws.send_text(message)
        await ws.close(code=code)
    except WebSocketDisconnect:
        # The transport may close between checking state and sending.
        return
    except RuntimeError as exc:
        # Uvicorn may reject the final ASGI send when its transport already
        # closed. Keep unexpected runtime failures visible.
        closed_race = (
            str(exc).startswith("Unexpected ASGI message ")
            and "after sending 'websocket.close'" in str(exc)
        )
        if not closed_race and str(exc) != (
            "Expected ASGI message 'websocket.send' or 'websocket.close', but got 'websocket.close'."
        ):
            raise
        logger.info("Realtime transport closed during final send")


async def standby(ws, returned=None):
    """Keep 16 kHz audio in an isolated local recognition phase."""
    preparing = monotonic()
    detector = await asyncio.to_thread(WakeDetector)
    resuming = returned is not None
    sent = monotonic()
    await ws.send_text("resume" if resuming else "standby")
    loop = asyncio.get_running_loop()
    renew_at = loop.time() + STANDBY_SECONDS
    next_ping = loop.time() + KEEPALIVE_SECONDS
    batch = bytearray()

    async def receive_before(limit=float("inf")):
        remaining = limit - loop.time()
        if remaining <= 0:
            return None
        try:
            event = await asyncio.wait_for(ws.receive(), min(FRAME_TIMEOUT, remaining))
        except TimeoutError:
            if loop.time() >= limit:
                return None
            raise
        if event["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(event.get("code", 1000))
        return event

    resume_deadline = loop.time() + PAUSE_TIMEOUT
    frames = reported = 0
    receive_max = detector_max = gap_max = 0.
    previous = None

    def report():
        nonlocal reported
        if frames > reported:
            audio_test_logger.info("Standby audio frames=%d gap_max_ms=%d receive_max_ms=%d detector_max_ms=%d",
                                   frames, round(1000 * gap_max), round(1000 * receive_max),
                                   round(1000 * detector_max))
            counts = detector.counts
            if isinstance(counts, dict):
                audio_test_logger.info(
                    "Standby wake partial=%d final=%d weak=%d other=%d unstable=%d reset=%d",
                    counts["partial"], counts["final"], counts["weak"], counts["other"],
                    counts["unstable"], counts["reset"])
            reported = frames

    try:
        while True:
            started = loop.time()
            event = await receive_before(resume_deadline if resuming else float("inf"))
            received = loop.time()
            if event is None or event.get("text") == "done":
                return False
            pcm = event.get("bytes")
            if resuming:
                # The first 16 kHz frame is the ordered boundary. Old 24 kHz
                # audio and playback receipts may already be in the TCP stream.
                receipt = event.get("text") or ""
                if (pcm is not None and len(pcm) == FRAME_BYTES
                        or receipt.startswith("played:") and receipt[7:].isdigit()):
                    continue
                if pcm is not None and len(pcm) == STANDBY_FRAME_BYTES:
                    resuming = False
                    now = monotonic()
                    audio_test_logger.info(
                        "Standby resumed detector_init_ms=%d first_pcm_ms=%d return_ms=%d",
                        round((sent - preparing) * 1000), round((now - sent) * 1000),
                        round((now - returned) * 1000))
            if pcm is None or len(pcm) != STANDBY_FRAME_BYTES:
                raise ValueError("Invalid standby packet")
            frames += 1
            receive_max = max(receive_max, received - started)
            if previous is not None:
                gap_max = max(gap_max, received - previous)
            previous = received
            batch.extend(pcm)
            if len(batch) < 5 * STANDBY_FRAME_BYTES:
                continue
            started = loop.time()
            detected = await asyncio.to_thread(detector.feed, bytes(batch))
            detector_max = max(detector_max, loop.time() - started)
            batch.clear()
            if loop.time() >= renew_at:
                if not await authorize(ws.headers["x-device-id"], ws.headers["authorization"]):
                    return False
                renew_at = loop.time() + STANDBY_SECONDS
            if detected:
                break
            # The reverse proxy times out after 100 s without upstream traffic.
            if loop.time() >= next_ping:
                report()
                await ws.send_text("waiting")
                next_ping = loop.time() + KEEPALIVE_SECONDS
    finally:
        report()

    waking = monotonic()
    await ws.send_text("wake")
    pause_deadline = loop.time() + PAUSE_TIMEOUT
    while True:
        event = await receive_before(pause_deadline)
        if event is None:
            raise TimeoutError("Standby pause acknowledgement timed out")
        if event.get("text") == "paused":
            audio_test_logger.info("Standby paused ack_ms=%d", round((monotonic() - waking) * 1000))
            return True
        if event.get("text") == "done":
            return False
        # Pending 16 kHz frames precede the acknowledgement and stay local.
        pcm = event.get("bytes")
        if pcm is None or len(pcm) != STANDBY_FRAME_BYTES:
            raise ValueError("Invalid standby pause packet")


async def audio_test(ws):
    """Echo synthetic PCM on the local server with bounded duration and volume."""
    frames = sent_frames = 0
    ended = False
    outcome = "error"
    last_received = last_sent = None
    receive_max = send_interval_max = send_duration_max = (0, 0)
    try:
        async with asyncio.timeout(AUDIO_TEST_SECONDS):
            await ws.send_text("ready")
            await ws.send_text("speaking")
            while True:
                event = await ws.receive()
                received = monotonic_ns()
                if event["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(event.get("code", 1000))
                pcm = event.get("bytes")
                command = event.get("text") or ""
                if command == "done":
                    outcome = "done"
                    return
                if command.startswith("played:"):
                    value = command.removeprefix("played:")
                    if value.isascii() and value.isdecimal() and len(value) <= 8:
                        continue
                if command == "end" and not ended:
                    ended = True
                    await ws.send_text("listening")
                    continue
                if ended or pcm is None or len(pcm) != AUDIO_TEST_FRAME_BYTES or frames >= AUDIO_TEST_FRAMES:
                    raise ValueError("Invalid audio test packet")
                frames += 1
                if last_received is not None:
                    interval = received - last_received
                    if receive_max[1] == 0 or interval > receive_max[0]:
                        receive_max = (interval, frames)
                last_received = received
                started = monotonic_ns()
                try:
                    await ws.send_bytes(pcm)
                finally:
                    # Measure a stalled or failed send as well as a successful one.
                    finished = monotonic_ns()
                    duration = finished - started
                    if send_duration_max[1] == 0 or duration > send_duration_max[0]:
                        send_duration_max = (duration, frames)
                sent_frames += 1
                if last_sent is not None:
                    interval = finished - last_sent
                    if send_interval_max[1] == 0 or interval > send_interval_max[0]:
                        send_interval_max = (interval, frames)
                last_sent = finished
    except WebSocketDisconnect:
        outcome = "peer_disconnected"
        raise
    except TimeoutError:
        outcome = "timeout"
        raise
    except ValueError:
        outcome = "protocol_error"
        raise
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        # A gap is attributed to its later frame, with zero used when no
        # interval was measured. Clock values and payloads stay local.
        audio_test_logger.info(
            "Audio test ended outcome=%s ended=%s received_frames=%d sent_frames=%d "
            "receive_interval_max_ms=%.3f receive_interval_max_frame=%d "
            "send_interval_max_ms=%.3f send_interval_max_frame=%d "
            "send_duration_max_ms=%.3f send_duration_max_frame=%d",
            outcome, ended, frames, sent_frames,
            receive_max[0] / 1_000_000, receive_max[1],
            send_interval_max[0] / 1_000_000, send_interval_max[1],
            send_duration_max[0] / 1_000_000, send_duration_max[1],
        )


class _ResumingSocket:
    """Consume stale microphone frames only until the replacement session is ready."""

    def __init__(self, socket):
        self.socket = socket
        self.drain = asyncio.create_task(self._discard())

    def __getattr__(self, name):
        return getattr(self.socket, name)

    async def _discard(self):
        while True:
            event = await self.socket.receive()
            if event["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(event.get("code", 1000))
            if event.get("text") == "done":
                return

    async def stop(self):
        if not self.drain.done():
            self.drain.cancel()
            await asyncio.gather(self.drain, return_exceptions=True)

    async def send_text(self, message):
        if message == "ready":
            await self.stop()
            if not self.drain.cancelled():
                self.drain.result()
                raise _Stopped()
        await self.socket.send_text(message)


class _Stopped(Exception):
    pass


class _LiveSocket:
    """Firmware accepts ready only while connecting, including after wake."""

    def __init__(self, socket):
        self.socket = socket
        self.ready = False
        self.started = monotonic()

    def __getattr__(self, name):
        return getattr(self.socket, name)

    async def send_text(self, message):
        if message == "ready" and self.ready:
            message = "listening"
        await self.socket.send_text(message)
        if message == "ready":
            self.ready = True
            audio_test_logger.info("Live connected startup_ms=%d",
                                   round((monotonic() - self.started) * 1000))


def create_app(key, review_loop=None, *, live=False):
    memory = DialogMemory()
    vectors = DialogVectors(key)

    async def expire_context():
        while True:
            await asyncio.sleep(30)
            memory.prune()

    @asynccontextmanager
    async def lifespan(app):
        stop = threading.Event()
        if review_loop and vectors.indexed and key:
            from .postgres.search import index_loop
            threading.Thread(target=index_loop, args=("/vault", vectors._embed, stop), daemon=True).start()
        if review_loop:
            thread = threading.Thread(target=review_loop, args=(key, stop), daemon=True)
            thread.start()
        expiry = asyncio.create_task(expire_context())
        try:
            yield
        finally:
            expiry.cancel()
            await asyncio.gather(expiry, return_exceptions=True)
            memory.clear()
            stop.set()
            if review_loop:
                await asyncio.to_thread(thread.join, 4)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    firmware_session = asyncio.Lock()
    mobile_session = asyncio.Lock()

    @app.websocket("/api/voice/audio-test")
    async def test_audio(ws: WebSocket):
        device = ws.headers.get("x-device-id")
        authorization = ws.headers.get("authorization")
        if (not device or not authorization or "origin" in ws.headers
                or ws.query_params):
            return await ws.close(code=1008)
        try:
            allowed = await authorize(device, authorization)
        except (ValueError, httpx.HTTPError):
            allowed = False
        if not allowed:
            return await ws.close(code=1008)
        await ws.accept()
        try:
            # Keep upgrade and first control frames separate for ESP-IDF.
            await asyncio.sleep(0.1)
            await audio_test(ws)
        except WebSocketDisconnect:
            return
        except Exception:
            await finish(ws, "error", 1011)
            return
        await finish(ws, "done", 1000)

    async def run_turn(ws, device, authorization, conversation):
        scope = (device, conversation) if conversation else device
        prior = await mobile_history(device, authorization, conversation) if conversation else ()
        if live:
            ws = _LiveSocket(ws)
        for attempt in range(3):
            stream = ws
            if attempt and (not live or ws.ready):
                await ws.send_text("clear")
                stream = _ResumingSocket(ws)
            try:
                if attempt:
                    await asyncio.sleep(.2 * attempt)
                stats = ModelUsage()
                async with connect(
                    LIVE_URL if live else f"wss://api.openai.com/v1/realtime?model={MODEL}",
                    additional_headers={"Authorization": f"Bearer {key}"},
                    proxy=None, open_timeout=6, close_timeout=2, logger=provider_logger,
                ) as provider:
                    exchange = live_bridge if live else bridge
                    options = {"key": key, "submit": live_submitter(device, authorization)} if live else {}
                    if live and conversation:
                        options["mobile"] = True
                    closed_at = await exchange(
                        stream, provider, stats, Path("/vault"), **options,
                        history=prior + memory.history(scope), semantic=vectors,
                        remember=lambda turn: memory.remember(scope, turn))
                return closed_at
            except _Stopped:
                break
            except (ProviderLost, ConnectionClosed, OSError, InvalidStatus) as exc:
                if isinstance(exc, InvalidStatus) and exc.response.status_code < 500:
                    raise
                if attempt == 2:
                    raise
                audio_test_logger.warning("Realtime reconnect attempt=%d cause=%s",
                                          attempt + 1, type(exc).__name__)
            finally:
                if stream is not ws:
                    await stream.stop()

    @app.websocket("/api/voice/realtime")
    async def realtime(ws: WebSocket):
        device = ws.headers.get("x-device-id")
        authorization = ws.headers.get("authorization")
        automatic = ws.headers.get("x-zateya-wake") == "1"
        conversation = ws.headers.get("x-conversation-id")
        if conversation is not None:
            try:
                if (automatic or len(ws.headers.getlist("x-conversation-id")) != 1
                        or str(uuid.UUID(conversation)) != conversation):
                    return await ws.close(code=1008)
            except ValueError:
                return await ws.close(code=1008)
        session = mobile_session if conversation else firmware_session
        persistent = live and automatic and ws.headers.getlist("x-zateya-resume") == ["1"]
        if (("x-zateya-resume" in ws.headers and not automatic)
                or ws.headers.getlist("x-zateya-resume") not in ([], ["1"])
                or ws.headers.getlist("x-zateya-wake") not in ([], ["1"])
                or not key or not device or not authorization or "origin" in ws.headers
                or ws.query_params or session.locked()):
            return await ws.close(code=1008)
        async with session:
            try:
                allowed = await authorize(device, authorization)
            except (ValueError, httpx.HTTPError):
                allowed = False
            if not allowed:
                return await ws.close(code=1008)
            await ws.accept()
            try:
                returned = None
                while True:
                    if automatic and not await standby(ws, returned):
                        break
                    closed_at = await run_turn(ws, device, authorization, conversation)
                    if not persistent or closed_at is None:
                        break
                    released = monotonic()
                    if not await authorize(device, authorization):
                        break
                    audio_test_logger.info("Live released cleanup_ms=%d auth_ms=%d",
                                           round((released - closed_at) * 1000),
                                           round((monotonic() - released) * 1000))
                    returned = closed_at
            except WebSocketDisconnect:
                return
            except Exception as exc:
                logger.warning("Realtime session stopped (%s)", type(exc).__name__)
                await finish(ws, "error", 1011)
                return
            await finish(ws, "done", 1000)

    return app
