#!/usr/bin/env python3
"""Tests A-L for the Avito Hunter scheduler."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
from scheduler import CollectorResult, Scheduler, SchedulerLock  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_scheduler.db"
LOCK_DB = Path(__file__).parent / "_test_scheduler_lock.db"
LOG_PATH = Path(__file__).parent / "_test_scheduler.log"
STOP_PATH = Path(__file__).parent / "_test_scheduler.stop"
FIXTURE = Path(__file__).parent / "fixtures" / "listings_40.json"
scheduler_module.DEFAULT_STOP_FILE = STOP_PATH


def subprocess_env() -> dict[str, str]:
    """Force UTF-8 in the child so the test does not depend on the locale."""
    return {**os.environ, "PYTHONIOENCODING": "utf-8"}

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def null_logger() -> logging.Logger:
    logger = logging.getLogger("test_scheduler")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def fresh_db(path: Path = DB_PATH):
    if path.exists():
        path.unlink()
    conn = avito_db.connect(path)
    avito_db.init_db(conn)
    return conn


def count(conn, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def scan_row(status="success", cards=40, new=0, errors="[]"):
    return {
        "status": status,
        "cards_found": cards,
        "new_listings": new,
        "errors": errors,
    }


def create_due_search(
    conn,
    name: str,
    interval: int = 45,
    next_run_at: str = "2026-01-01T00:00:00+00:00",
    enabled: bool = True,
) -> int:
    search_id = avito_db.create_search(
        conn,
        name=name,
        url=f"https://example.test/{name}",
        interval_minutes=interval,
        enabled=enabled,
    )
    conn.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        (next_run_at, search_id),
    )
    conn.commit()
    return search_id


def set_next_run(conn, search_id: int, value: str) -> None:
    conn.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        (value, search_id),
    )
    conn.commit()


def park_all(conn) -> None:
    conn.execute(
        "UPDATE search_queries SET next_run_at = '2099-01-01T00:00:00+00:00'"
    )
    conn.commit()


class FakeRunner:
    def __init__(self, results=None, on_run=None):
        self.calls: list[int] = []
        self.results = list(results or [])
        self.on_run = on_run

    def __call__(self, search_id: int, db_path: Path) -> CollectorResult:
        self.calls.append(search_id)
        if self.on_run:
            self.on_run(search_id)
        if self.results:
            return self.results.pop(0)
        return CollectorResult(0, scan_row(), None)


def main() -> int:
    if STOP_PATH.exists():
        STOP_PATH.unlink()
    conn = fresh_db()
    logger = null_logger()

    # A — disabled searches are not run.
    park_all(conn)
    disabled_id = create_due_search(conn, "disabled", enabled=False)
    runner = FakeRunner()
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("A: disabled not called", runner.calls == [])
    check("A: no results", results == [])
    check(
        "A: disabled last_run_at unchanged",
        avito_db.get_search(conn, disabled_id)["last_run_at"] is None,
    )

    # B — future searches are not run.
    park_all(conn)
    future_id = create_due_search(
        conn, "future", next_run_at="2099-01-01T00:00:00+00:00"
    )
    runner = FakeRunner()
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("B: future not called", runner.calls == [])
    check("B: no results", results == [])
    check(
        "B: future last_run_at unchanged",
        avito_db.get_search(conn, future_id)["last_run_at"] is None,
    )

    # C — overdue search runs.
    park_all(conn)
    overdue_id = create_due_search(conn, "overdue")
    runner = FakeRunner([CollectorResult(0, scan_row(cards=40, new=3), None)])
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("C: overdue called", runner.calls == [overdue_id])
    check("C: success result", results and results[0].status == "success")
    row = avito_db.get_search(conn, overdue_id)
    check("C: last_run_at set", row["last_run_at"] is not None)
    check("C: next_run_at set", row["next_run_at"] is not None)
    check("C: cards/new logged", results[0].cards_found == 40 and results[0].new_listings == 3)

    # D — two overdue searches run sequentially, oldest first.
    park_all(conn)
    first_id = create_due_search(
        conn, "first", next_run_at="2026-01-01T00:00:00+00:00"
    )
    second_id = create_due_search(
        conn, "second", next_run_at="2026-01-02T00:00:00+00:00"
    )
    runner = FakeRunner(
        [
            CollectorResult(0, scan_row(), None),
            CollectorResult(0, scan_row(), None),
        ]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("D: both called", runner.calls == [first_id, second_id], str(runner.calls))
    check("D: two results", len(results) == 2)

    # E — error of one search does not block the next.
    park_all(conn)
    error_id = create_due_search(
        conn, "error", next_run_at="2026-01-01T00:00:00+00:00"
    )
    next_id = create_due_search(
        conn, "next", next_run_at="2026-01-02T00:00:00+00:00"
    )
    runner = FakeRunner(
        [
            CollectorResult(2, scan_row("failed", 0, 0, "blocked"), "blocked"),
            CollectorResult(0, scan_row(), None),
        ]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("E: both called", runner.calls == [error_id, next_id], str(runner.calls))
    error_row = avito_db.get_search(conn, error_id)
    next_row = avito_db.get_search(conn, next_id)
    check("E: first error", error_row["last_status"] == "error")
    check("E: error text", error_row["last_error"] == "blocked")
    check("E: second success", next_row["last_status"] == "success")

    # F — success next_run_at = finish + interval.
    park_all(conn)
    success_id = create_due_search(conn, "success_interval", interval=45)
    runner = FakeRunner([CollectorResult(0, scan_row(), None)])
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, success_id)
    last = datetime.fromisoformat(row["last_run_at"])
    nxt = datetime.fromisoformat(row["next_run_at"])
    check("F: next_run_at = +45m", nxt - last == timedelta(minutes=45), str(nxt - last))

    # G — error next_run_at = finish + interval.
    park_all(conn)
    error_interval_id = create_due_search(conn, "error_interval", interval=30)
    runner = FakeRunner(
        [CollectorResult(2, scan_row("failed", 0, 0, "boom"), "boom")]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, error_interval_id)
    last = datetime.fromisoformat(row["last_run_at"])
    nxt = datetime.fromisoformat(row["next_run_at"])
    check("G: error status", row["last_status"] == "error")
    check("G: error text", row["last_error"] == "boom")
    check("G: next_run_at = +30m", nxt - last == timedelta(minutes=30), str(nxt - last))

    # H — second scheduler instance cannot acquire the lock.
    lock_conn = fresh_db(LOCK_DB)
    lock_conn.close()
    lock = SchedulerLock(LOCK_DB.with_suffix(".lock"))
    check("H: first lock acquired", lock.acquire())
    try:
        command = [
            sys.executable,
            str(ROOT / "scheduler.py"),
            "--once",
            "--db",
            str(LOCK_DB),
            "--delay-seconds",
            "0",
            "--log-file",
            str(LOG_PATH),
        ]
        blocked = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=subprocess_env(),
            timeout=30,
        )
        check("H: second instance exit 2", blocked.returncode == 2, str(blocked.returncode))
        check(
            "H: clear lock message",
            "уже запущен" in (blocked.stdout + blocked.stderr).lower(),
            blocked.stdout + blocked.stderr,
        )
    finally:
        lock.release()
    free_run = subprocess.run(
        command,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=subprocess_env(),
        timeout=30,
    )
    check("H: lock released", free_run.returncode == 0, str(free_run.returncode))

    # I — dry-run does not change DB and does not call the runner.
    park_all(conn)
    dry_id = create_due_search(conn, "dry")
    before_last = avito_db.get_search(conn, dry_id)["last_run_at"]
    before_scans = count(conn, "scan_history")
    runner = FakeRunner()
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(dry_run=True)
    check("I: dry-run no runner", runner.calls == [])
    check("I: dry-run result", results and results[0].status == "dry_run")
    check(
        "I: dry-run last_run_at unchanged",
        avito_db.get_search(conn, dry_id)["last_run_at"] == before_last,
    )
    check("I: dry-run scan_history unchanged", count(conn, "scan_history") == before_scans)

    # J — once processes the queue and returns.
    park_all(conn)
    once1 = create_due_search(conn, "once1", next_run_at="2026-01-01T00:00:00+00:00")
    once2 = create_due_search(conn, "once2", next_run_at="2026-01-02T00:00:00+00:00")
    runner = FakeRunner(
        [
            CollectorResult(0, scan_row(), None),
            CollectorResult(0, scan_row(), None),
        ]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("J: once processed both", runner.calls == [once1, once2], str(runner.calls))
    check("J: once returned", len(results) == 2)

    # K — disabling a search while waiting prevents its run.
    park_all(conn)
    wait1 = create_due_search(conn, "wait1", next_run_at="2026-01-01T00:00:00+00:00")
    wait2 = create_due_search(conn, "wait2", next_run_at="2026-01-02T00:00:00+00:00")

    def disable_second(search_id: int) -> None:
        if search_id == wait1:
            other = avito_db.connect(DB_PATH)
            avito_db.set_search_enabled(other, wait2, False)
            other.close()

    runner = FakeRunner([CollectorResult(0, scan_row(), None)], on_run=disable_second)
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    results = scheduler.run_due(once=True)
    check("K: only first called", runner.calls == [wait1], str(runner.calls))
    check("K: second disabled", avito_db.get_search(conn, wait2)["enabled"] == 0)
    check("K: second not run", avito_db.get_search(conn, wait2)["last_run_at"] is None)

    # L — repeated scheduler runs do not duplicate price/status history.
    park_all(conn)
    repeat_id = create_due_search(conn, "repeat", interval=1)
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["announcements"]

    def import_runner(search_id: int, db_path: Path) -> CollectorResult:
        c = avito_db.connect(db_path)
        scan_id = avito_db.start_scan(c, search_id=search_id)
        stats = avito_db.import_announcements(
            c, fixture, scan_id, search_id=search_id
        )
        avito_db.finish_scan(
            c,
            scan_id,
            status="success",
            cards_found=len(fixture),
            new_listings=stats["new_listings"],
            updated_listings=stats["updated_listings"],
            price_changes=stats["price_changes"],
            status_changes=stats["status_changes"],
            errors=stats["errors"],
        )
        row = c.execute(
            "SELECT * FROM scan_history WHERE id = ?", (scan_id,)
        ).fetchone()
        c.close()
        return CollectorResult(0, row, None)

    scheduler = Scheduler(DB_PATH, runner=import_runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    before_prices = count(conn, "price_history")
    before_status = count(conn, "listing_status_history")
    before_links = count(conn, "listing_searches")
    before_scans = count(conn, "scan_history")
    set_next_run(conn, repeat_id, "2026-01-01T00:00:00+00:00")
    scheduler.run_due(once=True)
    check("L: price history unchanged", count(conn, "price_history") == before_prices)
    check("L: status history unchanged", count(conn, "listing_status_history") == before_status)
    check("L: links unchanged", count(conn, "listing_searches") == before_links)
    check("L: one new scan row", count(conn, "scan_history") == before_scans + 1)

    conn.close()
    for path in (
        DB_PATH,
        LOCK_DB,
        LOG_PATH,
        STOP_PATH,
        LOCK_DB.with_suffix(".lock"),
    ):
        if path.exists():
            path.unlink()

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
