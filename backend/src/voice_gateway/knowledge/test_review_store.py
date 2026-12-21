import sqlite3

import pytest

from .review_store import decide, sync


def evidence(quote='first'):
    return {'classification': 'conflict', 'citations': [
        {'path': 'a.md', 'quote': quote}, {'path': 'b.md', 'quote': 'second'},
    ]}


def history(db):
    return db.execute('SELECT id,status,reason,author,assessment FROM question_review_history ORDER BY revision').fetchall()


def test_stable_id_and_manual_decision(tmp_path):
    with sqlite3.connect(tmp_path / 'review.sqlite') as db:
        assessment = evidence()
        first, = sync(db, [(assessment, 'open', 'unclear')])
        identity = first['id']
        assert len(identity) == 64
        assert sync(db, [(assessment, 'open', 'unclear')]) == [first]
        assert len(history(db)) == 1
        decide(db, identity, 'alternative', 'different route')
        assessment['citations'].reverse()
        second, = sync(db, [(assessment, 'obsolete', 'automatic')])
        assert (second['id'], second['status'], second['reason']) == (identity, 'alternative', 'different route')
        decide(db, identity, 'open', 'reconsider')
        third, = sync(db, [(assessment, 'resolved', 'automatic')])
        assert third['status'] == 'open'
        assert third['reason'] == 'reconsider'
        assert history(db)[0][3] == 'automatic'
        assert history(db)[1][3] == 'manual'
        assert len(history(db)) == 4


def test_new_quote_separate_and_old_history_retained():
    with sqlite3.connect(':memory:') as db:
        old, = sync(db, [(evidence(), 'resolved', 'finished')])
        decide(db, old['id'], 'false_positive', 'different objects')
        new, = sync(db, [(evidence('modified'), 'open', 'unclear')])
        assert old['id'] != new['id']
        assert new['status'] == 'open'
        assert db.execute('SELECT count(*) FROM question_review').fetchone()[0] == 2
        assert len(history(db)) == 3


def test_atomic_and_existing_tables():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE audit_decisions (id INTEGER PRIMARY KEY, record TEXT)')
        db.execute('INSERT INTO audit_decisions VALUES (1, ?)', ('existing',))
        sync(db, [])
        with pytest.raises(ValueError):
            sync(db, [(evidence(), 'open', 'unclear'), (evidence('modified'), 'invalid', 'bad')])
        assert history(db) == []
        assert db.execute('SELECT record FROM audit_decisions').fetchone()[0] == 'existing'
        with pytest.raises(ValueError):
            decide(db, 'missing', 'open', 'unknown')
