"""OpenAI-compatible TTS client over httpx (ТЗ sections 28, 29, 31, 33).

Concrete transport for the
:class:`~backend.src.voice_gateway.tts.base.TTSProvider` contract.
``synthesize`` POSTs to the configured (already-full) TTS endpoint URL
with a JSON body of ``model``/``voice``/``input`` and writes WAV to
``out_path``, wrapping raw PCM responses when requested.

Unlike the STT and Hermes transports, this contract's ``synthesize`` is
synchronous end to end, so the adapter is built on ``httpx.Client``
rather than ``httpx.AsyncClient`` (ТЗ architecture note: sync `httpx.Client`
injected via constructor so tests can use ``httpx.MockTransport``).

Timeout policy (ТЗ section 31): a single ``TTS_TIMEOUT`` (default 60 s)
covers the whole request via ``httpx.Timeout``. Retries are intentionally
absent. The API key is never logged, put into exception text, or
embedded in URLs (ТЗ section 33).
"""
from __future__ import annotations

import logging
import time
import wave
import tempfile
import threading
import socket
from contextlib import contextmanager
from io import BytesIO
from email.message import Message
from pathlib import Path

import httpx

from backend.common.error_codes import ErrorCode
from backend.src.voice_gateway.logging_config import log_stage_event
from backend.src.voice_gateway.models import TTSResult
from backend.src.voice_gateway.tts.base import TTSProvider, TTSProviderError
from backend.src.voice_gateway.tts.config import TTSConfig
from backend.src.voice_gateway.tts.wav import normalize_wav
from .marin_profile import ENDPOINT, SOCKET
from backend.src.voice_gateway.tts.streaming import FiniteWavWriter,MAX_TTS_BYTES
from backend.src.voice_gateway.usage.models import CallContext, Cost, UsageObservation
from backend.src.voice_gateway.usage.recorder import UsageRecorder

logger = logging.getLogger(__name__)

_SUPPORTED_SAMPLE_RATES = (16000, 24000)


class OpenAICompatibleTTS(TTSProvider):
    """Talks to any OpenAI-compatible TTS endpoint (``base_url`` is the
    full endpoint URL — no suffix is appended, ТЗ section 33)."""

    def __init__(
        self,
        config: TTSConfig,
        client: httpx.Client | None = None,
        usage_recorder: UsageRecorder | None = None,
    ) -> None:
        self._config = config
        # httpx.Timeout(float) applies the same bound to every phase the
        # client supports (connect/read/write/pool) — ТЗ section 31.
        if client is None and config.base_url == ENDPOINT:
            self._client = httpx.Client(transport=httpx.HTTPTransport(uds=SOCKET),
                                        trust_env=False, timeout=config.timeout)
        else:
            self._client = client or httpx.Client(timeout=httpx.Timeout(config.timeout))
        self._owns_client = client is None
        self._usage_recorder = usage_recorder

    def synthesize(
        self,
        text: str,
        out_path: Path,
        *,
        turn_id: str | None = None,
        device_id: str | None = None,
        context: CallContext | None = None,
        audio_ready=None,
        cancel_event=None,
    ) -> TTSResult:
        actual_context = context or CallContext(turn_id or "unknown", "recorder", "tts",
                                                self._config.model)
        call_id = self._usage_recorder.begin_call(actual_context) if self._usage_recorder else None
        usage = UsageObservation(text_characters=len(text))
        started_at = time.monotonic()
        try:
            result = self._synthesize_untracked(
                text, out_path, turn_id=turn_id, device_id=device_id,
                audio_ready=audio_ready,cancel_event=cancel_event
            )
        except TTSProviderError as exc:
            if self._usage_recorder is not None:
                outcome = "timeout" if isinstance(exc.__cause__, httpx.TimeoutException) else "error"
                self._usage_recorder.finish_call(
                    call_id, outcome=outcome, elapsed_seconds=time.monotonic() - started_at,
                    usage=usage, cost=Cost(None, None, "unknown"),
                )
            raise
        if self._usage_recorder is not None:
            self._usage_recorder.finish_call(
                call_id, outcome="success", elapsed_seconds=time.monotonic() - started_at,
                usage=usage, cost=self._usage_recorder.price(actual_context, usage),
            )
        return result

    def _synthesize_untracked(
        self,
        text: str,
        out_path: Path,
        *,
        turn_id: str | None = None,
        device_id: str | None = None,
        audio_ready=None,
        cancel_event=None,
    ) -> TTSResult:
        """Synthesize ``text`` into the WAV file at ``out_path``.

        Raises :class:`TTSProviderError` for transport failures, timeouts,
        non-2xx responses, non-WAV bodies and WAV bodies whose sample rate
        is not one of the supported rates (pipeline maps this to status
        ``tts_failed``, ТЗ section 32).

        ``turn_id``/``device_id`` are optional, keyword-only, and default
        to ``None`` — this class has no turn context of its own today (TTS
        is not yet wired into ``app.py``'s ``voice_turn`` handler, ТЗ §33
        card scope), so they are accepted here purely so a future call
        site (once TTS is wired in) can pass the turn's identifiers through
        for structured logging (:func:`log_stage_event`) without breaking
        this method's existing signature/callers.
        """
        stage_start = time.perf_counter()
        headers = {}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        payload = {
            "model": self._config.model,
            "voice": self._config.voice,
            "input": text,
            "response_format": self._config.response_format,
        }
        if self._config.instructions:
            payload["instructions"] = self._config.instructions
        if self._config.language_code:
            payload["provider"] = {"options": {"elevenlabs": {"language_code": self._config.language_code}}}
        if self._config.response_format == "mp3":
            return self._stream_mp3(payload, headers, out_path, audio_ready, cancel_event)
        if audio_ready is not None:
            return self._stream_synthesize(payload,headers,out_path,audio_ready,cancel_event,turn_id,device_id,stage_start)
        try:
            response = self._client.post(
                self._config.base_url,
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(self._config.timeout),
            )
        except httpx.HTTPError as exc:
            log_stage_event(
                logger, "tts", turn_id=turn_id, device_id=device_id,
                duration_ms=int(round((time.perf_counter() - stage_start) * 1000)),
                status=ErrorCode.TTS_FAILED.value,
                error=exc.__class__.__name__,
            )
            raise TTSProviderError(
                f"tts request failed: {exc.__class__.__name__}"
            ) from exc

        if response.status_code >= 400:
            logger.warning("tts returned HTTP %s", response.status_code)
            log_stage_event(
                logger, "tts", turn_id=turn_id, device_id=device_id,
                duration_ms=int(round((time.perf_counter() - stage_start) * 1000)),
                status=ErrorCode.TTS_FAILED.value,
                error=f"tts returned HTTP {response.status_code}",
            )
            raise TTSProviderError(f"tts returned HTTP {response.status_code}")

        body = response.content
        if not body:
            log_stage_event(
                logger, "tts", turn_id=turn_id, device_id=device_id,
                duration_ms=int(round((time.perf_counter() - stage_start) * 1000)),
                status=ErrorCode.TTS_FAILED.value,
                error="tts returned an empty response body",
            )
            raise TTSProviderError("tts returned an empty response body")

        try:
            if self._config.response_format == "pcm":
                body = self._pcm_to_wav(body, response.headers.get("content-type", ""))
            body = normalize_wav(body)
            sample_rate = self._validate_wav(body)
        except TTSProviderError as exc:
            log_stage_event(
                logger, "tts", turn_id=turn_id, device_id=device_id,
                duration_ms=int(round((time.perf_counter() - stage_start) * 1000)),
                status=ErrorCode.TTS_FAILED.value,
                error=str(exc),
            )
            raise

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(body)
        log_stage_event(
            logger, "tts", turn_id=turn_id, device_id=device_id,
            duration_ms=int(round((time.perf_counter() - stage_start) * 1000)),
            status="success",
        )
        return TTSResult(wav_path=out_path, sample_rate=sample_rate)

    def _stream_synthesize(self,payload,headers,out_path,audio_ready,cancel_event,turn_id,device_id,stage_start):
        writer=FiniteWavWriter(out_path,audio_ready)
        try:
            with tempfile.SpooledTemporaryFile(max_size=65536) as raw:
                with self._client.stream("POST",self._config.base_url,json=payload,headers=headers,
                        timeout=httpx.Timeout(self._config.timeout)) as response:
                    if response.status_code>=400:raise TTSProviderError(f"tts returned HTTP {response.status_code}")
                    if self._config.response_format=="pcm":
                        media=Message();media['content-type']=response.headers.get('content-type','')
                        if media.get_content_type() not in {'audio/pcm','application/octet-stream','audio/wav','audio/x-wav','audio/wave'}:
                            raise TTSProviderError('tts returned an unexpected PCM content type')
                    total=0
                    for block in response.iter_bytes():
                        if cancel_event is not None and cancel_event.is_set():raise TTSProviderError("tts cancelled")
                        total+=len(block)
                        if total>MAX_TTS_BYTES:raise TTSProviderError("tts response exceeds size limit")
                        raw.write(block);writer.feed(block)
                    if cancel_event is not None and cancel_event.is_set():raise TTSProviderError("tts cancelled")
                    if not total:raise TTSProviderError("tts returned an empty response body")
                    early=writer.finish()
                    if not early:
                        raw.seek(0);body=raw.read()
                        if self._config.response_format=="pcm":body=self._pcm_to_wav(body,response.headers.get("content-type",""))
                        body=normalize_wav(body);out_path.parent.mkdir(parents=True,exist_ok=True);out_path.write_bytes(body)
                rate=24000 if early else self._validate_wav(body)
        except (httpx.HTTPError,TTSProviderError,OSError) as exc:
            writer.abort()
            log_stage_event(logger,"tts",turn_id=turn_id,device_id=device_id,
                duration_ms=int((time.perf_counter()-stage_start)*1000),status=ErrorCode.TTS_FAILED.value,error=exc.__class__.__name__)
            if isinstance(exc,TTSProviderError):raise
            raise TTSProviderError(f"tts request failed: {exc.__class__.__name__}") from exc
        except BaseException:
            writer.abort();raise
        log_stage_event(logger,"tts",turn_id=turn_id,device_id=device_id,
            duration_ms=int((time.perf_counter()-stage_start)*1000),status="success")
        return TTSResult(wav_path=out_path,sample_rate=rate)

    @contextmanager
    def _mp3_response(self, payload, headers, check):
        """An unresponsive header read must not hold cancellation hostage.

        Only header acquisition runs in the helper. It never receives an output
        path and cannot publish late audio. On cancellation it closes any eventual
        response itself; underlying transport phase timeouts still bound the read.
        """
        lock = threading.Lock()
        ready = threading.Event()
        state = {'abandoned': False}
        context = self._client.stream('POST', self._config.base_url, json=payload,
            headers=headers, timeout=httpx.Timeout(self._config.timeout))
        def open_headers():
            try:
                response = context.__enter__()
            except BaseException as error:
                with lock:
                    state['error'] = error
                ready.set()
                return
            with lock:
                abandoned = state['abandoned']
                if not abandoned:
                    state['response'] = response
            if abandoned:
                context.__exit__(None, None, None)
            ready.set()
        threading.Thread(target=open_headers, daemon=True, name='tts-mp3-headers').start()
        try:
            while not ready.wait(0.025):
                check()
            check()
            if 'error' in state:
                raise state['error']
        except BaseException:
            with lock:
                state['abandoned'] = True
                response = state.get('response')
            if response is not None:
                context.__exit__(None, None, None)
            raise
        try:
            yield state['response']
        finally:
            context.__exit__(None, None, None)

    def _stream_mp3(self, payload, headers, out_path, audio_ready, cancel_event):
        from backend.src.voice_gateway.tts.mp3 import MP3Parser
        parser = MP3Parser()
        deadline = time.monotonic() + self._config.timeout
        def check():
            if cancel_event is not None and cancel_event.is_set():
                raise TTSProviderError("tts cancelled")
            if time.monotonic() >= deadline:
                raise TTSProviderError("tts MP3 deadline exceeded")
        try:
            check()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with self._mp3_response(payload, headers, check) as response:
                if response.status_code >= 400:
                    raise TTSProviderError(f"tts returned HTTP {response.status_code}")
                stopped = threading.Event()
                def interrupt_read():
                    while not stopped.wait(0.025):
                        if (cancel_event is not None and cancel_event.is_set()) or time.monotonic() >= deadline:
                            # Closing a file descriptor from another thread need not
                            # interrupt recv. Shutdown the transport socket first.
                            network = response.extensions.get('network_stream')
                            sock = network.get_extra_info('socket') if network is not None else None
                            if sock is not None:
                                try:
                                    sock.shutdown(socket.SHUT_RDWR)
                                except OSError:
                                    pass
                            try:
                                response.close()
                            except (ValueError, RuntimeError, OSError):
                                pass
                            return
                watcher = threading.Thread(target=interrupt_read, daemon=True, name='tts-mp3-cancel')
                watcher.start()
                try:
                    with out_path.open('wb') as output:
                        published = 0
                        # Preserve upstream arrival boundaries. A 4 KiB coalescing
                        # iterator delays a complete first MP3 frame until more speech.
                        for received in response.iter_bytes():
                            for offset in range(0, len(received), 4096):
                                check()
                                verified = parser.feed(received[offset:offset + 4096])
                                if verified:
                                    output.write(verified)
                                    output.flush()
                                    published += len(verified)
                                    check()
                                    if audio_ready is not None:
                                        audio_ready(dict(codec='mp3', available_bytes=published))
                        check()
                        parser.finish()
                finally:
                    stopped.set()
                    watcher.join(timeout=0.1)
            return TTSResult(wav_path=out_path, sample_rate=parser.sample_rate,
                             channels=parser.channels, codec='mp3', media_type='audio/mpeg')
        except BaseException as exc:
            out_path.unlink(missing_ok=True)
            if isinstance(exc, (httpx.HTTPError, OSError)):
                raise TTSProviderError(f"tts request failed: {exc.__class__.__name__}") from exc
            raise

    @staticmethod
    def _pcm_to_wav(body: bytes, content_type: str) -> bytes:
        """Wrap API PCM16 little-endian at 24 kHz mono without changing samples."""
        header = Message()
        header["content-type"] = content_type
        # Some compatible providers ignore response_format=pcm and return a
        # complete RIFF, even labelled application/octet-stream or audio/pcm.
        # Verify/extract the actual container before considering bare PCM.
        if body[:4]==b"RIFF":
            if header.get_content_type() not in {"audio/pcm","application/octet-stream","audio/wav","audio/x-wav","audio/wave"}:
                raise TTSProviderError("tts returned an unexpected PCM content type")
            return normalize_wav(body)
        if header.get_content_type() not in {"audio/pcm", "application/octet-stream"}:
            raise TTSProviderError("tts returned an unexpected PCM content type")
        # Bare PCM has no header; absent parameters use the requested API format.
        if (header.get_param("rate", "24000") != "24000"
                or header.get_param("channels", "1") != "1"):
            raise TTSProviderError("tts returned PCM that is not 24 kHz mono")
        if len(body) % 2:
            raise TTSProviderError("tts returned an incomplete PCM frame")
        output = BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(body)
        return output.getvalue()

    @staticmethod
    def _validate_wav(body: bytes) -> int:
        """Parse ``body`` as a WAV header and return its sample rate.

        Raises :class:`TTSProviderError` if the body is not a valid PCM16
        mono WAV, or its sample rate is unsupported. Never includes the
        raw audio bytes in the error (ТЗ section 33).
        """
        try:
            with wave.open(BytesIO(body), "rb") as wav:
                channels = wav.getnchannels()
                sample_width = wav.getsampwidth()
                sample_rate = wav.getframerate()
        except (wave.Error, EOFError) as exc:
            raise TTSProviderError(
                f"tts returned an invalid WAV response: {exc}"
            ) from exc

        if channels != 1 or sample_width != 2:
            raise TTSProviderError(
                "tts returned a WAV that is not PCM16 mono "
                f"(channels={channels}, sample_width={sample_width})"
            )
        if sample_rate not in _SUPPORTED_SAMPLE_RATES:
            raise TTSProviderError(
                f"tts returned an unsupported sample rate: {sample_rate}"
            )
        return sample_rate

    def close(self) -> None:
        """Close the underlying HTTP client (idempotent)."""
        if self._owns_client:
            self._client.close()
            self._owns_client = False

    def __enter__(self) -> "OpenAICompatibleTTS":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
