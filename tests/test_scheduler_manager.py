#!/usr/bin/env python3
"""Tests A-K for SchedulerManager and managed collector termination."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import scheduler_manager as manager_module  # noqa: E402
from scheduler import CollectorResult  # noqa: E402
from scheduler_manager import (  # noqa: E402
    SchedulerAlreadyRunning,
    SchedulerBusy,
    SchedulerManager,
)

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_manager.db"
STOP_PATH = TESTS_DIR / "_test_manager.stop"
DB2_PATH = TESTS_DIR / "_test_manager_timeout.db"
STOP2_PATH = TESTS_DIR / "_test_manager_timeout.stop"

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


def fresh_db(path: Path):
    remove_db(path)
    conn = avito_db.connect(path)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "manager test", "https://example.test/1", 60
    )
    conn.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        ("2099-01-01T00:00:00+00:00", search_id),
    )
    conn.commit()
    return conn, search_id


def null_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class FakeRunner:
    def __init__(self, block_event=None, entered_event=None):
        self.calls: list[int] = []
        self.block_event = block_event
        self.entered_event = entered_event
        self.terminated = threading.Event()

    def __call__(self, search_id: int, db_path: Path) -> CollectorResult:
        self.calls.append(search_id)
        if self.entered_event is not None:
            self.entered_event.set()
        if self.block_event is not None:
            self.block_event.wait(10)
        return CollectorResult(
            0,
            {
                "id": 1,
                "status": "success",
                "cards_found": 0,
                "new_listings": 0,
                "errors": "[]",
            },
            None,
        )

    def terminate(self) -> None:
        self.terminated.set()
        if self.block_event is not None:
            self.block_event.set()


class FakeProcess:
    def __init__(self):
        self.pid = 1234
        self.killed = False
        self.waited = False

    def poll(self):
        return None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0


def main() -> int:
    for path in (DB_PATH, DB2_PATH):
        remove_db(path)
    for path in (STOP_PATH, STOP2_PATH):
        path.unlink(missing_ok=True)

    conn, search_id = fresh_db(DB_PATH)
    block = threading.Event()
    entered = threading.Event()
    runner = FakeRunner(block, entered)
    manager = SchedulerManager(
        db_path=DB_PATH,
        runner=runner,
        delay_seconds=0,
        poll_seconds=1,
        timeout_seconds=5,
        logger=null_logger("test_manager"),
        stop_file=STOP_PATH,
    )

    # A — start acquires the lock and initializes scheduler_state.
    manager.start()
    check("A: running", manager.is_running)
    check(
        "A: lock held",
        scheduler_module.is_locked(DB_PATH.with_suffix(".lock")),
    )
    state = avito_db.get_scheduler_state(conn)
    check("A: started_at set", bool(state.get("started_at")))
    check("A: current_search_id empty", state.get("current_search_id") == "")
    check("A: status running", manager.status()["running"] is True)

    # B — a second manager cannot acquire the same lock.
    manager2 = SchedulerManager(
        db_path=DB_PATH,
        runner=FakeRunner(),
        delay_seconds=0,
        poll_seconds=1,
        timeout_seconds=5,
        logger=null_logger("test_manager_2"),
        stop_file=STOP_PATH,
    )
    try:
        manager2.start()
        check("B: second manager refused", False)
    except SchedulerAlreadyRunning:
        check("B: second manager refused", True)

    # C/D — wake processes the queue; is_collecting and current_search_id work.
    conn.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        (avito_db.utcnow(), search_id),
    )
    conn.commit()
    manager.wake()
    for _ in range(50):
        if entered.is_set():
            break
        time.sleep(0.1)
    check("C: runner called", runner.calls == [search_id], str(runner.calls))
    check("D: collecting", manager.is_collecting)
    check("D: current search id", manager.current_search_id == search_id)
    try:
        with manager.maintenance_guard():
            pass
        check("D: maintenance guard busy", False)
    except SchedulerBusy:
        check("D: maintenance guard busy", True)
    block.set()
    for _ in range(50):
        if not manager.is_collecting:
            break
        time.sleep(0.1)
    check("D: collecting cleared", not manager.is_collecting)

    # E — maintenance guard works while idle.
    try:
        with manager.maintenance_guard():
            check("E: idle maintenance guard", True)
    except SchedulerBusy:
        check("E: idle maintenance guard", False)

    # F — stop releases the lock, removes the stop file and updates state.
    check("F: stop returned", manager.stop(timeout=5))
    check("F: not running", not manager.is_running)
    check(
        "F: lock released",
        not scheduler_module.is_locked(DB_PATH.with_suffix(".lock")),
    )
    check("F: stop file removed", not STOP_PATH.exists())
    state = avito_db.get_scheduler_state(conn)
    check("F: stopped_at set", bool(state.get("stopped_at")))
    check("F: current_search_id cleared", state.get("current_search_id") == "")
    check(
        "F: no scheduler thread",
        all(t.name != "avito-scheduler" for t in threading.enumerate()),
    )

    # G — restart after stop works.
    manager.start()
    check("G: restarted", manager.is_running)
    manager.stop(timeout=5)
    check("G: stopped again", not manager.is_running)

    # H — timeout terminates the managed collector runner.
    conn2, search2 = fresh_db(DB2_PATH)
    block2 = threading.Event()
    entered2 = threading.Event()
    runner2 = FakeRunner(block2, entered2)
    manager3 = SchedulerManager(
        db_path=DB2_PATH,
        runner=runner2,
        delay_seconds=0,
        poll_seconds=1,
        timeout_seconds=5,
        logger=null_logger("test_manager_3"),
        stop_file=STOP2_PATH,
    )
    manager3.start()
    conn2.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        (avito_db.utcnow(), search2),
    )
    conn2.commit()
    manager3.wake()
    for _ in range(50):
        if entered2.is_set():
            break
        time.sleep(0.1)
    check("H: collecting before timeout", manager3.is_collecting)
    check("H: stop with timeout", manager3.stop(timeout=0.1))
    check("H: terminate called", runner2.terminated.is_set())
    check("H: not running after timeout", not manager3.is_running)
    check(
        "H: lock released after timeout",
        not scheduler_module.is_locked(DB2_PATH.with_suffix(".lock")),
    )

    # I — process-tree termination uses taskkill /T /F on Windows.
    fake_process = FakeProcess()
    if os.name == "nt":
        with patch.object(scheduler_module.subprocess, "run") as run_mock:
            scheduler_module.terminate_process_tree(fake_process)
            check("I: taskkill called", run_mock.called)
            args = run_mock.call_args.args[0]
            check("I: taskkill tree", "/T" in args and "/F" in args, str(args))
            check("I: process kill fallback", fake_process.killed)
    else:
        with patch.object(
            scheduler_module.os, "killpg"
        ) as killpg_mock, patch.object(
            scheduler_module.os, "getpgid", return_value=1234
        ):
            scheduler_module.terminate_process_tree(fake_process)
            check("I: killpg called", killpg_mock.called)

    # J — CollectorRunner.terminate delegates to process-tree termination.
    collector_runner = scheduler_module.CollectorRunner(timeout_seconds=1)
    collector_runner._process = fake_process
    with patch.object(
        scheduler_module, "terminate_process_tree"
    ) as terminate_mock:
        collector_runner.terminate()
        check("J: terminate called", terminate_mock.called)
        check(
            "J: terminate got process",
            terminate_mock.call_args.args[0] is fake_process,
        )

    # K — status exposes the expected fields.
    status = manager.status()
    for key in (
        "running",
        "collecting",
        "current_search_id",
        "thread_alive",
        "lock_held",
        "lock_path",
    ):
        check(f"K: status has {key}", key in status)

    # L — real process-tree termination (dummy process, no Avito/Telegram).
    popen_kwargs = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    dummy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **popen_kwargs,
    )
    scheduler_module.terminate_process_tree(dummy)
    try:
        dummy.wait(timeout=10)
        check("L: real process tree terminated", True)
    except subprocess.TimeoutExpired:
        dummy.kill()
        dummy.wait()
        check("L: real process tree terminated", False)

    conn.close()
    conn2.close()
    for path in (DB_PATH, DB2_PATH):
        remove_db(path)
    for path in (STOP_PATH, STOP2_PATH):
        path.unlink(missing_ok=True)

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
