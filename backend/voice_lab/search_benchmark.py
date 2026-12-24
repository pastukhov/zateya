"""Paired retrieval benchmark. Input JSON [[question, topic_stem], ...] via stdin."""
import json
import os
from pathlib import Path
from statistics import median
import sys
import time

from backend.src.voice_gateway.dialog_search import dialog_search
from backend.src.voice_gateway.dialog_vectors import DialogVectors
from backend.src.voice_gateway.knowledge.retrieval import VaultRetrieval
from backend.src.voice_gateway.postgres.search import rank


def measure(vault, cases, embed, choose=None):
    if not 1 <= len(cases) <= 64:
        raise ValueError("Expected 1..64 reference questions")
    reader = VaultRetrieval(vault, respect_ai_review=True, prioritize_zateya=True, max_scan_seconds=6)
    docs = reader.scan()
    expected = [f"Затея/wiki/concepts/{name}.md" for _, name in cases]
    if any(path not in docs for path in expected):
        raise ValueError("Reference unavailable")
    queries = [q for q, _ in cases]
    vectors = dict(zip(queries, embed(queries), strict=True))
    legacy = DialogVectors("benchmark")
    legacy._embed = lambda batch: [vectors[batch[0]]] + (embed(batch[1:]) if batch[1:] else [])

    class Indexed:
        indexed = True

        @staticmethod
        def rank(query, documents):
            return rank(query, documents, lambda batch: [vectors[batch[0]]])

    # Warm the old four-excerpt cache once. Exclude network calls from both timings.
    dialog_search(vault, queries[0], semantic=legacy.__call__)
    reports = {}
    modes = [("legacy", legacy.__call__), ("postgres", Indexed())]
    if choose:
        ranked = Indexed()
        ranked.choose = choose
        modes.append(("ranked", ranked))
    for mode, scorer in modes:
        positions, latencies = [], []
        for q, target in zip(queries, expected):
            start = time.monotonic()
            result = dialog_search(vault, q, semantic=scorer)
            latencies.append(round((time.monotonic() - start) * 1000))
            hits = [p["path"] for p in result["retrieved_pages"]]
            positions.append(1 + hits.index(target) if target in hits else 0)
        reports[mode] = dict(first=positions.count(1), top3=sum(0 < n <= 3 for n in positions),
                             positions=positions, median_ms=median(latencies), max_ms=max(latencies))
    if {p:r[-1] for p,r in reader.scan().items()} != {p:r[-1] for p,r in docs.items()}:
        raise ValueError("Corpus changed")
    return reports


if __name__ == "__main__":
    provider = DialogVectors(os.environ["ZATEYA_AUDIT_OPENAI_KEY"])
    print(json.dumps(measure(Path("/vault"), json.load(sys.stdin), provider._embed,
                             provider.choose if "--rank" in sys.argv else None)))
