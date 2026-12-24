"""Persistent local review decisions and immutable evidence history."""

from contextlib import contextmanager
import hashlib
import json


STATUSES = frozenset({'open', 'resolved', 'alternative', 'obsolete', 'false_positive'})


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _identity(assessment):
    left, right = assessment['citations']
    pair = sorted((item['path'], item['quote']) for item in (left, right))
    if any(not isinstance(value, str) or not value for item in pair for value in item):
        raise ValueError('Invalid review evidence')
    return hashlib.sha256(_json(pair).encode('utf-8')).hexdigest()


def _validate(status, reason):
    if status not in STATUSES or not isinstance(reason, str) or not reason.strip():
        raise ValueError('Invalid review decision')


@contextmanager
def _transaction(db):
    if hasattr(db, "atomic"):
        with db.atomic():
            yield
        return
    # A savepoint works both inside an existing transaction and independently.
    db.execute('SAVEPOINT question_review')
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS question_review (
            id TEXT PRIMARY KEY, assessment TEXT NOT NULL, status TEXT NOT NULL,
            reason TEXT NOT NULL, author TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS question_review_history (
            revision INTEGER PRIMARY KEY, id TEXT NOT NULL, assessment TEXT NOT NULL,
            status TEXT NOT NULL, reason TEXT NOT NULL, author TEXT NOT NULL,
            recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        yield
    except BaseException:
        db.execute('ROLLBACK TO question_review')
        raise
    finally:
        db.execute('RELEASE question_review')


def _current(db, identity):
    return db.execute(
        'SELECT assessment,status,reason,author FROM question_review WHERE id=?', (identity,)
    ).fetchone()


def _record(db, identity, assessment, status, reason, author):
    values = (assessment, status, reason, author)
    previous = _current(db, identity)
    if previous is not None and tuple(previous) == values:
        return
    db.execute(
        'INSERT INTO question_review(id,assessment,status,reason,author) VALUES (?,?,?,?,?) '
        'ON CONFLICT(id) DO UPDATE SET assessment=excluded.assessment,status=excluded.status,'
        'reason=excluded.reason,author=excluded.author',
        (identity, *values),
    )
    db.execute(
        'INSERT INTO question_review_history(id,assessment,status,reason,author) VALUES (?,?,?,?,?)',
        (identity, *values),
    )


def sync(db, rows):
    """Update automatic reviews, retaining explicit decisions and old evidence."""
    result = []
    with _transaction(db):
        for assessment, status, reason in rows:
            _validate(status, reason)
            identity = _identity(assessment)
            previous = _current(db, identity)
            author = 'automatic'
            if previous is not None and previous[3] == 'manual':
                status, reason, author = previous[1:]
            _record(db, identity, _json(assessment), status, reason, author)
            result.append(dict(id=identity, status=status, reason=reason, assessment=assessment))
    return result


def decide(db, identity, status, reason):
    """Set an explicit local decision, including reopening a reviewed question."""
    _validate(status, reason)
    with _transaction(db):
        previous = _current(db, identity)
        if previous is None:
            raise ValueError('Unknown review ID')
        _record(db, identity, previous[0], status, reason, 'manual')
