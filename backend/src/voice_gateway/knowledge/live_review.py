"""Incremental, network-enabled peer of the offline indexer."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

import yaml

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


def _private(text):
    if not text.lstrip('\ufeff').startswith('---'):
        return False
    front = re.split(r'(?m)^---[ \t]*\r?$', text.lstrip('\ufeff'), maxsplit=2)
    if len(front) != 3 or len(front[1]) > 8192:
        return True
    try:
        fields = yaml.compose(front[1], Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError):
        return True
    if fields is None:
        return False
    if not isinstance(fields, yaml.MappingNode):
        return True
    for key, value in fields.value:
        if not isinstance(key, yaml.ScalarNode) or key.value == '<<':
            return True
        field = key.value.lower()
        if field in ('private', 'ai_review'):
            if not isinstance(value, yaml.ScalarNode):
                return True
            allowed = ('false', 'off', 'no', '0') if field == 'private' else ('true', 'on', 'yes', '1')
            if value.value.strip().lower() not in allowed:
                return True
    return False


def _prior(db, texts):
    # Reuse an old hash only if the entire difference is our generated suffix.
    previous = {}
    for path, text in texts.items():
        before, marker, tail = text.partition(_SUFFIX)
        if marker and tail.strip().endswith('<!-- site-private:end -->') and tail.count('<!-- site-private:end -->') == 1:
            previous[path] = (_sha(before), _sha(text))
    seen = set()
    for raw, in db.execute('SELECT record FROM audit_claims UNION ALL SELECT record FROM live_claims'):
        item = json.loads(raw)
        path = item['path']
        if path not in texts:
            continue
        old, current = previous.get(path, (None, None))
        if old is not None and item['sha256'] == old:
            item['sha256'] = current
        key = (path, item['sha256'], item['quote'], item['claim'])
        if key not in seen:
            seen.add(key)
            yield item


def _questions(db, texts):
    for identity, raw in db.execute("""SELECT id,assessment FROM question_review
            JOIN live_questions USING(id) WHERE status='open' ORDER BY live_questions.rowid"""):
        item = json.loads(raw)
        citations = item['citations']
        if not all(c['path'] in texts and c['sha256'] == _sha(texts[c['path']])
                   and c['quote'] in texts[c['path']] for c in citations):
            continue
        a, b = (' '.join(c['quote'].split())[:180] for c in citations)
        yield dict(id=identity, citations=[{k: c[k] for k in ('path', 'quote', 'sha256')} for c in citations],
                   question=f'В новой заметке «{a}», в прежней «{b}». Что считать верным?')


def cycle(vault, state, key, *, transport=None, retry=False):
    if not (state / 'semantic.sqlite').is_file():
        raise ValueError('missing_ledger')
    exchange = Exchange()
    with Client(vault, state, key, transport) as client:
        db = client.budget.db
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
            if not _private(text):
                texts[path] = text
        seen = dict(db.execute('SELECT path,status FROM live_seen'))
        if not seen and texts:
            with client.budget._transaction():
                db.executemany("INSERT INTO live_seen VALUES(?,?,'baseline')",
                               [(p, docs[p].sha256) for p in texts])
            seen = dict.fromkeys(texts, 'baseline')
        hashes = {sha for sha, in db.execute('SELECT sha FROM live_seen')}
        for path, text in texts.items():
            sha = docs[path].sha256
            if retry:
                if seen.get(path) not in ('failed', 'started'):
                    continue
            elif path in seen:
                continue
            elif sha in hashes:
                db.execute("INSERT INTO live_seen VALUES(?,?,'copy')", (path, sha))
                continue
            db.execute("INSERT OR REPLACE INTO live_seen VALUES(?,?,'started')", (path, sha))
            try:
                claims, items = compare_new(client, path, text, _prior(db, texts), texts)
                verify = {path} | {c['path'] for item in items for c in item['citations']}
                if any(_read(vault, p) != texts[p] for p in verify):
                    raise ValueError('changed_source')
                with client.budget._transaction():
                    db.executemany('INSERT INTO live_claims VALUES(?)',
                                   [(json.dumps(c, ensure_ascii=False),) for c in claims])
                    reviews = sync(db, [(item, 'open', item['reason']) for item in items])
                    db.executemany('INSERT OR IGNORE INTO live_questions VALUES(?)',
                                   [(x['id'],) for x in reviews])
                    db.execute("UPDATE live_seen SET status='done' WHERE path=?", (path,))
            except Exception:
                db.execute("UPDATE live_seen SET status='failed' WHERE path=?", (path,))
                raise
            # Reopen the ledger between documents and deliver pending decisions.
            break
        questions = list(_questions(db, texts))
        exchange.offer(questions)
        seen = dict(db.execute('SELECT path,status FROM live_seen'))
        counts = Counter(seen.values())
        return dict(documents=len(texts), seen=dict(counts), questions=len(questions),
                    requests=client.requests, pending=sum(p not in seen for p in texts),
                    budget=client.budget.snapshot())


def review_loop(key, stop, retry_failed=False):
    state, vault = Path('/data/index'), Path('/vault')
    while not stop.is_set():
        try:
            status = cycle(vault, state, key, retry=retry_failed)
        except Exception as exc:
            code = str(exc) if isinstance(exc, ValueError) else ''
            status = dict(error=code if code in {
                'missing_ledger', 'missing_audit_key', 'index_not_ready', 'changed_source',
                'audit_state_unavailable', 'budget_exhausted', 'request_failed',
                'invalid_response', 'incomplete_response', 'truncated_index'} else 'unavailable')
        status['finished'] = time.time()
        print(json.dumps(status), flush=True)
        if retry_failed:
            return int('error' in status)
        _write(state / 'live-status.json', status)
        stop.wait(2 if status.get('pending') else 45)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--retry-failed', action='store_true', help='retry one interrupted document')
    args = parser.parse_args()
    key = os.environ.pop('ZATEYA_AUDIT_OPENAI_KEY', None)
    if args.retry_failed:
        return review_loop(key, threading.Event(), True)

    import uvicorn
    from ..realtime_service import create_app
    from contextlib import nullcontext
    from ..tts.marin_socket import serve_speech
    with serve_speech(key) if key else nullcontext():
        uvicorn.run(create_app(key, review_loop, live=True), host='0.0.0.0', port=8091,
                access_log=False, proxy_headers=False, ws='websockets-sansio',
                ws_max_size=4096, ws_per_message_deflate=False,
                timeout_graceful_shutdown=5)


if __name__ == '__main__':
    raise SystemExit(main())
