#!/usr/bin/env python3
"""Tests A-M for safe database maintenance.

All tests use temporary SQLite databases.  They never touch the production
database, Avito or Telegram.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
import web_app  # noqa: E402
from scheduler import SchedulerLock  # noqa: E402

TESTS_DIR = Path(__file__).parent
FIXTURE = TESTS_DIR / "fixtures" / "listings_40.json"
TOKEN = "secret-token-maintenance-test"

ACTIVE_DB = TESTS_DIR / "_test_maintenance_active.db"
ACTIVE_BACKUPS = TESTS_DIR / "_test_maintenance_active_backups"
LOCK_DB = TESTS_DIR / "_test_maintenance_lock.db"
LOCK_BACKUPS = TESTS_DIR / "_test_maintenance_lock_backups"
ROLLBACK_DB = TESTS_DIR / "_test_maintenance_rollback.db"
ROLLBACK_BACKUPS = TESTS_DIR / "_test_maintenance_rollback_backups"
API_DIR = TESTS_DIR / "_test_maintenance_api"
API_DB = API_DIR / "avito_hunter.db"
API_BACKUPS = API_DIR / "backups"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def db_sidecars(path: Path) -> tuple[Path, ...]:
    return (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    )


def remove_db(path: Path) -> None:
    for item in db_sidecars(path):
        item.unlink(missing_ok=True)


def fresh_db(path: Path) -> sqlite3.Connection:
    remove_db(path)
    conn = avito_db.connect(path)
    avito_db.init_db(conn)
    return conn


def fresh_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def seed(conn: sqlite3.Connection, running_scan: bool = False) -> tuple[int, int]:
    first = avito_db.create_search(
        conn, "Первый", "https://www.avito.ru/ufa/test?q=router", 45
    )
    second = avito_db.create_search(
        conn, "Второй", "https://www.avito.ru/all/test?q=router", 60
    )
    now = avito_db.utcnow()
    conn.execute(
        "UPDATE search_queries SET next_run_at = ?, last_run_at = ?, "
        "last_status = 'success', last_error = NULL WHERE id = ?",
        (now, now, first),
    )
    conn.commit()

    announcements = json.loads(FIXTURE.read_text(encoding="utf-8"))["announcements"]
    scan_id = avito_db.start_scan(conn, search_id=first)
    stats = avito_db.import_announcements(
        conn, announcements, scan_id, search_id=first
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=len(announcements),
        new_listings=stats["new_listings"],
        updated_listings=stats["updated_listings"],
        price_changes=stats["price_changes"],
        status_changes=stats["status_changes"],
        errors=stats["errors"],
    )
    avito_db.update_search_run(
        conn, first, status="success", error=None
    )

    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token=TOKEN,
        enabled=True,
        notify_new=True,
    )
    conn.execute(
        "INSERT INTO telegram_outbox("
        "event_type, event_key, payload_json, status, attempts, "
        "created_at, next_attempt_at"
        ") VALUES('new_listing', 'test:1', '{}', 'pending', 0, ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO telegram_delivery_history("
        "outbox_id, attempted_at, status, http_status, error, response_json"
        ") VALUES(1, ?, 'sent', 200, NULL, '{}')",
        (now,),
    )
    avito_db.set_scheduler_state(conn, "current_search_id", "")
    avito_db.set_scheduler_state(conn, "last_check_at", now)
    avito_db.set_scheduler_state(conn, "started_at", now)
    conn.commit()

    if running_scan:
        avito_db.start_scan(conn, search_id=second)
    return first, second


def snapshot(conn: sqlite3.Connection) -> dict:
    return {
        "counts": {
            table: count(conn, table) for table in maintenance.ACCUMULATED_TABLES
        },
        "searches": [
            dict(row)
            for row in conn.execute("SELECT * FROM search_queries ORDER BY id")
        ],
        "settings": {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM app_settings")
        },
        "secret": conn.execute(
            "SELECT value FROM telegram_secrets WHERE key = 'bot_token'"
        ).fetchone()["value"],
        "scheduler_state": count(conn, "scheduler_state"),
    }


def main() -> int:
    for path in (ACTIVE_DB, LOCK_DB, ROLLBACK_DB):
        remove_db(path)
    for path in (ACTIVE_BACKUPS, LOCK_BACKUPS, ROLLBACK_BACKUPS):
        fresh_dir(path)
    if API_DIR.exists():
        shutil.rmtree(API_DIR)
    API_DIR.mkdir(parents=True, exist_ok=True)

    # A — status endpoint and explicit confirmation.
    conn = fresh_db(API_DB)
    seed(conn)
    before = snapshot(conn)
    client = TestClient(web_app.create_app(API_DB, auth_required=False))
    response = client.get("/api/maintenance/status")
    check("A: status 200", response.status_code == 200, response.text)
    status = response.json()
    check("A: can cleanup", status["can_cleanup"] is True, str(status))
    check("A: listings count", status["counts"]["listings"] == 40, str(status["counts"]))
    check("A: searches preserved count", status["preserved"]["search_queries"] == 2)
    response = client.post("/api/maintenance/cleanup", json={})
    check("A: confirmation required", response.status_code == 400, response.text)
    check("A: data unchanged after refusal", count(conn, "listings") == 40)
    conn.close()

    # B — cleanup through the Web API creates a backup and clears data.
    response = client.post(
        "/api/maintenance/cleanup", json={"confirm": True}
    )
    check("B: cleanup 200", response.status_code == 200, response.text)
    result = response.json()
    backup_path = Path(result["backup_path"])
    check("B: backup exists", backup_path.exists(), str(backup_path))
    check(
        "B: backup in backups dir",
        backup_path.parent == API_BACKUPS.resolve(),
        str(backup_path.parent),
    )
    check("B: backup integrity", _integrity(backup_path) == "ok")
    backup_conn = sqlite3.connect(str(backup_path))
    try:
        check(
            "B: backup has pre-cleanup listings",
            count(backup_conn, "listings") == before["counts"]["listings"],
        )
        check(
            "B: backup has pre-cleanup searches",
            count(backup_conn, "search_queries") == 2,
        )
    finally:
        backup_conn.close()
    check("B: deleted listings", result["deleted"]["listings"] == 40, str(result))
    check("B: deleted price history", result["deleted"]["price_history"] == 40)
    check(
        "B: deleted status history",
        result["deleted"]["listing_status_history"] == 40,
    )
    check("B: deleted links", result["deleted"]["listing_searches"] == 40)
    check("B: deleted scans", result["deleted"]["scan_history"] == 1)
    check("B: deleted outbox", result["deleted"]["telegram_outbox"] == 1)
    check(
        "B: deleted delivery history",
        result["deleted"]["telegram_delivery_history"] == 1,
    )
    check("B: total deleted", result["total_deleted"] == 163, str(result["total_deleted"]))
    check("B: integrity ok", result["integrity_check"] == "ok")

    # C — accumulated tables are empty, preserved data is intact.
    conn2 = avito_db.connect(API_DB)
    try:
        for table in maintenance.ACCUMULATED_TABLES:
            check(f"C: {table} empty", count(conn2, table) == 0)
        check("C: searches preserved", count(conn2, "search_queries") == 2)
        check(
            "C: settings preserved",
            count(conn2, "app_settings") >= 10,
            str(count(conn2, "app_settings")),
        )
        check(
            "C: maintenance time recorded",
            bool(avito_db.get_app_setting(conn2, "storage_last_maintenance_at")),
        )
        check("C: token preserved", count(conn2, "telegram_secrets") >= 1)
        check("C: scheduler_state reset", count(conn2, "scheduler_state") == 0)
        check(
            "C: integrity after cleanup",
            conn2.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
        )
        check(
            "C: lock file not deleted",
            API_DB.with_suffix(".lock").exists(),
        )
        check(
            "C: token decrypts",
            avito_db.get_telegram_token(conn2) == TOKEN,
        )
        settings = avito_db.get_telegram_settings(conn2)
        check("C: bot name preserved", settings["bot_name"] == "@TestBot")
        check("C: chat id preserved", settings["chat_id"] == "12345")
        check("C: notifications preserved", settings["notify_new"] is True)

        after_searches = [
            dict(row)
            for row in conn2.execute("SELECT * FROM search_queries ORDER BY id")
        ]
        for before_row, after_row in zip(before["searches"], after_searches):
            check(
                f"C: search {before_row['id']} url preserved",
                after_row["url"] == before_row["url"],
            )
            check(
                f"C: search {before_row['id']} enabled preserved",
                after_row["enabled"] == before_row["enabled"],
            )
            check(
                f"C: search {before_row['id']} interval preserved",
                after_row["interval_minutes"] == before_row["interval_minutes"],
            )
            check(
                f"C: search {before_row['id']} schedule preserved",
                after_row["next_run_at"] == before_row["next_run_at"],
            )
            check(
                f"C: search {before_row['id']} last_run_at reset",
                after_row["last_run_at"] is None,
            )
            check(
                f"C: search {before_row['id']} last_status reset",
                after_row["last_status"] is None,
            )
            check(
                f"C: search {before_row['id']} last_error reset",
                after_row["last_error"] is None,
            )
    finally:
        conn2.close()

    # D — repeated cleanup of an empty database is safe.
    response = client.post(
        "/api/maintenance/cleanup", json={"confirm": True}
    )
    check("D: second cleanup 200", response.status_code == 200, response.text)
    second_result = response.json()
    check(
        "D: all deleted counts zero",
        all(value == 0 for value in second_result["deleted"].values()),
        str(second_result["deleted"]),
    )
    check("D: second integrity ok", second_result["integrity_check"] == "ok")
    check("D: second backup exists", Path(second_result["backup_path"]).exists())
    conn3 = avito_db.connect(API_DB)
    try:
        check("D: searches still preserved", count(conn3, "search_queries") == 2)
        check(
            "D: settings still preserved",
            count(conn3, "app_settings") >= 10,
            str(count(conn3, "app_settings")),
        )
    finally:
        conn3.close()

    # E — refuse while a collector has a running scan.
    active_conn = fresh_db(ACTIVE_DB)
    seed(active_conn, running_scan=True)
    active_before = snapshot(active_conn)
    try:
        maintenance.cleanup_database(ACTIVE_DB, backups_dir=ACTIVE_BACKUPS)
        check("E: active scan refused", False)
    except maintenance.MaintenanceError as exc:
        check("E: active scan refused", exc.code == "active_scan", str(exc))
    check(
        "E: data unchanged",
        snapshot(active_conn)["counts"] == active_before["counts"],
    )
    check("E: no backup on refusal", not any(ACTIVE_BACKUPS.glob("*.db")))
    active_conn.close()

    # F — refuse while the scheduler holds the project lock.
    lock_conn = fresh_db(LOCK_DB)
    seed(lock_conn)
    lock_before = snapshot(lock_conn)
    lock = SchedulerLock(LOCK_DB.with_suffix(".lock"))
    check("F: test lock acquired", lock.acquire())
    try:
        maintenance.cleanup_database(LOCK_DB, backups_dir=LOCK_BACKUPS)
        check("F: scheduler lock refused", False)
    except maintenance.MaintenanceError as exc:
        check(
            "F: scheduler lock refused",
            exc.code == "scheduler_running",
            str(exc),
        )
    finally:
        lock.release()
    check(
        "F: data unchanged",
        snapshot(lock_conn)["counts"] == lock_before["counts"],
    )
    check("F: no backup on refusal", not any(LOCK_BACKUPS.glob("*.db")))
    lock_conn.close()

    # G — rollback when a deletion fails inside the transaction.
    rollback_conn = fresh_db(ROLLBACK_DB)
    seed(rollback_conn)
    rollback_before = snapshot(rollback_conn)
    original_delete = maintenance._delete_table

    def failing_delete(conn, table):
        if table == "price_history":
            raise RuntimeError("simulated failure inside transaction")
        return original_delete(conn, table)

    with patch.object(
        maintenance, "_delete_table", side_effect=failing_delete
    ):
        try:
            maintenance.cleanup_database(
                ROLLBACK_DB, backups_dir=ROLLBACK_BACKUPS
            )
            check("G: transaction failure raised", False)
        except maintenance.MaintenanceError as exc:
            check(
                "G: transaction failure raised",
                exc.code == "cleanup_failed",
                str(exc),
            )
    rollback_after = snapshot(rollback_conn)
    check(
        "G: counts rolled back",
        rollback_after["counts"] == rollback_before["counts"],
        str(rollback_after["counts"]),
    )
    check(
        "G: searches rolled back",
        rollback_after["searches"] == rollback_before["searches"],
    )
    check(
        "G: scheduler state rolled back",
        rollback_after["scheduler_state"] == rollback_before["scheduler_state"],
    )
    check(
        "G: backup created before failed transaction",
        any(ROLLBACK_BACKUPS.glob("*.db")),
    )
    check(
        "G: integrity after rollback",
        rollback_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
    )
    rollback_conn.close()

    # H — API refuses cleanup while the scheduler lock is held.
    lock = SchedulerLock(API_DB.with_suffix(".lock"))
    check("H: API test lock acquired", lock.acquire())
    try:
        response = client.get("/api/maintenance/status")
        check("H: status 200 while locked", response.status_code == 200)
        check(
            "H: status reports scheduler running",
            response.json()["scheduler_running"] is True,
            response.text,
        )
        check(
            "H: status forbids cleanup",
            response.json()["can_cleanup"] is False,
            response.text,
        )
        response = client.post(
            "/api/maintenance/cleanup", json={"confirm": True}
        )
        check("H: API cleanup 409", response.status_code == 409, response.text)
        check(
            "H: API error mentions scheduler",
            "планировщик" in response.text.lower(),
            response.text,
        )
    finally:
        lock.release()

    # H2 — API refuses cleanup while a collector has a running scan.
    conn4 = avito_db.connect(API_DB)
    running_scan_id = avito_db.start_scan(conn4, search_id=1)
    conn4.close()
    response = client.post(
        "/api/maintenance/cleanup", json={"confirm": True}
    )
    check("H2: API active scan 409", response.status_code == 409, response.text)
    check(
        "H2: API error mentions collection",
        "сбор" in response.text.lower(),
        response.text,
    )
    conn4 = avito_db.connect(API_DB)
    avito_db.finish_scan(
        conn4,
        running_scan_id,
        status="failed",
        errors=["test cleanup"],
    )
    conn4.close()

    # I — tests never use the production database.
    production = ROOT / "avito_hunter.db"
    check("I: API DB is not production", API_DB.resolve() != production.resolve())

    # Cleanup.
    for path in (ACTIVE_DB, LOCK_DB, ROLLBACK_DB):
        remove_db(path)
    for path in (ACTIVE_BACKUPS, LOCK_BACKUPS, ROLLBACK_BACKUPS):
        if path.exists():
            shutil.rmtree(path)
    if API_DIR.exists():
        shutil.rmtree(API_DIR)

    failed = [item for item in RESULTS if not item[1]]
    print(f"\nИТОГО: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name, _, details in failed:
            print(" -", name, details)
        return 1
    return 0


def _integrity(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
