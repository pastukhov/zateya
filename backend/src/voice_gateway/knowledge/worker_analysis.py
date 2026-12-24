"""Incremental, bounded local thematic analysis with verified review evidence."""
from contextlib import closing
import json
import os
from pathlib import Path
from ..postgres import db as storage

from .audit import _directory, _normalized_name
from .local_index import _directory_identity, _read_current, _state_path, run_index
from .retrieval import canonical_link, terms
from .index_fragments import fragments

_SCOPE = 'Затея'
_ROOTS = ('builds', 'ideas', 'sources', 'wiki')
_VERSION = 1
_JOB_LIMIT = 20
_FILE_LIMIT = 300
_MAX_FILE_BYTES = 524288
_WORD_LIMIT = 256
_LINK_LIMIT = 128
_QUOTE_LIMIT = 280
_DB = 'index.sqlite'


def _schema(connection):
    connection.execute('CREATE TABLE IF NOT EXISTS jobs('
                       'path TEXT PRIMARY KEY REFERENCES documents(path) ON DELETE CASCADE, '
                       'sha256 TEXT NOT NULL, version INTEGER NOT NULL, done INTEGER NOT NULL, '
                       'visible INTEGER NOT NULL, words TEXT, links TEXT)')
    connection.execute('CREATE TABLE IF NOT EXISTS pairs('
                       'left_path TEXT REFERENCES jobs(path) ON DELETE CASCADE, '
                       'right_path TEXT REFERENCES jobs(path) ON DELETE CASCADE, '
                       'score INTEGER NOT NULL, PRIMARY KEY(left_path,right_path))')
    connection.execute('CREATE INDEX IF NOT EXISTS pairs_right ON pairs(right_path)')
    connection.execute('CREATE TABLE IF NOT EXISTS worker_coverage(truncated INTEGER NOT NULL)')


def _derived(connection, path):
    words = [word for word, in connection.execute(
        'SELECT word FROM words JOIN fragments ON fragment_id=fragments.id '
        'WHERE path=? GROUP BY word ORDER BY SUM(weight) DESC, word LIMIT ?',
        (path, _WORD_LIMIT))]
    targets = set()
    for links, in connection.execute('SELECT links FROM fragments WHERE path=? ORDER BY id', (path,)):
        for target in json.loads(links):
            if len(targets) < _LINK_LIMIT:
                targets.add(_normalized_name(target.removesuffix('.md')))
    return set(words), targets


def _matches(targets, path, other):
    name = _normalized_name(other.removesuffix('.md'))
    relative = _normalized_name(str(Path(path).parent))
    return any(target == name or relative + '/' + target == name
               or ('/' not in target and target == Path(name).name)
               for target in targets)


def _score(left, right):
    left_path, left_words, left_links = left
    right_path, right_words, right_links = right
    shared = left_words & right_words
    direct = _matches(left_links, left_path, right_path) or _matches(right_links, right_path, left_path)
    shared_links = left_links & right_links
    if not direct and not shared_links and len(shared) < 3:
        return 0
    return len(shared) + 10 * len(shared_links) + 100 * direct


def _sync(connection, report):
    _schema(connection)
    if report['documents'] > 2 * _FILE_LIMIT:
        raise ValueError('Worker retained document limit exceeded')
    connection.execute('DELETE FROM worker_coverage')
    connection.execute('INSERT INTO worker_coverage VALUES (?)', (int(report['coverage']['truncated']),))
    connection.execute('DELETE FROM jobs WHERE version != ?', (_VERSION,))
    # Retain derived results for unseen documents but exclude them from review.
    connection.execute('UPDATE jobs SET visible=CASE WHEN path IN (SELECT path FROM current_documents) THEN 1 ELSE 0 END')
    connection.execute(
        'INSERT OR IGNORE INTO jobs(path,sha256,version,done,visible) '
        'SELECT path,sha256,?,0,1 FROM documents JOIN current_documents USING(path)', (_VERSION,))
    pending = connection.execute(
        'SELECT path FROM jobs WHERE done=0 AND visible=1 ORDER BY path LIMIT ?', (_JOB_LIMIT,)).fetchall()
    completed = []
    if pending:
        rows = connection.execute('SELECT path,words,links FROM jobs WHERE done=1 ORDER BY path')
        completed = [(path, set(json.loads(words)), set(json.loads(links))) for path, words, links in rows]
    for path, in pending:
        words, links = _derived(connection, path)
        current = (path, words, links)
        for previous in completed:
            score = _score(current, previous)
            if score:
                left, right = sorted((path, previous[0]))
                connection.execute('INSERT INTO pairs VALUES (?,?,?)', (left, right, score))
        connection.execute('UPDATE jobs SET done=1,words=?,links=? WHERE path=?',
                           (json.dumps(sorted(words)), json.dumps(sorted(links)), path))
        completed.append(current)
    return dict(processed=len(pending),
                pending=connection.execute('SELECT COUNT(*) FROM jobs WHERE done=0 AND visible=1').fetchone()[0],
                pairs=connection.execute('SELECT COUNT(*) FROM pairs JOIN jobs l ON l.path=left_path '
                                         'JOIN jobs r ON r.path=right_path WHERE l.visible=1 AND r.visible=1').fetchone()[0])


def process(vault: Path, state: Path):
    report = run_index(vault, _SCOPE, state / _DB, roots=_ROOTS, max_files=_FILE_LIMIT,
                       max_file_bytes=_MAX_FILE_BYTES, max_words=2_000_000, after_sync=_sync)
    keys = ('documents', 'created', 'updated', 'deleted', 'reused', 'processed', 'pending', 'pairs')
    coverage = report['coverage']
    return {**{key: report[key] for key in keys}, 'truncated': coverage['truncated'],
            'skipped': coverage['skipped_files'], 'read_files': coverage['read_files'],
            'retained': coverage['retained_unverified_documents']}


def _page(root, path, sha256, shared, checked, context):
    parts = Path(path).parts
    if len(parts) < 3 or parts[0] != _SCOPE or parts[1] not in _ROOTS:
        return None
    if path not in checked:
        document = _read_current(root, (_SCOPE,), path, sha256, _MAX_FILE_BYTES)
        checked[path] = [] if document is None else [
            (fragment['quote'] + (fragment['after'] if context else ''))[:_QUOTE_LIMIT]
            for fragment in fragments(document.content)]
    quote = max(checked[path], key=lambda quote: len(set(terms(quote)) & shared), default='')
    if not quote.strip():
        return None
    vault_name = os.environ.get('ZATEYA_INDEX_NAME', 'obsidian')
    return dict(path=path, sha256=sha256, link=canonical_link(vault_name, path), quote=quote)


def review(vault: Path, state: Path, limit: int, *, context=False):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Review limit must be between 1 and 100')
    path = state / _DB
    if not storage.enabled() and not path.exists():
        return dict(candidates=[], skipped=0, pending=0, truncated=True)
    if not storage.enabled():
        path, _ = _state_path(vault.absolute(), path)
    candidates = []
    skipped = 0
    with _directory(vault, ()) as root, closing(storage.connect(path)) as connection:
        if not storage.enabled():
            connection.execute('PRAGMA query_only=ON')
        binding = (str(vault.absolute()), *map(str, _directory_identity(root)),
                   '/' + json.dumps([_SCOPE, list(_ROOTS)], ensure_ascii=False))
        if connection.execute('SELECT vault,device,inode,scope FROM binding').fetchall() != [binding]:
            raise ValueError('Worker index belongs to a different vault or scope')

        rows = connection.execute(
            'SELECT left_path,right_path,score,l.sha256,r.sha256,l.words,r.words '
            'FROM pairs JOIN jobs l ON l.path=left_path JOIN jobs r ON r.path=right_path '
            'WHERE l.version=? AND r.version=? AND l.visible=1 AND r.visible=1 ORDER BY score DESC,left_path,right_path LIMIT ?',
            (_VERSION, _VERSION, max(100, 4 * limit)))
        checked = {}
        for left, right, score, left_hash, right_hash, lw, rw in rows:
            shared = set(json.loads(lw)) & set(json.loads(rw))
            left_page = _page(root, left, left_hash, shared, checked, context)
            right_page = _page(root, right, right_hash, shared, checked, context)
            if left_page is not None and right_page is not None:
                candidates.append(dict(left=left_page, right=right_page, score=score))
            else:
                skipped += 1
            if len(candidates) >= limit:
                break
        total = connection.execute(
            'SELECT COUNT(*) FROM pairs JOIN jobs l ON l.path=left_path '
            'JOIN jobs r ON r.path=right_path WHERE l.visible=1 AND r.visible=1').fetchone()[0]
        pending = connection.execute('SELECT COUNT(*) FROM jobs WHERE done=0 AND visible=1').fetchone()[0]
        incomplete = connection.execute('SELECT truncated FROM worker_coverage').fetchone()[0]
    return dict(candidates=candidates, skipped=skipped, pending=pending,
                truncated=len(candidates) < total or bool(pending) or bool(incomplete))


def shortlist(vault: Path, state: Path, limit: int = 5):
    """Filter verified thematic hits locally. No minimum output quota."""
    from .priority import signals

    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Shortlist limit must be between 1 and 100')
    report = review(vault, state, 100, context=True)
    pool = report.pop('candidates')
    selected = []
    seen = set()
    for pair in pool:
        left, right = pair['left']['quote'], pair['right']['quote']
        key = tuple(sorted(' '.join(text.casefold().split()) for text in (left, right)))
        if key[0] == key[1] or key in seen:
            continue
        seen.add(key)
        reasons = signals(left, right)
        if reasons:
            selected.append(dict(**pair, signals=reasons))
    return dict(candidates=selected[:limit], examined=len(pool), eligible=len(selected),
                returned=min(limit, len(selected)), skipped=report['skipped'], pending=report['pending'],
                truncated=report['truncated'] or len(selected) > limit)
