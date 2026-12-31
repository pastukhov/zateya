"""Entrypoint of the database container. No TCP listener or host credentials."""
import os
from pathlib import Path
import subprocess
import sys

from psycopg import sql

from .backup import admin, BACKUPS, SOCKET
from .layout import OWNERS

ROOT = Path("/pg/state/db")
HERE = Path(__file__).parent


def install(db):
    if db.execute("SELECT to_regclass('public.version')").fetchone()[0]:
        version = db.execute("SELECT number FROM public.version").fetchall()
        if version == [(1,)]:
            with db.transaction():
                db.execute("""CREATE TABLE audit.live_revisions(
                    path TEXT, raw TEXT, body TEXT NOT NULL, PRIMARY KEY(path,raw))""")
                db.execute("GRANT SELECT, INSERT ON audit.live_revisions TO semantic")
                db.execute("UPDATE public.version SET number=2")
            version = [(2,)]
        if version == [(2,)]:
            with db.transaction():
                db.execute("""CREATE TABLE audit.live_attempts(
                    path TEXT, body TEXT, status TEXT NOT NULL, PRIMARY KEY(path,body))""")
                db.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON audit.live_attempts TO semantic")
                db.execute("UPDATE public.version SET number=3")
            version = [(3,)]
        if version == [(3,)]:
            with db.transaction():
                db.execute("""CREATE TABLE queue.mobile_turns (
                        seq BIGSERIAL PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
                        context_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
                        payload TEXT NOT NULL, UNIQUE(owner, request_id));
                    CREATE INDEX mobile_context ON queue.mobile_turns(context_id, seq);
                    CREATE INDEX mobile_status ON queue.mobile_turns(status, seq);""")
                db.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON queue.mobile_turns TO backend")
                db.execute("GRANT USAGE, SELECT, UPDATE ON queue.mobile_turns_seq_seq TO backend")
                db.execute("UPDATE public.version SET number=4")
            version = [(4,)]
        if version == [(4,)]:
            with db.transaction():
                db.execute((HERE / "accounts.sql").read_text())
                db.execute("UPDATE public.version SET number=5")
        elif version != [(5,)]:
            raise RuntimeError("Unknown schema version")
        return
    with db.transaction():
        db.execute((HERE / "schema.sql").read_text())
        db.execute("ALTER TABLE public.migrations ENABLE ROW LEVEL SECURITY")
        db.execute("CREATE VIEW public.imported AS SELECT name FROM public.migrations")
        for role, schemas in OWNERS.items():
            db.execute(f"CREATE ROLE {role} LOGIN")
            for schema in schemas:
                db.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
                db.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}")
                db.execute(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {role}")
            db.execute(f"GRANT SELECT ON public.imported TO {role}")
            db.execute(f"GRANT INSERT, SELECT ON public.migrations TO {role}")
            db.execute(sql.SQL("CREATE POLICY {} ON public.migrations TO {} USING (name = ANY({}))")
                       .format(sql.Identifier(role), sql.Identifier(role), sql.Literal(list(schemas))))
        db.execute((HERE / "accounts.sql").read_text())
        db.execute("GRANT USAGE ON SCHEMA exchange,catalogue TO semantic")
        db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA catalogue TO semantic")
        db.execute("GRANT SELECT, INSERT, UPDATE ON exchange.questions TO semantic")
        db.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA exchange TO semantic")


def run():
    os.umask(0o077)
    BACKUPS.chmod(0o700)
    if not (ROOT / "PG_VERSION").exists():
        if (BACKUPS / "initialized").exists():
            raise RuntimeError("Missing data volume, restore a verified backup")
        subprocess.run(["initdb", "-D", ROOT, "--locale=C.UTF-8", "--auth-local=peer",
                        "--auth-host=reject", "--data-checksums"], check=True)
    (ROOT / "pg_hba.conf").write_text(
        "local all postgres peer\nlocal zateya backend,worker,semantic scram-sha-256\n")
    args = ["-D", str(ROOT), "-h", "", "-k", SOCKET, "-c", "log_statement=none",
            "-c", "log_min_error_statement=panic", "-c", "log_error_verbosity=terse"]
    subprocess.run(["pg_ctl", "-D", ROOT, "-o", f"-h '' -k {SOCKET} -c log_min_error_statement=panic",
                    "-w", "start"], check=True)
    try:
        with admin("postgres") as db:
            if not db.execute("SELECT 1 FROM pg_database WHERE datname='zateya'").fetchone():
                if (BACKUPS / "initialized").exists():
                    raise RuntimeError("Missing database")
                db.execute("CREATE DATABASE zateya")
        with admin() as db:
            install(db)
            from .auth import provision
            provision(db)
        (BACKUPS / "initialized").touch()
    finally:
        subprocess.run(["pg_ctl", "-D", ROOT, "-m", "fast", "-w", "stop"], check=True)
    subprocess.Popen([sys.executable, "-c",
                      "from backend.src.voice_gateway.postgres.backup import watch; watch()"])
    Path("/tmp/serving").touch()
    os.execvp("postgres", ["postgres", *args])


if __name__ == "__main__":
    run()
