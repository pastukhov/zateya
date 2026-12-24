"""One-way import. Keep originals, independent snapshots and verified manifests."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from psycopg import sql
from psycopg.types.json import Jsonb

from .db import session
from .layout import OWNERS, STORES


def fingerprint(rows):
    # Compare multisets (including duplicates) without relying on collation.
    digests = []
    for row in rows:
        encoded = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        digests.append(hashlib.sha256(encoded.encode()).digest())
    total = hashlib.sha256()
    for digest in sorted(digests):
        total.update(digest)
    return dict(rows=len(digests), sha256=total.hexdigest())


def transfer(source, db, schema, table):
    dest = sql.Identifier(schema, table)
    fields = [c.name for c in db.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(dest)).description]
    columns = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")')]
    if set(columns) != set(fields) - {"rowid"}:
        raise ValueError(f"Unexpected columns in {schema}.{table}")
    selection = sql.SQL(",").join(map(sql.Identifier, fields))
    query = "SELECT " + ",".join(f'"{c}"' for c in fields) + f' FROM "{table}"'
    with db.cursor().copy(sql.SQL("COPY {} ({}) FROM STDIN").format(dest, selection)) as stream:
        for row in source.execute(query):
            stream.write_row(row)
    before = fingerprint(source.execute(query))
    with db.cursor(name="verify_import") as cursor:
        cursor.execute(sql.SQL("SELECT {} FROM {}").format(selection, dest))
        if before != fingerprint(cursor):
            raise ValueError(f"Import mismatch in {schema}.{table}")
    for field in ("rowid", "revision", "event_id", "id"):
        if field not in fields:
            continue
        seq, = db.execute("SELECT pg_get_serial_sequence(%s,%s)", (f"{schema}.{table}", field)).fetchone()
        if seq and before["rows"]:
            db.execute(sql.SQL("SELECT setval(%s, max({})) FROM {}").format(sql.Identifier(field), dest), (seq,))
    return before


def snapshot(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Unsafe legacy database")
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(path) + suffix)
        if side.is_symlink() or (side.exists() and (not side.is_file() or side.stat().st_nlink != 1)):
            raise ValueError("Unsafe legacy sidecar")
    backup = path.with_name(path.name + ".pre-pg")
    temp = path.with_name(path.name + ".snapshot")
    temp.unlink(missing_ok=True)
    temp.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(temp)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Damaged legacy store")
    temp.replace(backup)
    return backup


def migrate(db, path, schema, tables):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (schema,))
        if db.execute("SELECT 1 FROM public.migrations WHERE name=%s", (schema,)).fetchone():
            return
        if path.resolve() != path:
            raise ValueError("Unsafe source path")
        if not path.exists() and path.with_name(path.name + ".pre-pg").exists():
            raise ValueError("Missing original database")
        if schema == "audit" and not path.exists() and (path.parent / "knowledge-audit.json").exists():
            raise ValueError("Missing audit database")
        if path.is_symlink():
            raise ValueError("Unsafe source")
        report = {}
        if path.exists():
            backup = snapshot(path)
            with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as source:
                if schema == "catalogue" and (source.execute("PRAGMA application_id").fetchone()[0] != 0x5A494458
                                              or source.execute("PRAGMA user_version").fetchone()[0] != 1):
                    raise ValueError("Unknown index format")
                if schema == "audit" and source.execute("PRAGMA application_id").fetchone()[0] != 0x5A415544:
                    raise ValueError("Unknown audit format")
                found = {r[0] for r in source.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                if found - set(tables):
                    raise ValueError(f"Unknown tables in {schema}")
                if schema == "audit" and not {"audit_cache", "audit_claims", "audit_decisions"} <= found:
                    raise ValueError("Incomplete audit store")
                for table in tables:
                    if table in found:
                        report[table] = transfer(source, db, schema, table)
        db.execute("INSERT INTO public.migrations(name,report) VALUES(%s,%s)", (schema, Jsonb(report)))
        print("Verified", schema, {k: v["rows"] for k, v in report.items()}, flush=True)


def bootstrap():
    role = os.environ["ZATEYA_PG_ROLE"]
    deadline = time.monotonic() + 100
    with session(autocommit=True) as db:
        for path, (schema, tables) in STORES.items():
            if schema in OWNERS[role]:
                migrate(db, Path(path), schema, tables)
        if role == "semantic":
            while db.execute("SELECT count(*) FROM public.imported WHERE name IN ('catalogue','exchange')").fetchone()[0] < 2:
                if time.monotonic() > deadline:
                    raise TimeoutError("Waiting for worker and backend migrations")
                time.sleep(1)


if __name__ == "__main__":
    try:
        bootstrap()
    except Exception as error:
        print("Migration aborted", type(error).__name__, getattr(error, "sqlstate", None), flush=True)
        raise SystemExit(1) from None
    for label in ("A", "B"):
        os.environ.pop(f"ZATEYA_PG_WORKER_{label}", None)
    os.execvp(sys.argv[1], sys.argv[1:])
