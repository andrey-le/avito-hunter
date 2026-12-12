#!/usr/bin/env python3
"""Tests for multiple Telegram profiles (TG-MULTI-1)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import secret_store  # noqa: E402
import telegram_notifier  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_telegram_profiles.db"
BACKUPS_DIR = TESTS_DIR / "backups"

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


class FakeResponse:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class FakeClient:
    def __init__(self, fail_chat_ids=None, status=200):
        self.calls: list[dict] = []
        self.fail_chat_ids = set(fail_chat_ids or [])
        self.status = status

    def post(self, url, json=None, timeout=None):
        self.calls.append(json or {})
        chat_id = str((json or {}).get("chat_id"))
        if chat_id in self.fail_chat_ids:
            return FakeResponse(500, {"ok": False, "description": "server error"})
        return FakeResponse(
            self.status, {"ok": True, "result": {"message_id": 1}}
        )


def fresh_db() -> object:
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def legacy_db() -> object:
    """Create a database in the pre-TG-MULTI-1 shape."""
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    now = avito_db.utcnow()
    with conn:
        conn.execute("DROP TABLE search_telegram_profiles")
        conn.execute("DROP TABLE telegram_profiles")
        conn.execute("DROP INDEX IF EXISTS idx_telegram_outbox_event_profile")
        conn.execute("DROP TABLE telegram_outbox")
        conn.execute(
            """
            CREATE TABLE telegram_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                event_key TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                next_attempt_at DATETIME,
                sent_at DATETIME,
                last_error TEXT,
                telegram_message_id TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) "
            "VALUES('telegram_chat_id', '12345', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) "
            "VALUES('telegram_enabled', '1', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) "
            "VALUES('telegram_notify_new', '1', ?)",
            (now,),
        )
        secret_store.ensure_initialized(conn)
        secret_store.set_secret(
            conn, secret_store.TELEGRAM_TOKEN, "123:legacy-token"
        )
        conn.execute(
            "INSERT INTO telegram_outbox(event_type, event_key, payload_json, "
            "status, attempts, created_at) VALUES('new_listing', "
            "'new_listing:legacy-1', ?, 'pending', 0, ?)",
            (json.dumps({"text": "legacy"}), now),
        )
    return conn


def main() -> int:
    # A — migration of a legacy database.
    conn = legacy_db()
    search_id = avito_db.create_search(
        conn, "legacy search", "https://example.test/1", 60
    )
    avito_db.init_db(conn)
    profiles = avito_db.list_telegram_profiles(conn)
    check("A: one profile created", len(profiles) == 1, str(profiles))
    profile = profiles[0]
    check("A: profile name", profile["name"] == "Основной", str(profile))
    check("A: chat id moved", profile["chat_id"] == "12345", str(profile))
    check(
        "A: token moved",
        avito_db.get_telegram_profile_token(conn, profile["id"])
        == "123:legacy-token",
    )
    check(
        "A: legacy token kept",
        avito_db.get_telegram_token(conn) == "123:legacy-token",
    )
    check(
        "A: search bound",
        avito_db.get_search_telegram_profile_ids(conn, search_id)
        == [profile["id"]],
    )
    row = conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = 'new_listing:legacy-1'"
    ).fetchone()
    check("A: outbox row kept", row is not None)
    check(
        "A: outbox profile set",
        row is not None and row["profile_id"] == profile["id"],
        str(dict(row) if row else None),
    )
    check(
        "A: schema version",
        conn.execute("PRAGMA user_version").fetchone()[0]
        == avito_db.DB_SCHEMA_VERSION,
    )
    profile_columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(telegram_profiles)")
    }
    check(
        "A: bot identity columns",
        {"bot_id", "bot_username", "bot_name"} <= profile_columns,
        str(profile_columns),
    )
    backups = list(BACKUPS_DIR.glob("*.db"))
    check("A: backup created", len(backups) == 1, str(backups))
    # Idempotent second run.
    avito_db.init_db(conn)
    check(
        "A: idempotent profile count",
        len(avito_db.list_telegram_profiles(conn)) == 1,
    )
    conn.close()

    # B — migration without legacy settings.
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    with conn:
        conn.execute("DROP TABLE search_telegram_profiles")
        conn.execute("DROP TABLE telegram_profiles")
        conn.execute("DROP INDEX IF EXISTS idx_telegram_outbox_event_profile")
        conn.execute("DROP TABLE telegram_outbox")
        conn.execute(
            "CREATE TABLE telegram_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_type TEXT NOT NULL, event_key TEXT NOT NULL UNIQUE, "
            "payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', "
            "attempts INTEGER NOT NULL DEFAULT 0, created_at DATETIME NOT NULL, "
            "next_attempt_at DATETIME, sent_at DATETIME, last_error TEXT, "
            "telegram_message_id TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
    avito_db.init_db(conn)
    check(
        "B: no profile without settings",
        avito_db.list_telegram_profiles(conn) == [],
    )
    check(
        "B: migration note",
        bool(
            avito_db.get_app_setting(
                conn, "telegram_profiles_migration_note"
            )
        ),
    )
    conn.close()

    # C — profile CRUD and bindings.
    conn = fresh_db()
    first = avito_db.create_telegram_profile(
        conn, "Первый", "111", "111:token"
    )
    second = avito_db.create_telegram_profile(
        conn, "Второй", "222", "222:token"
    )
    check("C: two profiles", len(avito_db.list_telegram_profiles(conn)) == 2)
    identified = avito_db.create_telegram_profile(
        conn,
        "С ботом",
        "333",
        "333:token",
        bot_id=333,
        bot_username="@identified_bot",
        bot_name="Identified Bot",
    )
    check(
        "C: bot identity stored",
        identified["bot_id"] == 333
        and identified["bot_username"] == "identified_bot"
        and identified["bot_name"] == "Identified Bot",
        str(identified),
    )
    conflict = avito_db.find_telegram_profile_conflict(conn, 333, "333")
    check(
        "C: duplicate bot/chat conflict",
        conflict is not None and conflict["id"] == identified["id"],
        str(conflict),
    )
    check(
        "C: conflict excludes self",
        avito_db.find_telegram_profile_conflict(
            conn, 333, "333", exclude_profile_id=identified["id"]
        )
        is None,
    )
    updated_identity = avito_db.set_telegram_profile_bot_identity(
        conn, identified["id"], 444, "other_bot", "Other Bot"
    )
    check(
        "C: bot identity updated",
        updated_identity["bot_id"] == 444
        and updated_identity["bot_username"] == "other_bot"
        and updated_identity["bot_name"] == "Other Bot",
        str(updated_identity),
    )
    check(
        "C: token stored encrypted",
        avito_db.get_telegram_profile_token(conn, first["id"]) == "111:token",
    )
    search_one = avito_db.create_search(
        conn, "one", "https://example.test/1", 60
    )
    search_two = avito_db.create_search(
        conn, "two", "https://example.test/2", 60
    )
    avito_db.set_search_telegram_profiles(
        conn, search_one, [first["id"], second["id"]]
    )
    avito_db.set_search_telegram_profiles(conn, search_two, [first["id"]])
    check(
        "C: many-to-many",
        avito_db.get_search_telegram_profile_ids(conn, search_one)
        == [first["id"], second["id"]]
        and avito_db.get_search_telegram_profile_ids(conn, search_two)
        == [first["id"]],
    )
    avito_db.update_telegram_profile(
        conn, second["id"], enabled=False
    )
    check(
        "C: disabled profile excluded",
        avito_db.get_active_search_telegram_profiles(conn, search_one)
        == [first],
    )
    avito_db.update_telegram_profile(conn, second["id"], enabled=True)
    check(
        "C: re-enabled profile restored",
        len(avito_db.get_active_search_telegram_profiles(conn, search_one))
        == 2,
    )
    conn.close()

    # D — routing and delivery to several profiles.
    conn = fresh_db()
    first = avito_db.create_telegram_profile(
        conn, "Первый", "111", "111:token"
    )
    second = avito_db.create_telegram_profile(
        conn, "Второй", "222", "222:token"
    )
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:token",
        enabled=True,
        notify_new=True,
    )
    search_id = avito_db.create_search(
        conn, "multi", "https://example.test/1", 60
    )
    avito_db.set_search_telegram_profiles(
        conn, search_id, [first["id"], second["id"]]
    )
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "multi-1",
                "title": "Item",
                "price": 100,
                "link": "https://www.avito.ru/item/multi-1",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )
    rows = conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = 'new_listing:multi-1'"
    ).fetchall()
    check("D: one row per profile", len(rows) == 2, str(len(rows)))
    check(
        "D: rows target both profiles",
        {row["profile_id"] for row in rows} == {first["id"], second["id"]},
    )
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("D: both sent", stats["sent"] == 2, str(stats))
    check(
        "D: both chat ids used",
        {call.get("chat_id") for call in client.calls} == {"111", "222"},
        str(client.calls),
    )
    # Deduplication per profile.
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "multi-1",
                "title": "Item",
                "price": 100,
                "link": "https://www.avito.ru/item/multi-1",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )
    rows = conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = 'new_listing:multi-1'"
    ).fetchall()
    check("D: no duplicate rows", len(rows) == 2, str(len(rows)))
    conn.close()

    # E — one profile fails, the other still receives the message.
    conn = fresh_db()
    first = avito_db.create_telegram_profile(
        conn, "Первый", "111", "111:token"
    )
    second = avito_db.create_telegram_profile(
        conn, "Второй", "222", "222:token"
    )
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:token",
        enabled=True,
        notify_new=True,
    )
    search_id = avito_db.create_search(
        conn, "fail", "https://example.test/1", 60
    )
    avito_db.set_search_telegram_profiles(
        conn, search_id, [first["id"], second["id"]]
    )
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "fail-1",
                "title": "Item",
                "price": 100,
                "link": "https://www.avito.ru/item/fail-1",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )
    client = FakeClient(fail_chat_ids={"111"})
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("E: one sent", stats["sent"] == 1, str(stats))
    check("E: one pending retry", stats["pending"] == 1, str(stats))
    statuses = {
        row["profile_id"]: row["status"]
        for row in conn.execute(
            "SELECT profile_id, status FROM telegram_outbox "
            "WHERE event_key = 'new_listing:fail-1'"
        )
    }
    check(
        "E: independent statuses",
        statuses[first["id"]] == "pending"
        and statuses[second["id"]] == "sent",
        str(statuses),
    )
    conn.close()

    # F — disabled profile does not receive new events.
    conn = fresh_db()
    first = avito_db.create_telegram_profile(
        conn, "Первый", "111", "111:token"
    )
    second = avito_db.create_telegram_profile(
        conn, "Второй", "222", "222:token", enabled=False
    )
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:token",
        enabled=True,
        notify_new=True,
    )
    search_id = avito_db.create_search(
        conn, "disabled", "https://example.test/1", 60
    )
    avito_db.set_search_telegram_profiles(
        conn, search_id, [first["id"], second["id"]]
    )
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "disabled-1",
                "title": "Item",
                "price": 100,
                "link": "https://www.avito.ru/item/disabled-1",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )
    rows = conn.execute(
        "SELECT * FROM telegram_outbox "
        "WHERE event_key = 'new_listing:disabled-1'"
    ).fetchall()
    check(
        "F: only active profile gets a row",
        [row["profile_id"] for row in rows] == [first["id"]],
        str([row["profile_id"] for row in rows]),
    )
    conn.close()

    # G — no bindings means no notifications.
    conn = fresh_db()
    avito_db.create_telegram_profile(conn, "Первый", "111", "111:token")
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:token",
        enabled=True,
        notify_new=True,
    )
    search_id = avito_db.create_search(
        conn, "none", "https://example.test/1", 60, telegram_enabled=False
    )
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "none-1",
                "title": "Item",
                "price": 100,
                "link": "https://www.avito.ru/item/none-1",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )
    rows = conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = 'new_listing:none-1'"
    ).fetchall()
    check("G: no rows without profiles", rows == [], str(len(rows)))
    conn.close()

    # H — deleting a profile removes its bindings and secret.
    conn = fresh_db()
    profile = avito_db.create_telegram_profile(
        conn, "Удаляемый", "333", "333:token"
    )
    search_id = avito_db.create_search(
        conn, "delete", "https://example.test/1", 60
    )
    avito_db.set_search_telegram_profiles(conn, search_id, [profile["id"]])
    avito_db.delete_telegram_profile(conn, profile["id"])
    check(
        "H: bindings removed",
        avito_db.get_search_telegram_profile_ids(conn, search_id) == [],
    )
    check(
        "H: secret removed",
        avito_db.get_telegram_profile_token(conn, profile["id"]) is None,
    )
    conn.close()

    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)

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
