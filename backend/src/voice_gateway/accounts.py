"""The existing vault's owner, legacy device credentials and mobile sessions."""
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sys
import uuid

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .jobs.auth import parse_device_tokens
from .middleware import RateLimiter
from .postgres import db

PHONE = "android-artem"


def digest(salt, token):
    return hashlib.sha256(salt + token.encode()).digest()


def bootstrap():
    with db.session() as conn:
        if not conn.execute("""INSERT INTO accounts.bootstrap VALUES(TRUE)
                ON CONFLICT DO NOTHING RETURNING singleton""").fetchone():
            return
        tokens = parse_device_tokens(os.environ.get("VOICE_DEVICE_TOKENS"))
        if not tokens or any(not key.strip() or not value.isascii() for key, value in tokens.items()):
            raise ValueError("Missing or invalid initial device credentials")
        conn.execute("INSERT INTO accounts.users(login) VALUES('artem')")
        conn.execute("INSERT INTO accounts.spaces VALUES('existing', '/data/obsidian')")
        conn.execute("INSERT INTO accounts.members VALUES('artem', 'existing', 'owner')")
        for device, token in tokens.items():
            salt = secrets.token_bytes(16)
            conn.execute("""INSERT INTO accounts.devices(device_id,login,space_id,salt,token_hash)
                VALUES(%s,'artem','existing',%s,%s)""", (device, salt, digest(salt, token)))
        if PHONE not in tokens:
            conn.execute("""INSERT INTO accounts.devices(device_id,login,space_id)
                VALUES(%s,'artem','existing')""", (PHONE,))


def authorize(device, token):
    if not device or "\0" in device:
        return False
    with db.session() as conn:
        rows = conn.execute("""WITH allowed AS (
                SELECT * FROM accounts.devices WHERE device_id=%s AND enabled
                    AND login='artem' AND space_id='existing')
            SELECT salt,token_hash FROM allowed WHERE salt IS NOT NULL
            UNION ALL
            SELECT s.salt,s.token_hash FROM accounts.sessions s JOIN allowed USING(device_id)
                WHERE s.expires_at > now()""", (device,)).fetchall()
    return any(hmac.compare_digest(digest(salt, token), stored) for salt, stored in rows)


def administer(password=None):
    with db.session() as conn:
        if not conn.execute("SELECT login FROM accounts.users WHERE login='artem' FOR UPDATE").fetchone():
            raise RuntimeError("Account not initialized")
        if password is not None:
            if not 12 <= len(password) <= 256:
                raise ValueError("Password must contain 12 to 256 characters")
            encoded = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3,
                               lanes=1, memory_cost=65536).derive_phc_encoded(password.encode())
            conn.execute("UPDATE accounts.users SET password_hash=%s WHERE login='artem'", (encoded,))
        conn.execute("DELETE FROM accounts.sessions WHERE device_id=%s", (PHONE,))


def login(name, password):
    with db.session() as conn:
        row = conn.execute("""SELECT password_hash FROM accounts.users u
            JOIN accounts.devices d USING(login)
            WHERE login='artem' AND d.device_id=%s AND d.space_id='existing'
                AND enabled FOR UPDATE OF u""", (PHONE,)).fetchone()
        if not row or not row[0]:
            return None
        try:
            Argon2id.verify_phc_encoded(password.encode(), row[0])
        except InvalidKey:
            return None
        if name != "artem":
            return None
        salt = secrets.token_bytes(16)
        token = secrets.token_urlsafe(32)
        conn.execute("DELETE FROM accounts.sessions WHERE expires_at <= now()")
        conn.execute("""INSERT INTO accounts.sessions(id,device_id,salt,token_hash,expires_at)
            VALUES(%s,%s,%s,%s,now()+interval '90 days')""",
                     (uuid.uuid4(), PHONE, salt, digest(salt, token)))
        return token


def install_login(app):
    limiter = RateLimiter(5, 60)

    @app.post("/api/voice/mobile/login")
    async def mobile_login(request: Request):
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(413)
            body.extend(chunk)
        try:
            data = json.loads(body.decode())
            if not isinstance(data, dict) or set(data) != {"login", "password"}:
                raise ValueError
            for value in data.values():
                if not isinstance(value, str) or not 1 <= len(value) <= 256:
                    raise ValueError
                value.encode()
        except (ValueError, RecursionError):
            raise HTTPException(400) from None
        if limiter.check("owner", "login") != "ok":
            raise HTTPException(429, headers={"Retry-After": "60"})
        token = await asyncio.to_thread(login, data["login"], data["password"])
        if not token:
            raise HTTPException(401)
        return JSONResponse({"device_id": PHONE, "token": token}, headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["set-password", "revoke-sessions"])
    if parser.parse_args().command == "set-password":
        if sys.stdin.isatty():
            parser.error("Provide the password via redirected stdin")
        administer(sys.stdin.readline(259).rstrip("\r\n"))
    else:
        administer()
