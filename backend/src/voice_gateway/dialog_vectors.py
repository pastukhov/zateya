"""Voice embeddings for PostgreSQL and standalone Markdown search."""
import hashlib
import logging
import math
import threading
import time

import httpx

from .model_usage import ModelUsage

MODEL = "text-embedding-3-small"
DIM = 256
logger = logging.getLogger("uvicorn.error.realtime")


class DialogVectors:
    def __init__(self, key, *, transport=None, stats=None):
        self._key = key
        self._transport = transport
        self._stats = stats or ModelUsage()
        self._cache = {}
        self._lock = threading.Lock()
        self._retry_after = 0

    @property
    def indexed(self):
        from .postgres.db import enabled
        return enabled()

    def rank(self, query, documents):
        from .postgres.search import rank
        try:
            return rank(query, documents, self._embed)
        except Exception as error:
            logger.warning("Indexed ranking unavailable cause=%s", type(error).__name__)
            return {}, {}

    def _embed(self, texts):
        with httpx.Client(transport=self._transport, trust_env=False, timeout=8) as client:
            response = client.post("https://api.openai.com/v1/embeddings",
                headers={"Authorization": "Bearer " + self._key},
                json={"model": MODEL, "input": texts, "dimensions": DIM, "encoding_format": "float"})
            result = response.raise_for_status().json()
            self._stats.record("embeddings", MODEL, result.get("usage"))
        vectors = []
        for i, row in enumerate(sorted(result["data"], key=lambda item: item["index"])):
            vector = row["embedding"]
            if row["index"] != i or len(vector) != DIM:
                raise ValueError("invalid embedding")
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or not norm:
                raise ValueError("invalid embedding norm")
            vectors.append(tuple(value / norm for value in vector))
        if len(vectors) != len(texts):
            raise ValueError("missing embedding")
        return vectors

    def __call__(self, query, docs):
        if not docs or time.monotonic() < self._retry_after or not self._lock.acquire(False):
            return {}
        try:
            # One batched request per search. Cache by content only, never by
            # path, so edits, privacy changes and deletions take effect at once.
            pieces = {}
            rows = []
            remaining = 240000
            for index in range(4):
                for path, samples in docs.items():
                    if index >= len(samples):
                        continue
                    offset, text = samples[index]
                    size = len(text.encode())
                    if size > remaining or len(rows) >= 384:
                        continue
                    digest = hashlib.sha256(text.encode()).digest()
                    pieces[digest] = text
                    rows.append((path, offset, digest))
                    remaining -= size
            missing = [key for key in pieces if key not in self._cache]
            vector, *fresh = self._embed([query[:1000], *(pieces[key] for key in missing)])
            self._cache.update(zip(missing, fresh))
            self._cache = {key: self._cache[key] for key in pieces}
            scores = {}
            for path, offset, digest in rows:
                cosine = sum(x*y for x,y in zip(vector, self._cache[digest]))
                if path not in scores or cosine > scores[path][0]:
                    scores[path] = (cosine, offset)
            return scores
        except Exception as exc:
            self._retry_after = time.monotonic() + 30
            logger.warning("Semantic ranking unavailable cause=%s", type(exc).__name__)
            return {}
        finally:
            self._lock.release()
