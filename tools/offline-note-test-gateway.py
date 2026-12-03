#!/usr/bin/env python3
"""Run the hardware acceptance gateway against fresh local state and no providers."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import math
import os
import struct
import sys
import tempfile
import wave
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.src.voice_gateway.jobs.api import install_voice_job_routes
from backend.src.voice_gateway.jobs.store import VoiceJobStore
from backend.src.voice_gateway.jobs.worker import VoiceJobWorker
from backend.src.voice_gateway.knowledge.store import KnowledgeStore
from backend.src.voice_gateway.models.hermes_response import HermesNote


def create_gateway(root: Path, tokens: dict[str, str]) -> FastAPI:
    archive = root / "archive"
    vault = root / "vault"
    vault.mkdir()
    jobs = VoiceJobStore(root / "voice-jobs.sqlite", archive)
    knowledge = KnowledgeStore(vault, root / "knowledge-state")

    def record_note(job: dict) -> Path:
        audio = Path(job["audio_path"])
        with audio.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        transcript = f"Изолированная проверка диктовки. SHA-256 аудио {digest}."
        source_id = knowledge.capture(job, transcript, defer=True)
        note = HermesNote(
            create=True,
            title=f"Offline test {job['request_id']}",
            content=transcript,
            knowledge={"operation": "capture"},
        )
        knowledge.publish(
            source_id, job["device_id"], note,
            knowledge.context(job["device_id"], source_id, transcript), "Сохранено.",
        )

        reply = audio.with_name("reply.wav")
        sample_rate = 24_000
        with wave.open(str(reply), "wb") as stream:
            stream.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
            stream.writeframes(b"".join(
                struct.pack("<h", round(2000 * math.sin(math.tau * 440 * i / sample_rate)))
                for i in range(sample_rate // 10)
            ))
        return reply

    async def process(job: dict, report) -> Path:
        report("thinking")
        return await asyncio.to_thread(record_note, job)

    worker = VoiceJobWorker(jobs, process)

    @asynccontextmanager
    async def lifespan(_app):
        await worker.start()
        try:
            yield
        finally:
            await worker.close()

    app = FastAPI(title="Isolated offline note test gateway", lifespan=lifespan)
    install_voice_job_routes(app, jobs, worker, tokens, knowledge=knowledge)

    @app.middleware("http")
    async def simulate_offline(request: Request, call_next):
        if (root / "OFFLINE").exists():
            return JSONResponse({"status": "test_gateway_offline"}, status_code=503)
        return await call_next(request)

    @app.get("/health/ready")
    async def health_ready():
        return {"status": "ready"}

    return app


class DropFirstUploadResponse:
    """Close the connection before sending the first accepted upload's body."""

    def __init__(self, app):
        self.app = app
        self.pending = True

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != "/api/voice/turns"
        ):
            await self.app(scope, receive, send)
            return
        drop_body = False

        async def send_with_drop(message):
            nonlocal drop_body
            if (
                message["type"] == "http.response.start"
                and message["status"] == 202
                and self.pending
            ):
                self.pending = False
                drop_body = True
                # Preserve Content-Length so the client sees a truncated response.
                message = {**message, "headers": [*message["headers"], (b"connection", b"close")]}
            if not drop_body or message["type"] == "http.response.start":
                await send(message)

        # Uvicorn closes the socket if the app returns without completing the response.
        await self.app(scope, receive, send_with_drop)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Local interface or IP address to bind")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--cert", required=True, type=Path, help="TLS certificate chain PEM")
    parser.add_argument("--key", required=True, type=Path, help="TLS private key PEM")
    parser.add_argument("--drop-first-upload-response", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    for path in (args.cert, args.key):
        if not path.is_file():
            parser.error(f"not a file: {path}")
    device_id = os.environ.get("OFFLINE_TEST_DEVICE_ID", "")
    token = os.environ.get("OFFLINE_TEST_DEVICE_TOKEN", "")
    if any(not value or not value.isascii() or not value.isprintable() or " " in value
           for value in (device_id, token)):
        parser.error("set OFFLINE_TEST_DEVICE_ID and OFFLINE_TEST_DEVICE_TOKEN for the test device")

    root = Path(tempfile.mkdtemp(prefix="zateya-offline-note-test-"))
    gateway = create_gateway(root, {device_id: token})
    app = DropFirstUploadResponse(gateway) if args.drop_first_upload_response else gateway
    print(f"Isolated test state: {root} (touch OFFLINE here to pause the gateway)", flush=True)
    uvicorn.run(
        app, host=args.host, port=args.port, ssl_certfile=str(args.cert),
        ssl_keyfile=str(args.key), proxy_headers=False,
    )


if __name__ == "__main__":
    main()
