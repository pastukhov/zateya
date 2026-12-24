"""Private handoff. No audit storage, credentials or vault access in this module."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from ..postgres import db as storage

from .review_store import STATUSES


def _root():
    return Path(os.environ.get('ZATEYA_REVIEW_DIR', '/data/review'))


class Exchange:
    @classmethod
    def available(cls):
        return _root().is_dir()

    def __init__(self, directory=None):
        self.path = (directory or _root()) / 'exchange.sqlite'

    @contextmanager
    def _db(self):
        if not storage.enabled():
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        db = storage.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('''CREATE TABLE IF NOT EXISTS questions (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, active INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open', reason TEXT, turn_id TEXT UNIQUE,
                    decided_at TEXT, delivered INTEGER NOT NULL DEFAULT 0)''')
                yield db
        finally:
            db.close()

    def offer(self, questions):
        """Reconcile only open items. Never overwrite an answer in transit."""
        with self._db() as db:
            db.execute("UPDATE questions SET active=0 WHERE status='open' AND active=1")
            db.executemany("""INSERT INTO questions(id,payload,active) VALUES(?,?,1)
                ON CONFLICT(id) DO UPDATE SET active=1,payload=excluded.payload
                WHERE questions.status='open'""",
                [(q['id'], json.dumps(q, ensure_ascii=False)) for q in questions])

    @staticmethod
    def _item(row):
        return dict(json.loads(row['payload']), status=row['status'],
                    reason=row['reason'], decided_at=row['decided_at'])

    def rows(self):
        with self._db() as db:
            return [self._item(row) for row in db.execute(
                'SELECT * FROM questions WHERE active=1 ORDER BY rowid')]

    def _find(self, identity):
        with self._db() as db:
            row = db.execute("""SELECT * FROM questions WHERE status='open' AND active=1
                AND (? IS NULL OR id=?) ORDER BY rowid LIMIT 1""", (identity, identity)).fetchone()
            return self._item(row) if row else None

    def next(self):
        return self._find(None)

    def get(self, identity):
        return self._find(identity) if identity else None

    def receipt(self, turn_id):
        with self._db() as db:
            row = db.execute('SELECT reason FROM questions WHERE turn_id=?', (turn_id,)).fetchone()
            return row[0] if row else None

    def resolve(self, identity, status, reason, turn_id):
        if status not in STATUSES - {'open'} or not reason.strip() or not turn_id:
            return False
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT id FROM questions WHERE turn_id=?', (turn_id,)).fetchone()
            if prior:
                return prior[0] == identity
            return db.execute("""UPDATE questions SET status=?,reason=?,turn_id=?,
                decided_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
                WHERE id=? AND status='open' AND active=1""",
                (status, reason, turn_id, identity)).rowcount == 1

    def pending(self):
        with self._db() as db:
            return [self._item(row) for row in db.execute(
                "SELECT * FROM questions WHERE status!='open' AND delivered=0")]

    def delivered(self, identity):
        with self._db() as db:
            db.execute('UPDATE questions SET delivered=1 WHERE id=?', (identity,))
