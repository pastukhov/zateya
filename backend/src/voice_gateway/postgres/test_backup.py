from unittest.mock import MagicMock

from . import backup


def test_concurrent_backup_reuses_published_dump(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, 'BACKUPS', tmp_path)
    db = MagicMock()
    monkeypatch.setattr(backup, 'admin', lambda: db)
    run = MagicMock()
    monkeypatch.setattr(backup.subprocess, 'run', run)

    def execute(sql):
        if 'pg_try_advisory_lock' in sql:
            result = MagicMock()
            result.fetchone.return_value = (False,)
            return result
        if 'pg_advisory_lock' in sql:
            today = backup.datetime.now(backup.timezone.utc).date()
            (tmp_path / f'{today}.dump').write_bytes(b'verified')
    db.__enter__.return_value.execute.side_effect = execute
    backup.dump()
    run.assert_not_called()
