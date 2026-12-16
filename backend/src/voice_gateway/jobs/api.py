"""Streaming HTTP endpoints for authenticated, asynchronous voice turns."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import os
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from ..knowledge.store import KnowledgeStore
from .auth import owns_device
from .store import JobConflict, VoiceJobStore
from .worker import VoiceJobWorker


def install_voice_job_routes(
    app: FastAPI,
    store: VoiceJobStore,
    worker: VoiceJobWorker,
    device_tokens: dict[str, str],
    *,
    reset_device: Callable[[str], object] | None = None,
    git_status: Callable[[], dict] | None = None,
    resolve_mp3_profile: Callable[[str], object] | None = None,
    knowledge: KnowledgeStore | None = None,
) -> None:
    async def authenticate(request: Request) -> str:
        device_id = request.headers.get("X-Device-Id", "")
        if not device_id or not owns_device(
            device_id, request.headers.get("Authorization"), device_tokens
        ):
            raise HTTPException(status_code=401, detail={"error": "unauthorized"})
        return device_id

    @app.get("/api/voice/auth", include_in_schema=False)
    async def ingress_auth(request: Request):
        await authenticate(request)
        return Response(status_code=204)

    def stream_info(job: dict, source=None):
        if job['status'] not in ('synthesizing','ready') or not job.get('audio_path'):
            return None
        folder = Path(job['audio_path']).resolve().parent
        if store.archive_root.resolve() not in folder.parents:
            return None
        try:
            marker = folder / 'reply-stream.json'
            if marker.stat().st_size > 512:
                return None
            data = json.loads(marker.read_text())
            codec = data.get('codec', 'wav')
            if codec not in ('wav', 'mp3'):
                return None
            available = data.get('available_bytes') if codec == 'mp3' else data['size']
            if type(available) is not int or not 0 < available <= 16*1024*1024:
                return None
            expected = None if codec == 'mp3' else available
            final = folder / ('reply.' + codec)
            path = final if job['status'] == 'ready' else folder / ('reply.' + codec + '.part')
            if source is not None:
                # Once claimed, the descriptor survives the producer's rename.
                actual_size = os.fstat(source.fileno()).st_size
            else:
                if not path.exists() and final.exists():
                    path = final
                try:
                    actual_size = path.stat().st_size
                except FileNotFoundError:
                    # A producer may rename between exists() and stat(), before
                    # the durable READY transition. Probe final independently.
                    path = final
                    actual_size = final.stat().st_size
            if actual_size < (available if codec == 'mp3' else 45):
                return None
            return path, expected, codec, available
        except (OSError, ValueError, KeyError, TypeError):
            if job['status'] == 'ready' and job.get('result_json'):
                try:
                    path = Path(job['result_json']).resolve()
                    size = path.stat().st_size
                    if store.archive_root.resolve() in path.parents and 44 < size <= 16*1024*1024 and path.suffix == '.wav':
                        return path, size, 'wav', size
                except OSError:
                    pass
            return None

    def status_payload(job: dict) -> dict:
        payload = {
            "turn_id": job["turn_id"],
            "request_id": job["request_id"],
            "status": job["status"],
        }
        if job.get('audio_stream_claimed'):payload['audio_stream_consumed']=True
        elif (info := stream_info(job)):
            payload['audio_stream_ready']=True
            payload['audio_codec']=info[2]
        if job.get("error_code"):
            payload["error"] = job["error_code"]
        if job["status"] == "ready" and job.get("follow_up"):
            payload["follow_up"] = job["follow_up"]
        if job["status"]=="ready" and job.get("answer"):
            payload["answer_url"] = f"/api/voice/turns/{job['turn_id']}/answer"
        return payload

    async def lookup_status(job: dict, *, compact: bool = False) -> JSONResponse:
        if compact:
            payload = {"turn_id": job["turn_id"], "status": job["status"]}
        else:
            payload = status_payload(job)
        if knowledge is not None and job["status"] == "ready" and not (
            job.get("error_code") or job.get("follow_up")
        ):
            operation = await asyncio.to_thread(
                knowledge.completed_operation, job["device_id"], job["request_id"]
            )
            if operation in {"capture", "amend", "query", "plan", "build", "organize", "none"}:
                payload["processed"] = True
            if operation in {"capture", "amend"}:
                payload["note_saved"] = True
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/voice/history")
    async def history(request: Request):
        device_id=await authenticate(request)
        return JSONResponse({"turns":[status_payload(job) for job in store.history(device_id)]},
                            headers={"Cache-Control":"private, no-store"})

    @app.get("/api/voice/turns/{turn_id}/answer")
    async def answer(request: Request,turn_id: str):
        device_id=await authenticate(request)
        try:
            turn_id=str(uuid.UUID(turn_id))
        except ValueError:
            raise HTTPException(status_code=404,detail={"error":"not_found"}) from None
        job=store.get_owned(device_id,turn_id)
        if not job or job["status"]!="ready" or not job.get("answer"):
            raise HTTPException(status_code=404,detail={"error":"not_found"})
        return JSONResponse(job["answer"],headers={"Cache-Control":"private, no-store"})

    @app.post("/api/voice/turns", status_code=202)
    async def upload_turn(request: Request):
        device_id = await authenticate(request)
        raw_request_id = request.headers.get("X-Request-Id", "")
        try:
            request_id = str(uuid.UUID(raw_request_id))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail={"error": "invalid_request_id"}) from None
        codecs = {item.strip() for item in request.headers.get('X-Audio-Codecs', '').split(',')}
        generation = request.headers.get('X-Cue-Generation') or None
        audio_codec = 'wav'
        if 'mp3' in codecs:
            if resolve_mp3_profile is None or not generation:
                raise HTTPException(status_code=409, detail={"error":"cue_generation_update_required"})
            try:
                resolve_mp3_profile(generation)
            except ValueError:
                raise HTTPException(status_code=409, detail={"error":"cue_generation_update_required"}) from None
            audio_codec = 'mp3'
        elif generation:
            raise HTTPException(status_code=400, detail={"error":"invalid_audio_codec"})
        try:
            is_new, job = store.claim_upload(device_id, request_id, answer_to=request.headers.get("X-Answer-To"),
                audio_codec=audio_codec, cue_generation=generation)
        except JobConflict as exc:
            raise HTTPException(status_code=400 if str(exc) == "invalid_answer_to" else 409, detail={"error": str(exc)}) from None

        stage_path = (
            Path(job["upload_path"])
            if is_new
            else store.staging / f"duplicate-{uuid.uuid4().hex}.part"
        )
        size = 0
        digest = hashlib.sha256()
        try:
            content_length = request.headers.get("content-length")
            if content_length and int(content_length) > store.max_bytes:
                raise JobConflict("audio_too_large")
            with stage_path.open("wb") as output:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > store.max_bytes:
                        raise JobConflict("audio_too_large")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if size == 0 or size % 2:
                raise JobConflict("audio_invalid")
            audio_hash = digest.hexdigest()
            if not is_new:
                store.verify_duplicate(device_id, request_id, audio_hash)
                old = store.get_by_request(device_id, request_id)
                return JSONResponse(status_code=202, content=status_payload(old))
            completed = store.complete_upload(
                device_id,
                request_id,
                stage_path=stage_path,
                size=size,
                digest=audio_hash,
            )
            try:
                await worker.enqueue(completed["turn_id"])
            except (RuntimeError, asyncio.QueueFull):
                # The durable queued row is recovered by the next worker start.
                pass
            return JSONResponse(status_code=202, content=status_payload(completed))
        except JobConflict as exc:
            stage_path.unlink(missing_ok=True)
            if is_new:
                store.mark_upload_failed(job["turn_id"], str(exc))
            status = 413 if str(exc) == "audio_too_large" else 400
            if str(exc) in {"upload_in_progress", "idempotency_conflict", "agent_busy"}:
                status = 429 if str(exc) == "agent_busy" else 409
            raise HTTPException(status_code=status, detail={"error": str(exc)}) from None
        except Exception:
            stage_path.unlink(missing_ok=True)
            if is_new:
                store.mark_upload_failed(job["turn_id"], "audio_receive_failed")
            raise

    @app.get("/api/voice/requests/{request_id}")
    async def lookup_request(request: Request, request_id: str):
        device_id = await authenticate(request)
        try:
            request_id = str(uuid.UUID(request_id))
        except ValueError:
            raise HTTPException(status_code=404, detail={"error": "not_found"}) from None
        job = store.get_by_request(device_id, request_id)
        if job is None:
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        return await lookup_status(job, compact=request.query_params.get("receipt") == "1")

    @app.get("/api/voice/turns/{turn_id}")
    async def get_turn(request: Request, turn_id: str):
        device_id = await authenticate(request)
        try:
            turn_id = str(uuid.UUID(turn_id))
        except ValueError:
            raise HTTPException(status_code=404, detail={"error": "not_found"}) from None
        job = store.get_owned(device_id, turn_id)
        if job is None:
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        return await lookup_status(job)

    @app.get("/api/voice/turns/{turn_id}/audio")
    async def get_audio(request: Request, turn_id: str):
        device_id = await authenticate(request)
        job = store.get_owned(device_id, turn_id)
        if job is None:
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        if request.query_params.get('stream')=='1':
            info=stream_info(job)
            if info is None:raise HTTPException(status_code=409,detail={"error":"audio_not_ready"})
            path,expected,codec,available=info
            if codec == 'mp3' and 'audio/mpeg' not in request.headers.get('accept', ''):
                raise HTTPException(status_code=406, detail={"error":"audio_codec_not_accepted"})
            try:
                try:
                    source=path.open('rb')
                except FileNotFoundError:
                    # The same rename may happen after stream_info returned.
                    source=(path.parent / ('reply.' + codec)).open('rb')
            except OSError:
                raise HTTPException(status_code=409,detail={"error":"audio_not_ready"}) from None
            if not store.claim_audio_stream(device_id,turn_id):
                source.close();raise HTTPException(status_code=409,detail={"error":"audio_stream_consumed"})
            async def chunks():
                sent=0;deadline=time.monotonic()+180
                try:
                    while True:
                        current=store.get_owned(device_id,turn_id)
                        if not current or current['status'] not in ('synthesizing','ready'):
                            raise RuntimeError('audio stream interrupted')
                        if time.monotonic()>deadline:raise RuntimeError('audio stream deadline')
                        if await request.is_disconnected():return
                        limit = expected
                        if codec == 'mp3':
                            latest = stream_info(current, source)
                            if latest is None or latest[2] != 'mp3':
                                raise RuntimeError('audio stream metadata unavailable')
                            limit = latest[3]
                        if sent<limit:
                            data=await asyncio.to_thread(source.read,min(4096,limit-sent))
                            if data:sent+=len(data);yield data;continue
                        if current['status']=='ready':
                            if sent!=limit or source.read(1):raise RuntimeError('audio stream length mismatch')
                            return
                        await asyncio.sleep(.02)
                finally:source.close()
            return StreamingResponse(chunks(),media_type='audio/mpeg' if codec == 'mp3' else 'audio/wav',headers={
                'Cache-Control':'private, no-store','X-Accel-Buffering':'no'})
        if job["status"] != "ready" or not job.get("result_json"):
            raise HTTPException(status_code=409, detail={"error": "audio_not_ready"})
        path = Path(job["result_json"]).resolve()
        if store.archive_root.resolve() not in path.parents or not path.is_file():
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        codec = 'mp3' if path.suffix == '.mp3' else 'wav'
        if codec == 'mp3':
            # MP3 playback always passes the durable one-shot claim path above.
            # Legacy WAV downloads retain their pre-migration contract.
            raise HTTPException(status_code=409, detail={"error":"audio_stream_required"})
        return FileResponse(path, media_type='audio/mpeg' if codec == 'mp3' else 'audio/wav',
                            filename='reply.' + codec, headers={'Cache-Control':'private, no-store'})

    @app.post("/api/voice/turns/{turn_id}/cancel")
    async def cancel_turn(request: Request, turn_id: str):
        device_id = await authenticate(request)
        try:
            turn_id = str(uuid.UUID(turn_id))
        except ValueError:
            raise HTTPException(status_code=404, detail={"error": "not_found"}) from None
        status = store.cancel(device_id, turn_id)
        if status is None:
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        if status == "cancelled":
            await worker.cancel(turn_id)
        job = store.get_owned(device_id, turn_id)
        return status_payload(job)

    @app.post("/api/voice/sessions/reset")
    async def reset_session(request: Request):
        device_id = await authenticate(request)
        # This check and the synchronous generation advance below execute
        # without yielding, so upload cannot slip into the reset boundary.
        if store.device_busy(device_id):
            raise HTTPException(status_code=409, detail={"error": "device_busy"})
        if reset_device is None:
            raise HTTPException(status_code=503, detail={"error": "agent_reset_unavailable"})
        result = reset_device(device_id)
        if hasattr(result, "__await__"):
            await result
        return {"device_id": device_id, "status": "reset"}

    @app.get("/api/voice/knowledge/git")
    async def knowledge_git_status(request: Request):
        await authenticate(request)
        if git_status is None:
            raise HTTPException(status_code=503, detail={"error": "git_status_unavailable"})
        return git_status()
