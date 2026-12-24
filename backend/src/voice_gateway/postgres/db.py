"""Store connections. Compose explicitly selects PostgreSQL, never a fallback."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg.pq import TransactionStatus

from .layout import STORES


def enabled():
    return "ZATEYA_PG_ROLE" in os.environ


def session(*, autocommit=False):
    role = os.environ["ZATEYA_PG_ROLE"]
    return psycopg.connect(host="/pg/socket", user=role, dbname="zateya",
                           password=Path("/pg/client/password").read_text(),
                           connect_timeout=3, autocommit=autocommit)


def connect(path, **options):
    if not enabled():
        return sqlite3.connect(path, **options)
    uri = urlsplit(str(path)) if options.get("uri") else None
    name = unquote(uri.path) if uri else str(path)
    schema = STORES[name][0]
    try:
        return Store(schema, options.get("timeout", 5), uri and uri.query == "mode=ro")
    except psycopg.Error as error:
        raise sqlite3.OperationalError("PostgreSQL connection unavailable") from error


def _rows(cursor):
    names = [col.name for col in cursor.description or ()]

    class Row(tuple):
        def keys(self):
            return names

        def __getitem__(self, key):
            return super().__getitem__(names.index(key) if isinstance(key, str) else key)

    return Row


def _sql(statement):
    # Only the fixed templates in gateway stores reach this function.
    statement = statement.strip()
    if statement.startswith("INSERT OR IGNORE INTO "):
        statement = "INSERT INTO " + statement[22:] + " ON CONFLICT DO NOTHING"
    return (statement.replace("?", "%s")
            .replace("strftime('%Y-%m-%dT%H:%M:%fZ','now')",
                     """to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')""")
            .replace("strftime('%Y-%m-%dT%H:%M:%SZ','now')",
                     """to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"')""")
            .replace("date('now')", "CURRENT_DATE::text")
            .replace("LIMIT -1 OFFSET", "OFFSET")
            .replace("MAX(turns.note_saved", "GREATEST(turns.note_saved"))


class Store:
    """Shared parameterized statements and explicit transaction boundaries."""
    row_factory = None

    def __init__(self, schema, timeout, readonly):
        self.schema = schema
        self.raw = session(autocommit=True)
        self.raw.execute(f'SET search_path = "{schema}"')
        self.raw.execute(f"SET lock_timeout = {max(1, int(timeout * 1000))}")
        if readonly:
            self.raw.execute("SET default_transaction_read_only = on")

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        if kind:
            self.rollback()
        else:
            self.commit()
        if self.schema == "dialogue":
            self.close()

    def close(self):
        self.raw.close()

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def _begin(self):
        self.raw.execute("BEGIN")
        # Previous BEGIN IMMEDIATE protected read/modify/write across processes.
        self.raw.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.schema,))

    @contextmanager
    def atomic(self):
        with self.raw.transaction():
            self.raw.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.schema,))
            yield

    def execute(self, statement, params=()):
        query = _sql(statement)
        try:
            if query.startswith(("CREATE TABLE IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS")):
                return  # Versioned centrally in schema.sql.
            if query == "BEGIN IMMEDIATE":
                return self._begin()
            if query == "BEGIN":
                query = "BEGIN ISOLATION LEVEL REPEATABLE READ"
            if self.schema in ("exchange", "dialogue") and query.startswith(("INSERT ", "UPDATE ", "DELETE ")):
                if self.raw.info.transaction_status == TransactionStatus.IDLE:
                    self._begin()
            cursor = psycopg.ClientCursor(self.raw, row_factory=_rows if self.row_factory else None)
            cursor.execute(query, params or None)
            return cursor
        except psycopg.Error as error:
            raise sqlite3.OperationalError(f"Store {self.schema} failed ({error.sqlstate})") from error

    def executemany(self, statement, rows):
        try:
            with self.raw.cursor() as cursor:
                cursor.executemany(_sql(statement), rows)
        except psycopg.Error as error:
            raise sqlite3.OperationalError(f"Batch failed ({error.sqlstate})") from error
