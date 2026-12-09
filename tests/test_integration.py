#!/usr/bin/env python3
"""Integration audit tests for Web UI + scheduler + SQLite."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import web_app  # noqa: E402
from scheduler import CollectorResult, Scheduler  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_integration.db"
STOP_PATH = Path(__file__).parent / "_test_integration.stop"
LOG_PATH = Path(__file__).parent / "_test_integration.log"
LOCK_PATH = DB_PATH.with_suffix(".lock")

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def null_logger() -> logging.Logger:
    logger = logging.getLogger("test_integration")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def scan_row(status="success", cards=1, new=0, errors="[]"):
    return {
        "status": status,
        "cards_found": cards,
        "new_listings": new,
        "errors": errors,
    }


class FakeRunner:
    def __init__(self, on_run=None, result=None, raise_exc=False):
        self.calls: list[int] = []
        self.on_run = on_run
        self.result = result or CollectorResult(0, scan_row(), None)
        self.raise_exc = raise_exc

    def __call__(self, search_id: int, db_path: Path) -> CollectorResult:
        self.calls.append(search_id)
        if self.on_run:
            self.on_run(search_id)
        if self.raise_exc:
            raise RuntimeError("simulated runner crash")
        return self.result


def create_search(conn, name: str, next_run_at: str = "2099-01-01T00:00:00+00:00") -> int:
    search_id = avito_db.create_search(
        conn, name, f"https://example.test/{name}", 60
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


def fresh_db() -> tuple[int, int]:
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    first = create_search(conn, "first")
    second = create_search(conn, "second")
    conn.close()
    return first, second


def main() -> int:
    if STOP_PATH.exists():
        STOP_PATH.unlink()
    if LOG_PATH.exists():
        LOG_PATH.unlink()
    web_app.STOP_FILE = STOP_PATH
    scheduler_module.DEFAULT_STOP_FILE = STOP_PATH
    first, second = fresh_db()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # 1-3: double run, different searches, deduplication.
    with patch.object(web_app, "scheduler_is_running", return_value=True), patch.object(
        web_app, "start_scheduler_process"
    ) as start_mock:
        r1 = client.post(f"/api/searches/{first}/run")
        check("1: first run queued", r1.status_code == 202 and r1.json()["status"] == "queued", r1.text)
        conn = avito_db.connect(DB_PATH)
        queued_at = avito_db.get_search(conn, first)["next_run_at"]
        conn.close()
        r2 = client.post(f"/api/searches/{first}/run")
        check(
            "1: second run already queued",
            r2.status_code == 202 and r2.json()["status"] == "already_queued",
            r2.text,
        )
        conn = avito_db.connect(DB_PATH)
        check(
            "3: queue timestamp unchanged",
            avito_db.get_search(conn, first)["next_run_at"] == queued_at,
        )
        conn.close()
        r3 = client.post(f"/api/searches/{second}/run")
        check(
            "2: different search queued",
            r3.status_code == 202 and r3.json()["status"] == "queued",
            r3.text,
        )
        check("1-3: no scheduler process started", not start_mock.called)

    # 4: already running search is rejected.
    conn = avito_db.connect(DB_PATH)
    avito_db.set_scheduler_state(conn, "current_search_id", str(first))
    conn.close()
    with patch.object(web_app, "scheduler_is_running", return_value=True):
        r = client.post(f"/api/searches/{first}/run")
        check("4: running search rejected", r.status_code == 409, r.text)
    conn = avito_db.connect(DB_PATH)
    avito_db.set_scheduler_state(conn, "current_search_id", "")
    conn.close()

    # 5: manual + planned run does not duplicate.
    conn = avito_db.connect(DB_PATH)
    set_next_run(conn, first, avito_db.utcnow())
    set_next_run(conn, second, "2099-01-01T00:00:00+00:00")
    conn.close()
    runner = FakeRunner()
    scheduler = Scheduler(
        DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        logger=null_logger(),
        stop_file=STOP_PATH,
    )
    scheduler.run_due(once=True)
    check("5: manual run executed once", runner.calls == [first], str(runner.calls))
    conn = avito_db.connect(DB_PATH)
    check(
        "5: next_run_at moved to future",
        avito_db.get_search(conn, first)["next_run_at"] > avito_db.utcnow(),
    )
    conn.close()
    scheduler.run_due(once=True)
    check("5: no immediate duplicate", runner.calls == [first], str(runner.calls))

    # 6: FastAPI restart while scheduler is running.
    with patch.object(web_app, "scheduler_is_running", return_value=True):
        client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
        status1 = client.get("/api/scheduler/status").json()
        status2 = client2.get("/api/scheduler/status").json()
        check("6: both apps see running", status1["running"] and status2["running"])
        r = client2.post("/api/scheduler/start")
        check("6: second start rejected", r.status_code == 409, r.text)

    # 7: stop during wait.
    STOP_PATH.write_text("stop", encoding="utf-8")
    runner = FakeRunner()
    scheduler = Scheduler(
        DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        logger=null_logger(),
        stop_file=STOP_PATH,
    )
    scheduler.run_forever()
    check("7: stop during wait no run", runner.calls == [])
    STOP_PATH.unlink(missing_ok=True)

    # 8: stop during collection.
    def request_stop(search_id: int) -> None:
        STOP_PATH.write_text("stop", encoding="utf-8")

    runner = FakeRunner(on_run=request_stop)
    scheduler = Scheduler(
        DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        logger=null_logger(),
        stop_file=STOP_PATH,
    )
    conn = avito_db.connect(DB_PATH)
    set_next_run(conn, first, avito_db.utcnow())
    conn.close()
    scheduler.run_forever()
    check("8: current collection finished", runner.calls == [first], str(runner.calls))
    STOP_PATH.unlink(missing_ok=True)

    # 9: stale stop file is removed by a new scheduler start.
    conn = avito_db.connect(DB_PATH)
    set_next_run(conn, first, "2099-01-01T00:00:00+00:00")
    set_next_run(conn, second, "2099-01-01T00:00:00+00:00")
    conn.close()
    STOP_PATH.write_text("stale", encoding="utf-8")
    command = [
        sys.executable,
        str(ROOT / "scheduler.py"),
        "--once",
        "--db",
        str(DB_PATH),
        "--stop-file",
        str(STOP_PATH),
        "--log-file",
        str(LOG_PATH),
    ]
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    check("9: stale stop run exit 0", result.returncode == 0, result.stderr)
    check("9: stale stop removed", not STOP_PATH.exists())

    # 10: lock is released after a process exits without explicit release.
    child_code = (
        "import scheduler; "
        f"lock=scheduler.SchedulerLock(r'{LOCK_PATH}'); "
        "assert lock.acquire(); print('locked')"
    )
    child = subprocess.run(
        [sys.executable, "-c", child_code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    check("10: child acquired lock", child.returncode == 0, child.stderr)
    check("10: lock released after exit", not scheduler_module.is_locked(LOCK_PATH))

    # 11: simultaneous start requests create one scheduler.
    state = {"running": False}

    def fake_running(db_path):
        return state["running"]

    def fake_start(db_path, once=False):
        state["running"] = True
        return None

    with patch.object(web_app, "scheduler_is_running", side_effect=fake_running), patch.object(
        web_app, "start_scheduler_process", side_effect=fake_start
    ) as start_mock:
        client_a = TestClient(web_app.create_app(DB_PATH, auth_required=False))
        client_b = TestClient(web_app.create_app(DB_PATH, auth_required=False))
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(client_a.post, "/api/scheduler/start"),
                pool.submit(client_b.post, "/api/scheduler/start"),
            ]
            codes = sorted(future.result().status_code for future in futures)
        check("11: one start, one conflict", codes == [202, 409], str(codes))
        check("11: one process started", start_mock.call_count == 1)

    # 12: scheduler_state recovery.
    conn = avito_db.connect(DB_PATH)
    avito_db.set_scheduler_state(conn, "started_at", "2026-01-01T00:00:00+00:00")
    avito_db.set_scheduler_state(conn, "stopped_at", None)
    avito_db.set_scheduler_state(conn, "current_search_id", str(first))
    conn.close()
    with patch.object(web_app, "scheduler_is_running", return_value=False):
        status = client.get("/api/scheduler/status").json()
        check("12: stale current hidden", status["current_search"] is None)
        check("12: unknown state", status["state_status"] == "unknown", status["state_status"])
    conn = avito_db.connect(DB_PATH)
    avito_db.set_scheduler_state(conn, "stopped_at", "2026-01-02T00:00:00+00:00")
    conn.close()
    with patch.object(web_app, "scheduler_is_running", return_value=False):
        status = client.get("/api/scheduler/status").json()
        check("12: stopped state", status["state_status"] == "stopped", status["state_status"])

    # 13: stale current_search_id is cleared by scheduler start.
    conn = avito_db.connect(DB_PATH)
    avito_db.set_scheduler_state(conn, "current_search_id", str(first))
    set_next_run(conn, first, "2099-01-01T00:00:00+00:00")
    set_next_run(conn, second, "2099-01-01T00:00:00+00:00")
    conn.close()
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    check("13: scheduler start exit 0", result.returncode == 0, result.stderr)
    conn = avito_db.connect(DB_PATH)
    state = avito_db.get_scheduler_state(conn)
    check("13: current_search_id cleared", state.get("current_search_id") == "")
    check("13: stopped_at set", bool(state.get("stopped_at")))
    conn.close()

    # 14: concurrent SQLite read/write.
    errors: list[str] = []

    def writer():
        try:
            conn = avito_db.connect(DB_PATH)
            for index in range(20):
                avito_db.set_app_setting(conn, f"audit_{index}", str(index))
            conn.close()
        except Exception as exc:
            errors.append(f"writer: {exc}")

    def reader():
        try:
            conn = avito_db.connect(DB_PATH)
            for _ in range(20):
                avito_db.list_listings(conn, page_size=5)
            conn.close()
        except Exception as exc:
            errors.append(f"reader: {exc}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        pool.submit(writer)
        pool.submit(reader)
    check("14: concurrent read/write", not errors, str(errors))

    # 15: restart after stop.
    STOP_PATH.write_text("stop", encoding="utf-8")
    result1 = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    result2 = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    check("15: first restart exit 0", result1.returncode == 0, result1.stderr)
    check("15: second restart exit 0", result2.returncode == 0, result2.stderr)
    check("15: stop file removed", not STOP_PATH.exists())

    # 16: runner crash does not leave current_search_id stuck.
    conn = avito_db.connect(DB_PATH)
    set_next_run(conn, first, avito_db.utcnow())
    conn.close()
    runner = FakeRunner(raise_exc=True)
    scheduler = Scheduler(
        DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        logger=null_logger(),
        stop_file=STOP_PATH,
    )
    scheduler.run_due(once=True)
    conn = avito_db.connect(DB_PATH)
    check(
        "16: crash clears current_search_id",
        avito_db.get_scheduler_state(conn).get("current_search_id") == "",
    )
    check(
        "16: crash marks search error",
        avito_db.get_search(conn, first)["last_status"] == "error",
    )
    conn.close()

    # 17: a task added during a one-off run is not lost.
    conn = avito_db.connect(DB_PATH)
    set_next_run(conn, first, avito_db.utcnow())
    set_next_run(conn, second, "2099-01-01T00:00:00+00:00")
    conn.close()

    def add_second(search_id: int) -> None:
        if search_id == first:
            other = avito_db.connect(DB_PATH)
            set_next_run(other, second, avito_db.utcnow())
            other.close()

    runner = FakeRunner(on_run=add_second)
    scheduler = Scheduler(
        DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        logger=null_logger(),
        stop_file=STOP_PATH,
    )
    scheduler.run_due(once=True)
    check("17: added task processed", runner.calls == [first, second], str(runner.calls))

    # 18: repeated stop request is idempotent.
    with patch.object(web_app, "scheduler_is_running", return_value=True):
        STOP_PATH.unlink(missing_ok=True)
        r1 = client.post("/api/scheduler/stop")
        r2 = client.post("/api/scheduler/stop")
        check("18: first stop 202", r1.status_code == 202, r1.text)
        check(
            "18: second stop idempotent",
            r2.status_code == 202 and r2.json()["status"] == "stop_already_requested",
            r2.text,
        )
        STOP_PATH.unlink(missing_ok=True)

    for path in (DB_PATH, STOP_PATH, LOG_PATH, LOCK_PATH):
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
