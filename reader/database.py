import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta

import psycopg
from psycopg.rows import dict_row


PASSWORD_ITERATIONS = 600_000
SESSION_DAYS = 30


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def now() -> str:
    return datetime.now(UTC).isoformat()


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(database: psycopg.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(UTC) + timedelta(days=SESSION_DAYS)).isoformat()
    database.execute(
        "INSERT INTO refresh_tokens (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
        (hash_token(token), user_id, expires_at),
    )
    return token


def create_api_token(name: str) -> str:
    token = secrets.token_urlsafe(40)
    with connect() as database:
        database.execute(
            "INSERT INTO api_tokens (name, token_hash, created_at) VALUES (%s, %s, %s)",
            (name, hash_token(token), now()),
        )
    return token
