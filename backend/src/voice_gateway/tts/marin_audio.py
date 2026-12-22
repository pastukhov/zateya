"""Stream Marin PCM or device-compatible MP3, caching only known cues."""
from __future__ import annotations

import hashlib
import json
import os
import selectors
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from backend.src.voice_gateway.cues.cache import CUE_TEXTS

from .base import TTSProviderError
from .marin_profile import MODEL, STYLE, VOICE
from .marin_speech import speech_pcm

MAX_CUE_BYTES = 240000  # Five seconds of 24 kHz mono PCM16.
CACHE_DIGEST_BYTES = hashlib.sha256().digest_size
CHUNK_BYTES = 4096


class MarinAudio:
    def __init__(
        self,
        key: str,
        cache_dir: Path,
        *,
        source: Callable[[str, str], Iterable[bytes]] | None = None,
        ffmpeg: str = "ffmpeg",
    ):
        self.key = key
        self.cache_dir = Path(cache_dir)
        self.source = speech_pcm if source is None else source
        self.ffmpeg = ffmpeg
        self._failures = dict.fromkeys(CUE_TEXTS.values(), 0)
        self._cue_locks = {text: threading.Lock() for text in CUE_TEXTS.values()}

    def _source_pcm(self, text: str) -> Iterator[bytes]:
        chunks = iter(self.source(text, self.key))
        remainder = b""
        nonempty = False
        try:
            for chunk in chunks:
                data = remainder + chunk
                remainder = data[-1:] if len(data) % 2 else b""
                if remainder:
                    data = data[:-1]
                if data:
                    nonempty = True
                    yield data
            if remainder or not nonempty:
                raise TTSProviderError("Incomplete Marin PCM response")
        finally:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()

    def _cache_path(self, text: str) -> Path:
        identity = json.dumps(
            {"text": text, "model": MODEL, "style": STYLE, "voice": VOICE,
             "format": "pcm16le-24000-mono-v1"},
            sort_keys=True,
        ).encode()
        return self.cache_dir / (hashlib.sha256(identity).hexdigest() + ".pcm-cache")

    @staticmethod
    def _read_cache(path: Path) -> bytes | None:
        try:
            with path.open("rb") as file:
                record = file.read(CACHE_DIGEST_BYTES + MAX_CUE_BYTES + 1)
        except FileNotFoundError:
            return None
        digest, pcm = record[:CACHE_DIGEST_BYTES], record[CACHE_DIGEST_BYTES:]
        if not pcm or len(pcm) > MAX_CUE_BYTES or len(pcm) % 2:
            return None
        if hashlib.sha256(pcm).digest() != digest:
            return None
        return pcm

    def _write_cache(self, path: Path, pcm: bytes) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.cache_dir, delete=False) as file:
                temporary = Path(file.name)
                file.write(hashlib.sha256(pcm).digest())
                file.write(pcm)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _cached_cue(self, text: str) -> bytes:
        path = self._cache_path(text)
        with self._cue_locks[text]:
            pcm = self._read_cache(path)
            if pcm is not None:
                return pcm
            # Both cache builders retry missing prompts in the background.
            # Stop repeatedly billing for a prompt the model cannot reproduce.
            if self._failures[text] >= 3:
                raise TTSProviderError("Marin cue retries exhausted")
            self._failures[text] += 1
            data = bytearray()
            chunks = self._source_pcm(text)
            try:
                for chunk in chunks:
                    if len(data) + len(chunk) > MAX_CUE_BYTES:
                        raise TTSProviderError("Marin cue exceeds PCM size limit")
                    data.extend(chunk)
            finally:
                chunks.close()
            pcm = bytes(data)
            self._write_cache(path, pcm)
            self._failures[text] = 0
            return pcm

    def _pcm(self, text: str) -> Iterator[bytes]:
        if text in self._cue_locks:
            data = self._cached_cue(text)
            for offset in range(0, len(data), CHUNK_BYTES):
                yield data[offset:offset + CHUNK_BYTES]
        else:
            yield from self._source_pcm(text)

    def _mp3(self, pcm: Iterator[bytes]) -> Iterator[bytes]:
        command = [
            self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", "pipe:0",
            "-map", "0:a:0", "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame",
            "-b:a", "128k", "-write_xing", "0", "-id3v2_version", "0",
            "-f", "mp3", "pipe:1",
        ]
        process = None
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0,
            )
            assert process.stdin is not None and process.stdout is not None
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)

            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                selector.register(process.stdin, selectors.EVENT_WRITE)
                pending = memoryview(b"")
                input_done = False
                output_seen = False
                while True:
                    events = {key.fileobj for key, _ in selector.select(timeout=10)}
                    if not events:
                        raise TTSProviderError("Marin MP3 encoder timed out")
                    if process.stdout in events:
                        try:
                            block = os.read(process.stdout.fileno(), CHUNK_BYTES)
                        except BlockingIOError:
                            block = None
                        if block == b"":
                            break
                        if block:
                            output_seen = True
                            yield block
                    if not input_done and process.stdin in events:
                        if not pending:
                            try:
                                pending = memoryview(next(pcm))
                            except StopIteration:
                                selector.unregister(process.stdin)
                                process.stdin.close()
                                input_done = True
                                continue
                        try:
                            pending = pending[os.write(process.stdin.fileno(), pending):]
                        except BlockingIOError:
                            pass
                if not input_done or process.wait(timeout=10) or not output_seen:
                    raise TTSProviderError("Marin MP3 encoding failed")
        except (OSError, subprocess.SubprocessError) as exc:
            raise TTSProviderError("Marin MP3 encoder unavailable or failed") from exc
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                if process.stdin is not None:
                    process.stdin.close()
                if process.stdout is not None:
                    process.stdout.close()
                process.wait()
            close = getattr(pcm, "close", None)
            if close is not None:
                close()

    def render(self, text: str, response_format: str) -> Iterator[bytes]:
        if response_format == "pcm":
            yield from self._pcm(text)
        elif response_format == "mp3":
            yield from self._mp3(self._pcm(text))
        else:
            raise ValueError("Unsupported Marin response format")
