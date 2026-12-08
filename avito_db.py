#!/usr/bin/env python3
"""SQLite persistence and history for Avito Hunter.

The module is intentionally independent from Playwright: the collector passes
already extracted announcement dictionaries here.  Unknown tri-state values
(``None``) never overwrite the last known value in the database.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import re
import sqlite3
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import app_time
import proxy_manager
import secret_store

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "avito_hunter.db"
DEFAULT_TIMEZONE = app_time.DEFAULT_TIMEZONE
TIMEZONE_SETTING_KEY = "display_timezone"
DB_SCHEMA_VERSION = 7

# A curated IANA list for the settings dropdown.  The API accepts any valid
# IANA name, so this list only controls the convenience of the UI.
TIMEZONE_OPTIONS: tuple[dict[str, str], ...] = (
    {"value": "Europe/Kaliningrad", "label": "Калининград (UTC+2)", "group": "Россия"},
    {"value": "Europe/Moscow", "label": "Москва (UTC+3)", "group": "Россия"},
    {"value": "Europe/Simferopol", "label": "Симферополь (UTC+3)", "group": "Россия"},
    {"value": "Europe/Volgograd", "label": "Волгоград (UTC+3)", "group": "Россия"},
    {"value": "Europe/Kirov", "label": "Киров (UTC+3)", "group": "Россия"},
    {"value": "Europe/Astrakhan", "label": "Астрахань (UTC+4)", "group": "Россия"},
    {"value": "Europe/Saratov", "label": "Саратов (UTC+4)", "group": "Россия"},
    {"value": "Europe/Ulyanovsk", "label": "Ульяновск (UTC+4)", "group": "Россия"},
    {"value": "Europe/Samara", "label": "Самара (UTC+4)", "group": "Россия"},
    {"value": "Asia/Yekaterinburg", "label": "Екатеринбург (UTC+5)", "group": "Россия"},
    {"value": "Asia/Omsk", "label": "Омск (UTC+6)", "group": "Россия"},
    {"value": "Asia/Novosibirsk", "label": "Новосибирск (UTC+7)", "group": "Россия"},
    {"value": "Asia/Barnaul", "label": "Барнаул (UTC+7)", "group": "Россия"},
    {"value": "Asia/Tomsk", "label": "Томск (UTC+7)", "group": "Россия"},
    {"value": "Asia/Krasnoyarsk", "label": "Красноярск (UTC+7)", "group": "Россия"},
    {"value": "Asia/Irkutsk", "label": "Иркутск (UTC+8)", "group": "Россия"},
    {"value": "Asia/Chita", "label": "Чита (UTC+9)", "group": "Россия"},
    {"value": "Asia/Yakutsk", "label": "Якутск (UTC+9)", "group": "Россия"},
    {"value": "Asia/Vladivostok", "label": "Владивосток (UTC+10)", "group": "Россия"},
    {"value": "Asia/Magadan", "label": "Магадан (UTC+11)", "group": "Россия"},
    {"value": "Asia/Sakhalin", "label": "Сахалин (UTC+11)", "group": "Россия"},
    {"value": "Asia/Kamchatka", "label": "Камчатка (UTC+12)", "group": "Россия"},
    {"value": "Asia/Anadyr", "label": "Анадырь (UTC+12)", "group": "Россия"},
    {"value": "Europe/Minsk", "label": "Минск", "group": "СНГ"},
    {"value": "Europe/Kyiv", "label": "Киев", "group": "СНГ"},
    {"value": "Asia/Almaty", "label": "Алматы", "group": "СНГ"},
    {"value": "Asia/Tbilisi", "label": "Тбилиси", "group": "СНГ"},
    {"value": "Asia/Yerevan", "label": "Ереван", "group": "СНГ"},
    {"value": "Asia/Baku", "label": "Баку", "group": "СНГ"},
    {"value": "Asia/Tashkent", "label": "Ташкент", "group": "СНГ"},
    {"value": "Asia/Bishkek", "label": "Бишкек", "group": "СНГ"},
    {"value": "Europe/Helsinki", "label": "Хельсинки", "group": "Европа"},
    {"value": "Europe/Berlin", "label": "Берлин", "group": "Европа"},
    {"value": "Europe/London", "label": "Лондон", "group": "Европа"},
    {"value": "Europe/Paris", "label": "Париж", "group": "Европа"},
    {"value": "Europe/Warsaw", "label": "Варшава", "group": "Европа"},
    {"value": "Europe/Belgrade", "label": "Белград", "group": "Европа"},
    {"value": "Asia/Dubai", "label": "Дубай", "group": "Мир"},
    {"value": "Asia/Tokyo", "label": "Токио", "group": "Мир"},
    {"value": "Asia/Shanghai", "label": "Шанхай", "group": "Мир"},
    {"value": "America/New_York", "label": "Нью-Йорк", "group": "Мир"},
    {"value": "America/Los_Angeles", "label": "Лос-Анджелес", "group": "Мир"},
    {"value": "UTC", "label": "UTC", "group": "Мир"},
)

LISTING_COLUMNS: dict[str, str] = {
    "avito_id": "TEXT PRIMARY KEY",
    "title": "TEXT",
    "price": "INTEGER",
    "url": "TEXT",
    "location": "TEXT",
    "published_at": "DATETIME",
    "published_at_text": "TEXT",
    "published_at_precision": "TEXT",
    "published_at_source": "TEXT",
    "published_at_confidence": "TEXT",
    "first_seen_at": "DATETIME",
    "last_seen_at": "DATETIME",
    "last_price_change_at": "DATETIME",
    "status": "TEXT DEFAULT 'active'",
    "is_reserved": "BOOLEAN",
    "reserved_at": "DATETIME",
    "reserved_text": "TEXT",
    "shipping_available": "BOOLEAN",
    "ready_to_ship": "BOOLEAN",
    "shipping_text": "TEXT",
    "availability_checked_at": "DATETIME",
    "raw_json": "TEXT",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    # FastAPI may create a sync dependency and run the endpoint in different
    # thread-pool threads; each request still owns its own connection, so
    # allowing the close from another thread is safe and avoids spurious
    # "SQLite objects created in a thread..." errors.
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _ensure_columns(conn: sqlite3.Connection) -> None:
    existing = {
        row[1] for row in conn.execute("PRAGMA table_info(listings)").fetchall()
    }
    if "avito_id" not in existing:
        raise RuntimeError(
            "Existing listings table has no avito_id column; manual migration required."
        )
    for name, declaration in LISTING_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {name} {declaration}")


def _ensure_scan_history_columns(conn: sqlite3.Connection) -> None:
    existing = {
        row[1] for row in conn.execute("PRAGMA table_info(scan_history)").fetchall()
    }
    if "search_id" not in existing:
        conn.execute("ALTER TABLE scan_history ADD COLUMN search_id INTEGER")


def _ensure_search_query_columns(conn: sqlite3.Connection) -> None:
    existing = {
        row[1]
        for row in conn.execute("PRAGMA table_info(search_queries)").fetchall()
    }
    if "ai_profile_id" not in existing:
        conn.execute(
            "ALTER TABLE search_queries ADD COLUMN ai_profile_id INTEGER "
            "REFERENCES ai_profiles(id) ON DELETE SET NULL"
        )
    additions = {
        "telegram_enabled": "INTEGER NOT NULL DEFAULT 1",
        "ai_filter_enabled": "INTEGER NOT NULL DEFAULT 0",
        "ai_min_score": "INTEGER",
        "ai_allowed_verdicts": "TEXT",
        "ai_unanalyzed_policy": "TEXT NOT NULL DEFAULT 'send'",
    }
    for name, declaration in additions.items():
        if name not in existing:
            conn.execute(
                f"ALTER TABLE search_queries ADD COLUMN {name} {declaration}"
            )


def _schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _db_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def _backup_before_migration(conn: sqlite3.Connection) -> Path | None:
    """Create a WAL-safe backup before the schema is changed."""
    path = _db_path(conn)
    if path is None or not path.exists():
        return None
    # Local import: maintenance imports avito_db, so a module-level import
    # would create a cycle.
    import maintenance

    return maintenance.create_backup(path, path.parent / "backups")


def _ensure_table_columns(
    conn: sqlite3.Connection, table: str, additions: dict[str, str]
) -> None:
    existing = {
        row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for name, declaration in additions.items():
        if name not in existing:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
            )


def _outbox_has_unique_event_key(conn: sqlite3.Connection) -> bool:
    """Return True for the legacy outbox schema (UNIQUE event_key)."""
    for row in conn.execute("PRAGMA index_list(telegram_outbox)").fetchall():
        if not int(row[2]):
            continue
        columns = [
            info[2]
            for info in conn.execute(
                f"PRAGMA index_info({row[1]})"
            ).fetchall()
        ]
        if columns == ["event_key"]:
            return True
    return False


def _rebuild_telegram_outbox(conn: sqlite3.Connection) -> None:
    """Rebuild the outbox so one event can target several profiles."""
    conn.execute("ALTER TABLE telegram_outbox RENAME TO telegram_outbox_old")
    conn.execute(
        """
        CREATE TABLE telegram_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            event_key TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL,
            next_attempt_at DATETIME,
            sent_at DATETIME,
            last_error TEXT,
            telegram_message_id TEXT,
            profile_id INTEGER
        )
        """
    )
    conn.execute(
        """
        INSERT INTO telegram_outbox(
            id, event_type, event_key, payload_json, status, attempts,
            created_at, next_attempt_at, sent_at, last_error,
            telegram_message_id, profile_id
        )
        SELECT id, event_type, event_key, payload_json, status, attempts,
               created_at, next_attempt_at, sent_at, last_error,
               telegram_message_id, profile_id
        FROM telegram_outbox_old
        """
    )
    conn.execute("DROP TABLE telegram_outbox_old")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_outbox_event_profile "
        "ON telegram_outbox(event_key, profile_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_telegram_outbox_status "
        "ON telegram_outbox(status, next_attempt_at)"
    )


def _migrate_telegram_profiles(conn: sqlite3.Connection) -> None:
    """Create the multi-profile schema and move the legacy settings.

    Idempotent: the schema version is stored in ``PRAGMA user_version`` and
    the migration only runs while it is below 2.
    """
    if _schema_version(conn) >= 2:
        return
    now = utcnow()
    profile = conn.execute(
        "SELECT id FROM telegram_profiles ORDER BY id LIMIT 1"
    ).fetchone()
    if profile is None:
        token = None
        try:
            token = secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
        except secret_store.SecretStoreError:
            token = None
        chat_id = get_app_setting(conn, "telegram_chat_id") or ""
        if token and chat_id:
            cursor = conn.execute(
                "INSERT INTO telegram_profiles("
                "name, chat_id, enabled, created_at, updated_at"
                ") VALUES(?, ?, 1, ?, ?)",
                ("Основной", chat_id, now, now),
            )
            profile_id = int(cursor.lastrowid)
            secret_store.set_secret(
                conn,
                secret_store.telegram_profile_secret_name(profile_id),
                token,
            )
            conn.execute(
                "INSERT OR IGNORE INTO search_telegram_profiles("
                "search_id, profile_id, created_at"
                ") SELECT id, ?, ? FROM search_queries "
                "WHERE telegram_enabled = 1",
                (profile_id, now),
            )
            profile = conn.execute(
                "SELECT id FROM telegram_profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
        else:
            note = (
                "telegram profile migration skipped: legacy token or chat_id "
                "is missing; original settings were kept"
            )
            _upsert_app_setting(
                conn, "telegram_profiles_migration_note", note, now
            )
            logging.getLogger("avito_db").warning(note)
    if _outbox_has_unique_event_key(conn):
        _rebuild_telegram_outbox(conn)
    if profile is not None:
        profile_id = int(profile["id"])
        conn.execute(
            "UPDATE telegram_outbox SET profile_id = ? "
            "WHERE profile_id IS NULL",
            (profile_id,),
        )
        conn.execute(
            "UPDATE telegram_delivery_history SET profile_id = ? "
            "WHERE profile_id IS NULL",
            (profile_id,),
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_outbox_event_profile "
        "ON telegram_outbox(event_key, profile_id)"
    )
    conn.execute("PRAGMA user_version = 2")


def _migrate_telegram_binding_filters(conn: sqlite3.Connection) -> None:
    """Add per-binding notification filters (TG-MULTI-2)."""
    if _schema_version(conn) >= 3:
        return
    _ensure_table_columns(
        conn,
        "search_telegram_profiles",
        {
            "notify_new_listings": "INTEGER NOT NULL DEFAULT 1",
            "notify_ai_analyzed": "INTEGER NOT NULL DEFAULT 0",
            "notify_ai_passed": "INTEGER NOT NULL DEFAULT 0",
            "min_ai_score": "INTEGER",
            "notify_price_drop": "INTEGER NOT NULL DEFAULT 1",
            "notify_reserved": "INTEGER NOT NULL DEFAULT 1",
            "notify_errors": "INTEGER NOT NULL DEFAULT 1",
            "notify_429": "INTEGER NOT NULL DEFAULT 1",
        },
    )
    conn.execute("PRAGMA user_version = 3")


def _migrate_telegram_suppressed_events(conn: sqlite3.Connection) -> None:
    """Key suppressed Telegram events by ``(event_key, profile_id)``.

    Legacy rows have no profile.  They are mapped to the profile of the
    matching outbox row when one exists; otherwise they keep ``profile_id = 0``
    and are only consulted by the legacy single-profile fallback.  They are
    never treated as suppression for every profile.
    """
    if _schema_version(conn) >= 4:
        return
    columns = {
        row[1]
        for row in conn.execute(
            "PRAGMA table_info(telegram_suppressed_events)"
        ).fetchall()
    }
    if "profile_id" not in columns:
        conn.execute(
            "ALTER TABLE telegram_suppressed_events "
            "RENAME TO telegram_suppressed_events_old"
        )
        conn.execute(
            """
            CREATE TABLE telegram_suppressed_events (
                event_key TEXT NOT NULL,
                profile_id INTEGER NOT NULL DEFAULT 0,
                event_type TEXT NOT NULL,
                avito_id TEXT,
                reason TEXT,
                created_at DATETIME NOT NULL,
                PRIMARY KEY (event_key, profile_id)
            )
            """
        )
        rows = conn.execute(
            "SELECT * FROM telegram_suppressed_events_old"
        ).fetchall()
        for row in rows:
            outbox_rows = conn.execute(
                "SELECT DISTINCT profile_id FROM telegram_outbox "
                "WHERE event_key = ? AND profile_id IS NOT NULL "
                "ORDER BY profile_id",
                (row["event_key"],),
            ).fetchall()
            if outbox_rows:
                # A legacy marker was event-wide.  If several profiles had an
                # outbox row for the event, keep the suppression for each of
                # them instead of silently choosing one.
                profile_ids = [
                    int(item["profile_id"]) for item in outbox_rows
                ]
            else:
                # Without an outbox row the recipient is unknown.  A single
                # profile is unambiguous; with several profiles keep the
                # legacy marker at 0 so it cannot block any explicit binding.
                profiles = conn.execute(
                    "SELECT id FROM telegram_profiles ORDER BY id"
                ).fetchall()
                profile_ids = (
                    [int(profiles[0]["id"])] if len(profiles) == 1 else [0]
                )
            for profile_id in profile_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO telegram_suppressed_events("
                    "event_key, profile_id, event_type, avito_id, reason, "
                    "created_at"
                    ") VALUES(?, ?, ?, ?, ?, ?)",
                    (
                        row["event_key"],
                        profile_id,
                        row["event_type"],
                        row["avito_id"],
                        row["reason"],
                        row["created_at"],
                    ),
                )
        conn.execute("DROP TABLE telegram_suppressed_events_old")
    conn.execute("PRAGMA user_version = 4")


def _migrate_telegram_delivery_history(conn: sqlite3.Connection) -> None:
    """Add safe transport diagnostics to delivery history (TG-MULTI-3)."""
    if _schema_version(conn) >= 5:
        return
    _ensure_table_columns(
        conn,
        "telegram_delivery_history",
        {
            "error_type": "TEXT",
            "route": "TEXT",
            "elapsed_ms": "INTEGER",
            "attempt": "INTEGER",
        },
    )
    conn.execute("PRAGMA user_version = 5")


def _migrate_browser_extensions(conn: sqlite3.Connection) -> None:
    """Create Browser Extension manager tables (BEXT-4)."""
    if _schema_version(conn) >= 6:
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_extension_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at DATETIME NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_extension_repository_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            catalog_url TEXT NOT NULL DEFAULT '',
            repository TEXT NOT NULL DEFAULT '',
            check_interval_minutes INTEGER NOT NULL DEFAULT 360,
            last_sync_at DATETIME,
            last_sync_error TEXT,
            updated_at DATETIME NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_extension_installations (
            extension_id TEXT NOT NULL,
            version TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 0,
            installed_at DATETIME NOT NULL,
            source TEXT,
            signature_status TEXT,
            sha256 TEXT,
            manifest_json TEXT,
            path TEXT NOT NULL,
            last_error TEXT,
            last_run_at DATETIME,
            last_run_status TEXT,
            last_run_error TEXT,
            PRIMARY KEY (extension_id, version)
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_browser_extension_active "
        "ON browser_extension_installations(extension_id) WHERE active = 1"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_extension_operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extension_id TEXT,
            operation TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at DATETIME NOT NULL,
            finished_at DATETIME,
            error TEXT,
            details_json TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_browser_extension_operations_created "
        "ON browser_extension_operations(created_at)"
    )
    conn.execute("PRAGMA user_version = 6")


def _migrate_browser_extensions_v7(conn: sqlite3.Connection) -> None:
    """Add operation history fields and integrity metadata (BEXT-4.1)."""
    if _schema_version(conn) >= 7:
        return
    _ensure_table_columns(
        conn,
        "browser_extension_operations",
        {
            "source_version": "TEXT",
            "target_version": "TEXT",
            "source": "TEXT",
            "duration_ms": "INTEGER",
        },
    )
    _ensure_table_columns(
        conn,
        "browser_extension_installations",
        {"files_json": "TEXT"},
    )
    conn.execute("PRAGMA user_version = 7")


def init_db(conn: sqlite3.Connection) -> None:
    """Create or safely migrate the schema. Safe to call repeatedly."""
    version = _schema_version(conn)
    if version > DB_SCHEMA_VERSION:
        raise RuntimeError(
            "База данных создана более новой версией Avito Hunter "
            f"(schema {version}, поддерживается до {DB_SCHEMA_VERSION}). "
            "Обновите приложение; база не изменена."
        )
    existing_schema = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'telegram_outbox'"
    ).fetchone()
    if existing_schema and version < DB_SCHEMA_VERSION:
        # The backup is created before any schema change.  A failure here
        # aborts the migration and leaves the database untouched.
        _backup_before_migration(conn)
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS listings (
                avito_id TEXT PRIMARY KEY,
                title TEXT,
                price INTEGER,
                url TEXT,
                location TEXT,
                published_at DATETIME,
                published_at_text TEXT,
                published_at_precision TEXT,
                published_at_source TEXT,
                published_at_confidence TEXT,
                first_seen_at DATETIME,
                last_seen_at DATETIME,
                last_price_change_at DATETIME,
                status TEXT DEFAULT 'active',
                is_reserved BOOLEAN,
                reserved_at DATETIME,
                reserved_text TEXT,
                shipping_available BOOLEAN,
                ready_to_ship BOOLEAN,
                shipping_text TEXT,
                availability_checked_at DATETIME,
                raw_json TEXT
            )
            """
        )
        _ensure_columns(conn)
        conn.execute(
            "UPDATE listings SET url = 'https://www.avito.ru' || url "
            "WHERE url LIKE '/%'"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                avito_id TEXT NOT NULL,
                price INTEGER,
                observed_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS listing_status_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                avito_id TEXT NOT NULL,
                status_type TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                observed_at DATETIME NOT NULL,
                source_text TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scan_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at DATETIME NOT NULL,
                finished_at DATETIME,
                status TEXT NOT NULL,
                cards_found INTEGER DEFAULT 0,
                new_listings INTEGER DEFAULT 0,
                updated_listings INTEGER DEFAULT 0,
                price_changes INTEGER DEFAULT 0,
                status_changes INTEGER DEFAULT 0,
                duplicates INTEGER DEFAULT 0,
                errors TEXT,
                search_id INTEGER
            )
            """
        )
        _ensure_scan_history_columns(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                prompt TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT 1,
                version INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id TEXT NOT NULL UNIQUE
                    REFERENCES listings(avito_id) ON DELETE CASCADE,
                profile_id INTEGER
                    REFERENCES ai_profiles(id) ON DELETE SET NULL,
                profile_version INTEGER,
                model TEXT,
                schema_version TEXT NOT NULL,
                score INTEGER NOT NULL,
                verdict TEXT NOT NULL,
                confidence TEXT NOT NULL,
                result_json TEXT NOT NULL,
                analyzed_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT 1,
                interval_minutes INTEGER NOT NULL DEFAULT 60,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                last_run_at DATETIME,
                next_run_at DATETIME,
                last_status TEXT,
                last_error TEXT,
                ai_profile_id INTEGER REFERENCES ai_profiles(id)
                    ON DELETE SET NULL,
                telegram_enabled INTEGER NOT NULL DEFAULT 1,
                ai_filter_enabled INTEGER NOT NULL DEFAULT 0,
                ai_min_score INTEGER,
                ai_allowed_verdicts TEXT,
                ai_unanalyzed_policy TEXT NOT NULL DEFAULT 'send'
            )
            """
        )
        _ensure_search_query_columns(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS listing_searches (
                avito_id TEXT NOT NULL,
                search_id INTEGER NOT NULL,
                first_found_at DATETIME NOT NULL,
                last_found_at DATETIME NOT NULL,
                PRIMARY KEY (avito_id, search_id),
                FOREIGN KEY (avito_id) REFERENCES listings(avito_id)
                    ON DELETE CASCADE,
                FOREIGN KEY (search_id) REFERENCES search_queries(id)
                    ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scheduler_state (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_secrets (
                key TEXT PRIMARY KEY,
                value BLOB NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_secrets (
                key TEXT PRIMARY KEY,
                value BLOB NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS secret_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                app_password TEXT NOT NULL,
                kdf_salt BLOB NOT NULL,
                kdf_iterations INTEGER NOT NULL,
                format_version INTEGER NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                event_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                next_attempt_at DATETIME,
                sent_at DATETIME,
                last_error TEXT,
                telegram_message_id TEXT,
                profile_id INTEGER
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_delivery_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                outbox_id INTEGER NOT NULL,
                attempted_at DATETIME NOT NULL,
                status TEXT NOT NULL,
                http_status INTEGER,
                error TEXT,
                response_json TEXT,
                error_type TEXT,
                route TEXT,
                elapsed_ms INTEGER,
                attempt INTEGER
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS browser_extension_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS browser_extension_repository_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                catalog_url TEXT NOT NULL DEFAULT '',
                repository TEXT NOT NULL DEFAULT '',
                check_interval_minutes INTEGER NOT NULL DEFAULT 360,
                last_sync_at DATETIME,
                last_sync_error TEXT,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS browser_extension_installations (
                extension_id TEXT NOT NULL,
                version TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 0,
                installed_at DATETIME NOT NULL,
                source TEXT,
                signature_status TEXT,
                sha256 TEXT,
                manifest_json TEXT,
                path TEXT NOT NULL,
                last_error TEXT,
                last_run_at DATETIME,
                last_run_status TEXT,
                last_run_error TEXT,
                PRIMARY KEY (extension_id, version)
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "idx_browser_extension_active "
            "ON browser_extension_installations(extension_id) "
            "WHERE active = 1"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS browser_extension_operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                extension_id TEXT,
                operation TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                finished_at DATETIME,
                error TEXT,
                details_json TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_browser_extension_operations_created "
            "ON browser_extension_operations(created_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_suppressed_events (
                event_key TEXT NOT NULL,
                profile_id INTEGER NOT NULL DEFAULT 0,
                event_type TEXT NOT NULL,
                avito_id TEXT,
                reason TEXT,
                created_at DATETIME NOT NULL,
                PRIMARY KEY (event_key, profile_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS publication_queue (
                avito_id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at DATETIME,
                last_error TEXT,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_publication_queue_status "
            "ON publication_queue(status, next_attempt_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS proxy_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at DATETIME NOT NULL,
                search_id INTEGER,
                search_name TEXT,
                proxy TEXT,
                result TEXT NOT NULL,
                error TEXT,
                switched INTEGER NOT NULL DEFAULT 0,
                next_proxy TEXT,
                final_result TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_proxy_events_created "
            "ON proxy_events(created_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS backup_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at DATETIME NOT NULL,
                operation TEXT NOT NULL,
                result TEXT NOT NULL,
                archive_size INTEGER,
                app_version TEXT,
                error TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_backup_events_created "
            "ON backup_events(created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listings_reserved ON listings(is_reserved)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listings_last_seen ON listings(last_seen_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listings_first_seen "
            "ON listings(first_seen_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_price_history_avito "
            "ON price_history(avito_id, observed_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_status_history_avito "
            "ON listing_status_history(avito_id, status_type, observed_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scan_history_started "
            "ON scan_history(started_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_scan_history_search "
            "ON scan_history(search_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_queries_enabled "
            "ON search_queries(enabled)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listing_searches_search "
            "ON listing_searches(search_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_listing_searches_avito "
            "ON listing_searches(avito_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_telegram_outbox_status "
            "ON telegram_outbox(status, next_attempt_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_telegram_history_outbox "
            "ON telegram_delivery_history(outbox_id, attempted_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_analyses_verdict "
            "ON ai_analyses(verdict)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_analyses_score "
            "ON ai_analyses(score)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_analyses_analyzed_at "
            "ON ai_analyses(analyzed_at)"
        )
        # A later scan that only sees a relative date ("вчера") must not
        # replace an exact publication time ("вчера в 15:40").  The trigger
        # restores the more precise values after such an update while keeping
        # all other columns (price, status, description) fresh.
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS protect_published_at
            AFTER UPDATE OF published_at ON listings
            FOR EACH ROW
            WHEN (
              CASE lower(COALESCE(OLD.published_at_precision, ''))
                WHEN 'minute' THEN 5 WHEN 'hour' THEN 4 WHEN 'day' THEN 3
                WHEN 'week' THEN 2 WHEN 'month' THEN 1 WHEN 'year' THEN 0
                ELSE -1 END
            ) > (
              CASE lower(COALESCE(NEW.published_at_precision, ''))
                WHEN 'minute' THEN 5 WHEN 'hour' THEN 4 WHEN 'day' THEN 3
                WHEN 'week' THEN 2 WHEN 'month' THEN 1 WHEN 'year' THEN 0
                ELSE -1 END
            )
            BEGIN
              UPDATE listings
              SET published_at = OLD.published_at,
                  published_at_text = OLD.published_at_text,
                  published_at_precision = OLD.published_at_precision,
                  published_at_source = OLD.published_at_source,
                  published_at_confidence = OLD.published_at_confidence
              WHERE avito_id = NEW.avito_id;
            END
            """
        )
        # TG-MULTI-1: independent Telegram profiles and many-to-many bindings.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_telegram_profiles (
                search_id INTEGER NOT NULL
                    REFERENCES search_queries(id) ON DELETE CASCADE,
                profile_id INTEGER NOT NULL
                    REFERENCES telegram_profiles(id) ON DELETE CASCADE,
                created_at DATETIME NOT NULL,
                notify_new_listings INTEGER NOT NULL DEFAULT 1,
                notify_ai_analyzed INTEGER NOT NULL DEFAULT 0,
                notify_ai_passed INTEGER NOT NULL DEFAULT 0,
                min_ai_score INTEGER,
                notify_price_drop INTEGER NOT NULL DEFAULT 1,
                notify_reserved INTEGER NOT NULL DEFAULT 1,
                notify_errors INTEGER NOT NULL DEFAULT 1,
                notify_429 INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (search_id, profile_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_telegram_profiles_profile "
            "ON search_telegram_profiles(profile_id)"
        )
        _ensure_table_columns(
            conn,
            "telegram_outbox",
            {"profile_id": "INTEGER"},
        )
        _ensure_table_columns(
            conn,
            "telegram_delivery_history",
            {
                "profile_id": (
                    "INTEGER REFERENCES telegram_profiles(id) "
                    "ON DELETE SET NULL"
                ),
                "error_type": "TEXT",
                "route": "TEXT",
                "elapsed_ms": "INTEGER",
                "attempt": "INTEGER",
            },
        )
        _migrate_telegram_profiles(conn)
        _migrate_telegram_binding_filters(conn)
        _migrate_telegram_suppressed_events(conn)
        _migrate_telegram_delivery_history(conn)
        _migrate_browser_extensions(conn)
        _migrate_browser_extensions_v7(conn)


def normalize_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "да"):
            return True
        if normalized in ("false", "0", "no", "нет"):
            return False
    return None


# Publication timestamps can arrive with different precision.  A later scan
# that only sees "вчера" must not replace an exact "вчера в 15:40" value.
_PUBLISHED_PRECISION_RANK: dict[str, int] = {
    "minute": 5,
    "hour": 4,
    "day": 3,
    "week": 2,
    "month": 1,
    "year": 0,
}


def published_precision_rank(value: Any) -> int:
    return _PUBLISHED_PRECISION_RANK.get(str(value or "").strip().lower(), -1)


def prefer_published_at(
    existing: Any, common: dict[str, Any]
) -> dict[str, Any]:
    """Keep a more precise publication timestamp from an earlier scan."""
    if existing is None:
        return common
    old_rank = published_precision_rank(existing["published_at_precision"])
    new_rank = published_precision_rank(common.get("published_at_precision"))
    if old_rank <= new_rank:
        return common
    return {
        **common,
        "published_at": existing["published_at"],
        "published_at_text": existing["published_at_text"],
        "published_at_precision": existing["published_at_precision"],
        "published_at_source": existing["published_at_source"],
        "published_at_confidence": existing["published_at_confidence"],
    }


def set_listing_published_at(
    conn: sqlite3.Connection,
    avito_id: str,
    value: str,
    text: str | None = None,
) -> dict[str, Any] | None:
    """Set an exact publication timestamp for one listing.

    Used by the ``set-published-at`` CLI command and by manual corrections.
    The value must be an ISO-8601 timestamp with a timezone offset.
    """
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("published_at must include a timezone offset")
    iso = parsed.isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT raw_json FROM listings WHERE avito_id = ?", (avito_id,)
    ).fetchone()
    if row is None:
        return None
    try:
        raw = json.loads(row["raw_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    effective_text = text or raw.get("published_at_text")
    raw["published_at"] = iso
    raw["published_at_text"] = effective_text
    raw["published_at_precision"] = "minute"
    raw["published_at_source"] = "item-detail"
    raw["published_at_confidence"] = "high"
    candidates = raw.get("date_candidates")
    if isinstance(candidates, list) and candidates:
        candidates[0]["published_at"] = iso
        candidates[0]["text"] = effective_text or candidates[0].get("text")
        candidates[0]["precision"] = "minute"
        candidates[0]["source"] = "item-detail"
        candidates[0]["confidence"] = "high"
    with conn:
        conn.execute(
            """
            UPDATE listings
            SET published_at = ?, published_at_text = ?,
                published_at_precision = ?, published_at_source = ?,
                published_at_confidence = ?, raw_json = ?
            WHERE avito_id = ?
            """,
            (
                iso,
                effective_text,
                "minute",
                "item-detail",
                "high",
                json.dumps(raw, ensure_ascii=False),
                avito_id,
            ),
        )
    updated = conn.execute(
        "SELECT * FROM listings WHERE avito_id = ?", (avito_id,)
    ).fetchone()
    return dict(updated) if updated is not None else None


# Avito's link title uses the prepositional case ("в Москве"), while the image
# alt uses the nominative one ("Москва").  The collector prefers the nominative
# source; this map is the safety net for the title fallback and for the
# one-time normalization of already stored rows.  Keys are lowercase with
# "ё" replaced by "е".
_LOCATION_NOMINATIVE: dict[str, str] = {
    "москве": "Москва",
    "санкт-петербурге": "Санкт-Петербург",
    "петербурге": "Санкт-Петербург",
    "ленинграде": "Ленинград",
    "екатеринбурге": "Екатеринбург",
    "челябинске": "Челябинск",
    "новосибирске": "Новосибирск",
    "красноярске": "Красноярск",
    "владимире": "Владимир",
    "подольске": "Подольск",
    "нижнем новгороде": "Нижний Новгород",
    "нижнем тагиле": "Нижний Тагил",
    "иркутске": "Иркутск",
    "анапе": "Анапа",
    "хабаровске": "Хабаровск",
    "томске": "Томск",
    "ставрополе": "Ставрополь",
    "мурманске": "Мурманск",
    "махачкале": "Махачкала",
    "петрозаводске": "Петрозаводск",
    "талинке": "Талинка",
    "новом уренгое": "Новый Уренгой",
    "краснодаре": "Краснодар",
    "казани": "Казань",
    "самаре": "Самара",
    "омске": "Омск",
    "ростове-на-дону": "Ростов-на-Дону",
    "уфе": "Уфа",
    "перми": "Пермь",
    "воронеже": "Воронеж",
    "волгограде": "Волгоград",
    "саратове": "Саратов",
    "тюмени": "Тюмень",
    "барнауле": "Барнаул",
    "кемерове": "Кемерово",
    "твери": "Тверь",
    "туле": "Тула",
    "ярославле": "Ярославль",
    "рязани": "Рязань",
    "липецке": "Липецк",
    "пензе": "Пенза",
    "кирове": "Киров",
    "чебоксарах": "Чебоксары",
    "брянске": "Брянск",
    "курске": "Курск",
    "орле": "Орёл",
    "симферополе": "Симферополь",
    "севастополе": "Севастополь",
    "луганске": "Луганск",
    "донецке": "Донецк",
    "минске": "Минск",
    "киеве": "Киев",
    "ереване": "Ереван",
    "ташкенте": "Ташкент",
    "бишкеке": "Бишкек",
    "королеве": "Королёв",
    "мытищах": "Мытищи",
    "химках": "Химки",
    "балашихе": "Балашиха",
    "люберцах": "Люберцы",
    "красногорске": "Красногорск",
    "жуковском": "Жуковский",
    "раменском": "Раменское",
    "сергиевом посаде": "Сергиев Посад",
    # Additional cities observed in stored data.  This is an exact-match
    # lookup, not a declension algorithm: compound names, hyphens and unknown
    # values are returned unchanged.  Ambiguous forms (for example "Пушкине",
    # which can be "Пушкин" or "Пушкино") are intentionally absent.
    "анжеро-судженске": "Анжеро-Судженск",
    "арамиле": "Арамиль",
    "астрахани": "Астрахань",
    "белгороде": "Белгород",
    "буе": "Буй",
    "великом новгороде": "Великий Новгород",
    "верх-туле": "Верх-Тула",
    "владивостоке": "Владивосток",
    "вольске": "Вольск",
    "вурнарах": "Вурнары",
    "горячем ключе": "Горячий Ключ",
    "гусиноозерске": "Гусиноозерск",
    "дзержинске": "Дзержинск",
    "дмитрове": "Дмитров",
    "ейске": "Ейск",
    "ельце": "Елец",
    "заводоуковске": "Заводоуковск",
    "ижевске": "Ижевск",
    "калининграде": "Калининград",
    "калуге": "Калуга",
    "киришах": "Кириши",
    "копейске": "Копейск",
    "костроме": "Кострома",
    "кунгуре": "Кунгур",
    "куртамыше": "Куртамыш",
    "кызыле": "Кызыл",
    "магнитогорске": "Магнитогорск",
    "малаховке": "Малаховка",
    "мегете": "Мегет",
    "муроме": "Муром",
    "набережных челнах": "Набережные Челны",
    "нижневартовске": "Нижневартовск",
    "новокузнецке": "Новокузнецк",
    "новокуйбышевске": "Новокуйбышевск",
    "новомосковске": "Новомосковск",
    "нолинске": "Нолинск",
    "обнинске": "Обнинск",
    "оренбурге": "Оренбург",
    "павловском посаде": "Павловский Посад",
    "рыбинске": "Рыбинск",
    "серпухове": "Серпухов",
    "сестрорецке": "Сестрорецк",
    "тайцах": "Тайцы",
    "талдоме": "Талдом",
    "тамани": "Тамань",
    "тихорецке": "Тихорецк",
    "ульяновске": "Ульяновск",
    "ханты-мансийске": "Ханты-Мансийск",
    "шуе": "Шуя",
    "щербинке": "Щербинка",
    "электростали": "Электросталь",
    "энгельсе": "Энгельс",
}


def normalize_location(value: Any) -> str | None:
    """Return the city in the nominative case when it is known.

    Avito's visible location and link title use the prepositional case
    ("Москве", "в Москве"), while the image alt uses the nominative one
    ("Москва").  The collector prefers the image alt; this function is the
    safety net for the visible-location/title fallback and for the one-time
    normalization of already stored rows.

    The lookup is exact-match against a curated list of known cities.  It is
    deliberately not a suffix-stripping algorithm: compound names, hyphens,
    non-standard endings and unknown values are returned unchanged, so a
    wrong nominative is never invented.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return text
    key = text.lower().replace("ё", "е")
    return _LOCATION_NOMINATIVE.get(key, text)


def _backup_database(db_path: str | Path) -> Path:
    """Create a consistent SQLite backup before a data migration."""
    db_path = Path(db_path).resolve()
    backups_dir = db_path.parent / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(str(db_path), timeout=30)
    try:
        try:
            tz = get_display_timezone(source)
        except Exception:
            tz = app_time.load_timezone(None)
        stamp = app_time.now(tz).strftime("%Y%m%d_%H%M%S")
        backup_path = backups_dir / (
            f"{db_path.stem}_{stamp}_normalize_locations.db"
        )
        counter = 1
        while backup_path.exists():
            backup_path = backups_dir / (
                f"{db_path.stem}_{stamp}_normalize_locations_{counter}.db"
            )
            counter += 1
        destination = sqlite3.connect(str(backup_path))
        try:
            source.backup(destination)
            # Keep the backup as a single self-contained file instead of a WAL DB.
            destination.execute("PRAGMA journal_mode = DELETE")
            destination.commit()
        finally:
            destination.close()
    finally:
        source.close()
    return backup_path


def bool_text(value: Any) -> str:
    normalized = normalize_bool(value)
    if normalized is None:
        return "null"
    return "true" if normalized else "false"


def bool_equal(left: Any, right: Any) -> bool:
    return normalize_bool(left) is normalize_bool(right)


def listing_status(is_reserved: Any, shipping_available: Any) -> dict[str, str]:
    """Return the combined reservation/delivery status for the Web UI.

    Priority:
    * reservation=true -> red, regardless of delivery;
    * reservation=false or NULL + delivery=true -> green;
    * reservation=false or NULL + delivery=false or NULL -> yellow.

    NULL reservation and NULL delivery are treated as false for display only.
    The stored values in SQLite are never changed.
    """
    reserved = normalize_bool(is_reserved)
    delivery = normalize_bool(shipping_available)

    if reserved is True:
        color = "red"
        label = "Зарезервировано"
    elif delivery is True:
        color = "green"
        label = "Доставка есть"
    else:
        color = "yellow"
        label = "Без доставки"

    if reserved is True:
        base = "Зарезервировано"
    elif reserved is False:
        base = "Не зарезервировано"
    else:
        base = "Резервирование не указано (считается незарезервированным)"

    if delivery is True:
        delivery_text = "Avito Доставка доступна"
    elif delivery is False:
        delivery_text = "Avito Доставка недоступна"
    else:
        delivery_text = "Avito Доставка не указана (считается недоступной)"

    return {
        "color": color,
        "label": label,
        "description": f"{base}; {delivery_text}",
    }


ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)


def is_valid_timezone(name: Any) -> bool:
    """Return True when *name* is a valid IANA timezone key."""
    return app_time.is_valid_timezone(name)


def get_display_timezone_name(conn: sqlite3.Connection) -> str:
    """Return the saved IANA timezone or the default when it is invalid."""
    value = get_app_setting(conn, TIMEZONE_SETTING_KEY)
    if app_time.is_valid_timezone(value):
        return str(value).strip()
    if value:
        app_time.warn_invalid_timezone(value)
    return DEFAULT_TIMEZONE


def get_display_timezone(conn: sqlite3.Connection) -> ZoneInfo:
    return app_time.load_timezone(get_display_timezone_name(conn))


def set_display_timezone(conn: sqlite3.Connection, name: str) -> str:
    """Validate and persist the display timezone. Raises ValueError."""
    value = (name or "").strip()
    if not is_valid_timezone(value):
        raise ValueError(f"Неизвестный часовой пояс IANA: {name!r}")
    set_app_setting(conn, TIMEZONE_SETTING_KEY, value)
    return value


def get_timezone_options() -> list[dict[str, str]]:
    """Return the curated dropdown options, including the current default."""
    options = [
        dict(item)
        for item in TIMEZONE_OPTIONS
        if is_valid_timezone(item["value"])
    ]
    known = {item["value"] for item in options}
    if DEFAULT_TIMEZONE not in known:
        options.insert(
            0,
            {
                "value": DEFAULT_TIMEZONE,
                "label": DEFAULT_TIMEZONE,
                "group": "Россия",
            },
        )
    return options


def localize_datetime(value: Any, tz: ZoneInfo) -> Any:
    """Convert one ISO-8601 instant to *tz* for display.

    Non-timestamp values are returned unchanged.  Naive timestamps are treated
    as UTC.  The result keeps an explicit offset so the API stays unambiguous.
    """
    if not isinstance(value, str) or not ISO_DATETIME_RE.match(value):
        return value
    return app_time.localize_instant(value, tz)


def localize_payload(value: Any, tz: ZoneInfo) -> Any:
    """Recursively localize ISO timestamps in an API payload.

    ``published_at`` is a source wall-clock value, not an instant: it keeps its
    calendar date and clock time and only gets the current display offset.
    Every other timestamp is an internal UTC instant and is converted.
    """
    if isinstance(value, dict):
        source_date = "published_at_precision" in value
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key == "published_at" and source_date:
                result[key] = app_time.localize_source(item, tz)
            else:
                result[key] = localize_payload(item, tz)
        return result
    if isinstance(value, (list, tuple)):
        return [localize_payload(item, tz) for item in value]
    return localize_datetime(value, tz)


def record_suppressed_event(
    conn: sqlite3.Connection,
    event_key: str,
    event_type: str,
    avito_id: str | None,
    reason: str,
    created_at: str,
    profile_id: int = 0,
) -> bool:
    """Remember that an event was finally suppressed for one profile.

    The row is written in the same transaction as the listing import.  It is a
    terminal marker for the pair ``(event_key, profile_id)``: a later scan must
    not create the same event for that profile again.  ``profile_id = 0`` is
    reserved for legacy rows that predate per-profile suppression.
    """
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO telegram_suppressed_events(
            event_key, profile_id, event_type, avito_id, reason, created_at
        ) VALUES(?, ?, ?, ?, ?, ?)
        """,
        (
            event_key,
            int(profile_id or 0),
            event_type,
            avito_id,
            reason,
            created_at,
        ),
    )
    return cursor.rowcount > 0


def is_event_suppressed(
    conn: sqlite3.Connection,
    event_key: str,
    profile_id: int | None = None,
) -> bool:
    """Return True when the event is suppressed for the given profile.

    ``profile_id=None`` keeps the old any-profile check for callers that do
    not know about profiles.  Explicit profile checks never consult legacy
    ``profile_id = 0`` rows.
    """
    if profile_id is None:
        row = conn.execute(
            "SELECT 1 FROM telegram_suppressed_events WHERE event_key = ?",
            (event_key,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM telegram_suppressed_events "
            "WHERE event_key = ? AND profile_id = ?",
            (event_key, int(profile_id)),
        ).fetchone()
    return row is not None


def get_suppressed_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM telegram_suppressed_events"
    ).fetchone()
    return int(row[0]) if row else 0


def record_backup_event(
    conn: sqlite3.Connection,
    operation: str,
    result: str,
    archive_size: int | None = None,
    app_version: str | None = None,
    error: str | None = None,
) -> None:
    """Append an export/import operation to the backup journal.

    Passwords and secret values must never be passed here.
    """
    with conn:
        conn.execute(
            """
            INSERT INTO backup_events(
                created_at, operation, result, archive_size, app_version, error
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                utcnow(),
                str(operation),
                str(result),
                int(archive_size) if archive_size is not None else None,
                app_version,
                (error or "")[:500] or None,
            ),
        )


def list_backup_events(
    conn: sqlite3.Connection, limit: int = 20
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM backup_events ORDER BY id DESC LIMIT ?",
        (max(1, min(int(limit), 100)),),
    ).fetchall()
    return [dict(row) for row in rows]


def normalize_price(announcement: dict[str, Any]) -> int | str | None:
    price = announcement.get("price")
    if isinstance(price, bool):
        return None
    if isinstance(price, (int, float)):
        return int(price)
    if isinstance(price, str):
        digits = re.sub(r"\D", "", price)
        if digits:
            return int(digits)
        return price.strip() or None
    price_text = announcement.get("price_text")
    if price_text:
        digits = re.sub(r"\D", "", str(price_text))
        if digits:
            return int(digits)
        return str(price_text).strip() or None
    return None


def prices_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return int(left) == int(right)
    return str(left).strip() == str(right).strip()


def create_ai_profile(
    conn: sqlite3.Connection,
    name: str,
    description: str,
    prompt: str,
    enabled: bool = True,
) -> int:
    name = (name or "").strip()
    prompt = (prompt or "").strip()
    if not name:
        raise ValueError("AI profile name must not be empty")
    if not prompt:
        raise ValueError("AI profile prompt must not be empty")
    now = utcnow()
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO ai_profiles(
                name, description, prompt, enabled, version,
                created_at, updated_at
            ) VALUES(?, ?, ?, ?, 1, ?, ?)
            """,
            (
                name,
                (description or "").strip(),
                prompt,
                int(bool(enabled)),
                now,
                now,
            ),
        )
        return int(cursor.lastrowid)


def list_ai_profiles(
    conn: sqlite3.Connection, enabled: bool | None = None
) -> list[sqlite3.Row]:
    query = (
        "SELECT p.*, "
        "(SELECT COUNT(*) FROM search_queries sq "
        " WHERE sq.ai_profile_id = p.id) AS usage_count "
        "FROM ai_profiles p"
    )
    params: tuple[Any, ...] = ()
    if enabled is not None:
        query += " WHERE p.enabled = ?"
        params = (int(bool(enabled)),)
    query += " ORDER BY p.id"
    return conn.execute(query, params).fetchall()


def get_ai_profile(
    conn: sqlite3.Connection, profile_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT p.*, "
        "(SELECT COUNT(*) FROM search_queries sq "
        " WHERE sq.ai_profile_id = p.id) AS usage_count "
        "FROM ai_profiles p WHERE p.id = ?",
        (profile_id,),
    ).fetchone()


def update_ai_profile(
    conn: sqlite3.Connection,
    profile_id: int,
    name: str | None = None,
    description: str | None = None,
    prompt: str | None = None,
    enabled: bool | None = None,
) -> sqlite3.Row | None:
    profile = get_ai_profile(conn, profile_id)
    if profile is None:
        return None
    fields: list[str] = []
    params: list[Any] = []
    now = utcnow()
    if name is not None:
        value = name.strip()
        if not value:
            raise ValueError("AI profile name must not be empty")
        fields.append("name = ?")
        params.append(value)
    if description is not None:
        fields.append("description = ?")
        params.append(description.strip())
    if prompt is not None:
        value = prompt.strip()
        if not value:
            raise ValueError("AI profile prompt must not be empty")
        fields.append("prompt = ?")
        params.append(value)
        if value != (profile["prompt"] or "").strip():
            fields.append("version = version + 1")
    if enabled is not None:
        fields.append("enabled = ?")
        params.append(int(bool(enabled)))
    fields.append("updated_at = ?")
    params.append(now)
    params.append(profile_id)
    with conn:
        conn.execute(
            f"UPDATE ai_profiles SET {', '.join(fields)} WHERE id = ?",
            params,
        )
    return get_ai_profile(conn, profile_id)


def set_ai_profile_enabled(
    conn: sqlite3.Connection, profile_id: int, enabled: bool
) -> bool:
    with conn:
        cursor = conn.execute(
            "UPDATE ai_profiles SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(bool(enabled)), utcnow(), profile_id),
        )
        return cursor.rowcount > 0


def get_ai_profile_usage(
    conn: sqlite3.Connection, profile_id: int
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, name FROM search_queries "
        "WHERE ai_profile_id = ? ORDER BY id",
        (profile_id,),
    ).fetchall()


def delete_ai_profile(
    conn: sqlite3.Connection,
    profile_id: int,
    detach_searches: bool = False,
) -> bool:
    profile = get_ai_profile(conn, profile_id)
    if profile is None:
        return False
    usage = get_ai_profile_usage(conn, profile_id)
    if usage and not detach_searches:
        names = ", ".join(f"«{row['name']}»" for row in usage)
        raise RuntimeError(
            f"AI profile is used by searches: {names}"
        )
    with conn:
        if usage:
            conn.execute(
                "UPDATE search_queries SET ai_profile_id = NULL, updated_at = ? "
                "WHERE ai_profile_id = ?",
                (utcnow(), profile_id),
            )
        conn.execute("DELETE FROM ai_profiles WHERE id = ?", (profile_id,))
    return True


def set_search_ai_profile(
    conn: sqlite3.Connection, search_id: int, profile_id: int | None
) -> sqlite3.Row | None:
    search = get_search(conn, search_id)
    if search is None:
        return None
    if profile_id is not None and get_ai_profile(conn, profile_id) is None:
        raise ValueError(f"AI profile {profile_id} not found")
    with conn:
        conn.execute(
            "UPDATE search_queries SET ai_profile_id = ?, updated_at = ? "
            "WHERE id = ?",
            (profile_id, utcnow(), search_id),
        )
    return get_search(conn, search_id)


def get_ai_analysis(
    conn: sqlite3.Connection, avito_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT a.*, p.name AS profile_name
        FROM ai_analyses a
        LEFT JOIN ai_profiles p ON p.id = a.profile_id
        WHERE a.listing_id = ?
        """,
        (avito_id,),
    ).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["result"] = json.loads(item.get("result_json") or "{}")
    except (TypeError, ValueError):
        item["result"] = {}
    return item


def upsert_ai_analysis(
    conn: sqlite3.Connection,
    avito_id: str,
    profile_id: int | None,
    profile_version: int | None,
    model: str | None,
    schema_version: str,
    result: dict[str, Any],
    analyzed_at: str | None = None,
) -> dict[str, Any]:
    """Insert or fully update the single current AI result for a listing."""
    analyzed_at = analyzed_at or utcnow()
    result_json = json.dumps(result, ensure_ascii=False)
    with conn:
        conn.execute(
            """
            INSERT INTO ai_analyses(
                listing_id, profile_id, profile_version, model,
                schema_version, score, verdict, confidence,
                result_json, analyzed_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                profile_id = excluded.profile_id,
                profile_version = excluded.profile_version,
                model = excluded.model,
                schema_version = excluded.schema_version,
                score = excluded.score,
                verdict = excluded.verdict,
                confidence = excluded.confidence,
                result_json = excluded.result_json,
                analyzed_at = excluded.analyzed_at
            """,
            (
                avito_id,
                profile_id,
                profile_version,
                model,
                schema_version,
                int(result["score"]),
                str(result["verdict"]),
                str(result["confidence"]),
                result_json,
                analyzed_at,
            ),
        )
    analysis = get_ai_analysis(conn, avito_id)
    if analysis is None:
        raise RuntimeError("AI analysis was not saved")
    return analysis


def delete_ai_analysis(conn: sqlite3.Connection, avito_id: str) -> bool:
    with conn:
        cursor = conn.execute(
            "DELETE FROM ai_analyses WHERE listing_id = ?", (avito_id,)
        )
        return cursor.rowcount > 0


def get_ai_analysis_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    total_analyzed = int(
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0]
    )
    by_verdict = {
        row["verdict"]: int(row["count"])
        for row in conn.execute(
            "SELECT verdict, COUNT(*) AS count FROM ai_analyses "
            "GROUP BY verdict ORDER BY verdict"
        ).fetchall()
    }
    average = conn.execute("SELECT AVG(score) FROM ai_analyses").fetchone()[0]
    unanalyzed = int(
        conn.execute(
            "SELECT COUNT(*) FROM listings l "
            "LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id "
            "WHERE a.id IS NULL"
        ).fetchone()[0]
    )
    analyzed_today = int(
        conn.execute(
            "SELECT COUNT(*) FROM ai_analyses WHERE analyzed_at >= ?",
            (_start_of_today_utc(conn),),
        ).fetchone()[0]
    )
    return {
        "total_analyzed": total_analyzed,
        "by_verdict": by_verdict,
        "average_score": round(float(average), 1) if average is not None else None,
        "unanalyzed": unanalyzed,
        "analyzed_today": analyzed_today,
        "auto": _ai_auto_stats(conn),
    }


def _ai_auto_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Automatic analysis counters for the AI section of the UI."""
    auto = get_ai_auto_settings(conn)
    since = auto["enabled_at"]
    return {
        "enabled": auto["enabled"],
        "analyzed_total": auto["analyzed_total"],
        "errors_total": auto["errors_total"],
        "pending": count_ai_auto_pending(conn, since) if since else 0,
        "max_per_cycle": auto["max_per_cycle"],
        "timeout_seconds": auto["timeout_seconds"],
        "last_error": auto["last_error"],
        "last_run_at": auto["last_run_at"],
    }


def search_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a search row to an API-friendly dict."""
    item = dict(row)
    raw = item.get("ai_allowed_verdicts")
    if raw:
        try:
            parsed = json.loads(raw)
            item["ai_allowed_verdicts"] = (
                [str(value) for value in parsed]
                if isinstance(parsed, list)
                else []
            )
        except (TypeError, ValueError):
            item["ai_allowed_verdicts"] = []
    else:
        item["ai_allowed_verdicts"] = []
    item["telegram_enabled"] = bool(item.get("telegram_enabled", 1))
    item["ai_filter_enabled"] = bool(item.get("ai_filter_enabled", 0))
    item["ai_min_score"] = item.get("ai_min_score")
    item["ai_unanalyzed_policy"] = item.get("ai_unanalyzed_policy") or "send"
    return item


def _normalize_search_telegram_settings(
    telegram_enabled: bool,
    ai_filter_enabled: bool,
    ai_min_score: int | None,
    ai_allowed_verdicts: list[str] | None,
    ai_unanalyzed_policy: str,
) -> tuple[int, int, int | None, str | None, str]:
    if ai_min_score is not None:
        ai_min_score = int(ai_min_score)
        if not 0 <= ai_min_score <= 100:
            raise ValueError("ai_min_score must be between 0 and 100")
    if ai_unanalyzed_policy not in ("send", "skip"):
        raise ValueError("ai_unanalyzed_policy must be 'send' or 'skip'")
    from ai_analysis import VERDICTS

    allowed: list[str] = []
    for verdict in ai_allowed_verdicts or []:
        if verdict not in VERDICTS:
            raise ValueError(f"Unsupported AI verdict: {verdict}")
        if verdict not in allowed:
            allowed.append(verdict)
    raw = json.dumps(allowed, ensure_ascii=False) if allowed else None
    return (
        int(bool(telegram_enabled)),
        int(bool(ai_filter_enabled)),
        ai_min_score,
        raw,
        ai_unanalyzed_policy,
    )


def set_search_telegram_settings(
    conn: sqlite3.Connection,
    search_id: int,
    telegram_enabled: bool = True,
    ai_filter_enabled: bool = False,
    ai_min_score: int | None = None,
    ai_allowed_verdicts: list[str] | None = None,
    ai_unanalyzed_policy: str = "send",
) -> sqlite3.Row | None:
    search = get_search(conn, search_id)
    if search is None:
        return None
    (
        telegram_value,
        filter_value,
        min_score,
        allowed_raw,
        policy,
    ) = _normalize_search_telegram_settings(
        telegram_enabled,
        ai_filter_enabled,
        ai_min_score,
        ai_allowed_verdicts,
        ai_unanalyzed_policy,
    )
    with conn:
        conn.execute(
            """
            UPDATE search_queries
            SET telegram_enabled = ?, ai_filter_enabled = ?,
                ai_min_score = ?, ai_allowed_verdicts = ?,
                ai_unanalyzed_policy = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                telegram_value,
                filter_value,
                min_score,
                allowed_raw,
                policy,
                utcnow(),
                search_id,
            ),
        )
    return get_search(conn, search_id)


def create_search(
    conn: sqlite3.Connection,
    name: str,
    url: str,
    interval_minutes: int = 60,
    enabled: bool = True,
    ai_profile_id: int | None = None,
    telegram_enabled: bool = True,
    ai_filter_enabled: bool = False,
    ai_min_score: int | None = None,
    ai_allowed_verdicts: list[str] | None = None,
    ai_unanalyzed_policy: str = "send",
) -> int:
    name = name.strip()
    url = url.strip()
    if not name:
        raise ValueError("search name must not be empty")
    if not url:
        raise ValueError("search url must not be empty")
    if interval_minutes < 1:
        raise ValueError("interval_minutes must be >= 1")
    if ai_profile_id is not None and get_ai_profile(conn, ai_profile_id) is None:
        raise ValueError(f"AI profile {ai_profile_id} not found")
    (
        telegram_value,
        filter_value,
        min_score,
        allowed_raw,
        policy,
    ) = _normalize_search_telegram_settings(
        telegram_enabled,
        ai_filter_enabled,
        ai_min_score,
        ai_allowed_verdicts,
        ai_unanalyzed_policy,
    )
    now = utcnow()
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO search_queries(
                name, url, enabled, interval_minutes, created_at, updated_at,
                ai_profile_id, telegram_enabled, ai_filter_enabled,
                ai_min_score, ai_allowed_verdicts, ai_unanalyzed_policy
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                url,
                int(bool(enabled)),
                int(interval_minutes),
                now,
                now,
                ai_profile_id,
                telegram_value,
                filter_value,
                min_score,
                allowed_raw,
                policy,
            ),
        )
        return int(cursor.lastrowid)


def list_searches(
    conn: sqlite3.Connection, enabled: bool | None = None
) -> list[sqlite3.Row]:
    query = (
        "SELECT sq.*, p.name AS ai_profile_name, "
        "(SELECT COUNT(*) FROM listing_searches ls "
        " WHERE ls.search_id = sq.id) AS listing_count "
        "FROM search_queries sq "
        "LEFT JOIN ai_profiles p ON p.id = sq.ai_profile_id"
    )
    params: tuple[Any, ...] = ()
    if enabled is not None:
        query += " WHERE sq.enabled = ?"
        params = (int(bool(enabled)),)
    query += " ORDER BY sq.id"
    return conn.execute(query, params).fetchall()


def get_search(
    conn: sqlite3.Connection, search_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT sq.*, p.name AS ai_profile_name, "
        "(SELECT COUNT(*) FROM listing_searches ls "
        " WHERE ls.search_id = sq.id) AS listing_count "
        "FROM search_queries sq "
        "LEFT JOIN ai_profiles p ON p.id = sq.ai_profile_id "
        "WHERE sq.id = ?",
        (search_id,),
    ).fetchone()


def update_search(
    conn: sqlite3.Connection,
    search_id: int,
    name: str | None = None,
    url: str | None = None,
    interval_minutes: int | None = None,
    enabled: bool | None = None,
) -> sqlite3.Row | None:
    search = get_search(conn, search_id)
    if search is None:
        return None
    fields: list[str] = []
    params: list[Any] = []
    now = utcnow()
    if name is not None:
        fields.append("name = ?")
        params.append(name.strip())
    if url is not None:
        fields.append("url = ?")
        params.append(url.strip())
    if interval_minutes is not None:
        fields.append("interval_minutes = ?")
        params.append(max(1, int(interval_minutes)))
    if enabled is not None:
        fields.append("enabled = ?")
        params.append(int(bool(enabled)))
    if enabled is True and not search["enabled"]:
        fields.append("next_run_at = ?")
        params.append(now)
    elif interval_minutes is not None:
        now_dt = datetime.fromisoformat(now)
        base = now_dt + timedelta(minutes=max(1, int(interval_minutes)))
        floor = now_dt + timedelta(seconds=1)
        next_run = _apply_schedule_jitter(conn, base, floor)
        fields.append("next_run_at = ?")
        params.append(next_run)
    fields.append("updated_at = ?")
    params.append(now)
    params.append(search_id)
    with conn:
        conn.execute(
            f"UPDATE search_queries SET {', '.join(fields)} WHERE id = ?",
            params,
        )
    return get_search(conn, search_id)


def set_search_enabled(
    conn: sqlite3.Connection, search_id: int, enabled: bool
) -> bool:
    with conn:
        cursor = conn.execute(
            "UPDATE search_queries SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(bool(enabled)), utcnow(), search_id),
        )
        return cursor.rowcount > 0


def delete_search(conn: sqlite3.Connection, search_id: int) -> bool:
    search = get_search(conn, search_id)
    if search is None:
        return False
    running = conn.execute(
        "SELECT COUNT(*) FROM scan_history "
        "WHERE search_id = ? AND status = 'running'",
        (search_id,),
    ).fetchone()[0]
    if running:
        raise RuntimeError("search is currently running")
    with conn:
        conn.execute(
            "DELETE FROM listing_searches WHERE search_id = ?", (search_id,)
        )
        conn.execute(
            "UPDATE scan_history SET search_id = NULL WHERE search_id = ?",
            (search_id,),
        )
        conn.execute("DELETE FROM search_queries WHERE id = ?", (search_id,))
    return True


def update_search_run(
    conn: sqlite3.Connection,
    search_id: int,
    status: str,
    error: str | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    interval_minutes: int | None = None,
    pause_minutes: int | None = None,
) -> bool:
    """Update the schedule after a run.

    ``pause_minutes`` delays the next run of this search (used after a CAPTCHA
    block).  The pause never shortens the normal interval: the effective delay
    is ``max(interval, pause_minutes)``.
    """
    search = get_search(conn, search_id)
    if search is None:
        return False
    finished_at = finished_at or utcnow()
    interval = max(
        1,
        int(interval_minutes)
        if interval_minutes is not None
        else int(search["interval_minutes"]),
    )
    delay_minutes = interval
    if pause_minutes is not None and int(pause_minutes) > 0:
        delay_minutes = max(interval, int(pause_minutes))
    next_run_at = None
    try:
        finished_dt = datetime.fromisoformat(finished_at)
        base = finished_dt + timedelta(minutes=delay_minutes)
        floor = finished_dt + timedelta(seconds=1)
        next_run_at = _apply_schedule_jitter(conn, base, floor)
    except ValueError:
        next_run_at = None
    with conn:
        cursor = conn.execute(
            """
            UPDATE search_queries
            SET last_run_at = ?, next_run_at = ?, last_status = ?,
                last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                finished_at,
                next_run_at,
                status,
                error,
                utcnow(),
                search_id,
            ),
        )
        return cursor.rowcount > 0


def get_listing_searches(
    conn: sqlite3.Connection, avito_id: str
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT ls.*, sq.name AS search_name, sq.url AS search_url
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        WHERE ls.avito_id = ?
        ORDER BY ls.search_id
        """,
        (avito_id,),
    ).fetchall()


def get_search_listings(
    conn: sqlite3.Connection, search_id: int
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT l.*, ls.first_found_at, ls.last_found_at
        FROM listing_searches ls
        JOIN listings l ON l.avito_id = ls.avito_id
        WHERE ls.search_id = ?
        ORDER BY l.last_seen_at DESC, l.avito_id
        """,
        (search_id,),
    ).fetchall()


def get_search_listing_count(conn: sqlite3.Connection, search_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM listing_searches WHERE search_id = ?",
        (search_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def start_scan(
    conn: sqlite3.Connection,
    started_at: str | None = None,
    search_id: int | None = None,
) -> int:
    started_at = started_at or utcnow()
    with conn:
        cursor = conn.execute(
            "INSERT INTO scan_history(started_at, status, search_id) "
            "VALUES(?, 'running', ?)",
            (started_at, search_id),
        )
        return int(cursor.lastrowid)


def finish_scan(
    conn: sqlite3.Connection,
    scan_id: int,
    status: str,
    cards_found: int = 0,
    new_listings: int = 0,
    updated_listings: int = 0,
    price_changes: int = 0,
    status_changes: int = 0,
    duplicates: int = 0,
    errors: Iterable[str] | None = None,
    finished_at: str | None = None,
) -> None:
    finished_at = finished_at or utcnow()
    errors_json = json.dumps(list(errors or []), ensure_ascii=False)
    with conn:
        conn.execute(
            """
            UPDATE scan_history
            SET finished_at = ?, status = ?, cards_found = ?,
                new_listings = ?, updated_listings = ?, price_changes = ?,
                status_changes = ?, duplicates = ?, errors = ?
            WHERE id = ?
            """,
            (
                finished_at,
                status,
                cards_found,
                new_listings,
                updated_listings,
                price_changes,
                status_changes,
                duplicates,
                errors_json,
                scan_id,
            ),
        )


def stale_scan_minutes(
    timeout_seconds: int, manual_timeout_seconds: int = 0
) -> int:
    """Return a stale-scan cutoff that covers a full manual collection.

    A visible collection may wait ``timeout_seconds`` plus the manual pause;
    the cutoff adds a five-minute grace period on top.
    """
    total = max(0, int(timeout_seconds)) + max(0, int(manual_timeout_seconds))
    return max(10, int(math.ceil(total / 60)) + 5)


def recover_stale_scans(
    conn: sqlite3.Connection,
    older_than_minutes: int = 10,
    active_search_id: int | None = None,
) -> int:
    """Mark abandoned ``running`` scans as failed.

    A collector killed without a clean shutdown (SIGKILL, ``taskkill``, an
    application shutdown timeout) leaves a ``running`` row that blocks search
    deletion and database cleanup.  Only rows older than the cutoff are
    touched, so an active scan is never affected.  The scan of the search that
    the scheduler is currently running is skipped explicitly.
    """
    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(minutes=max(1, int(older_than_minutes)))
    ).isoformat(timespec="seconds")
    now = utcnow()
    if active_search_id is None:
        state = get_scheduler_state(conn)
        raw_active = state.get("current_search_id")
        try:
            active_search_id = int(raw_active) if raw_active else None
        except (TypeError, ValueError):
            active_search_id = None
    with conn:
        cursor = conn.execute(
            "UPDATE scan_history SET status = 'failed', finished_at = ?, "
            "errors = ? WHERE status = 'running' AND finished_at IS NULL "
            "AND started_at < ? "
            "AND (? IS NULL OR search_id IS NULL OR search_id != ?)",
            (
                now,
                json.dumps(
                    ["interrupted: stale running scan"], ensure_ascii=False
                ),
                cutoff,
                active_search_id,
                active_search_id,
            ),
        )
    return cursor.rowcount


def record_failed_scan(
    conn: sqlite3.Connection,
    started_at: str | None = None,
    finished_at: str | None = None,
    errors: Iterable[str] | None = None,
    cards_found: int = 0,
    search_id: int | None = None,
) -> int:
    started_at = started_at or utcnow()
    finished_at = finished_at or utcnow()
    errors_json = json.dumps(list(errors or []), ensure_ascii=False)
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO scan_history(
                started_at, finished_at, status, cards_found, errors, search_id
            ) VALUES(?, ?, 'failed', ?, ?, ?)
            """,
            (started_at, finished_at, cards_found, errors_json, search_id),
        )
        return int(cursor.lastrowid)


def _insert_status_event(
    conn: sqlite3.Connection,
    avito_id: str,
    status_type: str,
    old_value: Any,
    new_value: Any,
    observed_at: str,
    source_text: str | None,
) -> None:
    conn.execute(
        """
        INSERT INTO listing_status_history(
            avito_id, status_type, old_value, new_value, observed_at, source_text
        ) VALUES(?, ?, ?, ?, ?, ?)
        """,
        (
            avito_id,
            status_type,
            bool_text(old_value),
            bool_text(new_value),
            observed_at,
            source_text,
        ),
    )


def _upsert_listing_search(
    conn: sqlite3.Connection,
    avito_id: str,
    search_id: int | None,
    observed_at: str,
    stats: dict[str, Any],
) -> bool:
    if search_id is None:
        return False
    existing = conn.execute(
        "SELECT 1 FROM listing_searches WHERE avito_id = ? AND search_id = ?",
        (avito_id, search_id),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE listing_searches SET last_found_at = ? "
            "WHERE avito_id = ? AND search_id = ?",
            (observed_at, avito_id, search_id),
        )
        stats["updated_links"] += 1
        stats["updated_link_ids"].append(avito_id)
        return False
    conn.execute(
        "INSERT INTO listing_searches("
        "avito_id, search_id, first_found_at, last_found_at"
        ") VALUES(?, ?, ?, ?)",
        (avito_id, search_id, observed_at, observed_at),
    )
    stats["new_links"] += 1
    stats["new_link_ids"].append(avito_id)
    return True


def import_announcements(
    conn: sqlite3.Connection,
    announcements: Iterable[dict[str, Any]],
    scan_id: int,
    observed_at: str | None = None,
    search_id: int | None = None,
) -> dict[str, Any]:
    """Upsert announcements in one transaction and record history.

    Unknown tri-state values (``None``) do not overwrite the last known value.
    When ``search_id`` is provided, listing_searches is updated in the same
    transaction.
    """
    observed_at = observed_at or utcnow()
    stats: dict[str, Any] = {
        "new_listings": 0,
        "updated_listings": 0,
        "price_changes": 0,
        "status_changes": 0,
        "new_links": 0,
        "updated_links": 0,
        "new_link_ids": [],
        "updated_link_ids": [],
        "errors": [],
        "new_ids": [],
        "search_id": search_id,
    }

    if search_id is not None:
        search = conn.execute(
            "SELECT id FROM search_queries WHERE id = ?", (search_id,)
        ).fetchone()
        if search is None:
            raise ValueError(f"search_id {search_id} not found")

    with conn:
        for announcement in announcements:
            avito_id = str(announcement.get("id") or "").strip()
            if not avito_id:
                stats["errors"].append("announcement without avito_id")
                continue

            existing = conn.execute(
                "SELECT * FROM listings WHERE avito_id = ?", (avito_id,)
            ).fetchone()

            price = normalize_price(announcement)
            is_reserved = normalize_bool(announcement.get("reserved"))
            shipping_available = normalize_bool(
                announcement.get("shipping_available")
            )
            ready_to_ship = normalize_bool(announcement.get("ready_to_ship"))
            reserved_text = announcement.get("reserved_text")
            shipping_text = announcement.get("shipping_text")
            raw_json = json.dumps(announcement, ensure_ascii=False)

            url = announcement.get("link") or announcement.get("url")
            if isinstance(url, str) and url.startswith("/"):
                url = "https://www.avito.ru" + url
            common = {
                "title": announcement.get("title"),
                "url": url,
                "location": normalize_location(announcement.get("location")),
                "published_at": announcement.get("published_at"),
                "published_at_text": announcement.get("published_at_text"),
                "published_at_precision": announcement.get(
                    "published_at_precision"
                ),
                "published_at_source": announcement.get("published_at_source"),
                "published_at_confidence": announcement.get(
                    "published_at_confidence"
                ),
                "availability_checked_at": observed_at,
                "raw_json": raw_json,
            }
            common = prefer_published_at(existing, common)

            if existing is None:
                reserved_at = observed_at if is_reserved is True else None
                conn.execute(
                    """
                    INSERT INTO listings(
                        avito_id, title, price, url, location,
                        published_at, published_at_text, published_at_precision,
                        published_at_source, published_at_confidence,
                        first_seen_at, last_seen_at, last_price_change_at,
                        status, is_reserved, reserved_at, reserved_text,
                        shipping_available, ready_to_ship, shipping_text,
                        availability_checked_at, raw_json
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL,
                             'active', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        avito_id,
                        common["title"],
                        price,
                        common["url"],
                        common["location"],
                        common["published_at"],
                        common["published_at_text"],
                        common["published_at_precision"],
                        common["published_at_source"],
                        common["published_at_confidence"],
                        observed_at,
                        observed_at,
                        is_reserved,
                        reserved_at,
                        reserved_text,
                        shipping_available,
                        ready_to_ship,
                        shipping_text,
                        observed_at,
                        raw_json,
                    ),
                )
                if price is not None:
                    conn.execute(
                        "INSERT INTO price_history(avito_id, price, observed_at) "
                        "VALUES(?, ?, ?)",
                        (avito_id, price, observed_at),
                    )
                if is_reserved is not None:
                    _insert_status_event(
                        conn,
                        avito_id,
                        "reservation",
                        None,
                        is_reserved,
                        observed_at,
                        reserved_text,
                    )
                if shipping_available is not None:
                    _insert_status_event(
                        conn,
                        avito_id,
                        "shipping_available",
                        None,
                        shipping_available,
                        observed_at,
                        shipping_text,
                    )
                if ready_to_ship is not None:
                    _insert_status_event(
                        conn,
                        avito_id,
                        "ready_to_ship",
                        None,
                        ready_to_ship,
                        observed_at,
                        shipping_text,
                    )
                is_new_link = _upsert_listing_search(
                    conn, avito_id, search_id, observed_at, stats
                )
                try:
                    from telegram_notifier import enqueue_import_events

                    enqueue_import_events(
                        conn,
                        announcement,
                        None,
                        None,
                        price,
                        None,
                        is_reserved,
                        shipping_available,
                        search_id,
                        observed_at,
                        is_new_link=is_new_link,
                    )
                except Exception as exc:
                    stats["errors"].append(f"telegram enqueue: {exc}")
                stats["new_listings"] += 1
                stats["new_ids"].append(avito_id)
                continue

            stats["updated_listings"] += 1
            old_price = existing["price"]
            price_changed = price is not None and not prices_equal(old_price, price)
            last_price_change_at = existing["last_price_change_at"]
            if price_changed:
                conn.execute(
                    "INSERT INTO price_history(avito_id, price, observed_at) "
                    "VALUES(?, ?, ?)",
                    (avito_id, price, observed_at),
                )
                last_price_change_at = observed_at
                stats["price_changes"] += 1

            old_reserved = normalize_bool(existing["is_reserved"])
            new_reserved = (
                is_reserved if is_reserved is not None else old_reserved
            )
            reserved_at = existing["reserved_at"]
            if is_reserved is True and not reserved_at:
                reserved_at = observed_at
            if is_reserved is not None and not bool_equal(
                old_reserved, is_reserved
            ):
                _insert_status_event(
                    conn,
                    avito_id,
                    "reservation",
                    old_reserved,
                    is_reserved,
                    observed_at,
                    reserved_text,
                )
                stats["status_changes"] += 1
            new_reserved_text = (
                reserved_text
                if reserved_text is not None
                else existing["reserved_text"]
            )

            old_shipping = normalize_bool(existing["shipping_available"])
            new_shipping = (
                shipping_available
                if shipping_available is not None
                else old_shipping
            )
            if shipping_available is not None and not bool_equal(
                old_shipping, shipping_available
            ):
                _insert_status_event(
                    conn,
                    avito_id,
                    "shipping_available",
                    old_shipping,
                    shipping_available,
                    observed_at,
                    shipping_text,
                )
                stats["status_changes"] += 1
            new_shipping_text = (
                shipping_text
                if shipping_text is not None
                else existing["shipping_text"]
            )

            old_ready = normalize_bool(existing["ready_to_ship"])
            new_ready = (
                ready_to_ship if ready_to_ship is not None else old_ready
            )
            if ready_to_ship is not None and not bool_equal(
                old_ready, ready_to_ship
            ):
                _insert_status_event(
                    conn,
                    avito_id,
                    "ready_to_ship",
                    old_ready,
                    ready_to_ship,
                    observed_at,
                    shipping_text,
                )
                stats["status_changes"] += 1

            conn.execute(
                """
                UPDATE listings
                SET title = ?, price = ?, url = ?, location = ?,
                    published_at = ?, published_at_text = ?,
                    published_at_precision = ?, published_at_source = ?,
                    published_at_confidence = ?, last_seen_at = ?,
                    last_price_change_at = ?, status = 'active',
                    is_reserved = ?, reserved_at = ?, reserved_text = ?,
                    shipping_available = ?, ready_to_ship = ?, shipping_text = ?,
                    availability_checked_at = ?, raw_json = ?
                WHERE avito_id = ?
                """,
                (
                    common["title"] or existing["title"],
                    price if price is not None else old_price,
                    common["url"] or existing["url"],
                    common["location"] or existing["location"],
                    common["published_at"],
                    common["published_at_text"],
                    common["published_at_precision"],
                    common["published_at_source"],
                    common["published_at_confidence"],
                    observed_at,
                    last_price_change_at,
                    new_reserved,
                    reserved_at,
                    new_reserved_text,
                    new_shipping,
                    new_ready,
                    new_shipping_text,
                    observed_at,
                    raw_json,
                    avito_id,
                ),
            )
            is_new_link = _upsert_listing_search(
                conn, avito_id, search_id, observed_at, stats
            )
            try:
                from telegram_notifier import enqueue_import_events

                enqueue_import_events(
                    conn,
                    announcement,
                    existing,
                    old_price,
                    price,
                    old_reserved,
                    is_reserved,
                    shipping_available,
                    search_id,
                    observed_at,
                    is_new_link=is_new_link,
                )
            except Exception as exc:
                stats["errors"].append(f"telegram enqueue: {exc}")

    return stats


def get_report(conn: sqlite3.Connection) -> dict[str, Any]:
    def scalar(query: str) -> int:
        row = conn.execute(query).fetchone()
        return int(row[0]) if row else 0

    distribution = [
        {
            "search_id": row["id"],
            "name": row["name"],
            "listings": int(row["listings"]),
        }
        for row in conn.execute(
            """
            SELECT sq.id, sq.name, COUNT(ls.avito_id) AS listings
            FROM search_queries sq
            LEFT JOIN listing_searches ls ON ls.search_id = sq.id
            GROUP BY sq.id, sq.name
            ORDER BY sq.id
            """
        ).fetchall()
    ]

    return {
        "total_listings": scalar("SELECT COUNT(*) FROM listings"),
        "reserved": scalar("SELECT COUNT(*) FROM listings WHERE is_reserved = 1"),
        "explicitly_unreserved": scalar(
            "SELECT COUNT(*) FROM listings WHERE is_reserved = 0"
        ),
        "unknown_reservation": scalar(
            "SELECT COUNT(*) FROM listings WHERE is_reserved IS NULL"
        ),
        "active_unreserved": scalar(
            "SELECT COUNT(*) FROM listings "
            "WHERE status = 'active' AND (is_reserved IS NULL OR is_reserved = 0)"
        ),
        "shipping_available": scalar(
            "SELECT COUNT(*) FROM listings WHERE shipping_available = 1"
        ),
        "ready_to_ship": scalar(
            "SELECT COUNT(*) FROM listings WHERE ready_to_ship = 1"
        ),
        "missing": scalar("SELECT COUNT(*) FROM listings WHERE status = 'missing'"),
        "archived": scalar("SELECT COUNT(*) FROM listings WHERE status = 'archived'"),
        "search_queries_total": scalar("SELECT COUNT(*) FROM search_queries"),
        "search_queries_enabled": scalar(
            "SELECT COUNT(*) FROM search_queries WHERE enabled = 1"
        ),
        "search_queries_disabled": scalar(
            "SELECT COUNT(*) FROM search_queries WHERE enabled = 0"
        ),
        "listing_search_links": scalar("SELECT COUNT(*) FROM listing_searches"),
        "listings_multi_search": scalar(
            "SELECT COUNT(*) FROM ("
            "SELECT avito_id FROM listing_searches "
            "GROUP BY avito_id HAVING COUNT(DISTINCT search_id) > 1)"
        ),
        "listings_without_search": scalar(
            "SELECT COUNT(*) FROM listings l "
            "LEFT JOIN listing_searches ls ON ls.avito_id = l.avito_id "
            "WHERE ls.avito_id IS NULL"
        ),
        "search_distribution": distribution,
    }


def get_reserved_listings(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listings WHERE is_reserved = 1 "
        "ORDER BY last_seen_at DESC, avito_id"
    ).fetchall()


def get_active_listings(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listings WHERE status = 'active' "
        "AND (is_reserved IS NULL OR is_reserved = 0) "
        "ORDER BY last_seen_at DESC, avito_id"
    ).fetchall()


def get_listing(conn: sqlite3.Connection, avito_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM listings WHERE avito_id = ?", (avito_id,)
    ).fetchone()


def get_price_history(
    conn: sqlite3.Connection, avito_id: str
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM price_history WHERE avito_id = ? ORDER BY id",
        (avito_id,),
    ).fetchall()


def get_status_history(
    conn: sqlite3.Connection, avito_id: str
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listing_status_history WHERE avito_id = ? ORDER BY id",
        (avito_id,),
    ).fetchall()


def get_scan_history(
    conn: sqlite3.Connection, limit: int = 10
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM scan_history ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


def set_scheduler_state(
    conn: sqlite3.Connection, key: str, value: str | None
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO scheduler_state(key, value, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, utcnow()),
        )


def get_scheduler_state(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM scheduler_state")
    }


def get_app_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", (key,)
    ).fetchone()
    return row["value"] if row else None


def set_app_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, utcnow()),
        )


def delete_app_setting(conn: sqlite3.Connection, key: str) -> None:
    with conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def _setting_bool(conn: sqlite3.Connection, key: str) -> bool:
    return (get_app_setting(conn, key) or "0") == "1"


def _secret_status(conn: sqlite3.Connection, name: str) -> str:
    """Return ``ok``, ``missing`` or ``unreadable`` for a stored secret.

    A row in the database is not enough: the value must also decrypt with the
    current key.  An unsupported or corrupted value is reported as
    ``unreadable`` instead of being silently treated as configured.
    """
    try:
        value = secret_store.get_secret(conn, name)
    except secret_store.SecretStoreError:
        return "unreadable"
    return "ok" if value is not None else "missing"


# Telegram transport over the existing proxy list (stage TG-1).
TELEGRAM_PROXY_MODES = ("auto", "direct", "proxy")
TELEGRAM_PROXY_SELECTIONS = ("auto", "manual")
TELEGRAM_PROXY_MODE_DEFAULT = "auto"
TELEGRAM_PROXY_SELECTION_DEFAULT = "auto"


def get_telegram_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    status = _secret_status(conn, secret_store.TELEGRAM_TOKEN)
    configured = status == "ok"
    return {
        "bot_name": get_app_setting(conn, "telegram_bot_name") or "",
        "chat_id": get_app_setting(conn, "telegram_chat_id") or "",
        "token_configured": configured,
        "token_status": status,
        "token_masked": "••••••••" if configured else "Не настроено",
        "enabled": _setting_bool(conn, "telegram_enabled"),
        "notify_new": _setting_bool(conn, "telegram_notify_new"),
        "notify_price_drop": _setting_bool(
            conn, "telegram_notify_price_drop"
        ),
        "notify_reserved": _setting_bool(conn, "telegram_notify_reserved"),
        "notify_errors": _setting_bool(conn, "telegram_notify_errors"),
        "notify_429": _setting_bool(conn, "telegram_notify_429"),
        "exclude_reserved": _setting_bool(
            conn, "telegram_exclude_reserved"
        ),
        "exclude_delivery": _setting_bool(
            conn, "telegram_exclude_delivery"
        ),
        # Telegram transport (stage TG-1).  The proxy itself is never stored
        # here: ``proxy_selected`` only references an entry of the existing
        # proxy list, exactly like ``proxy_selected`` for the collector.
        "proxy_mode": get_app_setting(conn, "telegram_proxy_mode")
        or TELEGRAM_PROXY_MODE_DEFAULT,
        "proxy_selection": get_app_setting(conn, "telegram_proxy_selection")
        or TELEGRAM_PROXY_SELECTION_DEFAULT,
        "proxy_selected": get_app_setting(conn, "telegram_proxy_selected")
        or "",
        "proxy_require_check": _setting_bool(
            conn, "telegram_proxy_require_check"
        ),
        "last_check_at": get_app_setting(conn, "telegram_last_check_at")
        or "",
        "last_check_ok": _setting_bool(conn, "telegram_last_check_ok"),
        "last_check_error": get_app_setting(
            conn, "telegram_last_check_error"
        )
        or "",
        "last_check_error_type": get_app_setting(
            conn, "telegram_last_check_error_type"
        )
        or "",
        "last_check_route": get_app_setting(
            conn, "telegram_last_check_route"
        )
        or "",
        "last_check_ms": _setting_int(conn, "telegram_last_check_ms", 0),
    }


def get_telegram_token(conn: sqlite3.Connection) -> str | None:
    return secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)


def set_telegram_settings(
    conn: sqlite3.Connection,
    bot_name: str,
    chat_id: str,
    bot_token: str | None = None,
    clear_token: bool = False,
    enabled: bool = False,
    notify_new: bool = False,
    notify_price_drop: bool = False,
    notify_reserved: bool = False,
    notify_errors: bool = False,
    notify_429: bool = False,
    exclude_reserved: bool = False,
    exclude_delivery: bool = False,
    proxy_mode: str | None = None,
    proxy_selection: str | None = None,
    proxy_selected: str | None = None,
    proxy_require_check: bool | None = None,
) -> dict[str, Any]:
    secret_store.ensure_initialized(conn)
    current = get_telegram_settings(conn)
    if proxy_mode is not None and proxy_mode not in TELEGRAM_PROXY_MODES:
        raise ValueError("unknown telegram proxy mode")
    if (
        proxy_selection is not None
        and proxy_selection not in TELEGRAM_PROXY_SELECTIONS
    ):
        raise ValueError("unknown telegram proxy selection")
    now = utcnow()
    values = {
        "telegram_bot_name": bot_name,
        "telegram_chat_id": chat_id,
        "telegram_enabled": "1" if enabled else "0",
        "telegram_notify_new": "1" if notify_new else "0",
        "telegram_notify_price_drop": "1" if notify_price_drop else "0",
        "telegram_notify_reserved": "1" if notify_reserved else "0",
        "telegram_notify_errors": "1" if notify_errors else "0",
        "telegram_notify_429": "1" if notify_429 else "0",
        "telegram_exclude_reserved": "1" if exclude_reserved else "0",
        "telegram_exclude_delivery": "1" if exclude_delivery else "0",
        # ``None`` keeps the stored value so older API clients that do not
        # know about the transport settings cannot reset them by accident.
        "telegram_proxy_mode": (
            proxy_mode if proxy_mode is not None else current["proxy_mode"]
        ),
        "telegram_proxy_selection": (
            proxy_selection
            if proxy_selection is not None
            else current["proxy_selection"]
        ),
        "telegram_proxy_selected": (
            str(proxy_selected)[:2048]
            if proxy_selected is not None
            else current["proxy_selected"]
        ),
        "telegram_proxy_require_check": (
            "1"
            if (
                proxy_require_check
                if proxy_require_check is not None
                else current["proxy_require_check"]
            )
            else "0"
        ),
    }
    with conn:
        for key, value in values.items():
            conn.execute(
                """
                INSERT INTO app_settings(key, value, updated_at)
                VALUES(?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )
        if clear_token:
            secret_store.delete_secret(conn, secret_store.TELEGRAM_TOKEN)
        elif bot_token:
            secret_store.set_secret(
                conn, secret_store.TELEGRAM_TOKEN, bot_token
            )
    # Backward compatibility: the legacy global token/chat_id create the
    # "Основной" profile once, so old API clients keep working.  Existing
    # profiles are never overwritten by the legacy settings.
    if (bot_token or chat_id) and not list_telegram_profiles(conn):
        token = bot_token
        if not token:
            try:
                token = secret_store.get_secret(
                    conn, secret_store.TELEGRAM_TOKEN
                )
            except secret_store.SecretStoreError:
                token = None
        if chat_id:
            profile = create_telegram_profile(
                conn, "Основной", chat_id, token, enabled=True
            )
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO search_telegram_profiles("
                    "search_id, profile_id, created_at"
                    ") SELECT id, ?, ? FROM search_queries "
                    "WHERE telegram_enabled = 1",
                    (profile["id"], utcnow()),
                )
    return get_telegram_settings(conn)


def clear_telegram_settings(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            "DELETE FROM app_settings WHERE key LIKE 'telegram_%'"
        )
        secret_store.delete_secret(conn, secret_store.TELEGRAM_TOKEN)


# ----------------------------------------------------------------------
# Telegram profiles (TG-MULTI-1)
# ----------------------------------------------------------------------
def list_telegram_profiles(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM telegram_profiles ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def get_telegram_profile(
    conn: sqlite3.Connection, profile_id: int
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM telegram_profiles WHERE id = ?", (int(profile_id),)
    ).fetchone()
    return dict(row) if row else None


def get_telegram_profile_token(
    conn: sqlite3.Connection, profile_id: int
) -> str | None:
    return secret_store.get_secret(
        conn, secret_store.telegram_profile_secret_name(profile_id)
    )


def create_telegram_profile(
    conn: sqlite3.Connection,
    name: str,
    chat_id: str,
    token: str | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    value = (name or "").strip()
    if not value:
        raise ValueError("Telegram profile name must not be empty")
    now = utcnow()
    with conn:
        cursor = conn.execute(
            "INSERT INTO telegram_profiles("
            "name, chat_id, enabled, created_at, updated_at"
            ") VALUES(?, ?, ?, ?, ?)",
            (
                value,
                (chat_id or "").strip(),
                1 if enabled else 0,
                now,
                now,
            ),
        )
        profile_id = int(cursor.lastrowid)
        if token:
            secret_store.set_secret(
                conn,
                secret_store.telegram_profile_secret_name(profile_id),
                token,
            )
    return get_telegram_profile(conn, profile_id) or {}


def update_telegram_profile(
    conn: sqlite3.Connection,
    profile_id: int,
    name: str | None = None,
    chat_id: str | None = None,
    token: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    profile = get_telegram_profile(conn, profile_id)
    if profile is None:
        return None
    fields: list[str] = []
    params: list[Any] = []
    if name is not None:
        value = name.strip()
        if not value:
            raise ValueError("Telegram profile name must not be empty")
        fields.append("name = ?")
        params.append(value)
    if chat_id is not None:
        fields.append("chat_id = ?")
        params.append(chat_id.strip())
    if enabled is not None:
        fields.append("enabled = ?")
        params.append(1 if enabled else 0)
    fields.append("updated_at = ?")
    params.append(utcnow())
    params.append(int(profile_id))
    with conn:
        conn.execute(
            f"UPDATE telegram_profiles SET {', '.join(fields)} WHERE id = ?",
            params,
        )
        if token:
            secret_store.set_secret(
                conn,
                secret_store.telegram_profile_secret_name(profile_id),
                token,
            )
    return get_telegram_profile(conn, profile_id)


def delete_telegram_profile(
    conn: sqlite3.Connection, profile_id: int
) -> bool:
    profile = get_telegram_profile(conn, profile_id)
    if profile is None:
        return False
    with conn:
        conn.execute(
            "DELETE FROM search_telegram_profiles WHERE profile_id = ?",
            (int(profile_id),),
        )
        conn.execute(
            "DELETE FROM telegram_profiles WHERE id = ?", (int(profile_id),)
        )
        secret_store.delete_secret(
            conn, secret_store.telegram_profile_secret_name(profile_id)
        )
    return True


def get_search_telegram_profile_ids(
    conn: sqlite3.Connection, search_id: int
) -> list[int]:
    rows = conn.execute(
        "SELECT profile_id FROM search_telegram_profiles "
        "WHERE search_id = ? ORDER BY profile_id",
        (int(search_id),),
    ).fetchall()
    return [int(row["profile_id"]) for row in rows]


def get_search_telegram_profiles(
    conn: sqlite3.Connection, search_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT p.* FROM search_telegram_profiles sp "
        "JOIN telegram_profiles p ON p.id = sp.profile_id "
        "WHERE sp.search_id = ? ORDER BY p.id",
        (int(search_id),),
    ).fetchall()
    return [dict(row) for row in rows]


def get_active_search_telegram_profiles(
    conn: sqlite3.Connection, search_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT p.* FROM search_telegram_profiles sp "
        "JOIN telegram_profiles p ON p.id = sp.profile_id "
        "WHERE sp.search_id = ? AND p.enabled = 1 ORDER BY p.id",
        (int(search_id),),
    ).fetchall()
    return [dict(row) for row in rows]


# Per-binding notification filters (TG-MULTI-2).  Defaults keep the
# TG-MULTI-1 behaviour: every event type is sent, AI filters are off.
BINDING_FILTER_DEFAULTS: dict[str, Any] = {
    "notify_new_listings": 1,
    "notify_ai_analyzed": 0,
    "notify_ai_passed": 0,
    "min_ai_score": None,
    "notify_price_drop": 1,
    "notify_reserved": 1,
    "notify_errors": 1,
    "notify_429": 1,
}

_BINDING_SELECT = (
    "SELECT p.*, sp.notify_new_listings, sp.notify_ai_analyzed, "
    "sp.notify_ai_passed, sp.min_ai_score, sp.notify_price_drop, "
    "sp.notify_reserved, sp.notify_errors, sp.notify_429 "
    "FROM search_telegram_profiles sp "
    "JOIN telegram_profiles p ON p.id = sp.profile_id "
)


def get_search_telegram_bindings(
    conn: sqlite3.Connection, search_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        _BINDING_SELECT + "WHERE sp.search_id = ? ORDER BY p.id",
        (int(search_id),),
    ).fetchall()
    return [dict(row) for row in rows]


def get_active_search_telegram_bindings(
    conn: sqlite3.Connection, search_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        _BINDING_SELECT
        + "WHERE sp.search_id = ? AND p.enabled = 1 ORDER BY p.id",
        (int(search_id),),
    ).fetchall()
    return [dict(row) for row in rows]


def set_search_telegram_bindings(
    conn: sqlite3.Connection,
    search_id: int,
    bindings: list[dict[str, Any]],
) -> None:
    """Replace the bindings of a search, including per-binding filters."""
    now = utcnow()
    with conn:
        conn.execute(
            "DELETE FROM search_telegram_profiles WHERE search_id = ?",
            (int(search_id),),
        )
        for item in bindings:
            profile_id = int(item["profile_id"])
            values = dict(BINDING_FILTER_DEFAULTS)
            values.update(
                {
                    key: item[key]
                    for key in BINDING_FILTER_DEFAULTS
                    if key in item
                }
            )
            score = values["min_ai_score"]
            if score is not None:
                score = int(score)
                if not 0 <= score <= 100:
                    raise ValueError("min_ai_score must be between 0 and 100")
            conn.execute(
                "INSERT OR IGNORE INTO search_telegram_profiles("
                "search_id, profile_id, created_at, notify_new_listings, "
                "notify_ai_analyzed, notify_ai_passed, min_ai_score, "
                "notify_price_drop, notify_reserved, notify_errors, "
                "notify_429"
                ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(search_id),
                    profile_id,
                    now,
                    1 if values["notify_new_listings"] else 0,
                    1 if values["notify_ai_analyzed"] else 0,
                    1 if values["notify_ai_passed"] else 0,
                    score,
                    1 if values["notify_price_drop"] else 0,
                    1 if values["notify_reserved"] else 0,
                    1 if values["notify_errors"] else 0,
                    1 if values["notify_429"] else 0,
                ),
            )


def set_search_telegram_profiles(
    conn: sqlite3.Connection,
    search_id: int,
    profile_ids: list[int],
) -> None:
    set_search_telegram_bindings(
        conn,
        search_id,
        [{"profile_id": profile_id} for profile_id in profile_ids],
    )


def set_telegram_profile_check_result(
    conn: sqlite3.Connection,
    profile_id: int,
    ok: bool,
    error: str | None = None,
    error_type: str | None = None,
    route: str | None = None,
    elapsed_ms: int = 0,
) -> None:
    """Remember the last connection check of one Telegram profile."""
    now = utcnow()
    prefix = f"telegram_profile_{int(profile_id)}_last_check"
    values = {
        f"{prefix}_at": now,
        f"{prefix}_ok": "1" if ok else "0",
        f"{prefix}_error": (error or "")[:500],
        f"{prefix}_error_type": (error_type or "")[:100],
        f"{prefix}_route": (route or "")[:200],
        f"{prefix}_ms": str(max(0, int(elapsed_ms))),
    }
    with conn:
        for key, value in values.items():
            _upsert_app_setting(conn, key, value, now)


def get_telegram_profile_check(
    conn: sqlite3.Connection, profile_id: int
) -> dict[str, Any]:
    prefix = f"telegram_profile_{int(profile_id)}_last_check"
    return {
        "at": get_app_setting(conn, f"{prefix}_at") or "",
        "ok": (get_app_setting(conn, f"{prefix}_ok") or "0") == "1",
        "error": get_app_setting(conn, f"{prefix}_error") or "",
        "error_type": get_app_setting(conn, f"{prefix}_error_type") or "",
        "route": get_app_setting(conn, f"{prefix}_route") or "",
        "elapsed_ms": _setting_int(conn, f"{prefix}_ms", 0),
    }


def set_telegram_check_result(
    conn: sqlite3.Connection,
    ok: bool,
    error: str | None = None,
    error_type: str | None = None,
    route: str | None = None,
    elapsed_ms: int = 0,
) -> None:
    """Remember the outcome of the last connection check for the UI."""
    now = utcnow()
    values = {
        "telegram_last_check_at": now,
        "telegram_last_check_ok": "1" if ok else "0",
        "telegram_last_check_error": (error or "")[:500],
        "telegram_last_check_error_type": (error_type or "")[:100],
        "telegram_last_check_route": (route or "")[:200],
        "telegram_last_check_ms": str(max(0, int(elapsed_ms))),
    }
    with conn:
        for key, value in values.items():
            _upsert_app_setting(conn, key, value, now)


# Proxy check results (stage TG-1).  Only a credential-free hash of the proxy
# line is stored, so the database keeps no second copy of proxy credentials.
PROXY_CHECK_RESULTS_KEY = "proxy_check_results"
PROXY_CHECK_RESULTS_LIMIT = 200


def get_proxy_check_results(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    raw = get_app_setting(conn, PROXY_CHECK_RESULTS_KEY)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(key): value
        for key, value in data.items()
        if isinstance(value, dict)
    }


def set_proxy_check_results(
    conn: sqlite3.Connection, results: list[dict[str, Any]]
) -> None:
    """Persist the outcome of the existing proxy check for later filtering."""
    current = get_proxy_check_results(conn)
    now = utcnow()
    for item in results:
        raw = item.get("raw")
        if not raw:
            continue
        current[proxy_manager.proxy_key(str(raw))] = {
            "ok": bool(item.get("ok")),
            "status": str(item.get("status") or ""),
            "checked_at": now,
        }
    if len(current) > PROXY_CHECK_RESULTS_LIMIT:
        ordered = sorted(
            current.items(),
            key=lambda item: str(item[1].get("checked_at") or ""),
            reverse=True,
        )
        current = dict(ordered[:PROXY_CHECK_RESULTS_LIMIT])
    set_app_setting(
        conn, PROXY_CHECK_RESULTS_KEY, json.dumps(current, ensure_ascii=False)
    )


AI_PROVIDER_DEFAULT_NAME = "AI Provider"
AI_PROVIDER_DEFAULT_TEMPERATURE = 0.1
AI_PROVIDER_DEFAULT_MAX_TOKENS = 4096
AI_PROVIDER_DEFAULT_TIMEOUT_SECONDS = 120

# Automatic AI analysis of newly discovered listings (stage AI-4).
AI_AUTO_DEFAULT_MAX_PER_CYCLE = 5
AI_AUTO_DEFAULT_TIMEOUT_SECONDS = 120
AI_AUTO_MAX_PER_CYCLE = 50
AI_AUTO_MIN_TIMEOUT_SECONDS = 10
AI_AUTO_MAX_TIMEOUT_SECONDS = 600

# Storage limits (stage CP-2).  Defaults are used when the key is absent.
STORAGE_RESULTS_RETENTION_DAYS = 7
STORAGE_RESULTS_MAX_BYTES = 5 * 1024 ** 3
STORAGE_BACKUPS_RETENTION_DAYS = 30
STORAGE_BACKUPS_KEEP_LAST = 3
STORAGE_LOG_MAX_BYTES = 5 * 1024 * 1024
STORAGE_LOG_BACKUP_COUNT = 5

# Experimental browser settings (stage CP-3.1).
BROWSER_UA_OVERRIDE_DEFAULT = False
BROWSER_USER_AGENT_DEFAULT = ""
BROWSER_VISIBLE_DEFAULT = False
BROWSER_MANUAL_TIMEOUT_DEFAULT = 600
# Pause before the next run of a search that hit a CAPTCHA (stage TG-1 follow-up).
# 0 disables the pause and keeps the normal interval.
BROWSER_CAPTCHA_PAUSE_DEFAULT = 0
BROWSER_CAPTCHA_PAUSE_MAX = 1440
# Super-Debug browser diagnostics (stage DBG-1).  Off by default: it writes
# detailed resource/console records and can noticeably grow the logs.
BROWSER_SUPER_DEBUG_DEFAULT = False

# Proxy settings (stage NET-1).
PROXY_MODE_DEFAULT = "direct"
PROXY_LIST_DEFAULT = ""
PROXY_SELECTED_DEFAULT = ""
PROXY_POSITION_DEFAULT = 0
PROXY_CHECK_TIMEOUT_DEFAULT = 10
PROXY_MODES = ("direct", "manual", "auto", "auto_wrap")

# Random deviation of the polling interval (stage NET-2).
SCHEDULE_JITTER_DEFAULT = 0
SCHEDULE_JITTER_MAX = 3600


def _setting_float(
    conn: sqlite3.Connection, key: str, default: float
) -> float:
    value = get_app_setting(conn, key)
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _setting_int(conn: sqlite3.Connection, key: str, default: int) -> int:
    value = get_app_setting(conn, key)
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def get_ai_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return AI provider settings without ever returning the API key."""
    status = _secret_status(conn, secret_store.AI_API_KEY)
    return {
        "provider_name": get_app_setting(conn, "ai_provider_name")
        or AI_PROVIDER_DEFAULT_NAME,
        "base_url": get_app_setting(conn, "ai_base_url") or "",
        "model": get_app_setting(conn, "ai_model") or "",
        "temperature": _setting_float(
            conn, "ai_temperature", AI_PROVIDER_DEFAULT_TEMPERATURE
        ),
        "max_tokens": _setting_int(
            conn, "ai_max_tokens", AI_PROVIDER_DEFAULT_MAX_TOKENS
        ),
        "timeout_seconds": _setting_int(
            conn, "ai_timeout_seconds", AI_PROVIDER_DEFAULT_TIMEOUT_SECONDS
        ),
        "api_key_configured": status == "ok",
        "api_key_status": status,
    }


def get_ai_api_key(conn: sqlite3.Connection) -> str | None:
    return secret_store.get_secret(conn, secret_store.AI_API_KEY)


def set_ai_settings(
    conn: sqlite3.Connection,
    provider_name: str,
    base_url: str,
    model: str,
    temperature: float = AI_PROVIDER_DEFAULT_TEMPERATURE,
    max_tokens: int = AI_PROVIDER_DEFAULT_MAX_TOKENS,
    timeout_seconds: int = AI_PROVIDER_DEFAULT_TIMEOUT_SECONDS,
    api_key: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    """Persist AI provider settings; the API key is AES-256-GCM encrypted."""
    secret_store.ensure_initialized(conn)
    now = utcnow()
    values = {
        "ai_provider_name": provider_name.strip(),
        "ai_base_url": base_url.strip(),
        "ai_model": model.strip(),
        "ai_temperature": str(float(temperature)),
        "ai_max_tokens": str(int(max_tokens)),
        "ai_timeout_seconds": str(int(timeout_seconds)),
    }
    with conn:
        for key, value in values.items():
            conn.execute(
                """
                INSERT INTO app_settings(key, value, updated_at)
                VALUES(?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )
        if clear_api_key:
            secret_store.delete_secret(conn, secret_store.AI_API_KEY)
        elif api_key:
            secret_store.set_secret(conn, secret_store.AI_API_KEY, api_key)
    return get_ai_settings(conn)


def clear_ai_api_key(conn: sqlite3.Connection) -> None:
    with conn:
        secret_store.delete_secret(conn, secret_store.AI_API_KEY)


# ----------------------------------------------------------------------
# Automatic AI analysis settings and queue (stage AI-4)
# ----------------------------------------------------------------------
def _upsert_app_setting(
    conn: sqlite3.Connection, key: str, value: str, now: str
) -> None:
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at)
        VALUES(?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now),
    )


def _bump_app_setting(
    conn: sqlite3.Connection, key: str, delta: int, now: str
) -> None:
    """Atomically add *delta* to an integer setting stored as text."""
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at)
        VALUES(?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = CAST(CAST(app_settings.value AS INTEGER) + ? AS TEXT),
            updated_at = excluded.updated_at
        """,
        (key, str(int(delta)), now, int(delta)),
    )


def get_ai_auto_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return automatic AI analysis settings with safe defaults."""
    return {
        "enabled": _setting_bool(conn, "ai_auto_enabled"),
        "max_per_cycle": _setting_int(
            conn, "ai_auto_max_per_cycle", AI_AUTO_DEFAULT_MAX_PER_CYCLE
        ),
        "timeout_seconds": _setting_int(
            conn, "ai_auto_timeout_seconds", AI_AUTO_DEFAULT_TIMEOUT_SECONDS
        ),
        "enabled_at": get_app_setting(conn, "ai_auto_enabled_at") or "",
        "analyzed_total": _setting_int(conn, "ai_auto_analyzed_total", 0),
        "errors_total": _setting_int(conn, "ai_auto_errors_total", 0),
        "last_error": get_app_setting(conn, "ai_auto_last_error") or "",
        "last_run_at": get_app_setting(conn, "ai_auto_last_run_at") or "",
    }


def set_ai_auto_settings(
    conn: sqlite3.Connection,
    enabled: bool,
    max_per_cycle: int | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Validate and persist automatic AI analysis settings.

    Enabling the feature records ``ai_auto_enabled_at``.  Only listings first
    seen after that moment are eligible, so switching the feature on never
    triggers a mass re-analysis of the accumulated database.
    """
    current = get_ai_auto_settings(conn)
    max_per_cycle = (
        current["max_per_cycle"]
        if max_per_cycle is None
        else int(max_per_cycle)
    )
    timeout_seconds = (
        current["timeout_seconds"]
        if timeout_seconds is None
        else int(timeout_seconds)
    )
    if not 1 <= max_per_cycle <= AI_AUTO_MAX_PER_CYCLE:
        raise ValueError(
            f"ai_auto_max_per_cycle должен быть от 1 до {AI_AUTO_MAX_PER_CYCLE}"
        )
    if not AI_AUTO_MIN_TIMEOUT_SECONDS <= timeout_seconds <= AI_AUTO_MAX_TIMEOUT_SECONDS:
        raise ValueError(
            "ai_auto_timeout_seconds должен быть от "
            f"{AI_AUTO_MIN_TIMEOUT_SECONDS} до {AI_AUTO_MAX_TIMEOUT_SECONDS}"
        )

    now = utcnow()
    with conn:
        _upsert_app_setting(
            conn, "ai_auto_enabled", "1" if enabled else "0", now
        )
        _upsert_app_setting(
            conn, "ai_auto_max_per_cycle", str(max_per_cycle), now
        )
        _upsert_app_setting(
            conn, "ai_auto_timeout_seconds", str(timeout_seconds), now
        )
        if enabled and not current["enabled"]:
            _upsert_app_setting(conn, "ai_auto_enabled_at", now, now)
    return get_ai_auto_settings(conn)


def set_ai_auto_enabled_at(conn: sqlite3.Connection, value: str) -> None:
    with conn:
        _upsert_app_setting(conn, "ai_auto_enabled_at", value, utcnow())


def record_ai_auto_result(
    conn: sqlite3.Connection, ok: bool, error: str | None = None
) -> None:
    """Update the automatic analysis counters after one attempt."""
    now = utcnow()
    with conn:
        if ok:
            _bump_app_setting(conn, "ai_auto_analyzed_total", 1, now)
            # A successful analysis means the previous error is no longer
            # current; keep the error counter, but clear the stale message.
            _upsert_app_setting(conn, "ai_auto_last_error", "", now)
        else:
            _bump_app_setting(conn, "ai_auto_errors_total", 1, now)
            _upsert_app_setting(
                conn, "ai_auto_last_error", (error or "")[:500], now
            )


def mark_ai_auto_run(conn: sqlite3.Connection) -> None:
    now = utcnow()
    with conn:
        _upsert_app_setting(conn, "ai_auto_last_run_at", now, now)


# ----------------------------------------------------------------------
# Storage limits (stage CP-2)
# ----------------------------------------------------------------------
_STORAGE_RANGES: dict[str, tuple[int, int]] = {
    "results_retention_days": (0, 3650),
    "results_max_bytes": (0, 1024 ** 4),
    "backups_retention_days": (0, 3650),
    "backups_keep_last": (1, 100),
    "log_max_bytes": (1024 * 1024, 1024 ** 3),
    "log_backup_count": (1, 50),
}


def get_storage_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return storage limits with the CP-2 defaults."""
    return {
        "results_retention_days": _setting_int(
            conn, "storage_results_retention_days", STORAGE_RESULTS_RETENTION_DAYS
        ),
        "results_max_bytes": _setting_int(
            conn, "storage_results_max_bytes", STORAGE_RESULTS_MAX_BYTES
        ),
        "backups_retention_days": _setting_int(
            conn, "storage_backups_retention_days", STORAGE_BACKUPS_RETENTION_DAYS
        ),
        "backups_keep_last": _setting_int(
            conn, "storage_backups_keep_last", STORAGE_BACKUPS_KEEP_LAST
        ),
        "log_max_bytes": _setting_int(
            conn, "storage_log_max_bytes", STORAGE_LOG_MAX_BYTES
        ),
        "log_backup_count": _setting_int(
            conn, "storage_log_backup_count", STORAGE_LOG_BACKUP_COUNT
        ),
    }


def set_storage_settings(
    conn: sqlite3.Connection, **values: Any
) -> dict[str, Any]:
    """Validate and persist storage limits.  Unknown keys are rejected."""
    merged = get_storage_settings(conn)
    for key, value in values.items():
        if key not in _STORAGE_RANGES:
            raise ValueError(f"unknown storage setting: {key}")
        if value is None:
            continue
        number = int(value)
        low, high = _STORAGE_RANGES[key]
        if not low <= number <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        merged[key] = number
    now = utcnow()
    with conn:
        for key, value in merged.items():
            _upsert_app_setting(conn, f"storage_{key}", str(value), now)
    return get_storage_settings(conn)


# ----------------------------------------------------------------------
# Experimental browser settings (stage CP-3.1)
# ----------------------------------------------------------------------
def get_browser_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the experimental browser settings with safe defaults."""
    return {
        "ua_override": _setting_bool(conn, "browser_ua_override"),
        "user_agent": get_app_setting(conn, "browser_user_agent") or "",
        "visible": _setting_bool(conn, "browser_visible"),
        "manual_timeout_seconds": _setting_int(
            conn,
            "browser_manual_timeout_seconds",
            BROWSER_MANUAL_TIMEOUT_DEFAULT,
        ),
        "captcha_pause_minutes": _setting_int(
            conn,
            "browser_captcha_pause_minutes",
            BROWSER_CAPTCHA_PAUSE_DEFAULT,
        ),
        "super_debug_enabled": _setting_bool(
            conn, "browser_super_debug_enabled"
        ),
    }


def set_browser_settings(
    conn: sqlite3.Connection,
    ua_override: bool | None = None,
    user_agent: str | None = None,
    visible: bool | None = None,
    manual_timeout_seconds: int | None = None,
    captcha_pause_minutes: int | None = None,
    super_debug_enabled: bool | None = None,
) -> dict[str, Any]:
    """Validate and persist the experimental browser settings."""
    current = get_browser_settings(conn)
    if ua_override is not None:
        current["ua_override"] = bool(ua_override)
    if user_agent is not None:
        value = str(user_agent).strip()
        if len(value) > 1024:
            raise ValueError("user_agent is too long")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("user_agent contains control characters")
        current["user_agent"] = value
    if visible is not None:
        current["visible"] = bool(visible)
    if manual_timeout_seconds is not None:
        number = int(manual_timeout_seconds)
        if not 30 <= number <= 3600:
            raise ValueError(
                "manual_timeout_seconds must be between 30 and 3600"
            )
        current["manual_timeout_seconds"] = number
    if captcha_pause_minutes is not None:
        number = int(captcha_pause_minutes)
        if not 0 <= number <= BROWSER_CAPTCHA_PAUSE_MAX:
            raise ValueError(
                "captcha_pause_minutes must be between 0 and "
                f"{BROWSER_CAPTCHA_PAUSE_MAX}"
            )
        current["captcha_pause_minutes"] = number
    if super_debug_enabled is not None:
        current["super_debug_enabled"] = bool(super_debug_enabled)
    now = utcnow()
    with conn:
        _upsert_app_setting(
            conn,
            "browser_ua_override",
            "1" if current["ua_override"] else "0",
            now,
        )
        _upsert_app_setting(
            conn, "browser_user_agent", current["user_agent"], now
        )
        _upsert_app_setting(
            conn, "browser_visible", "1" if current["visible"] else "0", now
        )
        _upsert_app_setting(
            conn,
            "browser_manual_timeout_seconds",
            str(current["manual_timeout_seconds"]),
            now,
        )
        _upsert_app_setting(
            conn,
            "browser_captcha_pause_minutes",
            str(current["captcha_pause_minutes"]),
            now,
        )
        _upsert_app_setting(
            conn,
            "browser_super_debug_enabled",
            "1" if current["super_debug_enabled"] else "0",
            now,
        )
    return get_browser_settings(conn)


def get_browser_extension_repository_settings(
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """Return repository/catalog settings with safe defaults."""
    row = conn.execute(
        "SELECT * FROM browser_extension_repository_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        now = utcnow()
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO browser_extension_repository_settings("
                "id, catalog_url, repository, check_interval_minutes, "
                "updated_at) VALUES(1, '', '', 360, ?)",
                (now,),
            )
        row = conn.execute(
            "SELECT * FROM browser_extension_repository_settings WHERE id = 1"
        ).fetchone()
    return dict(row) if row else {
        "catalog_url": "",
        "repository": "",
        "check_interval_minutes": 360,
        "last_sync_at": None,
        "last_sync_error": None,
        "updated_at": None,
    }


def set_browser_extension_repository_settings(
    conn: sqlite3.Connection,
    catalog_url: str | None = None,
    repository: str | None = None,
    check_interval_minutes: int | None = None,
    last_sync_at: str | None = None,
    last_sync_error: str | None = None,
) -> dict[str, Any]:
    current = get_browser_extension_repository_settings(conn)
    if catalog_url is not None:
        current["catalog_url"] = str(catalog_url).strip()[:2048]
    if repository is not None:
        current["repository"] = str(repository).strip()[:200]
    if check_interval_minutes is not None:
        number = int(check_interval_minutes)
        if not 0 <= number <= 10080:
            raise ValueError(
                "check_interval_minutes must be between 0 and 10080"
            )
        current["check_interval_minutes"] = number
    if last_sync_at is not None:
        current["last_sync_at"] = last_sync_at
    if last_sync_error is not None:
        current["last_sync_error"] = str(last_sync_error)[:1000]
    now = utcnow()
    with conn:
        conn.execute(
            """
            INSERT INTO browser_extension_repository_settings(
                id, catalog_url, repository, check_interval_minutes,
                last_sync_at, last_sync_error, updated_at
            ) VALUES(1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                catalog_url = excluded.catalog_url,
                repository = excluded.repository,
                check_interval_minutes = excluded.check_interval_minutes,
                last_sync_at = excluded.last_sync_at,
                last_sync_error = excluded.last_sync_error,
                updated_at = excluded.updated_at
            """,
            (
                current["catalog_url"],
                current["repository"],
                current["check_interval_minutes"],
                current["last_sync_at"],
                current["last_sync_error"],
                now,
            ),
        )
    return get_browser_extension_repository_settings(conn)


def get_browser_extension_setting(
    conn: sqlite3.Connection, key: str, default: str | None = None
) -> str | None:
    row = conn.execute(
        "SELECT value FROM browser_extension_settings WHERE key = ?",
        (str(key),),
    ).fetchone()
    return row["value"] if row else default


def set_browser_extension_setting(
    conn: sqlite3.Connection, key: str, value: str
) -> None:
    now = utcnow()
    with conn:
        conn.execute(
            """
            INSERT INTO browser_extension_settings(key, value, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value, updated_at = excluded.updated_at
            """,
            (str(key), str(value), now),
        )


def list_browser_extension_installations(
    conn: sqlite3.Connection,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM browser_extension_installations "
        "ORDER BY extension_id, version"
    ).fetchall()
    return [dict(row) for row in rows]


def get_browser_extension_installation(
    conn: sqlite3.Connection,
    extension_id: str,
    version: str | None = None,
) -> dict[str, Any] | None:
    if version is None:
        row = conn.execute(
            "SELECT * FROM browser_extension_installations "
            "WHERE extension_id = ? AND active = 1",
            (str(extension_id),),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM browser_extension_installations "
            "WHERE extension_id = ? AND version = ?",
            (str(extension_id), str(version)),
        ).fetchone()
    return dict(row) if row else None


def upsert_browser_extension_installation(
    conn: sqlite3.Connection,
    extension_id: str,
    version: str,
    path: str,
    manifest_json: str,
    sha256: str | None = None,
    signature_status: str | None = None,
    source: str | None = None,
    active: bool = False,
    enabled: bool = False,
    files_json: str | None = None,
) -> None:
    now = utcnow()
    with conn:
        conn.execute(
            """
            INSERT INTO browser_extension_installations(
                extension_id, version, active, enabled, installed_at,
                source, signature_status, sha256, manifest_json, path,
                files_json
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(extension_id, version) DO UPDATE SET
                active = excluded.active,
                enabled = excluded.enabled,
                installed_at = excluded.installed_at,
                source = excluded.source,
                signature_status = excluded.signature_status,
                sha256 = excluded.sha256,
                manifest_json = excluded.manifest_json,
                path = excluded.path,
                files_json = excluded.files_json,
                last_error = NULL
            """,
            (
                str(extension_id),
                str(version),
                1 if active else 0,
                1 if enabled else 0,
                now,
                source,
                signature_status,
                sha256,
                manifest_json,
                str(path),
                files_json,
            ),
        )


def set_browser_extension_active(
    conn: sqlite3.Connection, extension_id: str, version: str
) -> None:
    with conn:
        conn.execute(
            "UPDATE browser_extension_installations SET active = 0 "
            "WHERE extension_id = ?",
            (str(extension_id),),
        )
        conn.execute(
            "UPDATE browser_extension_installations SET active = 1 "
            "WHERE extension_id = ? AND version = ?",
            (str(extension_id), str(version)),
        )


def set_browser_extension_enabled(
    conn: sqlite3.Connection, extension_id: str, enabled: bool
) -> None:
    with conn:
        conn.execute(
            "UPDATE browser_extension_installations SET enabled = ? "
            "WHERE extension_id = ? AND active = 1",
            (1 if enabled else 0, str(extension_id)),
        )


def delete_browser_extension_installation(
    conn: sqlite3.Connection, extension_id: str, version: str
) -> None:
    with conn:
        conn.execute(
            "DELETE FROM browser_extension_installations "
            "WHERE extension_id = ? AND version = ?",
            (str(extension_id), str(version)),
        )


def delete_browser_extension_all(
    conn: sqlite3.Connection, extension_id: str
) -> None:
    with conn:
        conn.execute(
            "DELETE FROM browser_extension_installations "
            "WHERE extension_id = ?",
            (str(extension_id),),
        )


def record_browser_extension_operation(
    conn: sqlite3.Connection,
    extension_id: str | None,
    operation: str,
    status: str,
    error: str | None = None,
    details: dict[str, Any] | None = None,
    source_version: str | None = None,
    target_version: str | None = None,
    source: str | None = None,
) -> int:
    now = utcnow()
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO browser_extension_operations(
                extension_id, operation, status, created_at, finished_at,
                error, details_json, source_version, target_version, source,
                duration_ms
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                extension_id,
                operation,
                status,
                now,
                now if status in ("completed", "failed", "interrupted") else None,
                error,
                json.dumps(details or {}, ensure_ascii=False),
                source_version,
                target_version,
                source,
                0 if status in ("completed", "failed", "interrupted") else None,
            ),
        )
    return int(cursor.lastrowid)


def update_browser_extension_operation(
    conn: sqlite3.Connection,
    operation_id: int,
    status: str,
    error: str | None = None,
    details: dict[str, Any] | None = None,
    target_version: str | None = None,
) -> None:
    now = utcnow()
    row = conn.execute(
        "SELECT created_at FROM browser_extension_operations WHERE id = ?",
        (int(operation_id),),
    ).fetchone()
    duration_ms: int | None = None
    if row is not None and row["created_at"]:
        try:
            started = datetime.fromisoformat(str(row["created_at"]))
            finished = datetime.fromisoformat(now)
            duration_ms = max(
                0, int((finished - started).total_seconds() * 1000)
            )
        except ValueError:
            duration_ms = None
    with conn:
        conn.execute(
            """
            UPDATE browser_extension_operations
            SET status = ?, finished_at = ?, error = ?, details_json = ?,
                duration_ms = ?,
                target_version = COALESCE(?, target_version)
            WHERE id = ?
            """,
            (
                status,
                now if status in ("completed", "failed", "interrupted") else None,
                error,
                json.dumps(details or {}, ensure_ascii=False),
                duration_ms,
                target_version,
                int(operation_id),
            ),
        )


def interrupt_running_browser_extension_operations(
    conn: sqlite3.Connection,
    error: str = "Операция прервана перезапуском приложения",
) -> int:
    """Close operations left in ``running`` state by a previous process."""
    rows = conn.execute(
        "SELECT id FROM browser_extension_operations WHERE status = 'running'"
    ).fetchall()
    for row in rows:
        update_browser_extension_operation(
            conn, int(row["id"]), "interrupted", error=error
        )
    return len(rows)


def list_browser_extension_operations(
    conn: sqlite3.Connection, limit: int = 50
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM browser_extension_operations "
        "ORDER BY id DESC LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    return [dict(row) for row in rows]


def update_browser_extension_run_state(
    conn: sqlite3.Connection,
    extension_id: str,
    status: str,
    error: str | None = None,
) -> None:
    with conn:
        conn.execute(
            "UPDATE browser_extension_installations "
            "SET last_run_at = ?, last_run_status = ?, last_run_error = ? "
            "WHERE extension_id = ? AND active = 1",
            (utcnow(), status, error, str(extension_id)),
        )


def set_browser_extension_last_error(
    conn: sqlite3.Connection,
    extension_id: str,
    error: str | None,
) -> None:
    with conn:
        conn.execute(
            "UPDATE browser_extension_installations SET last_error = ? "
            "WHERE extension_id = ? AND active = 1",
            (error, str(extension_id)),
        )


def get_proxy_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return proxy settings with safe defaults (direct, empty list)."""
    return {
        "list_text": get_app_setting(conn, "proxy_list_text") or "",
        "mode": get_app_setting(conn, "proxy_mode") or PROXY_MODE_DEFAULT,
        "selected": get_app_setting(conn, "proxy_selected") or "",
        "position": _setting_int(
            conn, "proxy_position", PROXY_POSITION_DEFAULT
        ),
        "check_timeout_seconds": _setting_int(
            conn,
            "proxy_check_timeout_seconds",
            PROXY_CHECK_TIMEOUT_DEFAULT,
        ),
    }


def set_proxy_settings(
    conn: sqlite3.Connection,
    list_text: str | None = None,
    mode: str | None = None,
    selected: str | None = None,
    position: int | None = None,
    check_timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Validate and persist proxy settings.  Credentials stay in list_text."""
    current = get_proxy_settings(conn)
    if list_text is not None:
        value = str(list_text)
        if len(value) > 20000:
            raise ValueError("proxy list is too long")
        current["list_text"] = value
    if mode is not None:
        value = str(mode)
        if value not in PROXY_MODES:
            raise ValueError("unknown proxy mode")
        current["mode"] = value
    if selected is not None:
        current["selected"] = str(selected)[:2048]
    if position is not None:
        current["position"] = max(0, int(position))
    if check_timeout_seconds is not None:
        number = int(check_timeout_seconds)
        if not 3 <= number <= 60:
            raise ValueError(
                "check_timeout_seconds must be between 3 and 60"
            )
        current["check_timeout_seconds"] = number
    now = utcnow()
    with conn:
        _upsert_app_setting(
            conn, "proxy_list_text", current["list_text"], now
        )
        _upsert_app_setting(conn, "proxy_mode", current["mode"], now)
        _upsert_app_setting(
            conn, "proxy_selected", current["selected"], now
        )
        _upsert_app_setting(
            conn, "proxy_position", str(current["position"]), now
        )
        _upsert_app_setting(
            conn,
            "proxy_check_timeout_seconds",
            str(current["check_timeout_seconds"]),
            now,
        )
    return get_proxy_settings(conn)


def set_proxy_position(conn: sqlite3.Connection, position: int) -> None:
    with conn:
        _upsert_app_setting(
            conn, "proxy_position", str(max(0, int(position))), utcnow()
        )


def get_schedule_jitter_seconds(conn: sqlite3.Connection) -> int:
    """Return the maximum random deviation of the polling interval."""
    value = _setting_int(
        conn, "schedule_jitter_seconds", SCHEDULE_JITTER_DEFAULT
    )
    return max(0, min(SCHEDULE_JITTER_MAX, value))


def set_schedule_jitter_seconds(
    conn: sqlite3.Connection, value: int
) -> int:
    number = int(value)
    if not 0 <= number <= SCHEDULE_JITTER_MAX:
        raise ValueError(
            "schedule_jitter_seconds must be between 0 and "
            f"{SCHEDULE_JITTER_MAX}"
        )
    with conn:
        _upsert_app_setting(
            conn, "schedule_jitter_seconds", str(number), utcnow()
        )
    return number


def _jitter_offset(max_seconds: int) -> int:
    """Random offset in ``[-max_seconds, +max_seconds]``."""
    return random.randint(-max_seconds, max_seconds)


def _apply_schedule_jitter(
    conn: sqlite3.Connection,
    base: datetime,
    floor: datetime | None = None,
) -> str:
    """Add a random offset to the next run time.

    ``0`` keeps the exact interval.  The result is never earlier than
    ``floor`` (normally one second after the scan finished).
    """
    jitter = get_schedule_jitter_seconds(conn)
    if jitter <= 0:
        return base.isoformat(timespec="seconds")
    candidate = base + timedelta(seconds=_jitter_offset(jitter))
    if floor is not None and candidate < floor:
        candidate = floor
    return candidate.isoformat(timespec="seconds")


def get_browser_manual_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the manual-interaction state shown in the Web UI."""
    scan_id = _setting_int(conn, "browser_manual_scan_id", 0)
    return {
        "state": get_app_setting(conn, "browser_manual_state") or "",
        "reason": get_app_setting(conn, "browser_manual_reason") or "",
        "started_at": get_app_setting(conn, "browser_manual_started_at") or "",
        "scan_id": scan_id or None,
    }


def set_browser_manual_state(
    conn: sqlite3.Connection,
    state: str,
    reason: str = "",
    scan_id: int | None = None,
) -> None:
    now = utcnow()
    with conn:
        _upsert_app_setting(conn, "browser_manual_state", state, now)
        _upsert_app_setting(conn, "browser_manual_reason", reason, now)
        _upsert_app_setting(
            conn, "browser_manual_started_at", now if state else "", now
        )
        _upsert_app_setting(
            conn,
            "browser_manual_scan_id",
            str(scan_id) if scan_id is not None else "",
            now,
        )


def clear_browser_manual_state(conn: sqlite3.Connection) -> None:
    set_browser_manual_state(conn, "", "", None)


_AI_AUTO_CANDIDATE_WHERE = """
    l.first_seen_at IS NOT NULL
    AND l.first_seen_at >= ?
    AND NOT EXISTS (
        SELECT 1 FROM ai_analyses a WHERE a.listing_id = l.avito_id
    )
    AND EXISTS (
        SELECT 1
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        JOIN ai_profiles p ON p.id = sq.ai_profile_id
        WHERE ls.avito_id = l.avito_id AND p.enabled = 1
    )
"""


def list_ai_auto_candidates(
    conn: sqlite3.Connection, since: str, limit: int
) -> list[sqlite3.Row]:
    """List new listings that still need an automatic AI analysis.

    A listing is eligible when it was first seen at or after *since*, has no
    stored AI result yet and is linked to at least one search whose AI profile
    is enabled.  Ordering is deterministic: oldest first, then by id.
    """
    if not since:
        return []
    return conn.execute(
        f"""
        SELECT l.avito_id, l.first_seen_at
        FROM listings l
        WHERE {_AI_AUTO_CANDIDATE_WHERE}
        ORDER BY l.first_seen_at ASC, l.avito_id ASC
        LIMIT ?
        """,
        (since, max(1, int(limit))),
    ).fetchall()


def count_ai_auto_pending(conn: sqlite3.Connection, since: str) -> int:
    """Count listings that are still waiting for an automatic analysis."""
    if not since:
        return 0
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM listings l WHERE {_AI_AUTO_CANDIDATE_WHERE}",
            (since,),
        ).fetchone()[0]
    )


def schedule_search_now(conn: sqlite3.Connection, search_id: int) -> bool:
    now = utcnow()
    with conn:
        cursor = conn.execute(
            "UPDATE search_queries SET next_run_at = ?, updated_at = ? "
            "WHERE id = ?",
            (now, now, search_id),
        )
        return cursor.rowcount > 0


def _start_of_today_utc(conn: sqlite3.Connection) -> str:
    """Return the start of today in the display timezone, as a UTC string."""
    tz = get_display_timezone(conn)
    start = datetime.now(tz).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return start.astimezone(timezone.utc).isoformat(timespec="seconds")


def get_dashboard_stats(conn: sqlite3.Connection) -> dict[str, int]:
    day_ago = (
        datetime.now(timezone.utc) - timedelta(hours=24)
    ).isoformat(timespec="seconds")
    today_start = _start_of_today_utc(conn)

    def scalar(query: str, params: tuple[Any, ...] = ()) -> int:
        row = conn.execute(query, params).fetchone()
        return int(row[0]) if row else 0

    return {
        "total_listings": scalar("SELECT COUNT(*) FROM listings"),
        "active_listings": scalar(
            "SELECT COUNT(*) FROM listings WHERE status = 'active' "
            "AND (is_reserved IS NULL OR is_reserved = 0)"
        ),
        "reserved": scalar("SELECT COUNT(*) FROM listings WHERE is_reserved = 1"),
        "unknown_reservation": scalar(
            "SELECT COUNT(*) FROM listings WHERE is_reserved IS NULL"
        ),
        "new_24h": scalar(
            "SELECT COUNT(*) FROM listings WHERE first_seen_at >= ?",
            (day_ago,),
        ),
        "new_today": scalar(
            "SELECT COUNT(*) FROM listings WHERE first_seen_at >= ?",
            (today_start,),
        ),
        "search_queries": scalar("SELECT COUNT(*) FROM search_queries"),
        "enabled_searches": scalar(
            "SELECT COUNT(*) FROM search_queries WHERE enabled = 1"
        ),
        "multi_search": scalar(
            "SELECT COUNT(*) FROM ("
            "SELECT avito_id FROM listing_searches "
            "GROUP BY avito_id HAVING COUNT(DISTINCT search_id) > 1)"
        ),
    }


def get_dashboard_chart(
    conn: sqlite3.Connection, days: int = 30
) -> dict[str, Any]:
    """Return new-listing counts per day in the display timezone.

    ``first_seen_at`` is the discovery timestamp, which is the correct field
    for a "findings" chart.  Days without findings are returned with count 0.
    """
    days = max(1, min(int(days), 90))
    tz = get_display_timezone(conn)
    today = datetime.now(tz).date()
    start_date = today - timedelta(days=days - 1)
    start_utc = (
        datetime.combine(start_date, time.min, tzinfo=tz)
        .astimezone(timezone.utc)
        .isoformat(timespec="seconds")
    )
    rows = conn.execute(
        "SELECT first_seen_at FROM listings WHERE first_seen_at >= ?",
        (start_utc,),
    ).fetchall()
    counts = {
        start_date + timedelta(days=index): 0 for index in range(days)
    }
    for row in rows:
        value = row["first_seen_at"]
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        day = parsed.astimezone(tz).date()
        if day in counts:
            counts[day] += 1
    return {
        "days": days,
        "timezone": str(tz),
        "points": [
            {"date": day.isoformat(), "count": counts[day]}
            for day in sorted(counts)
        ],
    }


def _scan_error_messages(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return [str(raw)]
    if isinstance(parsed, list):
        return [str(item) for item in parsed if str(item).strip()]
    return [str(parsed)]


def _is_diagnostic_warning(message: str) -> bool:
    """Return True for non-fatal collector diagnostics.

    New records are stored with a ``warning:`` prefix.  The raw XHR/fetch 429
    text is also recognised so already stored rows are classified correctly
    without rewriting history.
    """
    text = str(message).strip().lower()
    return (
        text.startswith("warning:")
        or "xhr/fetch returned 429" in text
        or "xhr/fetch 429" in text
    )


def classify_scan_event(status: Any, errors: Any) -> str:
    """Classify a scan_history row as ``error``, ``warning`` or ``success``.

    A successful scan with only diagnostic warnings is a warning, not an
    error.  A successful scan with any non-diagnostic error remains an error.
    """
    status_text = str(status or "").lower()
    messages = _scan_error_messages(errors)
    if status_text in ("failed", "error"):
        return "error"
    if status_text == "success":
        if not messages:
            return "success"
        if all(_is_diagnostic_warning(message) for message in messages):
            return "warning"
        return "error"
    return "error"


def _with_scan_event_kind(
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    for item in items:
        item["event_kind"] = classify_scan_event(
            item.get("status"), item.get("errors")
        )
    return items


def get_recent_events(
    conn: sqlite3.Connection, limit: int = 10
) -> dict[str, list[dict[str, Any]]]:
    limit = max(1, min(int(limit), 50))

    def rows(query: str) -> list[dict[str, Any]]:
        return [dict(row) for row in conn.execute(query, (limit,)).fetchall()]

    def with_status(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in items:
            item["status"] = listing_status(
                item.get("is_reserved"), item.get("shipping_available")
            )
        return items

    return {
        "new_listings": with_status(
            rows(
                "SELECT l.avito_id, l.title, l.price, l.location, "
                "l.published_at, l.published_at_text, "
                "l.published_at_precision, "
                "l.first_seen_at, l.url, l.is_reserved, l.shipping_available, "
                "a.score AS ai_score, a.verdict AS ai_verdict "
                "FROM listings l "
                "LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id "
                "ORDER BY l.first_seen_at DESC LIMIT ?"
            )
        ),
        "price_changes": with_status(
            rows(
                "SELECT ph.id, ph.avito_id, ph.price, ph.observed_at, "
                "l.title, l.url, l.is_reserved, l.shipping_available, "
                "a.score AS ai_score, a.verdict AS ai_verdict "
                "FROM price_history ph "
                "JOIN listings l ON l.avito_id = ph.avito_id "
                "LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id "
                "ORDER BY ph.id DESC LIMIT ?"
            )
        ),
        "reservation_changes": with_status(
            rows(
                "SELECT h.id, h.avito_id, h.old_value, h.new_value, "
                "h.observed_at, h.source_text, l.title, "
                "l.is_reserved, l.shipping_available, "
                "a.score AS ai_score, a.verdict AS ai_verdict "
                "FROM listing_status_history h "
                "JOIN listings l ON l.avito_id = h.avito_id "
                "LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id "
                "WHERE h.status_type = 'reservation' "
                "ORDER BY h.id DESC LIMIT ?"
            )
        ),
        "errors": rows(
            "SELECT id, started_at, finished_at, status, errors, search_id "
            "FROM scan_history "
            "WHERE errors IS NOT NULL AND errors NOT IN ('[]', '') "
            "ORDER BY id DESC LIMIT ?"
        ),
        "completed_scans": rows(
            "SELECT id, started_at, finished_at, status, cards_found, "
            "new_listings, search_id FROM scan_history "
            "WHERE status = 'success' ORDER BY id DESC LIMIT ?"
        ),
        "scan_events": _with_scan_event_kind(
            rows(
                """
                SELECT id, started_at, finished_at, status, errors, cards_found,
                       new_listings, search_id,
                       COALESCE(finished_at, started_at) AS event_at
                FROM scan_history
                WHERE status IN ('success', 'failed', 'error')
                ORDER BY COALESCE(finished_at, started_at) DESC, id DESC
                LIMIT ?
                """
            )
        ),
    }


def list_listings(
    conn: sqlite3.Connection,
    search_id: int | None = None,
    price_min: int | None = None,
    price_max: int | None = None,
    location: str | None = None,
    reserved: str | None = None,
    shipping: str | None = None,
    ready: str | None = None,
    new_only: bool = False,
    price_changed: bool = False,
    ai_verdict: str | None = None,
    ai_score_min: int | None = None,
    ai_score_max: int | None = None,
    ai_analyzed: bool | None = None,
    sort: str = "first_seen_desc",
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    day_ago = (
        datetime.now(timezone.utc) - timedelta(hours=24)
    ).isoformat(timespec="seconds")
    where = ["1 = 1"]
    params: list[Any] = []

    if search_id is not None:
        where.append(
            "EXISTS (SELECT 1 FROM listing_searches ls2 "
            "WHERE ls2.avito_id = l.avito_id AND ls2.search_id = ?)"
        )
        params.append(search_id)
    if price_min is not None:
        where.append("CAST(l.price AS INTEGER) >= ?")
        params.append(price_min)
    if price_max is not None:
        where.append("CAST(l.price AS INTEGER) <= ?")
        params.append(price_max)
    if location:
        where.append("l.location LIKE ?")
        params.append(f"%{location}%")
    for column, value in (
        ("is_reserved", reserved),
        ("shipping_available", shipping),
        ("ready_to_ship", ready),
    ):
        if value == "true":
            where.append(f"l.{column} = 1")
        elif value == "false":
            where.append(f"l.{column} = 0")
        elif value == "unknown":
            where.append(f"l.{column} IS NULL")
    if new_only:
        where.append("l.first_seen_at >= ?")
        params.append(day_ago)
    if price_changed:
        where.append("l.last_price_change_at IS NOT NULL")
    if ai_verdict:
        where.append("a.verdict = ?")
        params.append(ai_verdict)
    if ai_score_min is not None:
        where.append("a.score >= ?")
        params.append(int(ai_score_min))
    if ai_score_max is not None:
        where.append("a.score <= ?")
        params.append(int(ai_score_max))
    if ai_analyzed is True:
        where.append("a.id IS NOT NULL")
    elif ai_analyzed is False:
        where.append("a.id IS NULL")

    order_by = {
        "first_seen_desc": "l.first_seen_at DESC, l.avito_id",
        # ``published_at`` is a source wall-clock value; rows collected under
        # different display timezones carry different offsets.  Comparing the
        # wall-clock part keeps the visible order stable.
        "published_desc": "substr(l.published_at, 1, 19) DESC, l.avito_id",
        "price_asc": "CAST(l.price AS INTEGER) ASC, l.avito_id",
        "price_desc": "CAST(l.price AS INTEGER) DESC, l.avito_id",
        "price_changed_desc": "l.last_price_change_at DESC, l.avito_id",
    }.get(sort, "l.first_seen_at DESC, l.avito_id")

    where_sql = " AND ".join(where)
    total = int(
        conn.execute(
            f"SELECT COUNT(*) FROM listings l "
            f"LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id "
            f"WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )
    offset = (page - 1) * page_size
    rows = conn.execute(
        f"""
        SELECT l.*, GROUP_CONCAT(DISTINCT sq.name) AS search_names,
               a.score AS ai_score, a.verdict AS ai_verdict,
               a.confidence AS ai_confidence, a.analyzed_at AS ai_analyzed_at,
               a.profile_id AS ai_profile_id,
               a.profile_version AS ai_profile_version,
               ap.name AS ai_profile_name
        FROM listings l
        LEFT JOIN listing_searches ls ON ls.avito_id = l.avito_id
        LEFT JOIN search_queries sq ON sq.id = ls.search_id
        LEFT JOIN ai_analyses a ON a.listing_id = l.avito_id
        LEFT JOIN ai_profiles ap ON ap.id = a.profile_id
        WHERE {where_sql}
        GROUP BY l.avito_id
        ORDER BY {order_by}
        LIMIT ? OFFSET ?
        """,
        params + [page_size, offset],
    ).fetchall()
    pages = (total + page_size - 1) // page_size if total else 0
    items = [dict(row) for row in rows]
    for item in items:
        item["status"] = listing_status(
            item.get("is_reserved"), item.get("shipping_available")
        )
    # Global counters for the compact summary line.  They are independent of
    # the current filters and are fixed aggregates, not per-row queries.
    summary = {
        "total": int(
            conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        ),
        "new_24h": int(
            conn.execute(
                "SELECT COUNT(*) FROM listings WHERE first_seen_at >= ?",
                (day_ago,),
            ).fetchone()[0]
        ),
        "reserved": int(
            conn.execute(
                "SELECT COUNT(*) FROM listings WHERE is_reserved = 1"
            ).fetchone()[0]
        ),
        "analyzed": int(
            conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0]
        ),
    }
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "summary": summary,
    }


def get_listing_detail(
    conn: sqlite3.Connection, avito_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT l.*, GROUP_CONCAT(DISTINCT sq.name) AS search_names
        FROM listings l
        LEFT JOIN listing_searches ls ON ls.avito_id = l.avito_id
        LEFT JOIN search_queries sq ON sq.id = ls.search_id
        WHERE l.avito_id = ?
        GROUP BY l.avito_id
        """,
        (avito_id,),
    ).fetchone()
    if row is None:
        return None
    listing = dict(row)
    listing["status"] = listing_status(
        listing.get("is_reserved"), listing.get("shipping_available")
    )
    return {
        "listing": listing,
        "price_history": [dict(item) for item in get_price_history(conn, avito_id)],
        "status_history": [
            dict(item) for item in get_status_history(conn, avito_id)
        ],
        "searches": [
            dict(item) for item in get_listing_searches(conn, avito_id)
        ],
        "ai_analysis": get_ai_analysis(conn, avito_id),
    }


def list_scans(
    conn: sqlite3.Connection,
    search_id: int | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    where = ["1 = 1"]
    params: list[Any] = []
    if search_id is not None:
        where.append("sh.search_id = ?")
        params.append(search_id)
    if status:
        where.append("sh.status = ?")
        params.append(status)
    where_sql = " AND ".join(where)
    total = int(
        conn.execute(
            f"SELECT COUNT(*) FROM scan_history sh WHERE {where_sql}", params
        ).fetchone()[0]
    )
    offset = (page - 1) * page_size
    rows = conn.execute(
        f"""
        SELECT sh.*, sq.name AS search_name
        FROM scan_history sh
        LEFT JOIN search_queries sq ON sq.id = sh.search_id
        WHERE {where_sql}
        ORDER BY sh.id DESC
        LIMIT ? OFFSET ?
        """,
        params + [page_size, offset],
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        try:
            started = datetime.fromisoformat(item["started_at"])
            finished = datetime.fromisoformat(item["finished_at"])
            item["duration_seconds"] = (finished - started).total_seconds()
        except (TypeError, ValueError):
            item["duration_seconds"] = None
        items.append(item)
    pages = (total + page_size - 1) // page_size if total else 0
    summary = {
        "total": int(
            conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
        ),
        "success": int(
            conn.execute(
                "SELECT COUNT(*) FROM scan_history WHERE status = 'success'"
            ).fetchone()[0]
        ),
        "failed": int(
            conn.execute(
                "SELECT COUNT(*) FROM scan_history "
                "WHERE status IN ('failed', 'error')"
            ).fetchone()[0]
        ),
        "running": int(
            conn.execute(
                "SELECT COUNT(*) FROM scan_history WHERE status = 'running'"
            ).fetchone()[0]
        ),
    }
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "summary": summary,
    }


def _load_announcements(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        announcements = data.get("announcements", [])
    elif isinstance(data, list):
        announcements = data
    else:
        raise ValueError("JSON must be a list or an object with 'announcements'")
    return [item for item in announcements if isinstance(item, dict)]


def _print_report(conn: sqlite3.Connection) -> None:
    report = get_report(conn)
    print("Всего объявлений в базе:", report["total_listings"])
    print("Зарезервированных:", report["reserved"])
    print("Актуальных (не подтверждённых как зарезервированные):", report["active_unreserved"])
    print("Явно незарезервированных:", report["explicitly_unreserved"])
    print("С неизвестным резервированием:", report["unknown_reservation"])
    print("С доступной доставкой:", report["shipping_available"])
    print("Готовых к отправке:", report["ready_to_ship"])
    print("Missing:", report["missing"], "Archived:", report["archived"])
    print("Поисковых запросов:", report["search_queries_total"])
    print("Включённых поисков:", report["search_queries_enabled"])
    print("Отключённых поисков:", report["search_queries_disabled"])
    print("Связей объявление-поиск:", report["listing_search_links"])
    print("Объявлений в нескольких поисках:", report["listings_multi_search"])
    print("Объявлений без связи с поиском:", report["listings_without_search"])
    for item in report["search_distribution"]:
        print(
            f"  поиск {item['search_id']} «{item['name']}»: "
            f"{item['listings']} объявлений"
        )


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass

    parser = argparse.ArgumentParser(description="SQLite-хранилище Avito Hunter")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Путь к SQLite")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Создать/мигрировать схему")
    normalize_parser = subparsers.add_parser(
        "normalize-locations",
        help="Привести города в listings.location к именительному падежу",
    )
    normalize_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Показать изменения без записи",
    )
    import_parser = subparsers.add_parser("import", help="Импортировать JSON")
    import_parser.add_argument("--json", required=True, help="Путь к JSON")
    import_parser.add_argument(
        "--search-id", type=int, help="Привязать импорт к поисковому запросу"
    )
    subparsers.add_parser("report", help="Показать отчёт")

    search_add = subparsers.add_parser("search-add", help="Добавить поиск")
    search_add.add_argument("--name", required=True, help="Название поиска")
    search_add.add_argument("--url", required=True, help="Полный URL Avito")
    search_add.add_argument(
        "--interval", type=int, default=60, help="Интервал, минут (для будущего)"
    )
    search_add.add_argument(
        "--disabled", action="store_true", help="Создать отключённым"
    )

    subparsers.add_parser("search-list", help="Показать поиски")

    search_show = subparsers.add_parser("search-show", help="Показать поиск")
    search_show.add_argument("search_id", type=int)

    search_enable = subparsers.add_parser("search-enable", help="Включить поиск")
    search_enable.add_argument("search_id", type=int)

    search_disable = subparsers.add_parser("search-disable", help="Отключить поиск")
    search_disable.add_argument("search_id", type=int)

    search_delete = subparsers.add_parser("search-delete", help="Удалить поиск")
    search_delete.add_argument("search_id", type=int)
    search_delete.add_argument(
        "--yes", action="store_true", help="Подтвердить удаление"
    )

    published_parser = subparsers.add_parser(
        "set-published-at",
        help="Задать точное время публикации объявления",
    )
    published_parser.add_argument("--avito-id", required=True)
    published_parser.add_argument(
        "--value",
        required=True,
        help="ISO-8601 с часовым поясом, например 2026-12-03T15:40:00+05:00",
    )
    published_parser.add_argument(
        "--text", help="Исходный текст Avito, например «вчера в 15:40»"
    )

    args = parser.parse_args()
    conn = connect(args.db)
    try:
        init_db(conn)
        if args.command == "set-published-at":
            try:
                updated = set_listing_published_at(
                    conn, args.avito_id, args.value, args.text
                )
            except ValueError as exc:
                print(f"Ошибка: {exc}", file=sys.stderr)
                return 2
            if updated is None:
                print("Объявление не найдено", file=sys.stderr)
                return 1
            print(
                f"{updated['avito_id']}: {updated['published_at']} "
                f"({updated['published_at_precision']})"
            )
            return 0
        if args.command == "init":
            print(f"База готова: {Path(args.db).resolve()}")
            return 0
        if args.command == "normalize-locations":
            rows = conn.execute(
                "SELECT avito_id, location FROM listings "
                "WHERE location IS NOT NULL AND location != ''"
            ).fetchall()
            changes = [
                (row["avito_id"], row["location"], normalize_location(row["location"]))
                for row in rows
                if normalize_location(row["location"]) != row["location"]
            ]
            if args.dry_run:
                for avito_id, old, new in changes[:50]:
                    print(f"{avito_id}: {old!r} -> {new!r}")
                print(f"Будет обновлено: {len(changes)}")
                return 0
            if not changes:
                print("Обновлено: 0")
                return 0
            backup_path = _backup_database(args.db)
            report_path = backup_path.with_suffix(".json")
            report_path.write_text(
                json.dumps(
                    [
                        {"avito_id": avito_id, "old": old, "new": new}
                        for avito_id, old, new in changes
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            with conn:
                for avito_id, _, new in changes:
                    conn.execute(
                        "UPDATE listings SET location = ? WHERE avito_id = ?",
                        (new, avito_id),
                    )
            print(f"Резервная копия: {backup_path}")
            print(f"Отчёт об изменениях: {report_path}")
            print(f"Обновлено: {len(changes)}")
            return 0
        if args.command == "import":
            announcements = _load_announcements(Path(args.json))
            if args.search_id is not None and get_search(conn, args.search_id) is None:
                print(f"Поиск {args.search_id} не найден", file=sys.stderr)
                return 1
            started_at = utcnow()
            scan_id = start_scan(conn, started_at=started_at, search_id=args.search_id)
            try:
                stats = import_announcements(
                    conn,
                    announcements,
                    scan_id,
                    search_id=args.search_id,
                )
            except Exception as exc:
                finished_at = utcnow()
                finish_scan(
                    conn,
                    scan_id,
                    status="failed",
                    cards_found=len(announcements),
                    errors=[str(exc)],
                    finished_at=finished_at,
                )
                if args.search_id is not None:
                    update_search_run(
                        conn,
                        args.search_id,
                        status="failed",
                        error=str(exc),
                        started_at=started_at,
                        finished_at=finished_at,
                    )
                raise
            finished_at = utcnow()
            finish_scan(
                conn,
                scan_id,
                status="success",
                cards_found=len(announcements),
                new_listings=stats["new_listings"],
                updated_listings=stats["updated_listings"],
                price_changes=stats["price_changes"],
                status_changes=stats["status_changes"],
                errors=stats["errors"],
                finished_at=finished_at,
            )
            if args.search_id is not None:
                update_search_run(
                    conn,
                    args.search_id,
                    status="success",
                    error=None,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            print("Импорт завершён:", json.dumps(stats, ensure_ascii=False))
            _print_report(conn)
            return 0
        if args.command == "search-add":
            search_id = create_search(
                conn,
                name=args.name,
                url=args.url,
                interval_minutes=args.interval,
                enabled=not args.disabled,
            )
            print(f"Создан поиск {search_id}")
            return 0
        if args.command == "search-list":
            rows = list_searches(conn)
            if not rows:
                print("Поисков нет")
                return 0
            for row in rows:
                print(
                    f"{row['id']} | enabled={bool(row['enabled'])} | "
                    f"interval={row['interval_minutes']} | "
                    f"last_status={row['last_status']} | "
                    f"last_run_at={row['last_run_at']} | {row['name']}"
                )
                print(f"    {row['url']}")
            return 0
        if args.command == "search-show":
            row = get_search(conn, args.search_id)
            if row is None:
                print(f"Поиск {args.search_id} не найден", file=sys.stderr)
                return 1
            print(json.dumps(dict(row), ensure_ascii=False, indent=2))
            print("Связей с объявлениями:", get_search_listing_count(conn, args.search_id))
            return 0
        if args.command in ("search-enable", "search-disable"):
            enabled = args.command == "search-enable"
            if not set_search_enabled(conn, args.search_id, enabled):
                print(f"Поиск {args.search_id} не найден", file=sys.stderr)
                return 1
            print(f"Поиск {args.search_id}: enabled={enabled}")
            return 0
        if args.command == "search-delete":
            row = get_search(conn, args.search_id)
            if row is None:
                print(f"Поиск {args.search_id} не найден", file=sys.stderr)
                return 1
            print(
                f"ВНИМАНИЕ: удаление поиска {args.search_id} «{row['name']}» "
                "удалит только его связи listing_searches. "
                "Объявления, история цен/статусов и scan_history сохранятся."
            )
            if not args.yes:
                print("Для удаления добавьте --yes", file=sys.stderr)
                return 1
            try:
                delete_search(conn, args.search_id)
            except RuntimeError as exc:
                print(f"Удаление невозможно: {exc}", file=sys.stderr)
                return 1
            print(f"Поиск {args.search_id} удалён")
            return 0
        if args.command == "report":
            _print_report(conn)
            for scan in get_scan_history(conn, limit=5):
                print(dict(scan))
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
