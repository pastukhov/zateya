"""One durable, owner-scoped queue for mobile text and PCM."""
from contextlib import contextmanager, closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .context import excerpt
from ..dialog_memory import MAX_ANSWER_CHARS, MAX_QUESTION_CHARS, MAX_TURNS
from ..archive import atomic_write_bytes
from ..postgres import db as storage


@dataclass(frozen=True)
class Turn:
    request_id: str
    conversation_id: str
    kind: str
    answer_to: str | None = None


@dataclass(frozen=True)
class Job:
    turn: Turn
    owner: str
    turn_id: str
    digest: str
    created_at: str
    status: str = "queued"
    retries: int = 0
    retry_at: float = 0
    transcript: str | None = None
    reply: str | None = None
    source_id: str | None = None
    processed: bool = False
    note_saved: bool = False
    audio_ready: bool = False
    error: str | None = None
    question: dict | None = None
    resolution: dict | None = None

    @property
    def context_id(self):
        return context_id(self.owner, self.turn.conversation_id)


def context_id(owner, conversation_id):
    return "mobile:" + hashlib.sha256(f"{owner}:{conversation_id}".encode()).hexdigest()


class Conflict(Exception):
    def __init__(self, code, question=None):
        super().__init__(code)
        self.question = question


def decode(row):
    if not row:
        return None
    fields = json.loads(row[0])
    fields["turn"] = Turn(**fields["turn"])
    return Job(**fields)


class MobileStore:
    def __init__(self, database, root, dialogue=None, *, initialize=True):
        self.database, self.root = Path(database), Path(root) / "mobile"
        self.dialogue = dialogue
        if initialize:
            self.initialize()

    def initialize(self):
        if not storage.enabled():
            self.database.parent.mkdir(parents=True, exist_ok=True)
            with self.connection() as db:
                os.chmod(self.database, 0o600)
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS mobile_turns (
                        seq INTEGER PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
                        context_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
                        payload TEXT NOT NULL, UNIQUE(owner, request_id));
                    CREATE INDEX IF NOT EXISTS mobile_context ON mobile_turns(context_id, seq);
                    CREATE INDEX IF NOT EXISTS mobile_status ON mobile_turns(status, seq);
                """)

    @contextmanager
    def connection(self, write=False):
        with closing(storage.connect(self.database, timeout=15, isolation_level=None)) as db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()

    def directory(self, job):
        return self.root / job.turn_id

    @staticmethod
    def _get(db, owner, request_id):
        return decode(db.execute("SELECT payload FROM mobile_turns WHERE owner=? AND request_id=?",
                                 (owner, request_id)).fetchone())

    def get(self, owner, request_id):
        with self.connection() as db:
            return self._get(db, owner, request_id)

    def history(self, owner, conversation_id):
        scope = (owner, context_id(owner, conversation_id))
        query = ("SELECT payload FROM mobile_turns WHERE owner=? AND context_id=? "
                 "AND status='ready' AND kind=? ORDER BY seq DESC LIMIT ?")
        with self.connection() as db:
            recording = decode(db.execute(query, (*scope, "recording", 1)).fetchone())
            recent = [decode(row) for row in db.execute(query, (*scope, "text", MAX_TURNS)).fetchall()]
        turns = []
        if recording:
            text = excerpt(recording.transcript, recent[0].transcript if recent else "")
            turns.append(dict(question=text, answer=recording.reply[:MAX_ANSWER_CHARS]))
        turns.extend(dict(question=job.transcript[:MAX_QUESTION_CHARS],
                          answer=job.reply[:MAX_ANSWER_CHARS]) for job in reversed(recent))
        return turns

    def recording(self, job):
        with self.connection() as db:
            return decode(db.execute("SELECT payload FROM mobile_turns WHERE context_id=? "
                                     "AND kind='recording' AND status='ready'", (job.context_id,)).fetchone())

    def pending(self):
        with self.connection() as db:
            rows = db.execute("SELECT payload FROM mobile_turns WHERE status IN ('queued','processing') "
                              "ORDER BY seq").fetchall()
        return [decode(row) for row in rows]

    def check_question(self, job):
        current = self.dialogue.pending(job.context_id) if self.dialogue else None
        if job.turn.answer_to:
            if not current or current["question_id"] != job.turn.answer_to:
                raise Conflict("question_expired")
        elif current:
            raise Conflict("question_pending", self.dialogue.public_question(current))
        return current

    def accept(self, owner, turn, payload):
        digest = hashlib.sha256(payload).hexdigest()
        with self.connection(write=True) as db:
            existing = self._get(db, owner, turn.request_id)
            if existing:
                if existing.digest != digest or existing.turn != turn:
                    raise Conflict("idempotency_conflict")
                return existing
            job = Job(turn, owner, str(uuid4()), digest, datetime.now(UTC).isoformat(),
                      transcript=payload.decode() if turn.kind == "text" else None)
            self.check_question(job)
            if turn.kind == "recording" and db.execute(
                "SELECT 1 FROM mobile_turns WHERE context_id=? LIMIT 1", (job.context_id,)
            ).fetchone():
                raise Conflict("idempotency_conflict")
            if db.execute("SELECT count(*) FROM mobile_turns WHERE owner=? AND "
                          "status IN ('queued','processing')", (owner,)).fetchone()[0] >= 8:
                raise Conflict("queue_full")
            self.directory(job).mkdir(mode=0o700, parents=True)
            if turn.kind != "text":
                atomic_write_bytes(self.directory(job) / "input.pcm", payload)
            db.execute("INSERT INTO mobile_turns(owner,request_id,context_id,kind,status,payload) "
                       "VALUES (?,?,?,?,?,?)", (owner, turn.request_id, job.context_id, turn.kind,
                                              job.status, json.dumps(asdict(job))))
            return job

    def save(self, job, **changes):
        updated = replace(job, **changes)
        with self.connection(write=True) as db:
            db.execute("UPDATE mobile_turns SET status=?, payload=? WHERE owner=? AND request_id=?",
                       (updated.status, json.dumps(asdict(updated)), job.owner, job.turn.request_id))
        return updated
