"""On-demand audit of all verified worker documents. Only counters leave stdout."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from . import claims, worker_analysis as worker
from .audit import _directory, _read_markdown
from .audit_client import Client
from .audit_openai import _phrases
from .claim_groups import groups
from .retrieval import canonical_link


_SECRET = re.compile(
    r'(?i)sk-(?:proj-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9_]{12,}|github_pat_|'
    r'(?:(?:api[_ -]?key|password|passwd|secret|token|пароль|токен)\s*[:=]|'
    r'authorization:\s*|bearer\s+|://[^\s/]+:[^\s/]+@)|\b[\w-]{45,}\b')
_PRIVATE = re.compile(r'-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)', re.S)
_WORKERS = 5


def _snapshot(vault, state):
    path = state / worker._DB
    if not path.is_file() or path.is_symlink():
        raise ValueError('missing_index')
    with _directory(vault, ()) as root, closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        binding = (str(vault.absolute()), *map(str, worker._directory_identity(root)),
                   '/' + json.dumps([worker._SCOPE, list(worker._ROOTS)], ensure_ascii=False))
        if db.execute('SELECT vault,device,inode,scope FROM binding').fetchall() != [binding]:
            raise ValueError('wrong_index')
        if db.execute('SELECT truncated FROM worker_coverage').fetchall() != [(0,)]:
            raise ValueError('truncated_index')
        docs = {}
        for name, sha, version, done in db.execute(
                'SELECT path,sha256,version,done FROM jobs WHERE visible=1 ORDER BY path'):
            parts = Path(name).parts
            if (not done or version != worker._VERSION or len(parts) < 3 or
                    parts[0] != worker._SCOPE or parts[1] not in worker._ROOTS):
                raise ValueError('index_not_ready')
            doc = worker._read_current(root, (worker._SCOPE,), name, sha, worker._MAX_FILE_BYTES)
            if doc is None:
                raise ValueError('changed_source')
            docs[name] = doc
        if not docs:
            raise ValueError('empty_index')
        return docs


def _chunks(docs, stats):
    for path, doc in docs.items():
        content, keys = _PRIVATE.subn('\n', doc.content)
        stats['excluded'] += keys
        phrases = []
        size = 0
        for line in content.splitlines():
            if _SECRET.search(line):
                stats['excluded'] += 1
                continue
            for sentence in _phrases(line):
                for i in range(0, len(sentence), 600):
                    quote = sentence[i:i+600].strip()
                    if not any(c.isalnum() for c in quote):
                        continue
                    if size + len(quote) > 5000 or len(phrases) >= 35:
                        yield path, phrases
                        phrases, size = [], 0
                    phrases.append(quote)
                    size += len(quote)
        if phrases:
            yield path, phrases


def _batches(records, related):
    # Keep every thematic group intact. Packing small groups with the same
    # source avoids one network request per pair and localizes cache changes.
    pending = defaultdict(set)
    for group in related:
        if len(group) > 16:
            yield group
            continue
        bucket = pending[records[group[0]]['path']]
        if len(bucket.union(group)) > 32:
            yield sorted(bucket)
            bucket.clear()
        bucket.update(group)
    for bucket in pending.values():
        if bucket:
            yield sorted(bucket)


def _write(path, report):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False, encoding='utf-8') as f:
        try:
            json.dump(report, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def _parallel(items, operation, progress):
    output = [None] * len(items)
    incoming = iter(enumerate(items))
    pending = {}
    progress(0, len(items))
    completed = 0
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        while completed < len(items):
            while len(pending) < _WORKERS:
                item = next(incoming, None)
                if item is None:
                    break
                index, arg = item
                pending[pool.submit(operation, arg)] = index
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                output[pending.pop(future)] = future.result()
                completed += 1
            if completed % 5 == 0 or completed == len(items):
                progress(completed, len(items))
    return output


def _save(client, state, report):
    # Publish a complete snapshot only after the final source check.
    with client.budget._transaction():
        db = client.budget.db
        for table, rows in (('audit_claims', report['claims']), ('audit_decisions', report['assessments'])):
            db.execute(f'CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, record TEXT NOT NULL)')
            db.execute(f'DELETE FROM {table}')
            db.executemany(f'INSERT INTO {table}(record) VALUES (?)',
                           ((json.dumps(row, ensure_ascii=False),) for row in rows))
    _write(state / 'knowledge-audit.json', report)


def run(vault, state, *, execute=False, key=None, transport=None):
    vault, state = vault.absolute(), state.absolute()
    docs = _snapshot(vault, state)
    stats = dict(documents=len(docs), excluded=0)
    chunks = list(_chunks(docs, stats))
    stats.update(chunks=len(chunks), phrases=sum(len(q) for _, q in chunks),
                 documents_with_input=len({p for p, _ in chunks}))
    if not execute:
        return dict(stats, stage='preview')

    if transport is None and not (state / 'semantic.sqlite').is_file():
        raise ValueError('missing_ledger')
    with Client(vault, state, key, transport) as client, _directory(vault, ()) as root:
        def progress(done, total):
            stats.update(done=done, total=total, **client.snapshot())
            _write(state / 'audit-progress.json', stats)

        def verify(paths):
            for path in set(paths):
                parts = Path(path).parts
                with _directory(vault, parts[:-1]) as parent:
                    raw = _read_markdown(parent, parts[-1], worker._MAX_FILE_BYTES)
                if hashlib.sha256(raw).hexdigest() != docs[path].sha256:
                    raise ValueError('changed_source')

        def extract(item):
            path, phrases = item
            verify([path])
            name = os.environ.get('ZATEYA_INDEX_NAME', 'obsidian')
            return [dict(path=path, sha256=docs[path].sha256, link=canonical_link(name, path),
                         quote=phrases[c['index']], entity=c['entity'], topic=c['topic'], claim=c['claim'])
                    for c in claims.extract(client, phrases)]

        def compare(indices):
            block = [records[i] for i in indices]
            ids = {}
            verify(c['path'] for c in block)
            payload = [dict(c, doc=ids.setdefault(c['path'], len(ids))) for c in block]
            return [(indices[a], indices[b]) for a, b in claims.compare(client, payload)
                    if block[a]['path'] != block[b]['path']]

        def confirm(pair):
            left, right = pair
            verify(c['path'] for c in pair)
            return dict(claims.confirm(client, left, right), citations=[left, right])

        try:
            stats['stage'] = 'extract'
            records = [row for result in _parallel(chunks, extract, progress) for row in result]
            related = groups(records)
            blocks = list(_batches(records, related))
            stats.update(stage='compare', claims=len(records), groups=len(related),
                         grouped_claims=len({i for block in blocks for i in block}),
                         documents_with_claims=len({r['path'] for r in records}))
            candidates = {}
            for block in _parallel(blocks, compare, progress):
                for a, b in block:
                    pair = sorted((records[a], records[b]), key=lambda r: (r['quote'], r['path']))
                    if pair[0]['quote'] != pair[1]['quote']:
                        candidates[tuple((r['path'], r['quote']) for r in pair)] = pair
            stats.update(stage='confirm', candidates=len(candidates))
            results = _parallel(list(candidates.values()), confirm, progress)
            fresh = _snapshot(vault, state)
            if {p: d.sha256 for p, d in docs.items()} != {p: d.sha256 for p, d in fresh.items()}:
                raise ValueError('changed_source')
            stats.update(stage='complete', classifications=dict(Counter(r['classification'] for r in results)),
                         finished=datetime.now(timezone.utc).isoformat(), **client.snapshot())
            _save(client, state, dict(summary=stats, claims=records, assessments=results))
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) else ''
            allowed = {'request_failed', 'usage_unknown', 'estimate_exceeded', 'incomplete_response',
                       'invalid_response', 'invalid_cached_response', 'budget_exhausted', 'changed_source'}
            stats.update(stop_reason=reason if reason in allowed else 'audit_failed', **client.snapshot())
        _write(state / 'audit-progress.json', stats)
        return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    try:
        stats = run(Path('/vault'), Path('/data/index'), execute=args.execute,
                    key=os.environ.pop('ZATEYA_AUDIT_OPENAI_KEY', None))
    except Exception as exc:
        known = {'missing_ledger', 'missing_audit_key', 'audit_state_unavailable', 'missing_index', 'wrong_index',
                 'index_not_ready', 'truncated_index', 'changed_source', 'empty_index'}
        stats = dict(stop_reason=str(exc) if str(exc) in known else 'audit_unavailable')
    print(json.dumps(stats))
    return int('stop_reason' in stats)


if __name__ == '__main__':
    raise SystemExit(main())
