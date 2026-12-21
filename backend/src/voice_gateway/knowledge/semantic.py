"""Explicit semantic review of a bounded set of local knowledge-worker candidates."""

import argparse
import json
import os
from pathlib import Path

from .worker_analysis import review, _MAX_FILE_BYTES


def select(vault, state, limit):
    if type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError('Semantic review limit must be between 1 and 5')
    report = review(vault, state, 100, context=True)
    candidates = []
    seen = set()
    for item in report['candidates']:
        pair = []
        for side in ('left', 'right'):
            page = item[side]
            pair.append(dict(path=page['path'], link=page['link'], sha256=page['sha256'],
                             title=Path(page['path']).stem, content=page['quote'][:280]))
        key = tuple(sorted(' '.join(page['content'].casefold().split()) for page in pair))
        if not all(key) or key[0] == key[1] or key in seen:
            continue
        seen.add(key)
        candidates.append(pair)
        if len(candidates) == limit:
            break
    return dict(candidates=candidates, coverage=dict(
        max_file_bytes=_MAX_FILE_BYTES, possible_pairs=len(report['candidates']),
        truncated=report['truncated'], skipped=report['skipped'], pending=report['pending']))


def run(vault, state, limit, *, execute=False, key=None, transport=None):
    if state.resolve() != state.absolute() or state.resolve().is_relative_to(vault.resolve()):
        raise ValueError('Invalid index state location')
    selected = select(vault, state, limit)
    summary = dict(mode='execute' if execute else 'local', selected=len(selected['candidates']),
                   skipped=selected['coverage']['skipped'], pending=selected['coverage']['pending'],
                   truncated=selected['coverage']['truncated'])
    if not execute:
        return summary
    raise ValueError('Use the full knowledge audit for paid requests')


def main(argv=None, *, vault=Path('/vault'), state=Path('/data/index'), transport=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--limit', type=int, choices=range(1, 6), default=5)
    args = parser.parse_args(argv)
    try:
        key = os.environ.pop('ZATEYA_AUDIT_OPENAI_KEY', None) if args.execute else None
        summary = run(vault, state, args.limit, execute=args.execute, key=key, transport=transport)
        print(json.dumps(summary))
        return int(bool(summary.get('stop_reason')))
    except Exception:
        print(json.dumps({'state': 'error', 'reason': 'semantic_review_failed'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
