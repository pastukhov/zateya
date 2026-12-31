from unittest.mock import MagicMock

from .layout import STORES
from .server import install


def test_upgrades_leave_legacy_import_unchanged():
    assert STORES["/data/archive/voice-jobs.sqlite"] == ("queue", ("voice_jobs",))
    for version in (1, 2, 3, 4, 5):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [(version,)]
        install(db)
        sql = " ".join(call.args[0] for call in db.execute.call_args_list)
        assert ("CREATE TABLE queue.mobile_turns" in sql) == (version < 4)
        assert ("UPDATE public.version SET number=4" in sql) == (version < 4)
        assert ("CREATE SCHEMA accounts" in sql) == (version < 5)
        assert ("UPDATE public.version SET number=5" in sql) == (version < 5)
