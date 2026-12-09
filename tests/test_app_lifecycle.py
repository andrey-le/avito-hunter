#!/usr/bin/env python3
"""Tests A-P for the integrated FastAPI + Scheduler lifecycle."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import scheduler_manager as manager_module  # noqa: E402
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402
from scheduler import CollectorResult  # noqa: E402
from scheduler_manager import (  # noqa: E402
    SchedulerAlreadyRunning,
    SchedulerManager,
)

TESTS_DIR = Path(__file__).parent
APP_DIR = TESTS_DIR / "_test_app_lifecycle"
DB_PATH = APP_DIR / "avito_hunter.db"
STOP_PATH = APP_DIR / "scheduler.stop"
WEB_ONLY_DIR = TESTS_DIR / "_test_app_web_only"
WEB_ONLY_DB = WEB_ONLY_DIR / "avito_hunter.db"
FIXTURE = TESTS_DIR / "fixtures" / "listings_40.json"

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
    path.parent.mkdir(parents=True, exist_ok=True)
    remove_db(path)
    conn = avito_db.connect(path)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "lifecycle test", "https://example.test/1", 60
    )
    conn.execute(
        "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
        ("2099-01-01T00:00:00+00:00", search_id),
    )
    announcements = json.loads(FIXTURE.read_text(encoding="utf-8"))["announcements"]
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    stats = avito_db.import_announcements(
        conn, announcements, scan_id, search_id=search_id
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


def wait_until(predicate, timeout=5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)
    if WEB_ONLY_DIR.exists():
        shutil.rmtree(WEB_ONLY_DIR)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    WEB_ONLY_DIR.mkdir(parents=True, exist_ok=True)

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
        logger=null_logger("test_app_lifecycle"),
        stop_file=STOP_PATH,
    )
    app = web_app.create_app(DB_PATH, scheduler_manager=manager, auth_required=False)

    init_calls: list[int] = []
    original_init = avito_db.init_db

    def counting_init(connection):
        init_calls.append(1)
        return original_init(connection)

    with patch.object(avito_db, "init_db", side_effect=counting_init), patch.object(
        web_app, "start_scheduler_process"
    ) as start_mock:
        with TestClient(app) as client:
            # A — lifespan starts the scheduler thread.
            check("A: manager running", manager.is_running)
            response = client.get("/api/scheduler/status")
            check("A: status 200", response.status_code == 200, response.text)
            check("A: status running", response.json()["running"] is True)
            check("A: status collecting false", response.json()["collecting"] is False)

            # B — web UI is responsive.
            check("B: dashboard 200", client.get("/").status_code == 200)
            check("B: stats 200", client.get("/api/stats").status_code == 200)

            # C — manual run enqueues and wakes the scheduler; no --once process.
            response = client.post(f"/api/searches/{search_id}/run")
            check("C: run 202", response.status_code == 202, response.text)
            check(
                "C: run status",
                response.json()["status"] in ("queued", "started"),
                response.text,
            )
            check("C: runner called", wait_until(lambda: bool(runner.calls)))
            check("C: runner got search", runner.calls == [search_id], str(runner.calls))
            check("C: no --once subprocess", start_mock.call_count == 0)

            # D — web UI remains responsive while the fake collector runs.
            check("D: collecting", manager.is_collecting)
            check("D: stats during collection", client.get("/api/stats").status_code == 200)
            check("D: status during collection", client.get("/api/scheduler/status").json()["collecting"] is True)

            # E — maintenance refuses while collecting.
            response = client.get("/api/maintenance/status")
            check("E: maintenance status 200", response.status_code == 200)
            check("E: maintenance can_cleanup false", response.json()["can_cleanup"] is False)
            check("E: maintenance collecting true", response.json()["collecting"] is True)
            response = client.post(
                "/api/maintenance/cleanup", json={"confirm": True}
            )
            check("E: cleanup 409 while collecting", response.status_code == 409, response.text)

            block.set()
            check("E: collection finished", wait_until(lambda: not manager.is_collecting))

            # F — maintenance works while the scheduler is idle.
            response = client.get("/api/maintenance/status")
            check("F: maintenance can_cleanup true", response.json()["can_cleanup"] is True)
            response = client.post(
                "/api/maintenance/cleanup", json={"confirm": True}
            )
            check("F: cleanup 200", response.status_code == 200, response.text)
            cleanup = response.json()
            check("F: cleanup deleted data", cleanup["total_deleted"] > 0, str(cleanup))
            check("F: cleanup integrity", cleanup["integrity_check"] == "ok")
            check("F: cleanup backup exists", Path(cleanup["backup_path"]).exists())
            check("F: lock file remains", DB_PATH.with_suffix(".lock").exists())

            # G — Telegram outbox is processed by the scheduler thread.
            avito_db.set_telegram_settings(
                conn,
                bot_name="@TestBot",
                chat_id="12345",
                bot_token="lifecycle-token",
                enabled=True,
                notify_new=True,
            )
            now = avito_db.utcnow()
            profile_id = avito_db.list_telegram_profiles(conn)[0]["id"]
            conn.execute(
                "INSERT INTO telegram_outbox("
                "event_type, event_key, payload_json, status, attempts, "
                "created_at, next_attempt_at, profile_id"
                ") VALUES('new_listing', 'lifecycle:1', ?, 'pending', 0, ?, ?, ?)",
                (json.dumps({"text": "test"}), now, now, profile_id),
            )
            conn.commit()
            fake_result = telegram_notifier.SendResult(
                True, 200, "1", None, None, False, "{}"
            )
            with patch.object(
                telegram_notifier, "send_message", return_value=fake_result
            ):
                sent = wait_until(
                    lambda: conn.execute(
                        "SELECT status FROM telegram_outbox "
                        "WHERE event_key = 'lifecycle:1'"
                    ).fetchone()[0]
                    == "sent",
                    timeout=5.0,
                )
            check("G: outbox sent", sent)

            # H — init_db is not called on every HTTP request.
            after_start = len(init_calls)
            for _ in range(5):
                client.get("/api/stats")
            check(
                "H: init_db not per request",
                len(init_calls) == after_start,
                f"{after_start} -> {len(init_calls)}",
            )

            # I — a second manager cannot acquire the lock.
            manager2 = SchedulerManager(
                db_path=DB_PATH,
                runner=FakeRunner(),
                delay_seconds=0,
                poll_seconds=1,
                timeout_seconds=5,
                logger=null_logger("test_app_lifecycle_2"),
                stop_file=STOP_PATH,
            )
            try:
                manager2.start()
                check("I: second manager refused", False)
            except SchedulerAlreadyRunning:
                check("I: second manager refused", True)

            # J — stop endpoint stops the embedded scheduler.
            response = client.post("/api/scheduler/stop")
            check("J: stop 202", response.status_code == 202, response.text)
            check("J: manager stopped", wait_until(lambda: not manager.is_running))
            response = client.get("/api/scheduler/status")
            check("J: status stopped", response.json()["running"] is False)
            check("J: state stopped", response.json()["state_status"] == "stopped")

        # K — after the lifespan, no thread and no lock remain.
        check("K: manager not running", not manager.is_running)
        check(
            "K: lock released",
            not scheduler_module.is_locked(DB_PATH.with_suffix(".lock")),
        )
        check("K: stop file removed", not STOP_PATH.exists())
        check(
            "K: no scheduler thread",
            all(t.name != "avito-scheduler" for t in threading.enumerate()),
        )
        state = avito_db.get_scheduler_state(conn)
        check("K: stopped_at set", bool(state.get("stopped_at")))
        check("K: current_search_id cleared", state.get("current_search_id") == "")
        check("K: no --once subprocess after shutdown", start_mock.call_count == 0)

    # L — web-only mode does not start a scheduler.
    web_only_app = web_app.create_app(WEB_ONLY_DB, start_scheduler=False, auth_required=False)
    with TestClient(web_only_app) as client:
        check("L: no manager", web_only_app.state.scheduler_manager is None)
        response = client.get("/api/scheduler/status")
        check("L: web-only status 200", response.status_code == 200)
        check("L: web-only not running", response.json()["running"] is False)
        check(
            "L: no scheduler thread",
            all(t.name != "avito-scheduler" for t in threading.enumerate()),
        )

    # M — app.py CLI is available.
    result = subprocess.run(
        [sys.executable, str(ROOT / "app.py"), "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    check("M: app.py --help exit 0", result.returncode == 0, result.stderr)
    check("M: app.py help text", "Avito Hunter" in result.stdout, result.stdout[:200])

    conn.close()
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)
    if WEB_ONLY_DIR.exists():
        shutil.rmtree(WEB_ONLY_DIR)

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
