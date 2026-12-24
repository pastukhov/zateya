"""Offline-only decisions for an existing semantic audit."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
from ..postgres import db as storage
import sys

from .audit import _directory, _read_markdown
from .full_audit import _write
from .review_rules import classify
from .review_store import decide, sync
from .worker_analysis import _ROOTS, _SCOPE, _MAX_FILE_BYTES


def review(db, vault, decisions=()):
    assessments = [json.loads(row[0]) for row in db.execute(
        'SELECT record FROM audit_decisions ORDER BY id')]
    if not assessments:
        raise ValueError('empty audit')
    texts = {}
    rows = []
    for item in assessments:
        for citation in item['citations']:
            path = citation['path']
            if path in texts:
                continue
            parts = Path(path).parts
            if (len(parts) < 3 or parts[0] != _SCOPE or parts[1] not in _ROOTS
                    or '..' in parts or not path.endswith('.md')):
                raise ValueError('invalid source')
            try:
                with _directory(vault, parts[:-1]) as parent:
                    raw = _read_markdown(parent, parts[-1], _MAX_FILE_BYTES)
                texts[path] = raw.decode('utf-8')
            except FileNotFoundError:
                texts[path] = ''
        if any(c['quote'] not in texts[c['path']] for c in item['citations']):
            rows.append((item, 'obsolete', 'Исходная цитата больше не найдена.'))
        else:
            rows.append((item, *classify(item, texts)))
    current = sync(db, rows)
    ids = {x['id'] for x in current}
    for change in decisions:
        if change['id'] not in ids:
            raise ValueError('decision outside current audit')
        decide(db, change['id'], change['status'], change['reason'])
    return sync(db, rows) if decisions else current


def run(state, vault, decisions):
    path = state / 'semantic.sqlite'
    if not storage.enabled() and (path.is_symlink() or not path.is_file()):
        raise ValueError('missing audit state')
    with closing(storage.connect(path.as_uri() + '?mode=rw', uri=True)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            rows = review(db, vault, decisions)
        result = dict(counts=dict(Counter(x['status'] for x in rows)),
                      questions=[x for x in rows if x['status'] == 'open'])
        _write(state / 'questions.json', result)
        return result['counts']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--decisions-stdin', action='store_true')
    args = parser.parse_args()
    try:
        changes = json.load(sys.stdin) if args.decisions_stdin else []
        if not isinstance(changes, list):
            raise ValueError
        print(json.dumps(run(Path('/data/index'), Path('/vault'), changes)))
    except Exception:
        sys.exit('review unavailable')
