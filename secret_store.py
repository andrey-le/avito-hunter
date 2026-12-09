#!/usr/bin/env python3
"""Single place for Avito Hunter secret storage.

Everything needed to read and write secrets lives in the application SQLite
database:

* ``secret_settings`` — exactly one row with the application password, the KDF
  salt, the KDF iteration count and the storage format version;
* ``telegram_secrets`` / ``ai_secrets`` — AES-256-GCM envelopes.

No master-key file, no OS keychain, no Docker secret and no external service is
used for storage.  The only supported on-disk format is the ``AHSE`` envelope
described below; a value in any other format is reported as unsupported and is
never treated as a configured secret.

Threat model — read this before trusting the encryption
-------------------------------------------------------
The application password is stored in the same SQLite file as the encrypted
secrets.  Anyone who obtains a **full copy of the database** can read the
password and decrypt every secret.  The encryption protects against *partial*
exposure (a table dump, a log file, a casual database browser, a backup that
excludes ``secret_settings``) and provides integrity checking, but it does
**not** protect against theft of the whole database file.  Do not describe it
as such.

Envelope format (version 1)::

    b"AHSE" | version(1) | nonce(12) | ciphertext + GCM tag(16)

The additional authenticated data binds a value to its logical name, so a
ciphertext cannot be moved from ``telegram:bot_token`` to ``ai:api_key``.
"""

from __future__ import annotations

import base64
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# ----------------------------------------------------------------------
# Format constants
# ----------------------------------------------------------------------
FORMAT_VERSION = 1
ENVELOPE_MAGIC = b"AHSE"
ENVELOPE_VERSION = 1
NONCE_SIZE = 12
TAG_SIZE = 16
KDF_SALT_SIZE = 16
KDF_ITERATIONS = 200_000
KEY_SIZE = 32
PASSWORD_BYTES = 32

# Logical secret names used by the rest of the application.
TELEGRAM_TOKEN = "telegram:bot_token"
AI_API_KEY = "ai:api_key"
# Per-profile Telegram tokens (TG-MULTI-1): telegram:profile:<id>:token.
TELEGRAM_PROFILE_PREFIX = "telegram:profile:"
TELEGRAM_PROFILE_SUFFIX = ":token"

# name -> (table, key column value)
_SECRET_TARGETS: dict[str, tuple[str, str]] = {
    TELEGRAM_TOKEN: ("telegram_secrets", "bot_token"),
    AI_API_KEY: ("ai_secrets", "api_key"),
}


def telegram_profile_secret_name(profile_id: int) -> str:
    """Return the logical secret name of one Telegram profile token."""
    return f"{TELEGRAM_PROFILE_PREFIX}{int(profile_id)}{TELEGRAM_PROFILE_SUFFIX}"


# ----------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------
class SecretStoreError(RuntimeError):
    """Base class for secret storage failures."""


class SecretDecryptionError(SecretStoreError):
    """The value could not be authenticated or decrypted."""


class SecretFormatError(SecretStoreError):
    """The stored value is not a supported ``AHSE`` envelope."""


# ----------------------------------------------------------------------
# Key derivation cache
# ----------------------------------------------------------------------
_KEY_CACHE: dict[tuple[bytes, bytes, int], bytes] = {}
_KEY_CACHE_LOCK = threading.Lock()
_KEY_CACHE_MAX = 4


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    """Derive the AES key with PBKDF2-HMAC-SHA256 (cached per process)."""
    password_bytes = password.encode("utf-8")
    cache_key = (password_bytes, bytes(salt), int(iterations))
    with _KEY_CACHE_LOCK:
        cached = _KEY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    key = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_SIZE,
        salt=bytes(salt),
        iterations=int(iterations),
    ).derive(password_bytes)
    with _KEY_CACHE_LOCK:
        if len(_KEY_CACHE) >= _KEY_CACHE_MAX:
            _KEY_CACHE.clear()
        _KEY_CACHE[cache_key] = key
    return key


def clear_key_cache() -> None:
    """Drop cached keys (used by tests and after a password change)."""
    with _KEY_CACHE_LOCK:
        _KEY_CACHE.clear()


# ----------------------------------------------------------------------
# Envelope
# ----------------------------------------------------------------------
def _aad(name: str) -> bytes:
    return f"avito-hunter:{name}:v{ENVELOPE_VERSION}".encode("utf-8")


def _encrypt(key: bytes, name: str, plaintext: str) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(
        nonce, plaintext.encode("utf-8"), _aad(name)
    )
    return (
        ENVELOPE_MAGIC
        + bytes([ENVELOPE_VERSION])
        + nonce
        + ciphertext
    )


def _decrypt(key: bytes, name: str, blob: bytes) -> str:
    if not blob.startswith(ENVELOPE_MAGIC):
        raise SecretFormatError(
            f"Секрет «{name}» имеет неподдерживаемый формат. "
            "Введите значение заново в настройках."
        )
    header = len(ENVELOPE_MAGIC) + 1
    if len(blob) < header + NONCE_SIZE + TAG_SIZE:
        raise SecretFormatError(
            f"Секрет «{name}» повреждён: слишком короткая запись."
        )
    version = blob[len(ENVELOPE_MAGIC)]
    if version != ENVELOPE_VERSION:
        raise SecretFormatError(
            f"Секрет «{name}»: неподдерживаемая версия формата {version}."
        )
    nonce = blob[header : header + NONCE_SIZE]
    ciphertext = blob[header + NONCE_SIZE :]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _aad(name))
    except InvalidTag as exc:
        raise SecretDecryptionError(
            f"Секрет «{name}» не прошёл проверку целостности."
        ) from exc
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretDecryptionError(
            f"Секрет «{name}» содержит некорректный текст."
        ) from exc


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _target(name: str) -> tuple[str, str]:
    try:
        return _SECRET_TARGETS[name]
    except KeyError:
        pass
    if name.startswith(TELEGRAM_PROFILE_PREFIX) and name.endswith(
        TELEGRAM_PROFILE_SUFFIX
    ):
        raw_id = name[
            len(TELEGRAM_PROFILE_PREFIX) : -len(TELEGRAM_PROFILE_SUFFIX)
        ]
        if raw_id.isdigit():
            return ("telegram_secrets", f"profile_{int(raw_id)}_token")
    raise ValueError(f"unknown secret name: {name}")


def _all_secret_names(conn: sqlite3.Connection) -> list[str]:
    """Return fixed and per-profile secret names present in the database."""
    names = list(_SECRET_TARGETS)
    try:
        rows = conn.execute(
            "SELECT key FROM telegram_secrets WHERE key LIKE 'profile_%_token'"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        key = str(row["key"] if isinstance(row, sqlite3.Row) else row[0])
        raw_id = key[len("profile_") : -len("_token")]
        if raw_id.isdigit():
            names.append(telegram_profile_secret_name(int(raw_id)))
    return names


def _generate_password() -> str:
    return secrets.token_urlsafe(PASSWORD_BYTES)


def _read_settings_row(conn: sqlite3.Connection) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM secret_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        raise SecretStoreError("secret_settings is not initialized")
    if not row["app_password"] or not row["kdf_salt"]:
        raise SecretStoreError("secret_settings row is incomplete")
    return row


def _read_secret_blob(
    conn: sqlite3.Connection, name: str
) -> bytes | None:
    table, key_name = _target(name)
    row = conn.execute(
        f"SELECT value FROM {table} WHERE key = ?", (key_name,)
    ).fetchone()
    if row is None:
        return None
    value = row["value"]
    if isinstance(value, str):
        value = value.encode("utf-8")
    return bytes(value)


def _current_key(conn: sqlite3.Connection) -> bytes:
    ensure_initialized(conn)
    row = _read_settings_row(conn)
    return _derive_key(
        row["app_password"], row["kdf_salt"], row["kdf_iterations"]
    )


# ----------------------------------------------------------------------
# Initialization
# ----------------------------------------------------------------------
def has_settings(conn: sqlite3.Connection) -> bool:
    """Return True when the ``secret_settings`` row exists."""
    row = conn.execute(
        "SELECT id FROM secret_settings WHERE id = 1"
    ).fetchone()
    return row is not None


def ensure_initialized(conn: sqlite3.Connection) -> None:
    """Create the singleton settings row with a random password if missing.

    Idempotent and safe to call from several threads: the insert uses
    ``INSERT OR IGNORE`` on a fixed primary key.
    """
    if has_settings(conn):
        return
    password = _generate_password()
    salt = os.urandom(KDF_SALT_SIZE)
    now = _utcnow()
    statement = (
        "INSERT OR IGNORE INTO secret_settings("
        "id, app_password, kdf_salt, kdf_iterations, format_version, "
        "created_at, updated_at"
        ") VALUES(1, ?, ?, ?, ?, ?, ?)"
    )
    params = (
        password,
        salt,
        KDF_ITERATIONS,
        FORMAT_VERSION,
        now,
        now,
    )
    if conn.in_transaction:
        conn.execute(statement, params)
    else:
        with conn:
            conn.execute(statement, params)


# ----------------------------------------------------------------------
# Password
# ----------------------------------------------------------------------
def get_password(conn: sqlite3.Connection) -> str:
    """Return the application password.

    Internal use only: never expose it through the API, HTML or logs.
    """
    ensure_initialized(conn)
    return str(_read_settings_row(conn)["app_password"])


def set_password(conn: sqlite3.Connection, password: str) -> None:
    """Replace the application password and re-encrypt every stored secret.

    The whole change is written in one transaction.  The new ciphertexts are
    verified in memory before anything is committed.
    """
    password = (password or "").strip()
    if not password:
        raise ValueError("app password must not be empty")
    if len(password) > 1024:
        raise ValueError("app password is too long")
    ensure_initialized(conn)
    current = _read_settings_row(conn)
    old_key = _derive_key(
        current["app_password"], current["kdf_salt"], current["kdf_iterations"]
    )

    plaintexts: dict[str, str] = {}
    for name in _all_secret_names(conn):
        blob = _read_secret_blob(conn, name)
        if blob is None:
            continue
        plaintexts[name] = _decrypt(old_key, name, blob)

    salt = os.urandom(KDF_SALT_SIZE)
    new_key = _derive_key(password, salt, KDF_ITERATIONS)
    new_blobs = {
        name: _encrypt(new_key, name, value)
        for name, value in plaintexts.items()
    }
    for name, blob in new_blobs.items():
        if _decrypt(new_key, name, blob) != plaintexts[name]:
            raise SecretStoreError(
                "password change verification failed; nothing was written"
            )

    now = _utcnow()
    with conn:
        conn.execute(
            "UPDATE secret_settings SET app_password = ?, kdf_salt = ?, "
            "kdf_iterations = ?, format_version = ?, updated_at = ? "
            "WHERE id = 1",
            (password, salt, KDF_ITERATIONS, FORMAT_VERSION, now),
        )
        for name, blob in new_blobs.items():
            table, key_name = _target(name)
            conn.execute(
                f"UPDATE {table} SET value = ?, updated_at = ? WHERE key = ?",
                (blob, now, key_name),
            )
    clear_key_cache()


# ----------------------------------------------------------------------
# Secrets
# ----------------------------------------------------------------------
def secret_exists(conn: sqlite3.Connection, name: str) -> bool:
    return _read_secret_blob(conn, name) is not None


def list_secrets(conn: sqlite3.Connection) -> dict[str, bool]:
    """Return ``{logical_name: configured}`` for every known secret."""
    return {
        name: _read_secret_blob(conn, name) is not None
        for name in _all_secret_names(conn)
    }


def get_secret(conn: sqlite3.Connection, name: str) -> str | None:
    """Return the decrypted secret or ``None`` when it is not configured.

    A stored value in an unsupported format raises :class:`SecretFormatError`;
    it is never silently treated as a configured secret.
    """
    blob = _read_secret_blob(conn, name)
    if blob is None:
        return None
    if not blob.startswith(ENVELOPE_MAGIC):
        raise SecretFormatError(
            f"Секрет «{name}» имеет неподдерживаемый формат. "
            "Введите значение заново в настройках."
        )
    return _decrypt(_current_key(conn), name, blob)


def set_secret(conn: sqlite3.Connection, name: str, value: str) -> None:
    """Encrypt and store a secret.

    The caller owns the transaction: this function executes the statement but
    does not commit, so it can be combined with other settings updates.
    """
    table, key_name = _target(name)
    ensure_initialized(conn)
    key = _current_key(conn)
    blob = _encrypt(key, name, value)
    now = _utcnow()
    conn.execute(
        f"INSERT INTO {table}(key, value, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET "
        "value = excluded.value, updated_at = excluded.updated_at",
        (key_name, blob, now),
    )


def delete_secret(conn: sqlite3.Connection, name: str) -> bool:
    """Delete a secret.  The caller owns the transaction."""
    table, key_name = _target(name)
    cursor = conn.execute(
        f"DELETE FROM {table} WHERE key = ?", (key_name,)
    )
    return cursor.rowcount > 0


# ----------------------------------------------------------------------
# Authorization password hash
# ----------------------------------------------------------------------
#: Logical name of the login password hash.  It is not a user secret in the
#: Telegram/AI sense: it is the Argon2id PHC string used to verify the login
#: password.  It lives in ``secret_settings`` next to the encryption key and is
#: encrypted with the same envelope, so it travels in ``secrets.enc``.
AUTH_PASSWORD_HASH = "auth:password_hash"


def _auth_hash_blob(conn: sqlite3.Connection) -> bytes | None:
    row = conn.execute(
        "SELECT auth_hash FROM secret_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        return None
    value = row["auth_hash"] if isinstance(row, sqlite3.Row) else row[0]
    if not value:
        return None
    if isinstance(value, str):
        try:
            return base64.b64decode(value.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            return value.encode("utf-8")
    return bytes(value)


def has_auth_hash(conn: sqlite3.Connection) -> bool:
    """Return True when a login password has been set."""
    return _auth_hash_blob(conn) is not None


def get_auth_hash(conn: sqlite3.Connection) -> str | None:
    """Return the decrypted Argon2id PHC string, or ``None`` when unset."""
    blob = _auth_hash_blob(conn)
    if blob is None:
        return None
    if not blob.startswith(ENVELOPE_MAGIC):
        raise SecretFormatError(
            "Хеш пароля авторизации имеет неподдерживаемый формат."
        )
    return _decrypt(_current_key(conn), AUTH_PASSWORD_HASH, blob)


def set_auth_hash(conn: sqlite3.Connection, phc: str) -> None:
    """Encrypt and store the Argon2id PHC string.  Caller owns the transaction."""
    ensure_initialized(conn)
    key = _current_key(conn)
    blob = base64.b64encode(_encrypt(key, AUTH_PASSWORD_HASH, phc)).decode("ascii")
    now = _utcnow()
    conn.execute(
        "UPDATE secret_settings SET auth_hash = ?, auth_updated_at = ? "
        "WHERE id = 1",
        (blob, now),
    )


def clear_auth_hash(conn: sqlite3.Connection) -> None:
    """Remove the login password.  Caller owns the transaction."""
    conn.execute(
        "UPDATE secret_settings SET auth_hash = NULL, auth_updated_at = NULL "
        "WHERE id = 1"
    )

