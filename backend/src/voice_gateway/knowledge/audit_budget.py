"""Transactional, persistent micro-USD accounting for the optional audit."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
import math
import os
import re
from pathlib import Path
import sqlite3
import stat
import uuid


MICRO_USD = 1_000_000
MAX_MICRO_USD = 2**63 - 1
_APPLICATION_ID = 0x5A415544  # ZAUD


def positive_decimal(value):
    """Reject ambiguous, nonfinite or impractically large monetary values."""
    try:
        if isinstance(value, str) and not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?', value):
            raise ValueError
        number = Decimal(value)
        if (
            not number.is_finite() or number <= 0 or number > MAX_MICRO_USD
            or len(number.as_tuple().digits) > 24 or number.adjusted() < -18
        ):
            raise ValueError
        return number
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise ValueError('Invalid positive monetary amount') from exc


def budget_micro_usd(amount):
    exact = Fraction(positive_decimal(amount)) * MICRO_USD
    if exact.denominator != 1 or not 1 <= exact <= MAX_MICRO_USD:
        raise ValueError('Budget must be a positive whole number of micro-USD')
    return int(exact)


def cost_micro_usd(input_tokens, output_tokens, input_rate, output_rate):
    # The per-million rate in USD is also the per-token rate in micro-USD.
    cost = math.ceil(input_tokens * Fraction(input_rate) + output_tokens * Fraction(output_rate))
    if not 0 <= cost <= MAX_MICRO_USD:
        raise ValueError('Cost is outside the ledger range')
    return cost


def _state_path(vault, path):
    path = Path(path).absolute()
    if '..' in path.parts or path.resolve() != path or path.is_relative_to(Path(vault).resolve()):
        raise ValueError('Budget database requires a nonsymlink path outside the vault')
    if not path.parent.is_dir():
        raise ValueError('Budget database parent directory must exist')
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    except FileExistsError:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Budget database must be a regular file with one hard link')
    else:
        os.close(fd)
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = path.with_name(path.name + suffix)
        try:
            info = sidecar.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Unsafe budget database sidecar')
    return path


class Budget:
    """One ledger shared by all runs using the same state file."""

    def __init__(self, vault, path, limit, expires_at):
        self.owner = uuid.uuid4().hex
        self.source = "knowledge"
        self.limit = limit
        self.expires_at = expires_at
        self.db = None
        try:
            self.db = sqlite3.connect(_state_path(vault, path), timeout=5, isolation_level=None, check_same_thread=False)
            self.db.execute('PRAGMA synchronous=FULL')
            with self._transaction():
                app_id = self.db.execute('PRAGMA application_id').fetchone()[0]
                if app_id == 0:
                    if self.db.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone():
                        raise ValueError('State file belongs to a different application')
                    self.db.execute('CREATE TABLE charges (id INTEGER PRIMARY KEY, '
                                    'reserved INTEGER NOT NULL, actual INTEGER)')
                    self.db.execute(f'PRAGMA application_id={_APPLICATION_ID}')
                elif app_id != _APPLICATION_ID:
                    raise ValueError('State file belongs to a different application')
                self.db.execute('CREATE TABLE IF NOT EXISTS charge_activity ('
                                'id INTEGER PRIMARY KEY, owner TEXT, started INTEGER NOT NULL, source TEXT NOT NULL)')
                self.snapshot()
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            self.close()
            raise ValueError('Budget database unavailable') from exc
        except ValueError:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            try:
                self.db.execute('UPDATE charge_activity SET owner=NULL WHERE owner=?', (self.owner,))
            except sqlite3.Error:
                # A crash or failed cleanup ages out of active status. The
                # corresponding charges remain in the conservative total.
                pass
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

    def snapshot(self):
        spent, reserved, active = self.db.execute(
            'SELECT COALESCE(SUM(actual), 0), '
            'COALESCE(SUM(CASE WHEN actual IS NULL THEN reserved ELSE 0 END), 0), '
            'COALESCE(SUM(CASE WHEN actual IS NULL AND owner IS NOT NULL AND started > unixepoch()-600 '
            'THEN reserved ELSE 0 END), 0) FROM charges LEFT JOIN charge_activity USING(id)'
        ).fetchone()
        return dict(limit_micro_usd=self.limit, spent_micro_usd=spent,
                    reserved_micro_usd=reserved, active_micro_usd=active,
                    unconfirmed_micro_usd=reserved-active, remaining_micro_usd=max(0, self.limit - spent - reserved))

    def expired(self):
        return self.expires_at is not None and datetime.now(timezone.utc) >= self.expires_at

    def reserve(self, amount):
        with self._transaction():
            if self.expired():
                return None, 'expired'
            if amount > self.snapshot()['remaining_micro_usd']:
                return None, 'budget_exhausted'
            cursor = self.db.execute('INSERT INTO charges (reserved) VALUES (?)', (amount,))
            self.db.execute('INSERT INTO charge_activity VALUES (?, ?, unixepoch(), ?)',
                            (cursor.lastrowid, self.owner, self.source))
            return cursor.lastrowid, None

    def settle(self, reservation, actual):
        with self._transaction():
            cursor = self.db.execute(
                'UPDATE charges SET actual = ? WHERE id = ? AND actual IS NULL', (actual, reservation)
            )
            if cursor.rowcount != 1:
                raise ValueError('Invalid budget reservation')
            self.db.execute('UPDATE charge_activity SET owner=NULL WHERE id=?', (reservation,))
