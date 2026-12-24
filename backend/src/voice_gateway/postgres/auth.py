"""Database authentication from the sealed GitHub release for isolated Unix-socket clients."""
import os
import re

from psycopg import sql

from .layout import OWNERS


def provision(db):
    passwords = {r: os.environ.pop(f"ZATEYA_PG_{r.upper()}_PASSWORD") for r in OWNERS}
    if len(set(passwords.values())) != len(OWNERS) or not all(
            re.fullmatch(r"[A-Za-z0-9_-]{64}", p) for p in passwords.values()):
        raise ValueError("Invalid PostgreSQL credentials")
    with db.transaction():
        for role, password in passwords.items():
            verifier = db.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
            db.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(verifier.decode())))
