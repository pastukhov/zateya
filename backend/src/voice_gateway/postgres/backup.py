"""Private daily PostgreSQL dumps. Check a restore before publishing a dump."""
from datetime import datetime, timezone
from pathlib import Path
import os
import subprocess
import time

import psycopg

SOCKET = "/pg/socket"
BACKUPS = Path("/pg/backup")


def admin(database="zateya"):
    return psycopg.connect(host=SOCKET, dbname=database, user="postgres", autocommit=True)


def dump():
    today = datetime.now(timezone.utc).date().isoformat()
    dest = BACKUPS / f"{today}.dump"
    if dest.exists():
        return
    temporary = BACKUPS / ".partial"
    with admin() as db:
        db.execute("SET lock_timeout = '60s'")
        db.execute("SELECT pg_advisory_lock(92081)")
        db.execute("RESET lock_timeout")
        if dest.exists():
            return
        subprocess.run(["pg_dump", "-h", SOCKET, "-Fc", "-f", temporary, "zateya"], check=True)
        db.execute("DROP DATABASE IF EXISTS restore_check")
        db.execute("CREATE DATABASE restore_check TEMPLATE template0")
        try:
            subprocess.run(["pg_restore", "-h", SOCKET, "-e", "-d", "restore_check", temporary],
                           check=True, stderr=subprocess.DEVNULL)
            with admin("restore_check") as restored:
                query = "SELECT name,report FROM public.migrations ORDER BY name"
                if db.execute(query).fetchall() != restored.execute(query).fetchall():
                    raise ValueError("Restore manifest mismatch")
                restored.execute("SELECT count(*) FROM audit.audit_cache")
                restored.execute("SELECT '[1,2]'::vector <=> '[1,2]'::vector")
        finally:
            db.execute("DROP DATABASE restore_check")
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        temporary.replace(dest)
        for old in sorted(BACKUPS.glob("????-??-??.dump"))[:-7]:
            old.unlink()
    print("Restore verified", today, flush=True)


def watch():
    from .layout import STORES
    os.umask(0o077)
    while True:
        try:
            with admin() as db:
                complete = db.execute("SELECT count(*) FROM public.migrations").fetchone()[0] == len(STORES)
            if complete:
                dump()
        except Exception as error:
            print("Backup unavailable", type(error).__name__, flush=True)
            complete = False
        time.sleep(900 if complete else 15)


if __name__ == "__main__":
    os.umask(0o077)
    dump()
