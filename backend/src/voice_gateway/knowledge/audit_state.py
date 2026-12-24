"""Protected audit cache and evidence storage, including prior database versions."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from ..postgres import db as storage
import stat

_APPLICATION_ID = 0x5A415544  # ZAUD


def _state_path(vault, path):
    path = Path(path).absolute()
    if '..' in path.parts or path.resolve() != path or path.is_relative_to(Path(vault).resolve()):
        raise ValueError('State database requires a nonsymlink path outside the vault')
    if not path.parent.is_dir():
        raise ValueError('State database parent directory must exist')
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    except FileExistsError:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('State database must be a regular file with one hard link')
    else:
        os.close(fd)
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = path.with_name(path.name + suffix)
        try:
            info = sidecar.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Unsafe state database sidecar')
    return path


class AuditState:
    def __init__(self, vault, path):
        self.db = None
        try:
            if storage.enabled():
                self.db = storage.connect(path)
                return
            self.db = storage.connect(_state_path(vault, path), timeout=5, isolation_level=None, check_same_thread=False)
            self.db.execute('PRAGMA synchronous=FULL')
            with self._transaction():
                app_id = self.db.execute('PRAGMA application_id').fetchone()[0]
                if app_id == 0:
                    if self.db.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone():
                        raise ValueError('State file belongs to a different application')
                    self.db.execute(f'PRAGMA application_id={_APPLICATION_ID}')
                elif app_id != _APPLICATION_ID:
                    raise ValueError('State file belongs to a different application')
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            self.close()
            raise ValueError('State database unavailable') from exc
        except ValueError:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()
