"""Per-boot database authentication for isolated Unix-socket clients."""
from pathlib import Path
import secrets

from psycopg import sql

from .layout import OWNERS


def provision(db):
    for role in OWNERS:
        # Each directory is a separate tmpfs volume, read-only in exactly one client.
        folder = Path("/pg", role)
        password = secrets.token_urlsafe(48)
        temporary = folder / ".next"
        temporary.unlink(missing_ok=True)
        temporary.write_text(password)
        with db.cursor() as cursor:
            verifier = db.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
            cursor.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(verifier.decode())))
        temporary.chmod(0o444)
        temporary.replace(folder / "password")
