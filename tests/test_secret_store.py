#!/usr/bin/env python3
"""Tests A–T for the unified SQLite secret store (stage Secrets-1).

No real Avito, Telegram or AI requests are made.  The DPAPI helper below is
used only to create legacy blobs for the migration tests.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
import secret_store  # noqa: E402
import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_secret_store.db"
TOKEN = "123456789:AAH-test-telegram-token-value"
API_KEY = "sk-test-ai-provider-key-value"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def remove_db(path: Path) -> None:
    for item in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    ):
        item.unlink(missing_ok=True)


def setup_db():
    remove_db(DB_PATH)
    secret_store.clear_key_cache()
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def count(conn, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def blob_of(conn, table: str, key: str) -> bytes:
    row = conn.execute(
        f"SELECT value FROM {table} WHERE key = ?", (key,)
    ).fetchone()
    return bytes(row["value"]) if row else b""


def dpapi_encrypt(value: str) -> bytes:
    """Create a legacy DPAPI blob (test helper, Windows only)."""
    import ctypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_ulong),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    def make_blob(data: bytes):
        buffer = ctypes.create_string_buffer(data)
        return (
            DATA_BLOB(
                len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
            ),
            buffer,
        )

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_wchar_p,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, in_buffer = make_blob(value.encode("utf-8"))
    out_blob = DATA_BLOB()
    if not crypt32.CryptProtectData(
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
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def insert_legacy(conn, table: str, key: str, value: str) -> bytes:
    blob = dpapi_encrypt(value)
    with conn:
        conn.execute(
            f"INSERT INTO {table}(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, blob, avito_db.utcnow()),
        )
    return blob


# ----------------------------------------------------------------------
# A — table creation
# ----------------------------------------------------------------------
def test_a_schema() -> None:
    conn = setup_db()
    try:
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(secret_settings)")
        }
        for name in (
            "id",
            "app_password",
            "kdf_salt",
            "kdf_iterations",
            "format_version",
            "created_at",
            "updated_at",
        ):
            check(f"A: column {name}", name in columns, str(sorted(columns)))
        check("A: no row before init", count(conn, "secret_settings") == 0)

        avito_db.init_db(conn)
        avito_db.init_db(conn)
        check("A: init_db idempotent", count(conn, "secret_settings") == 0)

        secret_store.ensure_initialized(conn)
        check("A: one row", count(conn, "secret_settings") == 1)
        row = conn.execute("SELECT * FROM secret_settings").fetchone()
        check("A: id is 1", row["id"] == 1)
        check("A: format version", row["format_version"] == 1)
        check("A: kdf iterations", row["kdf_iterations"] == 200_000)
        check("A: salt length", len(bytes(row["kdf_salt"])) == 16)
        check("A: created_at", bool(row["created_at"]))
        check("A: updated_at", bool(row["updated_at"]))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# B — password
# ----------------------------------------------------------------------
def test_b_password() -> None:
    conn = setup_db()
    try:
        check("B: has_settings false", secret_store.has_settings(conn) is False)
        secret_store.ensure_initialized(conn)
        check("B: has_settings true", secret_store.has_settings(conn) is True)
        password = secret_store.get_password(conn)
        check("B: password not empty", bool(password), str(len(password)))
        check("B: password stable", secret_store.get_password(conn) == password)
        check("B: password long enough", len(password) >= 32, str(len(password)))
        check(
            "B: password not in settings row id",
            password != "1",
        )
        # A second ensure_initialized must not rotate the password.
        secret_store.ensure_initialized(conn)
        check(
            "B: ensure_initialized idempotent",
            secret_store.get_password(conn) == password,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# C — Telegram token
# ----------------------------------------------------------------------
def test_c_telegram() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        check(
            "C: roundtrip",
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN) == TOKEN,
        )
        blob = blob_of(conn, "telegram_secrets", "bot_token")
        check("C: envelope magic", blob.startswith(b"AHSE"), repr(blob[:5]))
        check("C: envelope version", blob[4] == 1, str(blob[4]))
        check("C: not plaintext", TOKEN.encode() not in blob)
        check(
            "C: exists",
            secret_store.secret_exists(conn, secret_store.TELEGRAM_TOKEN),
        )
        check(
            "C: list_secrets",
            secret_store.list_secrets(conn)[secret_store.TELEGRAM_TOKEN] is True,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# D — AI API key
# ----------------------------------------------------------------------
def test_d_ai_key() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.AI_API_KEY, API_KEY)
        check(
            "D: roundtrip",
            secret_store.get_secret(conn, secret_store.AI_API_KEY) == API_KEY,
        )
        blob = blob_of(conn, "ai_secrets", "api_key")
        check("D: envelope magic", blob.startswith(b"AHSE"))
        check("D: not plaintext", API_KEY.encode() not in blob)
        check(
            "D: telegram untouched",
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN) is None,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — deletion
# ----------------------------------------------------------------------
def test_e_delete() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
            secret_store.set_secret(conn, secret_store.AI_API_KEY, API_KEY)
        with conn:
            deleted = secret_store.delete_secret(
                conn, secret_store.TELEGRAM_TOKEN
            )
        check("E: delete returns true", deleted is True)
        check(
            "E: telegram gone",
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN) is None,
        )
        check(
            "E: ai still there",
            secret_store.get_secret(conn, secret_store.AI_API_KEY) == API_KEY,
        )
        with conn:
            again = secret_store.delete_secret(
                conn, secret_store.TELEGRAM_TOKEN
            )
        check("E: second delete false", again is False)
        check("E: row removed", count(conn, "telegram_secrets") == 0)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — corrupted records
# ----------------------------------------------------------------------
def test_f_corruption() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        good = blob_of(conn, "telegram_secrets", "bot_token")

        # Tampered ciphertext.
        tampered = bytearray(good)
        tampered[-1] ^= 0xFF
        with conn:
            conn.execute(
                "UPDATE telegram_secrets SET value = ? WHERE key = 'bot_token'",
                (bytes(tampered),),
            )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: tampered rejected", False)
        except secret_store.SecretDecryptionError:
            check("F: tampered rejected", True)

        # Truncated envelope.
        with conn:
            conn.execute(
                "UPDATE telegram_secrets SET value = ? WHERE key = 'bot_token'",
                (good[:10],),
            )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: truncated rejected", False)
        except secret_store.SecretFormatError:
            check("F: truncated rejected", True)

        # Unknown envelope version.
        unknown = bytearray(good)
        unknown[4] = 99
        with conn:
            conn.execute(
                "UPDATE telegram_secrets SET value = ? WHERE key = 'bot_token'",
                (bytes(unknown),),
            )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: unknown version rejected", False)
        except secret_store.SecretFormatError:
            check("F: unknown version rejected", True)

        # Foreign format is treated as a legacy value.
        with conn:
            conn.execute(
                "UPDATE telegram_secrets SET value = ? WHERE key = 'bot_token'",
                (b"\x01\x02\x03\x04legacy",),
            )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: foreign format rejected", False)
        except secret_store.SecretMigrationRequired:
            check("F: foreign format rejected", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — DPAPI migration
# ----------------------------------------------------------------------
def test_g_migration() -> None:
    if os.name != "nt":
        check("G: skipped on non-Windows", True)
        return
    conn = setup_db()
    try:
        avito_db.init_db(conn)
        legacy_token = insert_legacy(
            conn, "telegram_secrets", "bot_token", TOKEN
        )
        legacy_key = insert_legacy(conn, "ai_secrets", "api_key", API_KEY)
        check("G: legacy blob is not envelope", not legacy_token.startswith(b"AHSE"))

        result = avito_db.init_secrets(conn)
        check("G: migrated two", result["migrated"] == 2, str(result))
        check("G: no failures", result["failed"] == 0, str(result))
        check(
            "G: token preserved",
            avito_db.get_telegram_token(conn) == TOKEN,
        )
        check("G: key preserved", avito_db.get_ai_api_key(conn) == API_KEY)
        check(
            "G: token re-encrypted",
            blob_of(conn, "telegram_secrets", "bot_token").startswith(b"AHSE"),
        )
        check(
            "G: key re-encrypted",
            blob_of(conn, "ai_secrets", "api_key").startswith(b"AHSE"),
        )

        again = avito_db.init_secrets(conn)
        check("G: repeat is a no-op", again["migrated"] == 0, str(again))
        check(
            "G: token still preserved",
            avito_db.get_telegram_token(conn) == TOKEN,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — migration failure isolation
# ----------------------------------------------------------------------
def test_h_migration_failure() -> None:
    if os.name != "nt":
        check("H: skipped on non-Windows", True)
        return
    conn = setup_db()
    try:
        avito_db.init_db(conn)
        insert_legacy(conn, "telegram_secrets", "bot_token", TOKEN)
        broken = b"\x01\x00\x00\x00not-a-real-dpapi-blob"
        with conn:
            conn.execute(
                "INSERT INTO ai_secrets(key, value, updated_at) "
                "VALUES('api_key', ?, ?)",
                (broken, avito_db.utcnow()),
            )

        result = avito_db.init_secrets(conn)
        check("H: one migrated", result["migrated"] == 1, str(result))
        check("H: one failed", result["failed"] == 1, str(result))
        check("H: error reported", bool(result["errors"]), str(result))
        check("H: good value migrated", avito_db.get_telegram_token(conn) == TOKEN)
        check(
            "H: broken value untouched",
            blob_of(conn, "ai_secrets", "api_key") == broken,
        )
        try:
            avito_db.get_ai_api_key(conn)
            check("H: broken value raises", False)
        except secret_store.SecretMigrationRequired:
            check("H: broken value raises", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — non-Windows behaviour
# ----------------------------------------------------------------------
def test_i_non_windows() -> None:
    conn = setup_db()
    original = secret_store._dpapi_available
    try:
        avito_db.init_db(conn)
        with conn:
            conn.execute(
                "INSERT INTO telegram_secrets(key, value, updated_at) "
                "VALUES('bot_token', ?, ?)",
                (b"\x01\x00\x00\x00legacy-blob", avito_db.utcnow()),
            )
        secret_store._dpapi_available = lambda: False
        result = avito_db.init_secrets(conn)
        check("I: skipped", result["skipped"] == 1, str(result))
        check("I: migrated none", result["migrated"] == 0, str(result))
        check("I: error reported", bool(result["errors"]), str(result))
        check(
            "I: value untouched",
            blob_of(conn, "telegram_secrets", "bot_token")
            == b"\x01\x00\x00\x00legacy-blob",
        )
        try:
            avito_db.get_telegram_token(conn)
            check("I: read raises", False)
        except secret_store.SecretMigrationRequired:
            check("I: read raises", True)
    finally:
        secret_store._dpapi_available = original
        conn.close()


# ----------------------------------------------------------------------
# J — other tables and settings survive
# ----------------------------------------------------------------------
def test_j_other_data() -> None:
    conn = setup_db()
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "Secrets test", "https://example.test/1", 60
        )
        profile_id = avito_db.create_ai_profile(
            conn, "Profile", "desc", "prompt"
        )
        avito_db.set_search_ai_profile(conn, search_id, profile_id)
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        stats = avito_db.import_announcements(
            conn,
            [
                {
                    "id": "s-1",
                    "title": "Listing",
                    "price": 100,
                    "link": "https://www.avito.ru/item/s-1",
                    "location": "Уфа",
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=stats["new_listings"],
            errors=[],
        )
        avito_db.upsert_ai_analysis(
            conn,
            "s-1",
            profile_id,
            1,
            "model",
            "1.0",
            {
                "score": 80,
                "verdict": "priority",
                "confidence": "high",
                "summary": "s",
                "positive_factors": [],
                "negative_factors": [],
                "unknown_factors": [],
                "risks": [],
                "recommendation": "r",
                "evidence": [],
                "schema_version": "1.0",
            },
        )
        avito_db.set_app_setting(conn, "display_timezone", "Asia/Yekaterinburg")
        insert_legacy(conn, "telegram_secrets", "bot_token", TOKEN)

        before = {
            table: count(conn, table)
            for table in (
                "listings",
                "listing_searches",
                "scan_history",
                "search_queries",
                "ai_profiles",
                "ai_analyses",
                "app_settings",
            )
        }
        avito_db.init_secrets(conn)
        after = {
            table: count(conn, table)
            for table in before
        }
        check("J: counts unchanged", before == after, f"{before} != {after}")
        check(
            "J: timezone preserved",
            avito_db.get_app_setting(conn, "display_timezone")
            == "Asia/Yekaterinburg",
        )
        check(
            "J: analysis preserved",
            avito_db.get_ai_analysis(conn, "s-1")["score"] == 80,
        )
        check(
            "J: search preserved",
            avito_db.get_search(conn, search_id)["name"] == "Secrets test",
        )
        check(
            "J: integrity",
            conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — password change re-encrypts secrets
# ----------------------------------------------------------------------
def test_k_password_change() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
            secret_store.set_secret(conn, secret_store.AI_API_KEY, API_KEY)
        old_password = secret_store.get_password(conn)
        old_row = conn.execute("SELECT * FROM secret_settings").fetchone()
        old_salt = bytes(old_row["kdf_salt"])
        old_iterations = int(old_row["kdf_iterations"])
        old_blob = blob_of(conn, "telegram_secrets", "bot_token")

        secret_store.set_password(conn, "new-application-password-123")
        check(
            "K: password changed",
            secret_store.get_password(conn) == "new-application-password-123",
        )
        check(
            "K: token still readable",
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN) == TOKEN,
        )
        check(
            "K: key still readable",
            secret_store.get_secret(conn, secret_store.AI_API_KEY) == API_KEY,
        )
        new_blob = blob_of(conn, "telegram_secrets", "bot_token")
        check("K: ciphertext changed", new_blob != old_blob)

        # The old password (with the old salt) must no longer open the value.
        old_key = secret_store._derive_key(
            old_password, old_salt, old_iterations
        )
        try:
            secret_store._decrypt(
                old_key, secret_store.TELEGRAM_TOKEN, new_blob
            )
            check("K: old key rejected", False)
        except secret_store.SecretDecryptionError:
            check("K: old key rejected", True)

        try:
            secret_store.set_password(conn, "   ")
            check("K: empty password rejected", False)
        except ValueError:
            check("K: empty password rejected", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# L — unique nonce per value
# ----------------------------------------------------------------------
def test_l_nonce() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        first = blob_of(conn, "telegram_secrets", "bot_token")
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        second = blob_of(conn, "telegram_secrets", "bot_token")
        check("L: ciphertexts differ", first != second)
        check("L: nonces differ", first[5:17] != second[5:17])
        check(
            "L: both decrypt",
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN) == TOKEN,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# M — AAD binds a value to its name
# ----------------------------------------------------------------------
def test_m_aad() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        blob = blob_of(conn, "telegram_secrets", "bot_token")
        key = secret_store._current_key(conn)
        try:
            secret_store._decrypt(key, secret_store.AI_API_KEY, blob)
            check("M: cross-name rejected", False)
        except secret_store.SecretDecryptionError:
            check("M: cross-name rejected", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# N — secrets never appear in API responses or HTML
# ----------------------------------------------------------------------
def test_n_no_leak() -> None:
    conn = setup_db()
    try:
        app = web_app.create_app(DB_PATH)
        with TestClient(app) as client:
            response = client.put(
                "/api/settings/telegram",
                json={
                    "bot_name": "bot",
                    "chat_id": "1",
                    "bot_token": TOKEN,
                    "enabled": True,
                },
            )
            check("N: telegram save 200", response.status_code == 200, response.text)
            check("N: token not in response", TOKEN not in response.text)

            response = client.put(
                "/api/settings/ai",
                json={
                    "provider_name": "p",
                    "base_url": "http://127.0.0.1:1/v1",
                    "model": "m",
                    "api_key": API_KEY,
                },
            )
            check("N: ai save 200", response.status_code == 200, response.text)
            check("N: key not in response", API_KEY not in response.text)

            for path in (
                "/api/settings/telegram",
                "/api/settings/ai",
                "/api/telegram/status",
                "/settings",
            ):
                response = client.get(path)
                check(f"N: {path} 200", response.status_code == 200)
                check(f"N: {path} no token", TOKEN not in response.text)
                check(f"N: {path} no key", API_KEY not in response.text)

            password = secret_store.get_password(conn)
            response = client.get("/settings")
            check("N: password not in HTML", password not in response.text)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# O — avito_db integration
# ----------------------------------------------------------------------
def test_o_avito_db() -> None:
    conn = setup_db()
    try:
        avito_db.init_db(conn)
        avito_db.set_telegram_settings(
            conn,
            bot_name="@bot",
            chat_id="42",
            bot_token=TOKEN,
            enabled=True,
            notify_new=True,
        )
        check("O: token configured", avito_db.get_telegram_settings(conn)["token_configured"])
        check("O: token roundtrip", avito_db.get_telegram_token(conn) == TOKEN)

        avito_db.set_ai_settings(
            conn,
            provider_name="p",
            base_url="http://127.0.0.1:1/v1",
            model="m",
            api_key=API_KEY,
        )
        check("O: key configured", avito_db.get_ai_settings(conn)["api_key_configured"])
        check("O: key roundtrip", avito_db.get_ai_api_key(conn) == API_KEY)

        # Saving without a token keeps the existing one.
        avito_db.set_telegram_settings(
            conn, bot_name="@bot", chat_id="42", enabled=True
        )
        check("O: token kept", avito_db.get_telegram_token(conn) == TOKEN)

        avito_db.clear_telegram_settings(conn)
        check("O: token cleared", avito_db.get_telegram_token(conn) is None)
        avito_db.clear_ai_api_key(conn)
        check("O: key cleared", avito_db.get_ai_api_key(conn) is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# P — old database without secret_settings
# ----------------------------------------------------------------------
def test_p_old_database() -> None:
    if os.name != "nt":
        check("P: skipped on non-Windows", True)
        return
    conn = setup_db()
    try:
        avito_db.init_db(conn)
        insert_legacy(conn, "telegram_secrets", "bot_token", TOKEN)
        with conn:
            conn.execute("DROP TABLE secret_settings")
        check(
            "P: table dropped",
            conn.execute(
                "SELECT COUNT(*) FROM sqlite_master "
                "WHERE type='table' AND name='secret_settings'"
            ).fetchone()[0]
            == 0,
        )
        avito_db.init_db(conn)
        check(
            "P: table recreated",
            conn.execute(
                "SELECT COUNT(*) FROM sqlite_master "
                "WHERE type='table' AND name='secret_settings'"
            ).fetchone()[0]
            == 1,
        )
        result = avito_db.init_secrets(conn)
        check("P: migrated", result["migrated"] == 1, str(result))
        check("P: token preserved", avito_db.get_telegram_token(conn) == TOKEN)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Q — fresh database initialization
# ----------------------------------------------------------------------
def test_q_fresh() -> None:
    conn = setup_db()
    try:
        result = avito_db.init_secrets(conn)
        check("Q: nothing to migrate", result["migrated"] == 0, str(result))
        check("Q: settings created", secret_store.has_settings(conn))
        check("Q: no secrets", avito_db.get_telegram_token(conn) is None)
        check("Q: no ai key", avito_db.get_ai_api_key(conn) is None)
        check(
            "Q: list_secrets",
            secret_store.list_secrets(conn)
            == {
                secret_store.TELEGRAM_TOKEN: False,
                secret_store.AI_API_KEY: False,
            },
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# R — maintenance preserves the secret tables
# ----------------------------------------------------------------------
def test_r_maintenance() -> None:
    check(
        "R: secret_settings preserved",
        "secret_settings" in maintenance.PRESERVED_TABLES,
    )
    check(
        "R: telegram_secrets preserved",
        "telegram_secrets" in maintenance.PRESERVED_TABLES,
    )
    check(
        "R: ai_secrets preserved",
        "ai_secrets" in maintenance.PRESERVED_TABLES,
    )
    check(
        "R: secret_settings not deleted",
        "secret_settings" not in maintenance.DELETE_ORDER,
    )


# ----------------------------------------------------------------------
# S — unknown secret name
# ----------------------------------------------------------------------
def test_s_unknown_name() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        for func in (
            lambda: secret_store.get_secret(conn, "unknown:name"),
            lambda: secret_store.set_secret(conn, "unknown:name", "x"),
            lambda: secret_store.delete_secret(conn, "unknown:name"),
        ):
            try:
                func()
                check("S: unknown name rejected", False)
            except ValueError:
                check("S: unknown name rejected", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# T — no plaintext secrets anywhere in the database file
# ----------------------------------------------------------------------
def test_t_no_plaintext() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
            secret_store.set_secret(conn, secret_store.AI_API_KEY, API_KEY)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    raw = DB_PATH.read_bytes()
    wal = DB_PATH.with_name(DB_PATH.name + "-wal")
    if wal.exists():
        raw += wal.read_bytes()
    check("T: token not in db file", TOKEN.encode() not in raw)
    check("T: key not in db file", API_KEY.encode() not in raw)
    check("T: envelope present", b"AHSE" in raw)


def main() -> int:
    logging.getLogger("avito_ai").handlers.clear()
    logging.getLogger("avito_ai").addHandler(logging.NullHandler())
    logging.getLogger("avito_ai").propagate = False

    try:
        test_a_schema()
        test_b_password()
        test_c_telegram()
        test_d_ai_key()
        test_e_delete()
        test_f_corruption()
        test_g_migration()
        test_h_migration_failure()
        test_i_non_windows()
        test_j_other_data()
        test_k_password_change()
        test_l_nonce()
        test_m_aad()
        test_n_no_leak()
        test_o_avito_db()
        test_p_old_database()
        test_q_fresh()
        test_r_maintenance()
        test_s_unknown_name()
        test_t_no_plaintext()
    finally:
        remove_db(DB_PATH)

    failed = [item for item in RESULTS if not item[1]]
    print(f"\nИТОГО: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name, _, details in failed:
            print(" -", name, details)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
