"""Explicit semantic review of a bounded set of local knowledge-worker candidates."""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import tempfile

from .audit_openai import OpenAIConfig, compare_candidates
from .worker_analysis import review, _MAX_FILE_BYTES, _SCOPE


_MODEL = 'gpt-5.4-mini'
_EXPIRES = datetime(2027, 1, 1, tzinfo=timezone.utc)
_CLASSES = ('conflict', 'changed', 'context', 'uncertain', 'consistent')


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


def _write_report(state, report):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=state, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(report, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, state / 'semantic.json')
            directory = os.open(state, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def run(vault, state, limit, *, execute=False, key=None, transport=None):
    if state.resolve() != state.absolute() or state.resolve().is_relative_to(vault.resolve()):
        raise ValueError('Invalid index state location')
    selected = select(vault, state, limit)
    summary = dict(mode='execute' if execute else 'local', selected=len(selected['candidates']),
                   skipped=selected['coverage']['skipped'], pending=selected['coverage']['pending'],
                   truncated=selected['coverage']['truncated'])
    if not execute:
        return summary
    config = OpenAIConfig(_MODEL, key, Decimal('0.75'), Decimal('4.5'), Decimal('1'),
                          _EXPIRES, state / 'semantic.sqlite', numbered_evidence=True)
    config.validate()
    fd = os.open(state / 'semantic.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = compare_candidates(vault, _SCOPE, selected, config, transport=transport)
        matches = result['conflicts'] + result['assessments']
        summary.update({name: result[name] for name in (
            'requests', 'input_tokens', 'output_tokens', 'estimated_micro_usd',
            'unknown_usage_requests', 'unprocessed_pairs', 'stop_reason', 'incomplete', 'budget')})
        summary['classifications'] = {
            label: sum(item['classification'] == label for item in matches) for label in _CLASSES}
        _write_report(state, dict(summary, assessments=matches))
    return summary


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
