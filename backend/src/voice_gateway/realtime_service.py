"""Authenticated voice socket in the semantic worker, never in the recorder."""
import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os
from pathlib import Path
import threading

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect

from .realtime_budget import shared_budget
from .realtime_bridge import bridge

logger = logging.getLogger(__name__)
MODEL = 'gpt-realtime-2.1'


async def authorize(device, authorization):
    port = int(os.environ.get("VOICE_BIND_PORT", "8080"))
    async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
        response = await client.get(
            f"http://backend:{port}/api/voice/auth",
            headers={"Authorization": authorization, "X-Device-Id": device},
        )
        return response.status_code == 204


def create_app(key, review_loop=None):
    @asynccontextmanager
    async def lifespan(app):
        stop = threading.Event()
        if review_loop:
            thread = threading.Thread(target=review_loop, args=(key, stop), daemon=True)
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if review_loop:
                await asyncio.to_thread(thread.join, 4)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    session = asyncio.Lock()

    @app.websocket("/api/voice/realtime")
    async def realtime(ws: WebSocket):
        device = ws.headers.get("x-device-id")
        authorization = ws.headers.get("authorization")
        if (not key or not device or not authorization or "origin" in ws.headers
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
                with shared_budget(Path("/data/index/semantic.sqlite")) as budget:
                    async with connect(
                        f"wss://api.openai.com/v1/realtime?model={MODEL}",
                        additional_headers={"Authorization": f"Bearer {key}"},
                        proxy=None, open_timeout=10, close_timeout=2,
                    ) as provider:
                        await bridge(ws, provider, budget, Path("/vault"))
                await ws.send_text("done")
            except WebSocketDisconnect:
                return
            except Exception as exc:
                logger.warning("Realtime session stopped (%s)", type(exc).__name__)
                with suppress(WebSocketDisconnect, RuntimeError):
                    await ws.send_text("error")
                    await ws.close(code=1011)
                return
            await ws.close()

    return app
