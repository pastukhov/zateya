"""Integration checks, run only against a disposable Compose project."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ..dialog_vectors import DialogVectors
from ..knowledge.retrieval import VaultRetrieval

if os.environ.get("ZATEYA_DISPOSABLE_TEST") != "1":
    raise RuntimeError("Integration checks require a disposable project")


def compare():
    from .search import refresh, rank
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [(1., 0.) + (0.,) * 254 if "причал" in text or "паром" in text
                else (0., 1.) + (0.,) * 254 for text in texts]

    with TemporaryDirectory() as folder:
        root = Path(folder)
        page = root / "A.md"
        page.write_text("---\nprivate: true\n---\n" + "обычная запись " * 70 + "причал " + "описание " * 600)
        (root / "B.md").write_text("Docker Compose")
        (root / "hidden.md").write_text("---\nai_review: false\n---\nпричал")
        reader = VaultRetrieval(root, respect_ai_review=True)
        old = DialogVectors("synthetic")
        old._embed = embed
        questions = ("паром", "Docker")
        def answers(ranker):
            return [[p["path"] for p in reader.search(q, refine=lambda q, _: (q, None),
                     semantic=ranker)["retrieved_pages"]] for q in questions]

        baseline = answers(old.__call__)
        refresh(root, embed)
        calls.clear()
        refresh(root, embed)
        assert not calls
        class Indexed:
            indexed = True
            rank = staticmethod(lambda q, docs: rank(q, docs, embed))
        new = answers(Indexed())
        assert not baseline[0] and baseline[1][0] == "B.md"
        assert new[0][0] == "A.md" and new[1][0] == "B.md"
        assert not any("hidden.md" in hits for hits in new)
        assert calls == [1, 1]
        print("Synthetic top-1", baseline, new)
        page.write_text("---\nai_review: false\n---\nпричал")
        assert "A.md" not in answers(Indexed())[0]
        page.unlink()
        refresh(root, embed)


def check_accounts():
    from .. import accounts
    from .db import session
    from unittest.mock import patch

    with patch.dict(os.environ, VOICE_DEVICE_TOKENS='{"mic":"one","android-artem":"two"}'):
        accounts.bootstrap()
    with patch.dict(os.environ, VOICE_DEVICE_TOKENS='{"mic":"changed","new":"three"}'):
        accounts.bootstrap()
    assert accounts.authorize("mic", "one")
    assert not accounts.authorize("mic", "changed")
    assert not accounts.authorize("new", "three")
    assert not accounts.authorize("android-artem", "one")
    password = "synthetic-password"
    accounts.administer(password)
    assert accounts.login("artem", "wrong") is None
    assert accounts.login("other", password) is None
    first = accounts.login("artem", password)
    second = accounts.login("artem", password)
    assert first and second and first != second
    assert accounts.authorize(accounts.PHONE, first)
    assert accounts.authorize(accounts.PHONE, second)
    assert not accounts.authorize("mic", first)
    with session() as conn:
        assert conn.execute("SELECT password_hash FROM accounts.users").fetchone()[0].startswith("$argon2id$")
        assert conn.execute("""SELECT count(*) FROM accounts.sessions
            WHERE expires_at BETWEEN now()+interval '89 days' AND now()+interval '90 days'""").fetchone() == (2,)
    accounts.administer()
    assert not accounts.authorize(accounts.PHONE, first)
    assert not accounts.authorize(accounts.PHONE, second)
    assert accounts.authorize(accounts.PHONE, "two")


def backend():
    check_accounts()
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from ..jobs.store import VoiceJobStore, JobConflict
    from ..mobile.store import MobileStore, Turn
    from ..agents.sessions import AgentSessionStore
    from ..alice.store import AliceStore
    from ..usage.store import UsageStore
    from ..dialogue import DialogueStore
    from ..knowledge.review_exchange import Exchange
    from ..knowledge.store import KnowledgeStore

    root = Path("/data/archive")
    jobs = VoiceJobStore(root / "voice-jobs.sqlite", root)
    jobs.initialize()
    def claim(_):
        try:
            return jobs.claim_upload("device", "one")[0]
        except JobConflict as exc:
            assert str(exc) == "upload_in_progress"
            return False
    with ThreadPoolExecutor(4) as executor:
        claims = list(executor.map(claim, range(8)))
    assert sum(claims) == 1
    # Keep test archives on the container filesystem, owned and removed by its user.
    with TemporaryDirectory() as archive:
        mobile = MobileStore(jobs.database, archive)
        turn = Turn(str(uuid4()), str(uuid4()), "text")
        with ThreadPoolExecutor(2) as executor:
            first, duplicate = executor.map(lambda _: mobile.accept("phone", turn, b"one"), range(2))
        assert first == duplicate and mobile.pending() == [first]
        assert mobile.get("other", turn.request_id) is None
        mobile.save(first, status="ready")
        assert not mobile.pending()
    sessions = AgentSessionStore(root / "llm-sessions.sqlite3")
    sessions.initialize()
    sessions.begin("device", "one", "hash")
    assert sessions.history("device") == []
    alice = AliceStore(root / "alice.sqlite3")
    alice.initialize()
    assert alice.claim_next() is None
    from ..alice.models import AliceEvent, AliceReply
    from ..text_turns import TextTurnResult
    fallback = AliceReply(text="queued")
    events = [AliceEvent(owner="owner", context_id="mic", skill_id="skill", session_id="session",
                         message_id=str(i), payload_hash="", action="new_idea", text="Запиши мысль",
                         archive_dir="/tmp/alice") for i in range(2)]
    for event in events:
        alice.accept(event, fallback)
        job = alice.claim_next()
        alice.complete(job.job_id, TextTurnResult("ответ " + event.message_id, None, None, "test", None))
    for event in reversed(events):
        assert alice.resolve_webhook_reply(event, fallback).text == "ответ " + event.message_id
    usage = UsageStore(root / "usage.sqlite3")
    usage.initialize()
    usage.finish_turn("test", channel="voice", outcome="ok", operation="none", note_saved=False)
    dialogue = DialogueStore(root / "knowledge-state/dialogue.sqlite3")
    assert dialogue.pending("device") is None
    with TemporaryDirectory() as vault:
        store = KnowledgeStore(Path(vault), root / "knowledge-state")
        assert store.completed_operation("device", "one") is None
    exchange = Exchange()
    exchange.offer([{"id": "test"}])
    assert exchange.next()["id"] == "test"
    assert exchange.resolve("test", "resolved", "manual", "turn")


def semantic():
    from ..knowledge.audit_state import AuditState
    from ..knowledge.review_store import sync, decide
    from ..model_usage import ModelUsage
    with AuditState("/vault", "/data/index/semantic.sqlite") as state:
        from types import SimpleNamespace
        from ..knowledge.revisions import prepare, remember_attempt
        path = 'example.md'
        docs = {path: SimpleNamespace(sha256='abc')}
        with state._transaction():
            changed, aliases = prepare(state.db, Path('/vault'), {path: 'hello'}, docs)
            for status in ('started', 'failed', 'done'):
                remember_attempt(state.db, path, 'abc', status)
        assert not changed and aliases[path, 'abc'] == 'abc'
        item = {"citations": [{"path": p, "quote": "test"} for p in ("a", "b")]}
        decision, = sync(state.db, [(item, "open", "check")])
        decide(state.db, decision["id"], "resolved", "manual")
        assert sync(state.db, [(item, "open", "check")])[0]["status"] == "resolved"
    stats = ModelUsage()
    stats.record("test", "fake", {"seconds": 1})
    assert stats.rows()[0]["seconds"] == 1
    compare()


def seed():
    """A fake legacy audit, including duplicate claims and a gap in generated ids."""
    import sqlite3
    with sqlite3.connect("/data/index/semantic.sqlite") as db:
        db.executescript("""
            PRAGMA application_id=1514231108;
            CREATE TABLE live_revisions(path TEXT, raw TEXT, body TEXT, PRIMARY KEY(path,raw));
            INSERT INTO live_revisions VALUES ('legacy','r','b');
            CREATE TABLE live_attempts(path TEXT, body TEXT, status TEXT, PRIMARY KEY(path,body));
            INSERT INTO live_attempts VALUES ('legacy','b','failed');
            CREATE TABLE audit_cache(key TEXT PRIMARY KEY, result TEXT NOT NULL);
            INSERT INTO audit_cache VALUES ('a','текст');
            CREATE TABLE audit_claims(id INTEGER PRIMARY KEY, record TEXT NOT NULL);
            INSERT INTO audit_claims VALUES (1,'same'), (8,'same');
            CREATE TABLE audit_decisions(id INTEGER PRIMARY KEY, record TEXT NOT NULL);
            INSERT INTO audit_decisions VALUES (4,'test');
        """)


def audit_import():
    from .db import session
    with session() as db:
        assert db.execute("SELECT * FROM audit.live_revisions").fetchall() == [('legacy','r','b')]
        assert db.execute("SELECT * FROM audit.live_attempts").fetchall() == [('legacy','b','failed')]
        assert db.execute("SELECT * FROM audit.audit_cache").fetchall() == [("a", "текст")]
        assert db.execute("SELECT * FROM audit.audit_claims ORDER BY id").fetchall() == [(1, "same"), (8, "same")]
        assert db.execute("INSERT INTO audit.audit_claims(record) VALUES('new') RETURNING id").fetchone() == (9,)
        assert db.execute("SELECT * FROM audit.audit_decisions").fetchall() == [(4, "test")]
        assert db.execute("SELECT NOT has_schema_privilege('queue','USAGE')").fetchone() == (True,)
