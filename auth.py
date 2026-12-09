# -*- coding: utf-8 -*-
"""Login password, sessions, CSRF and rate limiting for Avito Hunter.

The login password is a separate entity from ``secret_store``'s application
password: the latter is a random key that encrypts stored secrets, the former is
chosen by the user and only its Argon2id hash is stored (encrypted with the
application key, so it travels in ``secrets.enc``).

Nothing here changes the encryption key: changing the login password never
re-encrypts Telegram or AI secrets.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

import avito_db
import secret_store

SESSION_COOKIE = "ah_session"
CSRF_COOKIE = "ah_csrf"
CSRF_HEADER = "X-CSRF-Token"

SESSION_TTL = timedelta(days=7)
SESSION_RENEW_AFTER = timedelta(hours=1)
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024

RATE_LIMIT_WINDOW = timedelta(minutes=15)
RATE_LIMIT_PER_IP = 5
RATE_LIMIT_GLOBAL = 20
ATTEMPT_RETENTION = timedelta(hours=1)

PUBLIC_PATHS = {"/health", "/login", "/setup", "/favicon.ico"}
PUBLIC_PREFIXES = ("/static/",)
PUBLIC_API = {
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/setup",
}

_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


# ----------------------------------------------------------------------
# Time helpers
# ----------------------------------------------------------------------
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# ----------------------------------------------------------------------
# Password
# ----------------------------------------------------------------------
def validate_password(password: str) -> str:
    """Return the password or raise ``ValueError``.

    Only a length floor is enforced: a long passphrase must be accepted, so no
    digit/case/symbol rules are applied.
    """
    value = password or ""
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов"
        )
    if len(value) > MAX_PASSWORD_LENGTH:
        raise ValueError("Пароль слишком длинный")
    return value


def hash_password(password: str) -> str:
    return _hasher.hash(validate_password(password))


def verify_password(phc: str, password: str) -> bool:
    try:
        return bool(_hasher.verify(phc, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    except Exception:
        return False


def password_is_set(conn: sqlite3.Connection) -> bool:
    return secret_store.has_auth_hash(conn)


def set_password(conn: sqlite3.Connection, password: str) -> None:
    """Set the login password.  The encryption key is not touched."""
    phc = hash_password(password)
    with conn:
        secret_store.set_auth_hash(conn, phc)


def change_password(
    conn: sqlite3.Connection, current: str, new: str
) -> None:
    """Verify the current password, store the new one, revoke every session."""
    phc = secret_store.get_auth_hash(conn)
    if phc is None:
        raise ValueError("Пароль ещё не установлен")
    if not verify_password(phc, current):
        raise ValueError("Текущий пароль неверен")
    new_phc = hash_password(new)
    with conn:
        secret_store.set_auth_hash(conn, new_phc)
        avito_db.delete_all_auth_sessions(conn)


# ----------------------------------------------------------------------
# Sessions
# ----------------------------------------------------------------------
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(
    conn: sqlite3.Connection,
    ip: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, str, datetime]:
    """Create a session and return ``(token, csrf_token, expires_at)``."""
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    expires = _utcnow() + SESSION_TTL
    with conn:
        avito_db.create_auth_session(
            conn,
            _token_hash(token),
            csrf,
            _iso(expires),
            ip,
            (user_agent or "")[:300] or None,
        )
    return token, csrf, expires


def resolve_session(
    conn: sqlite3.Connection, token: str | None
) -> sqlite3.Row | None:
    """Return the live session row, renewing it on activity, or ``None``."""
    if not token:
        return None
    row = avito_db.get_auth_session(conn, _token_hash(token))
    if row is None:
        return None
    now = _utcnow()
    if _parse(row["expires_at"]) <= now:
        with conn:
            avito_db.delete_auth_session(conn, row["id"])
        return None
    if now - _parse(row["last_seen_at"]) >= SESSION_RENEW_AFTER:
        new_expires = now + SESSION_TTL
        with conn:
            avito_db.touch_auth_session(
                conn, row["id"], _iso(now), _iso(new_expires)
            )
        row = avito_db.get_auth_session(conn, _token_hash(token))
    return row


def revoke_session(conn: sqlite3.Connection, token: str | None) -> None:
    if not token:
        return
    row = avito_db.get_auth_session(conn, _token_hash(token))
    if row is not None:
        with conn:
            avito_db.delete_auth_session(conn, row["id"])


def revoke_all_sessions(conn: sqlite3.Connection) -> int:
    with conn:
        return avito_db.delete_all_auth_sessions(conn)


# ----------------------------------------------------------------------
# Rate limiting
# ----------------------------------------------------------------------
def rate_limit_status(
    conn: sqlite3.Connection, ip: str | None
) -> tuple[bool, int]:
    """Return ``(allowed, retry_after_seconds)`` for a login attempt."""
    since = _iso(_utcnow() - RATE_LIMIT_WINDOW)
    per_ip = avito_db.count_auth_failures(conn, since, ip) if ip else 0
    global_count = avito_db.count_auth_failures(conn, since)
    if per_ip >= RATE_LIMIT_PER_IP or global_count >= RATE_LIMIT_GLOBAL:
        return False, int(RATE_LIMIT_WINDOW.total_seconds())
    return True, 0


def record_attempt(
    conn: sqlite3.Connection, ip: str | None, success: bool
) -> None:
    with conn:
        avito_db.record_auth_attempt(conn, ip, success)
        avito_db.delete_old_auth_attempts(
            conn, _iso(_utcnow() - ATTEMPT_RETENTION)
        )


# ----------------------------------------------------------------------
# CSRF
# ----------------------------------------------------------------------
def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_ok(header: str | None, expected: str | None) -> bool:
    if not header or not expected:
        return False
    return hmac.compare_digest(str(header), str(expected))


# ----------------------------------------------------------------------
# Cookies
# ----------------------------------------------------------------------
def is_secure_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def set_session_cookies(
    response: Any,
    request: Request,
    token: str,
    csrf: str,
) -> None:
    max_age = int(SESSION_TTL.total_seconds())
    secure = is_secure_request(request)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookies(response: Any) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


# ----------------------------------------------------------------------
# Middleware
# ----------------------------------------------------------------------
def is_public_path(path: str) -> bool:
    if path in PUBLIC_PATHS or path in PUBLIC_API:
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES)


def client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


class AuthMiddleware(BaseHTTPMiddleware):
    """Require a session for every route except the public ones."""

    def __init__(self, app: Any, db_path: str | Path) -> None:
        super().__init__(app)
        self.db_path = Path(db_path)

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        path = request.url.path
        if is_public_path(path):
            return await call_next(request)

        conn = avito_db.connect(self.db_path)
        try:
            try:
                password_set = password_is_set(conn)
            except sqlite3.OperationalError:
                # The middleware can run before the app's lifespan created the
                # schema (for example under TestClient without a context
                # manager).  Initialise once and continue.
                avito_db.init_db(conn)
                password_set = password_is_set(conn)
            if not password_set:
                if path.startswith("/api/"):
                    return JSONResponse(
                        {"detail": "password_not_set"}, status_code=403
                    )
                return RedirectResponse("/setup", status_code=302)

            token = request.cookies.get(SESSION_COOKIE)
            session = resolve_session(conn, token)
            if session is None:
                if path.startswith("/api/"):
                    return JSONResponse(
                        {"detail": "unauthorized"}, status_code=401
                    )
                target = "/login"
                if path not in ("/", ""):
                    target = f"/login?next={quote(path)}"
                return RedirectResponse(target, status_code=302)

            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                if not csrf_ok(
                    request.headers.get(CSRF_HEADER), session["csrf_token"]
                ):
                    return JSONResponse(
                        {"detail": "csrf_failed"}, status_code=403
                    )

            request.state.auth_session = dict(session)
        finally:
            conn.close()
        return await call_next(request)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Avito Hunter: сброс пароля и сессий"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    reset = sub.add_parser("reset", help="удалить пароль авторизации")
    reset.add_argument("--db", required=True, help="путь к базе")
    reset.add_argument("--yes", action="store_true", help="подтвердить сброс")

    revoke = sub.add_parser("revoke-sessions", help="отозвать все сессии")
    revoke.add_argument("--db", required=True, help="путь к базе")

    args = parser.parse_args(argv)
    conn = avito_db.connect(Path(args.db))
    try:
        avito_db.init_db(conn)
        if args.command == "reset":
            if not args.yes:
                print(
                    "Отмена: добавьте --yes, чтобы сбросить пароль.",
                    file=sys.stderr,
                )
                return 2
            with conn:
                secret_store.clear_auth_hash(conn)
                avito_db.delete_all_auth_sessions(conn)
            print(
                "Пароль авторизации сброшен. При следующем открытии — "
                "первоначальная настройка."
            )
            return 0
        if args.command == "revoke-sessions":
            with conn:
                count = avito_db.delete_all_auth_sessions(conn)
            print(f"Отозвано сессий: {count}")
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
