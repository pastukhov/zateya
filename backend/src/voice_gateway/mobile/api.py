"""Authenticated, bounded mobile uploads and owner-only result polling."""
import asyncio
import json
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from ..jobs.auth import owns_device
from .store import Conflict, Turn

PREFIX = "/api/voice/mobile"
MAX_AUDIO_BYTES = 19_200_000
MAX_TEXT_CHARS = 4_000


def fail(status, code, **fields):
    raise HTTPException(status, detail={"error": code, **fields})


def identifier(raw):
    try:
        value = str(UUID(raw))
    except (ValueError, TypeError):
        fail(400, "invalid_id")
    if value != raw:
        fail(400, "invalid_id")
    return value


async def read_payload(request, kind):
    media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media != ("application/json" if kind == "text" else "application/octet-stream"):
        fail(415, "invalid_content_type")
    data = bytearray()
    limit = 65536 if kind == "text" else MAX_AUDIO_BYTES
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            fail(413, "payload_too_large")
        data.extend(chunk)
    if kind == "text":
        try:
            body = json.loads(data.decode())
            if not isinstance(body, dict) or set(body) != {"text"}:
                fail(400, "invalid_text")
            text = body["text"]
            if not isinstance(text, str) or not text.strip() or "\0" in text:
                fail(400, "invalid_text")
            if len(text) > MAX_TEXT_CHARS:
                fail(413, "payload_too_large")
            return text.encode()
        except (ValueError, RecursionError):
            fail(400, "invalid_text")
    if not data or len(data) % 2:
        fail(400, "invalid_audio")
    return bytes(data)


def present(job):
    return dict(request_id=job.turn.request_id, conversation_id=job.turn.conversation_id,
                turn_id=job.turn_id, status=job.status, transcript=job.transcript,
                reply=job.reply, processed=job.processed, note_saved=job.note_saved,
                audio_ready=job.audio_ready, error=job.error, question=job.question,
                resolution=job.resolution)


def install_mobile_routes(app, store, worker, device_tokens):
    def owner(request):
        device = request.headers.get("x-device-id")
        auth = request.headers.get("authorization", "")
        if not device or not auth.isascii() or not owns_device(device, auth, device_tokens):
            fail(401, "unauthorized")
        return device

    def lookup(request, request_id):
        job = store.get(owner(request), identifier(request_id))
        if not job:
            fail(404, "not_found")
        return job

    @app.get(PREFIX + "/profile")
    def profile(request: Request):
        return dict(device_id=owner(request), api_version=1,
                    max_audio_bytes=MAX_AUDIO_BYTES, max_text_chars=MAX_TEXT_CHARS)

    # Internal to the semantic worker. Excluded from the proxy allowlist.
    @app.get(PREFIX + "/history", include_in_schema=False)
    def history(request: Request):
        return store.history(owner(request), identifier(request.headers.get("x-conversation-id")))

    @app.post(PREFIX + "/turns", status_code=202)
    async def accept(request: Request):
        device = owner(request)
        kind = request.headers.get("x-kind")
        if kind not in {"text", "recording"}:
            fail(400, "invalid_kind")
        turn = Turn(identifier(request.headers.get("x-request-id")),
                    identifier(request.headers.get("x-conversation-id")), kind,
                    identifier(request.headers["x-answer-to"]) if "x-answer-to" in request.headers else None)
        data = await read_payload(request, kind)
        try:
            job = await asyncio.to_thread(store.accept, device, turn, data)
        except Conflict as exc:
            fail(429 if str(exc) == "queue_full" else 409, str(exc), question=exc.question)
        worker.wake.set()
        return present(job)

    @app.get(PREFIX + "/requests/{request_id}")
    def result(request: Request, request_id: str):
        return present(lookup(request, request_id))

    @app.get(PREFIX + "/requests/{request_id}/audio")
    def audio(request: Request, request_id: str):
        job = lookup(request, request_id)
        path = store.directory(job) / "reply.wav"
        if not job.audio_ready or not path.is_file():
            fail(404, "not_found")
        return FileResponse(path, media_type="audio/wav")
