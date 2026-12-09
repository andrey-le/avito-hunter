#!/usr/bin/env python3
"""Tests A-P for the display timezone setting.

The tests use a temporary SQLite database and never call Avito or Telegram.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_timezone.db"
BACKUPS_DIR = TESTS_DIR / "_test_timezone_backups"
UTC_STAMP = "2026-12-02T19:19:59+00:00"
QUEUE_STAMP = "2026-12-02T10:00:00+00:00"
SUMMER_STAMP = "2026-07-15T12:00:00+00:00"
WINTER_STAMP = "2026-01-15T12:00:00+00:00"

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


def fresh_db() -> tuple[object, int]:
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "timezone test", "https://example.test/1", 60
    )
    return conn, search_id


def import_one(conn, search_id: int, avito_id: str, observed_at: str) -> None:
    announcement = {
        "id": avito_id,
        "title": f"Item {avito_id}",
        "price": 100,
        "link": f"https://www.avito.ru/item/{avito_id}",
        "location": "Test",
        "reserved": False,
        "shipping_available": True,
        "ready_to_ship": None,
    }
    scan_id = avito_db.start_scan(
        conn, started_at=observed_at, search_id=search_id
    )
    stats = avito_db.import_announcements(
        conn,
        [announcement],
        scan_id,
        observed_at=observed_at,
        search_id=search_id,
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=1,
        new_listings=stats["new_listings"],
        updated_listings=stats["updated_listings"],
        price_changes=stats["price_changes"],
        status_changes=stats["status_changes"],
        errors=stats["errors"],
        finished_at=observed_at,
    )
    avito_db.update_search_run(
        conn,
        search_id,
        status="success",
        error=None,
        started_at=observed_at,
        finished_at=observed_at,
    )


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


def expected(utc_iso: str, tz_name: str) -> datetime:
    return datetime.fromisoformat(utc_iso).astimezone(ZoneInfo(tz_name))


def check_localized(name: str, value: str, utc_iso: str, tz_name: str) -> None:
    try:
        parsed = parse(value)
    except (TypeError, ValueError):
        check(name, False, f"not ISO: {value!r}")
        return
    expected_value = expected(utc_iso, tz_name)
    check(
        name,
        parsed == expected_value,
        "" if parsed == expected_value else f"{value!r} != {expected_value.isoformat()}",
    )
    check(
        f"{name} (single conversion)",
        parsed.astimezone(timezone.utc) == datetime.fromisoformat(utc_iso),
        "" if parsed.astimezone(timezone.utc) == datetime.fromisoformat(utc_iso) else value,
    )


def test_q_scheduler_log() -> None:
    import tempfile
    import time as _time

    with tempfile.TemporaryDirectory() as tmp:
        log_path = Path(tmp) / "scheduler.log"
        log_path.write_text(
            "2026-12-05 12:00:00 INFO test line\n"
            "no timestamp here\n",
            encoding="utf-8",
        )
        db_path = Path(tmp) / "log.db"
        conn = avito_db.connect(db_path)
        try:
            avito_db.init_db(conn)
            avito_db.set_display_timezone(conn, "Europe/Moscow")
        finally:
            conn.close()
        app = web_app.create_app(
            db_path, start_scheduler=False, log_path=log_path
        , auth_required=False)
        client = TestClient(app)
        lines = client.get("/api/scheduler/log").json()["lines"]
        parsed = datetime.strptime("2026-12-05 12:00:00", "%Y-%m-%d %H:%M:%S")
        expected = datetime.fromtimestamp(
            _time.mktime(parsed.timetuple()), ZoneInfo("Europe/Moscow")
        ).strftime("%Y-%m-%d %H:%M:%S")
        check(
            "Q: log timestamp localized",
            bool(lines) and lines[0].startswith(expected),
            str(lines[:1]),
        )
        check(
            "Q: log message kept",
            bool(lines) and lines[0].endswith("INFO test line"),
            str(lines[:1]),
        )
        check(
            "Q: plain line kept",
            len(lines) > 1 and lines[1] == "no timestamp here",
            str(lines[1:2]),
        )


def main() -> int:
    # A — default timezone.
    conn, search_id = fresh_db()
    check(
        "A: default is Europe/Moscow",
        avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
    )
    check(
        "A: default ZoneInfo",
        avito_db.get_display_timezone(conn).key == "Europe/Moscow",
    )
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.get("/api/settings/timezone")
    check("A: API 200", response.status_code == 200)
    data = response.json()
    check("A: API default", data["timezone"] == "Europe/Moscow", str(data))
    check("A: API default field", data["default"] == "Europe/Moscow")
    check("A: options non-empty", len(data["options"]) > 10, str(len(data["options"])))
    check(
        "A: options contain examples",
        {"Europe/Moscow", "Europe/Helsinki", "Asia/Yekaterinburg", "Asia/Novosibirsk", "UTC"}
        <= {item["value"] for item in data["options"]},
    )

    # B — save another timezone.
    check(
        "B: set returns value",
        avito_db.set_display_timezone(conn, "Europe/Helsinki") == "Europe/Helsinki",
    )
    check(
        "B: saved value",
        avito_db.get_display_timezone_name(conn) == "Europe/Helsinki",
    )
    response = client.put(
        "/api/settings/timezone", json={"timezone": "Asia/Yekaterinburg"}
    )
    check("B: PUT 200", response.status_code == 200, response.text)
    check("B: PUT value", response.json()["timezone"] == "Asia/Yekaterinburg")
    check(
        "B: GET after PUT",
        client.get("/api/settings/timezone").json()["timezone"]
        == "Asia/Yekaterinburg",
    )

    # C — persistence after an application restart.
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    check(
        "C: persists after restart",
        client2.get("/api/settings/timezone").json()["timezone"]
        == "Asia/Yekaterinburg",
    )

    # D — UTC is displayed correctly in Europe/Moscow.
    conn.close()
    conn, search_id = fresh_db()
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    import_one(conn, search_id, "tz-1", UTC_STAMP)
    avito_db.set_scheduler_state(conn, "last_check_at", UTC_STAMP)
    with conn:
        conn.execute(
            "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
            (QUEUE_STAMP, search_id),
        )
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    listing = client.get("/api/listings", params={"page_size": 10}).json()["items"][0]
    check_localized(
        "D: list first_seen_at", listing["first_seen_at"], UTC_STAMP, "Europe/Moscow"
    )
    detail = client.get("/api/listings/tz-1").json()
    check_localized(
        "D: detail first_seen_at",
        detail["listing"]["first_seen_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    check_localized(
        "D: price history observed_at",
        detail["price_history"][0]["observed_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    check_localized(
        "D: status history observed_at",
        detail["status_history"][0]["observed_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    check_localized(
        "D: listing search first_found_at",
        detail["searches"][0]["first_found_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    stats = client.get("/api/stats").json()["events"]
    check_localized(
        "D: dashboard first_seen_at",
        stats["new_listings"][0]["first_seen_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    scans = client.get("/api/scans").json()["items"][0]
    check_localized(
        "D: scan started_at", scans["started_at"], UTC_STAMP, "Europe/Moscow"
    )
    check_localized(
        "D: scan finished_at", scans["finished_at"], UTC_STAMP, "Europe/Moscow"
    )
    searches = client.get("/api/searches").json()
    check_localized(
        "D: search last_run_at",
        searches[0]["last_run_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    scheduler = client.get("/api/scheduler/status").json()
    check_localized(
        "D: scheduler last_check_at",
        scheduler["state"]["last_check_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )
    check_localized(
        "D: scheduler next_run_at",
        scheduler["next_search"]["next_run_at"],
        QUEUE_STAMP,
        "Europe/Moscow",
    )
    queue = client.get("/api/scheduler/queue").json()
    check_localized(
        "D: scheduler queue next_run_at",
        queue["queue"][0]["next_run_at"],
        QUEUE_STAMP,
        "Europe/Moscow",
    )

    # E — Europe/Helsinki (winter offset UTC+2).
    avito_db.set_display_timezone(conn, "Europe/Helsinki")
    listing = client.get("/api/listings", params={"page_size": 10}).json()["items"][0]
    check_localized(
        "E: Helsinki first_seen_at",
        listing["first_seen_at"],
        UTC_STAMP,
        "Europe/Helsinki",
    )
    check(
        "E: Helsinki offset",
        listing["first_seen_at"].endswith("+02:00"),
        listing["first_seen_at"],
    )

    # F — Asia/Yekaterinburg (UTC+5).
    avito_db.set_display_timezone(conn, "Asia/Yekaterinburg")
    listing = client.get("/api/listings", params={"page_size": 10}).json()["items"][0]
    check_localized(
        "F: Yekaterinburg first_seen_at",
        listing["first_seen_at"],
        UTC_STAMP,
        "Asia/Yekaterinburg",
    )
    check(
        "F: Yekaterinburg offset",
        listing["first_seen_at"].endswith("+05:00"),
        listing["first_seen_at"],
    )

    # G — UTC.
    avito_db.set_display_timezone(conn, "UTC")
    listing = client.get("/api/listings", params={"page_size": 10}).json()["items"][0]
    check_localized(
        "G: UTC first_seen_at", listing["first_seen_at"], UTC_STAMP, "UTC"
    )
    check(
        "G: UTC offset",
        listing["first_seen_at"].endswith("+00:00"),
        listing["first_seen_at"],
    )

    # H — invalid timezone is rejected and never persisted.
    try:
        avito_db.set_display_timezone(conn, "Bad/Zone")
        check("H: invalid raises", False)
    except ValueError:
        check("H: invalid raises", True)
    check(
        "H: invalid not saved",
        avito_db.get_display_timezone_name(conn) == "UTC",
    )
    response = client.put("/api/settings/timezone", json={"timezone": "Bad/Zone"})
    check("H: API invalid 422", response.status_code == 422, response.text)
    check(
        "H: API invalid keeps value",
        client.get("/api/settings/timezone").json()["timezone"] == "UTC",
    )

    # I — missing or invalid stored value falls back to Europe/Moscow.
    avito_db.delete_app_setting(conn, avito_db.TIMEZONE_SETTING_KEY)
    check(
        "I: missing falls back",
        avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
    )
    avito_db.set_app_setting(conn, avito_db.TIMEZONE_SETTING_KEY, "Bad/Zone")
    check(
        "I: invalid stored falls back",
        avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
    )

    # J — DST transitions are handled by zoneinfo.
    moscow = ZoneInfo("Europe/Moscow")
    helsinki = ZoneInfo("Europe/Helsinki")
    yekaterinburg = ZoneInfo("Asia/Yekaterinburg")
    new_york = ZoneInfo("America/New_York")
    check(
        "J: Moscow winter",
        avito_db.localize_datetime(WINTER_STAMP, moscow)
        == "2026-01-15T15:00:00+03:00",
        avito_db.localize_datetime(WINTER_STAMP, moscow),
    )
    check(
        "J: Moscow summer",
        avito_db.localize_datetime(SUMMER_STAMP, moscow)
        == "2026-07-15T15:00:00+03:00",
        avito_db.localize_datetime(SUMMER_STAMP, moscow),
    )
    check(
        "J: Helsinki winter",
        avito_db.localize_datetime(WINTER_STAMP, helsinki)
        == "2026-01-15T14:00:00+02:00",
        avito_db.localize_datetime(WINTER_STAMP, helsinki),
    )
    check(
        "J: Helsinki summer",
        avito_db.localize_datetime(SUMMER_STAMP, helsinki)
        == "2026-07-15T15:00:00+03:00",
        avito_db.localize_datetime(SUMMER_STAMP, helsinki),
    )
    check(
        "J: Yekaterinburg winter",
        avito_db.localize_datetime(WINTER_STAMP, yekaterinburg)
        == "2026-01-15T17:00:00+05:00",
        avito_db.localize_datetime(WINTER_STAMP, yekaterinburg),
    )
    check(
        "J: Yekaterinburg summer",
        avito_db.localize_datetime(SUMMER_STAMP, yekaterinburg)
        == "2026-07-15T17:00:00+05:00",
        avito_db.localize_datetime(SUMMER_STAMP, yekaterinburg),
    )
    check(
        "J: New York winter",
        avito_db.localize_datetime(WINTER_STAMP, new_york)
        == "2026-01-15T07:00:00-05:00",
        avito_db.localize_datetime(WINTER_STAMP, new_york),
    )
    check(
        "J: New York summer",
        avito_db.localize_datetime(SUMMER_STAMP, new_york)
        == "2026-07-15T08:00:00-04:00",
        avito_db.localize_datetime(SUMMER_STAMP, new_york),
    )

    # K — SQLite keeps UTC and the scheduler is not affected.
    row = conn.execute(
        "SELECT first_seen_at, last_seen_at FROM listings WHERE avito_id = 'tz-1'"
    ).fetchone()
    check("K: SQLite first_seen_at is UTC", row["first_seen_at"] == UTC_STAMP, str(dict(row)))
    check("K: SQLite last_seen_at is UTC", row["last_seen_at"] == UTC_STAMP, str(dict(row)))
    next_run = conn.execute(
        "SELECT next_run_at FROM search_queries WHERE id = ?", (search_id,)
    ).fetchone()["next_run_at"]
    check("K: SQLite next_run_at is UTC", next_run == QUEUE_STAMP, next_run)
    check("K: utcnow is UTC", avito_db.utcnow().endswith("+00:00"), avito_db.utcnow())
    check(
        "K: scheduler module uses utcnow",
        "utcnow" in (ROOT / "scheduler.py").read_text(encoding="utf-8"),
    )

    # L — the browser must not convert the already-localized value again.
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    fmt_date = js.split("function fmtDate", 1)[1].split("function ", 1)[0]
    check("L: fmtDate has no Date parsing", "new Date(" not in fmt_date)
    check(
        "L: fmtDate has no Intl conversion",
        "Intl.DateTimeFormat" not in fmt_date,
    )
    check("L: fmtDate has no toLocaleString", "toLocaleString" not in fmt_date)
    check(
        "L: fmtDate documents server conversion",
        "server already converted" in fmt_date,
    )
    check(
        "L: fmtDate formats ISO",
        r"/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/" in fmt_date,
    )

    # M — all user-facing pages use fmtDate.
    check(
        "M: dashboard uses fmtDateMinute",
        "fmtDateMinute(x.first_seen_at)" in js,
    )
    check(
        "M: listings use fmtDateMinute",
        "fmtDateMinute(x.first_seen_at)" in js,
    )
    check(
        "M: detail uses fmtDateMinute",
        "fmtDateMinute(l.first_seen_at)" in js,
    )
    check("M: scans use fmtDate", "fmtDate(x.started_at)" in js)
    check("M: searches use fmtDate", "fmtDate(s.last_run_at)" in js)
    check("M: scheduler uses fmtDate", "fmtDate(state.last_check_at)" in js)
    check("M: telegram history uses fmtDate", "fmtDate(item.created_at)" in js)
    check("M: history table formats dates", 'c.endsWith("_at")' in js)

    # N — Telegram notification timestamps are localized too.
    conn.close()
    conn, search_id = fresh_db()
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="secret-token-timezone-test",
        enabled=True,
        notify_new=True,
    )
    import_one(conn, search_id, "tz-tg", UTC_STAMP)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    history = client.get("/api/telegram/history").json()["items"][0]
    check_localized(
        "N: telegram created_at",
        history["created_at"],
        UTC_STAMP,
        "Europe/Moscow",
    )

    # O — cleanup preserves the timezone setting.
    conn.close()
    result = maintenance.cleanup_database(
        DB_PATH,
        backups_dir=BACKUPS_DIR,
        lock_path=DB_PATH.with_suffix(".lock"),
    )
    check("O: cleanup ran", result["integrity_check"] == "ok", str(result))
    conn = avito_db.connect(DB_PATH)
    check(
        "O: timezone preserved after cleanup",
        avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
    )
    conn.close()

    # P — API timestamps are unambiguous ISO-8601 with an offset.
    conn, search_id = fresh_db()
    avito_db.set_display_timezone(conn, "Asia/Novosibirsk")
    import_one(conn, search_id, "tz-iso", UTC_STAMP)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    value = client.get("/api/listings", params={"page_size": 10}).json()["items"][0][
        "first_seen_at"
    ]
    check(
        "P: ISO with offset",
        avito_db.ISO_DATETIME_RE.match(value) is not None,
        value,
    )
    check(
        "P: Novosibirsk offset",
        value.endswith("+07:00"),
        value,
    )
    conn.close()

    test_q_scheduler_log()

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
