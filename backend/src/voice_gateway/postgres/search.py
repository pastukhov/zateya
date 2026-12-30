"""Private, revision-bound passages. Indexing and querying share one safe scan."""
import hashlib
import logging


from ..dialog_vectors import DIM, MODEL
from ..knowledge.retrieval import VaultRetrieval
from . import db

VERSION = f"{MODEL}:{DIM}"
log = logging.getLogger("uvicorn.error.realtime")


def passages(documents):
    for path, (_, _, _, title, body, revision) in documents.items():
        start = 0
        if body.startswith("---\n") and "\n---\n" in body[:8192]:
            start = body.index("\n---\n", 4) + 5
        for offset in range(start, len(body), 550):
            text = title[:100] + "\n" + body[offset:offset + 650]
            digest = hashlib.sha256(text.encode()).hexdigest()
            yield path, revision, offset, digest, text
            if offset + 650 >= len(body):
                break


def refresh(vault, embed):
    reader = VaultRetrieval(vault, respect_ai_review=True, prioritize_zateya=True, max_scan_seconds=30)
    documents = reader.scan(require_complete=True)
    texts = {}
    with db.session() as conn:
        old = dict(conn.execute("SELECT DISTINCT path,revision FROM search.passages"))
        changed = [p for p, sha in old.items() if p not in documents or documents[p][-1] != sha]
        if changed:
            conn.execute("DELETE FROM search.passages WHERE path=ANY(%s)", (changed,))
        rows = []
        for path, sha, offset, digest, text in passages(documents):
            texts[digest] = text
            if old.get(path) != sha:
                rows.append((path, sha, offset, digest, text))
        if rows:
            conn.cursor().executemany("""INSERT INTO search.passages VALUES
                (%s,%s,%s,%s,to_tsvector('russian',%s))""", rows)
        conn.execute("""DELETE FROM search.embeddings e WHERE NOT EXISTS
            (SELECT FROM search.passages p WHERE p.digest=e.digest)""")
        known = {r[0] for r in conn.execute(
            "SELECT digest FROM search.embeddings WHERE model=%s", (VERSION,))}
    missing = [k for k in texts if k not in known]
    # Keep provider latency outside database transactions. One bounded batch per scan.
    keys = missing[:16]
    if keys:
        vectors = embed([texts[k] for k in keys])
        with db.session() as conn:
            conn.cursor().executemany("""INSERT INTO search.embeddings VALUES
                (%s,%s,%s::vector) ON CONFLICT DO NOTHING""",
                [(VERSION, k, str(list(v))) for k, v in zip(keys, vectors, strict=True)])
    return len(missing) - len(keys)


def index_loop(vault, embed, stop):
    while not stop.is_set():
        try:
            pending = refresh(vault, embed)
        except Exception as error:
            log.warning("Passage indexing unavailable cause=%s", type(error).__name__)
            pending = 0
        try:
            share_neighbors()
        except Exception as error:
            log.warning("Atlas neighbors unavailable cause=%s", type(error).__name__)
        stop.wait(3 if pending else 60)


def rank(query, documents, embed):
    if not documents:
        return {}, {}
    try:
        vector = str(list(embed([query[:1000]])[0]))
    except Exception as error:
        log.warning("Query embedding unavailable cause=%s", type(error).__name__)
        vector = None
    scores, lexical = {}, {}
    with db.session() as conn:
        # Hash equality prevents stale or no-longer-permitted excerpts from winning.
        eligible = (list(documents), [row[-1] for row in documents.values()])
        visible = """ FROM search.passages p JOIN unnest(%s::text[],%s::text[])
                        AS allowed(path,revision) USING(path,revision) """
        for path, value in conn.execute("""SELECT path,max(ts_rank_cd(tokens,q))""" + visible +
                """ CROSS JOIN plainto_tsquery('russian', %s) q
                    WHERE tokens @@ q GROUP BY path ORDER BY 2 DESC LIMIT 50""", (*eligible, query[:1000])):
            lexical[path] = min(8., float(value) * 30.)
        if vector:
            for path, offset, distance in conn.execute(
                    "SELECT path, position, embedding <=> %s::vector AS distance" + visible +
                    """ JOIN search.embeddings USING(digest)
                        WHERE model=%s ORDER BY distance, path, position LIMIT 128""",
                    (vector, *eligible, VERSION)):
                scores.setdefault(path, (1. - distance, offset))
    return scores, lexical


def share_neighbors():
    """Publish only revision-bound nearest pairs to the existing private exchange."""
    import json
    import os
    from tempfile import NamedTemporaryFile
    from ..knowledge.review_exchange import _root

    root = _root()
    with db.session() as conn:
        rows = conn.execute("""
            WITH first_passages AS (
                SELECT DISTINCT ON (path) path, revision, digest
                FROM search.passages
                WHERE path ~ '^Затея/(ideas|wiki/concepts|Материалы)/[^/]+[.]md$'
                ORDER BY path, position LIMIT 500
            )
            , heads AS MATERIALIZED (
                SELECT path, revision, embedding
                FROM first_passages p LEFT JOIN search.embeddings e
                  ON p.digest=e.digest AND e.model=%s
            ), incomplete AS (
                SELECT FROM heads WHERE embedding IS NULL LIMIT 1
            ), ranked AS (
            SELECT a.path AS src,a.revision AS rev,b.path AS dst,b.revision AS target_rev,
                   1-(a.embedding <=> b.embedding) AS score,
                   row_number() OVER (PARTITION BY a.path ORDER BY a.embedding <=> b.embedding,b.path) AS rank
            FROM heads a JOIN heads b ON a.path <> b.path
            WHERE NOT EXISTS (SELECT FROM incomplete) AND (a.embedding <=> b.embedding) <= 0.44
            )
            SELECT src, rev, dst, target_rev, score FROM ranked r
            WHERE rank <= 3 AND (src < dst OR NOT EXISTS (
                SELECT FROM ranked s WHERE s.src=r.dst AND s.dst=r.src AND s.rank <= 3))
            UNION ALL
            SELECT NULL, NULL, NULL, NULL, NULL FROM incomplete
            ORDER BY score DESC, src, dst LIMIT 1500
        """, (VERSION,)).fetchall()
    # Missing head vector and a complete graph with no matches have different meanings.
    if rows and rows[0][0] is None:
        return
    pairs = [[a.removeprefix('Затея/'), va, b.removeprefix('Затея/'), vb, float(s)]
             for a, va, b, vb, s in rows]
    with NamedTemporaryFile(mode='w', dir=root, delete=False) as out:
        json.dump(pairs, out)
    os.replace(out.name, root / 'neighbors.json')
