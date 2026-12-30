"""Incremental, network-enabled peer of the offline indexer."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from .eligibility import ai_excluded
from .revisions import prepare, remember_attempt
from .retrieval import without_previews

from .audit import _directory, _read_markdown
from .audit_client import Client
from .full_audit import _snapshot, _write
from .live_compare import compare_new
from .review_exchange import Exchange
from .review_store import decide, sync
from .worker_analysis import _MAX_FILE_BYTES

_SUFFIX = '<!-- site-private:start -->\n\n> [!info]- Связи Затеи'
_ROOTS = ('Затея/ideas/', 'Затея/wiki/', 'Затея/builds/')


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _read(vault, path):
    with _directory(vault, Path(path).parts[:-1]) as parent:
        return _read_markdown(parent, Path(path).name, _MAX_FILE_BYTES).decode()


def _prior(db, texts, aliases):
    # Reuse an old hash only if the entire difference is our generated suffix.
    previous = {}
    for path, text in texts.items():
        before, marker, tail = text.partition(_SUFFIX)
        tail = without_previews(tail)
        if marker and tail.strip().endswith('<!-- site-private:end -->') and tail.count('<!-- site-private:end -->') == 1:
            for prefix in {before, without_previews(before)}:
                previous[path, _sha(prefix)] = _sha(text)
    seen = set()
    for raw, in db.execute('SELECT record FROM audit_claims UNION ALL SELECT record FROM live_claims'):
        item = json.loads(raw)
        path = item['path']
        if path not in texts:
            continue
        item['sha256'] = previous.get((path, item['sha256']), item['sha256'])
        item['sha256'] = aliases.get((path, item['sha256']), item['sha256'])
        key = (path, item['sha256'], item['quote'], item['claim'])
        if key not in seen:
            seen.add(key)
            yield item


def _questions(db, texts, aliases):
    for identity, raw in db.execute("""SELECT id,assessment FROM question_review
            JOIN live_questions USING(id) WHERE status='open' ORDER BY live_questions.rowid"""):
        item = json.loads(raw)
        citations = item['citations']
        for c in citations:
            c['sha256'] = aliases.get((c['path'], c['sha256']), c['sha256'])
        if not all(c['path'] in texts and c['sha256'] == _sha(texts[c['path']])
                   and c['quote'] in texts[c['path']] for c in citations):
            continue
        a, b = (' '.join(c['quote'].split())[:180] for c in citations)
        yield dict(id=identity, citations=[{k: c[k] for k in ('path', 'quote', 'sha256')} for c in citations],
                   question=f'В новой заметке «{a}», в прежней «{b}». Что считать верным?')


def cycle(vault, state, key, *, transport=None, retry=False):
    from ..postgres import db as storage
    if not storage.enabled() and not (state / 'semantic.sqlite').is_file():
        raise ValueError('missing_audit_state')
    exchange = Exchange()
    with Client(vault, state, key, transport) as client:
        db = client.cache.db
        db.execute('SELECT id FROM audit_claims LIMIT 1')
        db.execute('''CREATE TABLE IF NOT EXISTS live_seen(
            path TEXT PRIMARY KEY, sha TEXT NOT NULL, status TEXT NOT NULL)''')
        db.execute('CREATE TABLE IF NOT EXISTS live_questions(id TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS live_claims(record TEXT NOT NULL)')
        sync(db, [])
        for answer in exchange.pending():
            decide(db, answer['id'], answer['status'], answer['reason'])
            exchange.delivered(answer['id'])
        docs = _snapshot(vault, state)
        texts = {}
        for path, doc in docs.items():
            if not path.startswith(_ROOTS):
                continue
            text = _read(vault, path)
            if _sha(text) != doc.sha256:
                raise ValueError('changed_source')
            if not ai_excluded(text):
                texts[path] = text
        seen = dict(db.execute('SELECT path,status FROM live_seen'))
        if not seen and texts:
            with client.cache._transaction():
                db.executemany("INSERT INTO live_seen VALUES(?,?,'baseline')",
                               [(p, docs[p].sha256) for p in texts])
            seen = dict.fromkeys(texts, 'baseline')
        with client.cache._transaction():
            changed, aliases = prepare(db, vault, texts, docs)
            seen = dict(db.execute('SELECT path,status FROM live_seen'))
        hashes = {sha for sha, in db.execute('SELECT sha FROM live_seen')}
        for path, text in texts.items():
            sha = docs[path].sha256
            if retry:
                if seen.get(path) not in ('failed', 'started'):
                    continue
            elif path in seen and path not in changed:
                continue
            elif path not in seen and sha in hashes:
                db.execute("INSERT INTO live_seen VALUES(?,?,'copy')", (path, sha))
                continue
            with client.cache._transaction():
                remember_attempt(db, path, sha, 'started')
            try:
                claims, items = compare_new(client, path, text, _prior(db, texts, aliases), texts)
                verify = {path} | {c['path'] for item in items for c in item['citations']}
                if any(_read(vault, p) != texts[p] for p in verify):
                    raise ValueError('changed_source')
                with client.cache._transaction():
                    db.executemany('INSERT INTO live_claims VALUES(?)',
                                   [(json.dumps(c, ensure_ascii=False),) for c in claims])
                    reviews = sync(db, [(item, 'open', item['reason']) for item in items])
                    db.executemany('INSERT OR IGNORE INTO live_questions VALUES(?)',
                                   [(x['id'],) for x in reviews])
                    remember_attempt(db, path, sha, 'done')
            except Exception:
                with client.cache._transaction():
                    remember_attempt(db, path, sha, 'failed')
                raise
            changed.discard(path)
            # Reopen the cache between documents and deliver pending decisions.
            break
        questions = list(_questions(db, texts, aliases))
        exchange.offer(questions)
        from .topic_pages import evidence
        spans = evidence(_prior(db, texts, aliases), texts)
        _write(exchange.path.parent / "topic-spans.json", spans)
        neighbors = exchange.path.parent / "neighbors.json"
        if neighbors.is_file() and not retry and not changed:
            from .synthesis import run
            from . import feedback
            run(client, exchange.path.parent, texts, json.loads(neighbors.read_bytes()), spans,
                feedback_text=feedback.read(vault))
        seen = dict(db.execute('SELECT path,status FROM live_seen'))
        counts = Counter(seen.values())
        return dict(documents=len(texts), seen=dict(counts), questions=len(questions),
                    pending=sum(p not in seen or p in changed for p in texts), **client.snapshot())


def review_loop(key, stop, retry_failed=False):
    state, vault = Path('/data/index'), Path('/vault')
    while not stop.is_set():
        try:
            status = cycle(vault, state, key, retry=retry_failed)
        except Exception as exc:
            code = str(exc) if isinstance(exc, ValueError) else ''
            status = dict(error=code if code in {
                'missing_audit_state', 'missing_audit_key', 'index_not_ready', 'changed_source',
                'audit_state_unavailable', 'request_failed',
                'invalid_response', 'incomplete_response', 'truncated_index'} else 'unavailable')
        status['finished'] = time.time()
        print(json.dumps(status), flush=True)
        if retry_failed:
            return int('error' in status)
        _write(state / 'live-status.json', status)
        stop.wait(2 if status.get('pending') else 45)
    return 0


def background(key):
    import signal
    from ..dialog_vectors import DialogVectors
    from ..postgres.search import index_loop

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    vectors = DialogVectors(key)
    jobs = [threading.Thread(target=review_loop, args=(key, stop), daemon=True)]
    if vectors.indexed and key:
        jobs.append(threading.Thread(target=index_loop, args=("/vault", vectors._embed, stop), daemon=True))
    for job in jobs:
        job.start()
    while not stop.is_set():
        if not all(job.is_alive() for job in jobs):
            raise RuntimeError("Background worker exited")
        Path("/tmp/review.alive").touch()
        stop.wait(10)
    for job in jobs:
        job.join(4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--background', action='store_true')
    mode.add_argument('--voice-only', action='store_true')
    mode.add_argument('--retry-failed', action='store_true', help='retry one interrupted document')
    args = parser.parse_args()
    key = os.environ.pop('ZATEYA_AUDIT_OPENAI_KEY', None)
    if args.background:
        return background(key)
    if args.retry_failed:
        return review_loop(key, threading.Event(), True)

    import uvicorn
    from ..realtime_service import create_app
    from contextlib import nullcontext
    from ..tts.marin_socket import serve_speech
    with serve_speech(key) if key else nullcontext():
        uvicorn.run(create_app(key, None if args.voice_only else review_loop, live=True), host='0.0.0.0', port=8091,
                access_log=False, proxy_headers=False, ws='websockets-sansio',
                ws_max_size=4096, ws_per_message_deflate=False,
                timeout_graceful_shutdown=5)


if __name__ == '__main__':
    raise SystemExit(main())
