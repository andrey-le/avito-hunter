#!/usr/bin/env python3
"""Tests A–E for recovery of abandoned ``running`` scans.

All tests use temporary databases.  The production database is never touched.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def setup():
    directory = temp_dir("stale_scan_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    return conn, db_path


def insert_running(conn, search_id, minutes_ago):
    started = (
        datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    ).isoformat(timespec="seconds")
    with conn:
        cursor = conn.execute(
            "INSERT INTO scan_history(started_at, status, search_id) "
            "VALUES(?, 'running', ?)",
            (started, search_id),
        )
    return int(cursor.lastrowid)


def row(conn, scan_id):
    return conn.execute(
        "SELECT * FROM scan_history WHERE id = ?", (scan_id,)
    ).fetchone()


# ----------------------------------------------------------------------
# A — old running scans are failed, recent ones are kept
# ----------------------------------------------------------------------
def test_a_recovery() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        old_id = insert_running(conn, search_id, 30)
        recent_id = insert_running(conn, search_id, 1)
        updated = avito_db.recover_stale_scans(conn, older_than_minutes=10)
        check("A: one updated", updated == 1, str(updated))
        old = row(conn, old_id)
        check("A: old failed", old["status"] == "failed", str(dict(old)))
        check("A: old finished", old["finished_at"] is not None, str(dict(old)))
        check(
            "A: old error",
            "stale running scan" in (old["errors"] or ""),
            str(dict(old)),
        )
        recent = row(conn, recent_id)
        check(
            "A: recent untouched",
            recent["status"] == "running" and recent["finished_at"] is None,
            str(dict(recent)),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# B — delete_search works after recovery
# ----------------------------------------------------------------------
def test_b_delete() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        insert_running(conn, search_id, 30)
        try:
            avito_db.delete_search(conn, search_id)
            check("B: blocked before recovery", False)
        except RuntimeError:
            check("B: blocked before recovery", True)
        avito_db.recover_stale_scans(conn, older_than_minutes=10)
        deleted = avito_db.delete_search(conn, search_id)
        check("B: deleted after recovery", deleted is True)
        check("B: search gone", avito_db.get_search(conn, search_id) is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# C — maintenance no longer sees a running scan
# ----------------------------------------------------------------------
def test_c_maintenance() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        insert_running(conn, search_id, 30)
        check("C: running before", maintenance._running_scans(conn) == 1)
        avito_db.recover_stale_scans(conn, older_than_minutes=10)
        check("C: running after", maintenance._running_scans(conn) == 0)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# D — idempotent
# ----------------------------------------------------------------------
def test_d_idempotent() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        insert_running(conn, search_id, 30)
        first = avito_db.recover_stale_scans(conn, older_than_minutes=10)
        second = avito_db.recover_stale_scans(conn, older_than_minutes=10)
        check("D: first updates", first == 1, str(first))
        check("D: second no-op", second == 0, str(second))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — init_db does not touch running scans
# ----------------------------------------------------------------------
def test_e_init_db() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        scan_id = insert_running(conn, search_id, 30)
        avito_db.init_db(conn)
        check(
            "E: init_db keeps running",
            row(conn, scan_id)["status"] == "running",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — cutoff covers a full manual collection
# ----------------------------------------------------------------------
def test_f_manual_budget() -> None:
    conn, _ = setup()
    try:
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60
        )
        minutes = avito_db.stale_scan_minutes(180, 600)
        check("F: derived cutoff", minutes == 18, str(minutes))
        recent_id = insert_running(conn, search_id, 11)
        old_id = insert_running(conn, search_id, 20)
        updated = avito_db.recover_stale_scans(
            conn, older_than_minutes=minutes
        )
        check("F: one updated", updated == 1, str(updated))
        check(
            "F: 11-minute scan kept",
            row(conn, recent_id)["status"] == "running",
            str(dict(row(conn, recent_id))),
        )
        check(
            "F: 20-minute scan failed",
            row(conn, old_id)["status"] == "failed",
            str(dict(row(conn, old_id))),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — the active search is never marked failed
# ----------------------------------------------------------------------
def test_g_active_search() -> None:
    conn, _ = setup()
    try:
        active_id = avito_db.create_search(
            conn, "Active", "https://example.test/1", 60
        )
        other_id = avito_db.create_search(
            conn, "Other", "https://example.test/2", 60
        )
        active_scan = insert_running(conn, active_id, 30)
        other_scan = insert_running(conn, other_id, 30)
        avito_db.set_scheduler_state(
            conn, "current_search_id", str(active_id)
        )
        updated = avito_db.recover_stale_scans(
            conn, older_than_minutes=10
        )
        check("G: one updated", updated == 1, str(updated))
        check(
            "G: active scan kept",
            row(conn, active_scan)["status"] == "running",
            str(dict(row(conn, active_scan))),
        )
        check(
            "G: other scan failed",
            row(conn, other_scan)["status"] == "failed",
            str(dict(row(conn, other_scan))),
        )
    finally:
        conn.close()


def main() -> int:
    test_a_recovery()
    test_b_delete()
    test_c_maintenance()
    test_d_idempotent()
    test_e_init_db()
    test_f_manual_budget()
    test_g_active_search()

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
