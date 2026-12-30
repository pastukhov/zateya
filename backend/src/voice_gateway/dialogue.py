"""Durable, context-scoped clarification state; never a command parser.

A question is evidence, not a publication receipt. Expired/declined/superseded
questions remain in this journal and their original sources are never removed.
"""
from __future__ import annotations

import json
import os
import sqlite3
from .postgres import db as storage
import time
import uuid
from pathlib import Path


class DialogueStore:
    def __init__(self, path: Path, *, ttl_seconds=900, clock=time.time):
        self.path, self.ttl_seconds, self.clock = Path(path), ttl_seconds, clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS questions (id TEXT PRIMARY KEY, context TEXT, '
                       'source TEXT UNIQUE, payload TEXT, expires REAL, status TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS query_history (source TEXT PRIMARY KEY, context TEXT, '
                       'question TEXT, payload TEXT, expires REAL, status TEXT)')

    def _db(self):
        db = storage.connect(self.path, timeout=15)
        if not storage.enabled():
            os.chmod(self.path, 0o600)
        return db

    def pending(self, context):
        with self._db() as db:
            db.execute("UPDATE questions SET status='expired' WHERE context=? AND status='pending' AND expires<=?",
                       (context, self.clock()))
            row = db.execute("SELECT payload FROM questions WHERE context=? AND status='pending' ORDER BY rowid DESC LIMIT 1",
                             (context,)).fetchone()
        return json.loads(row[0]) if row else None

    def public_question(self, question):
        with self._db() as db:
            expires = db.execute("SELECT expires FROM questions WHERE id=?",
                                 (question["question_id"],)).fetchone()[0]
        return dict(id=question["question_id"], text=question["question"], expires_at=int(expires))

    def reset(self, context):
        with self._db() as db:
            db.execute("UPDATE questions SET status='reset' WHERE context=? AND status='pending'", (context,))
            db.execute("UPDATE query_history SET status='reset' WHERE context=? AND status='active'",(context,))

    def remember_query(self, context, source, question, answer, paths):
        payload=dict(question=question[:4000],paths=list(dict.fromkeys(paths))[:8],
                     answer=answer)
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO query_history VALUES (?, ?, ?, ?, ?, 'active')",
                       (source,context,question[:4000],json.dumps(payload,ensure_ascii=False),self.clock()+self.ttl_seconds))

    def query_context(self, context):
        with self._db() as db:
            row=db.execute("SELECT payload FROM query_history WHERE context=? AND status='active' "
                           "AND expires>? ORDER BY rowid DESC LIMIT 1",(context,self.clock())).fetchone()
        return json.loads(row[0]) if row else None

    def close_queries(self, context):
        with self._db() as db:
            db.execute("UPDATE query_history SET status='closed' WHERE context=? AND status='active'",(context,))

    def for_source(self, source):
        with self._db() as db:
            row = db.execute('SELECT payload FROM questions WHERE source=?', (source,)).fetchone()
        return json.loads(row[0]) if row else None

    def apply(self, context, source, clarification, resolution, pending, *, mobile_request_id=None):
        with self._db() as db:
            old = db.execute('SELECT payload FROM questions WHERE source=?', (source,)).fetchone()
            if old:
                return json.loads(old[0])
            if resolution:
                db.execute("UPDATE questions SET status=? WHERE id=? AND context=? AND status='pending'",
                           (resolution.action, resolution.question_id, context))
            if clarification is None:
                return None
            # An omitted resolution must not bypass the consecutive listen cap.
            depth = (pending['depth'] if pending else 0) + 1
            payload = dict(question_id=str(uuid.uuid5(uuid.NAMESPACE_URL, 'zateya-question:'+source)),
                           question=clarification.question, source_ids=clarification.source_ids,
                           depth=depth, listen=depth <= 3)
            if mobile_request_id:
                # Keep the new journal key unique while retaining the recording's receipt identity.
                origin = pending or {}
                payload["source_request_id"] = origin.get("source_request_id", mobile_request_id)
                payload["question_source"] = origin.get("question_source", source)
                if pending and payload["question_source"] not in payload["source_ids"]:
                    payload["source_ids"] = [*payload["source_ids"], payload["question_source"]]
            db.execute("UPDATE questions SET status='superseded' WHERE context=? AND status='pending'", (context,))
            db.execute("INSERT INTO questions VALUES (?, ?, ?, ?, ?, 'pending')",
                       (payload['question_id'], context, source, json.dumps(payload, ensure_ascii=False),
                        self.clock()+self.ttl_seconds))
            return payload
