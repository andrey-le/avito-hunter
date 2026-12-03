#!/usr/bin/env python3
"""Single place for Avito Hunter secret storage.

Everything needed to read and write secrets lives in the application SQLite
database:

* ``secret_settings`` — exactly one row with the application password, the KDF
  salt, the KDF iteration count and the storage format version;
* ``telegram_secrets`` / ``ai_secrets`` — AES-256-GCM envelopes.

No master-key file, no DPAPI, no OS keychain, no Docker secret and no external
service is used for storage.  DPAPI appears only in the one-shot migration of
values written by older versions.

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

import ctypes
import logging
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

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

# name -> (table, key column value)
_SECRET_TARGETS: dict[str, tuple[str, str]] = {
    TELEGRAM_TOKEN: ("telegram_secrets", "bot_token"),
    AI_API_KEY: ("ai_secrets", "api_key"),
}

logger = logging.getLogger("avito_secrets")


# ----------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------
class SecretStoreError(RuntimeError):
    """Base class for secret storage failures."""


class SecretMigrationRequired(SecretStoreError):
    """The stored value uses the legacy Windows DPAPI format."""


class SecretDecryptionError(SecretStoreError):
    """The value could not be authenticated or decrypted."""


class SecretFormatError(SecretStoreError):
    """The stored value is not a valid envelope."""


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
        raise SecretMigrationRequired(
            f"Секрет «{name}» сохранён в старом формате (Windows DPAPI). "
            "Запустите приложение на Windows для автоматической миграции "
            "или введите значение заново."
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
        raise ValueError(f"unknown secret name: {name}") from None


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
    for name in _SECRET_TARGETS:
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
            table, key_name = _SECRET_TARGETS[name]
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
        for name in _SECRET_TARGETS
    }


def get_secret(conn: sqlite3.Connection, name: str) -> str | None:
    """Return the decrypted secret or ``None`` when it is not configured."""
    blob = _read_secret_blob(conn, name)
    if blob is None:
        return None
    if not blob.startswith(ENVELOPE_MAGIC):
        raise SecretMigrationRequired(
            f"Секрет «{name}» сохранён в старом формате (Windows DPAPI). "
            "Запустите приложение на Windows для автоматической миграции "
            "или введите значение заново."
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
# Legacy DPAPI migration
# ----------------------------------------------------------------------
def _dpapi_available() -> bool:
    return os.name == "nt"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DATA_BLOB, Any]:
    buffer = ctypes.create_string_buffer(data)
    return (
        _DATA_BLOB(
            len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
        ),
        buffer,
    )


def _dpapi_decrypt(blob: bytes) -> str:
    """Decrypt a legacy DPAPI blob (migration only, Windows only)."""
    if not _dpapi_available():
        raise SecretMigrationRequired(
            "DPAPI недоступен на этой платформе; миграция возможна только "
            "на Windows."
        )
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, in_buffer = _make_blob(blob)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode(
            "utf-8"
        )
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _log_migration(result: dict[str, Any]) -> None:
    if not (result["migrated"] or result["skipped"] or result["failed"]):
        return
    logger.info(
        "secret migration: migrated=%s skipped=%s failed=%s",
        result["migrated"],
        result["skipped"],
        result["failed"],
    )
    for error in result["errors"]:
        logger.warning("secret migration: %s", error)


def migrate_legacy_secrets(conn: sqlite3.Connection) -> dict[str, Any]:
    """Re-encrypt legacy DPAPI values with the SQLite-backed key.

    The migration is repeatable and transactional:

    * every legacy value is decrypted and re-encrypted in memory first;
    * the new ciphertext is verified by decrypting it again;
    * only then are the rows updated, inside a single transaction;
    * the update is verified inside the same transaction, so any failure
      rolls back and leaves the old values untouched.

    A value that cannot be decrypted (for example a DPAPI blob from another
    Windows account) is left as is and reported in ``errors``.
    """
    ensure_initialized(conn)
    key = _current_key(conn)

    legacy: list[tuple[str, bytes]] = []
    for name in _SECRET_TARGETS:
        blob = _read_secret_blob(conn, name)
        if blob is not None and not blob.startswith(ENVELOPE_MAGIC):
            legacy.append((name, blob))

    result: dict[str, Any] = {
        "migrated": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
    }
    if not legacy:
        return result
    if not _dpapi_available():
        result["skipped"] = len(legacy)
        result["errors"].append(
            "DPAPI недоступен на этой платформе; значения не изменены"
        )
        _log_migration(result)
        return result

    plaintexts: dict[str, str] = {}
    prepared: dict[str, bytes] = {}
    for name, blob in legacy:
        try:
            plaintext = _dpapi_decrypt(blob)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            result["failed"] += 1
            result["errors"].append(f"{name}: {type(exc).__name__}")
            continue
        new_blob = _encrypt(key, name, plaintext)
        if _decrypt(key, name, new_blob) != plaintext:
            result["failed"] += 1
            result["errors"].append(f"{name}: verification failed")
            continue
        plaintexts[name] = plaintext
        prepared[name] = new_blob

    if not prepared:
        _log_migration(result)
        return result

    now = _utcnow()
    with conn:
        for name, blob in prepared.items():
            table, key_name = _SECRET_TARGETS[name]
            conn.execute(
                f"UPDATE {table} SET value = ?, updated_at = ? WHERE key = ?",
                (blob, now, key_name),
            )
        # Verify inside the transaction: a mismatch rolls everything back.
        for name, expected in plaintexts.items():
            table, key_name = _SECRET_TARGETS[name]
            row = conn.execute(
                f"SELECT value FROM {table} WHERE key = ?", (key_name,)
            ).fetchone()
            if row is None or _decrypt(key, name, bytes(row["value"])) != expected:
                raise SecretStoreError(
                    f"migration verification failed for {name}; rolled back"
                )
    result["migrated"] = len(prepared)
    _log_migration(result)
    return result
