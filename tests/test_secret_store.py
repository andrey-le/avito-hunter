#!/usr/bin/env python3
"""Tests A–U for the unified SQLite secret store (stage CP-1).

The store supports exactly one on-disk format: the ``AHSE`` AES-256-GCM
envelope.  There is no DPAPI code, no migration and no Windows API usage.
No real Avito, Telegram or AI requests are made.
"""

from __future__ import annotations

import json
import logging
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


def put_blob(conn, table: str, key: str, blob: bytes) -> None:
    with conn:
        conn.execute(
            f"UPDATE {table} SET value = ? WHERE key = ?", (blob, key)
        )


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

        tampered = bytearray(good)
        tampered[-1] ^= 0xFF
        put_blob(conn, "telegram_secrets", "bot_token", bytes(tampered))
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: tampered rejected", False)
        except secret_store.SecretDecryptionError:
            check("F: tampered rejected", True)

        put_blob(conn, "telegram_secrets", "bot_token", good[:10])
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: truncated rejected", False)
        except secret_store.SecretFormatError:
            check("F: truncated rejected", True)

        unknown = bytearray(good)
        unknown[4] = 99
        put_blob(conn, "telegram_secrets", "bot_token", bytes(unknown))
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: unknown version rejected", False)
        except secret_store.SecretFormatError:
            check("F: unknown version rejected", True)

        put_blob(
            conn, "telegram_secrets", "bot_token", b"\x01\x02\x03\x04legacy"
        )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("F: foreign format rejected", False)
        except secret_store.SecretFormatError:
            check("F: foreign format rejected", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — unsupported format is never reported as configured
# ----------------------------------------------------------------------
def test_g_unsupported_format() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            conn.execute(
                "INSERT INTO telegram_secrets(key, value, updated_at) "
                "VALUES('bot_token', ?, ?)",
                (b"\x01\x00\x00\x00legacy-blob", avito_db.utcnow()),
            )
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("G: read raises", False)
        except secret_store.SecretFormatError:
            check("G: read raises", True)
        settings = avito_db.get_telegram_settings(conn)
        check(
            "G: not configured",
            settings["token_configured"] is False,
            str(settings),
        )
        check(
            "G: status unreadable",
            settings["token_status"] == "unreadable",
            str(settings),
        )
        check(
            "G: masked as not configured",
            settings["token_masked"] == "Не настроено",
            str(settings),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — wrong password
# ----------------------------------------------------------------------
def test_h_wrong_password() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)
        with conn:
            conn.execute(
                "UPDATE secret_settings SET app_password = ? WHERE id = 1",
                ("wrong-application-password",),
            )
        secret_store.clear_key_cache()
        try:
            secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
            check("H: wrong password rejected", False)
        except secret_store.SecretDecryptionError:
            check("H: wrong password rejected", True)
        settings = avito_db.get_telegram_settings(conn)
        check(
            "H: status unreadable",
            settings["token_status"] == "unreadable",
            str(settings),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — no DPAPI or Windows API left
# ----------------------------------------------------------------------
def test_i_no_dpapi() -> None:
    source = (ROOT / "secret_store.py").read_text(encoding="utf-8")
    for marker in (
        "ctypes",
        "windll",
        "CryptProtect",
        "CryptUnprotect",
        "dpapi",
        "DPAPI",
        "migrate_legacy",
        "SecretMigrationRequired",
    ):
        check(f"I: secret_store has no {marker}", marker not in source)
    db_source = (ROOT / "avito_db.py").read_text(encoding="utf-8")
    check("I: avito_db has no init_secrets", "init_secrets" not in db_source)
    check(
        "I: avito_db has no migrate_legacy",
        "migrate_legacy" not in db_source,
    )
    check("I: avito_db has no DPAPI", "DPAPI" not in db_source)
    check("I: avito_db has no ctypes", "ctypes" not in db_source)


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
        with conn:
            secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, TOKEN)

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
        avito_db.init_db(conn)
        after = {table: count(conn, table) for table in before}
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
        app = web_app.create_app(DB_PATH, auth_required=False)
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
            check(
                "N: token status ok",
                response.json()["token_status"] == "ok",
                response.text,
            )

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
            check(
                "N: key status ok",
                response.json()["api_key_status"] == "ok",
                response.text,
            )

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
        settings = avito_db.get_telegram_settings(conn)
        check("O: token configured", settings["token_configured"])
        check("O: token status ok", settings["token_status"] == "ok")
        check("O: token roundtrip", avito_db.get_telegram_token(conn) == TOKEN)

        avito_db.set_ai_settings(
            conn,
            provider_name="p",
            base_url="http://127.0.0.1:1/v1",
            model="m",
            api_key=API_KEY,
        )
        ai_settings = avito_db.get_ai_settings(conn)
        check("O: key configured", ai_settings["api_key_configured"])
        check("O: key status ok", ai_settings["api_key_status"] == "ok")
        check("O: key roundtrip", avito_db.get_ai_api_key(conn) == API_KEY)

        avito_db.set_telegram_settings(
            conn, bot_name="@bot", chat_id="42", enabled=True
        )
        check("O: token kept", avito_db.get_telegram_token(conn) == TOKEN)

        avito_db.clear_telegram_settings(conn)
        check("O: token cleared", avito_db.get_telegram_token(conn) is None)
        check(
            "O: token status missing",
            avito_db.get_telegram_settings(conn)["token_status"] == "missing",
        )
        avito_db.clear_ai_api_key(conn)
        check("O: key cleared", avito_db.get_ai_api_key(conn) is None)
        check(
            "O: key status missing",
            avito_db.get_ai_settings(conn)["api_key_status"] == "missing",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# P — old database without secret_settings
# ----------------------------------------------------------------------
def test_p_old_database() -> None:
    conn = setup_db()
    try:
        avito_db.init_db(conn)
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
        check("P: no row yet", count(conn, "secret_settings") == 0)
        secret_store.ensure_initialized(conn)
        check("P: row created", count(conn, "secret_settings") == 1)
        check("P: no secrets", avito_db.get_telegram_token(conn) is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Q — fresh database initialization
# ----------------------------------------------------------------------
def test_q_fresh() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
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
        check(
            "Q: telegram status missing",
            avito_db.get_telegram_settings(conn)["token_status"] == "missing",
        )
        check(
            "Q: ai status missing",
            avito_db.get_ai_settings(conn)["api_key_status"] == "missing",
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


# ----------------------------------------------------------------------
# U — Web API returns 409 for an unreadable secret
# ----------------------------------------------------------------------
def test_u_api_409() -> None:
    conn = setup_db()
    try:
        secret_store.ensure_initialized(conn)
        with conn:
            conn.execute(
                "INSERT INTO telegram_secrets(key, value, updated_at) "
                "VALUES('bot_token', ?, ?)",
                (b"\x01\x00\x00\x00legacy-blob", avito_db.utcnow()),
            )
            conn.execute(
                "INSERT INTO ai_secrets(key, value, updated_at) "
                "VALUES('api_key', ?, ?)",
                (b"\x01\x00\x00\x00legacy-blob", avito_db.utcnow()),
            )
        app = web_app.create_app(DB_PATH, auth_required=False)
        with TestClient(app) as client:
            response = client.post("/api/telegram/check")
            check(
                "U: telegram check 409",
                response.status_code == 409,
                response.text,
            )
            check(
                "U: telegram no blob",
                "legacy-blob" not in response.text,
            )
            response = client.post("/api/telegram/test")
            check(
                "U: telegram test 409",
                response.status_code == 409,
                response.text,
            )
            response = client.post("/api/settings/ai/check")
            check(
                "U: ai check 409",
                response.status_code == 409,
                response.text,
            )
            check("U: ai no blob", "legacy-blob" not in response.text)
            response = client.get("/api/settings/telegram")
            check(
                "U: telegram status unreadable",
                response.json()["token_status"] == "unreadable",
                response.text,
            )
            response = client.get("/api/settings/ai")
            check(
                "U: ai status unreadable",
                response.json()["api_key_status"] == "unreadable",
                response.text,
            )
    finally:
        conn.close()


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
        test_g_unsupported_format()
        test_h_wrong_password()
        test_i_no_dpapi()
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
        test_u_api_409()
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
