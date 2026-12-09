#!/usr/bin/env python3
"""Tests for the CAPTCHA pause (experimental settings).

The pause delays the next run of a search that hit a CAPTCHA.  It is a
scheduling mitigation, not a bypass: the collector still stops on a block and
never tries to solve or evade anything.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import block_detection  # noqa: E402
import public_search_probe  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import web_app  # noqa: E402
from scheduler import CollectorResult, Scheduler  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_captcha_pause.db"
STOP_PATH = Path(__file__).parent / "_test_captcha_pause.stop"
PORT = 8794
BASE = f"http://127.0.0.1:{PORT}"
scheduler_module.DEFAULT_STOP_FILE = STOP_PATH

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


def null_logger() -> logging.Logger:
    logger = logging.getLogger("test_captcha_pause")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def fresh_db():
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def create_due_search(conn, name: str, interval: int = 60) -> int:
    search_id = avito_db.create_search(
        conn,
        name=name,
        url=f"https://example.test/{name}",
        interval_minutes=interval,
    )
    conn.execute(
        "UPDATE search_queries SET next_run_at = '2026-01-01T00:00:00+00:00' "
        "WHERE id = ?",
        (search_id,),
    )
    conn.commit()
    return search_id


def park_all(conn) -> None:
    conn.execute(
        "UPDATE search_queries SET next_run_at = '2099-01-01T00:00:00+00:00'"
    )
    conn.commit()


def scan_row(status="failed", errors="[]"):
    return {
        "status": status,
        "cards_found": 0,
        "new_listings": 0,
        "errors": errors,
    }


class FakeRunner:
    def __init__(self, results):
        self.calls: list[int] = []
        self.results = list(results)

    def __call__(self, search_id: int, db_path: Path) -> CollectorResult:
        self.calls.append(search_id)
        return self.results.pop(0)


def delay_minutes(row) -> float:
    started = datetime.fromisoformat(row["last_run_at"])
    nxt = datetime.fromisoformat(row["next_run_at"])
    return (nxt - started).total_seconds() / 60


def main() -> int:
    if STOP_PATH.exists():
        STOP_PATH.unlink()
    logger = null_logger()

    # A — update_search_run: a pause longer than the interval wins.
    conn = fresh_db()
    search_id = create_due_search(conn, "pause-long", interval=60)
    avito_db.update_search_run(
        conn,
        search_id,
        "error",
        "captcha",
        finished_at="2026-12-05T10:00:00+00:00",
        pause_minutes=120,
    )
    row = avito_db.get_search(conn, search_id)
    check("A: pause longer than interval", delay_minutes(row) == 120, str(row["next_run_at"]))
    check(
        "A: next run is finished + pause",
        row["next_run_at"].startswith("2026-12-05T12:00:00"),
        row["next_run_at"],
    )

    # B — a pause shorter than the interval does not shorten the schedule.
    avito_db.update_search_run(
        conn,
        search_id,
        "error",
        "captcha",
        finished_at="2026-12-05T10:00:00+00:00",
        pause_minutes=30,
    )
    row = avito_db.get_search(conn, search_id)
    check("B: interval wins over short pause", delay_minutes(row) == 60, str(row["next_run_at"]))

    # C — no pause keeps the normal interval.
    avito_db.update_search_run(
        conn,
        search_id,
        "error",
        "captcha",
        finished_at="2026-12-05T10:00:00+00:00",
    )
    row = avito_db.get_search(conn, search_id)
    check("C: no pause uses interval", delay_minutes(row) == 60, str(row["next_run_at"]))
    avito_db.update_search_run(
        conn,
        search_id,
        "error",
        "captcha",
        finished_at="2026-12-05T10:00:00+00:00",
        pause_minutes=0,
    )
    row = avito_db.get_search(conn, search_id)
    check("C: zero pause uses interval", delay_minutes(row) == 60, str(row["next_run_at"]))
    conn.close()

    # D — the scheduler applies the pause after a CAPTCHA block.
    conn = fresh_db()
    avito_db.set_browser_settings(conn, captcha_pause_minutes=90)
    park_all(conn)
    captcha_id = create_due_search(conn, "captcha", interval=30)
    runner = FakeRunner(
        [
            CollectorResult(
                2,
                scan_row(errors="На странице найдено видимых элементов CAPTCHA: 1"),
                "На странице найдено видимых элементов CAPTCHA: 1",
            )
        ]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, captcha_id)
    check("D: captcha run recorded", row["last_status"] == "error", str(row["last_status"]))
    check("D: captcha pause applied", delay_minutes(row) == 90, str(row["next_run_at"]))

    # E — an IP block (403) is not a CAPTCHA and keeps the interval.
    park_all(conn)
    ip_id = create_due_search(conn, "ip-block", interval=30)
    runner = FakeRunner(
        [
            CollectorResult(
                2,
                scan_row(errors="HTTP 403 — доступ ограничен"),
                "HTTP 403 — доступ ограничен",
            )
        ]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, ip_id)
    check("E: ip block keeps interval", delay_minutes(row) == 30, str(row["next_run_at"]))

    # F — other collector errors keep the interval.
    park_all(conn)
    other_id = create_due_search(conn, "other", interval=30)
    runner = FakeRunner(
        [CollectorResult(4, scan_row(errors="fatal page error"), "fatal page error")]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, other_id)
    check("F: other error keeps interval", delay_minutes(row) == 30, str(row["next_run_at"]))

    # G — a disabled pause keeps the interval even for a CAPTCHA.
    avito_db.set_browser_settings(conn, captcha_pause_minutes=0)
    park_all(conn)
    off_id = create_due_search(conn, "pause-off", interval=30)
    runner = FakeRunner(
        [CollectorResult(2, scan_row(errors="CAPTCHA"), "CAPTCHA")]
    )
    scheduler = Scheduler(DB_PATH, runner=runner, delay_seconds=0, logger=logger)
    scheduler.run_due(once=True)
    row = avito_db.get_search(conn, off_id)
    check("G: disabled pause keeps interval", delay_minutes(row) == 30, str(row["next_run_at"]))
    conn.close()

    # H — settings API: default, save, validation.
    conn = fresh_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    defaults = client.get("/api/settings/browser").json()
    check("H: default pause is 0", defaults["captcha_pause_minutes"] == 0, str(defaults))
    response = client.put("/api/settings/browser", json={"captcha_pause_minutes": 120})
    check("H: save 200", response.status_code == 200, response.text)
    check(
        "H: pause saved",
        response.json()["captcha_pause_minutes"] == 120,
        response.text,
    )
    check(
        "H: pause persisted",
        avito_db.get_browser_settings(conn)["captcha_pause_minutes"] == 120,
    )
    response = client.put("/api/settings/browser", json={"captcha_pause_minutes": 1441})
    check("H: too large rejected", response.status_code == 422, response.text)
    response = client.put("/api/settings/browser", json={"captcha_pause_minutes": -1})
    check("H: negative rejected", response.status_code == 422, response.text)
    response = client.put("/api/settings/browser", json={"visible": True})
    check("H: partial save 200", response.status_code == 200, response.text)
    check(
        "H: partial save keeps pause",
        response.json()["captcha_pause_minutes"] == 120,
        response.text,
    )
    conn.close()

    # I — the classifier is shared with the collector and still works.
    check(
        "I: shared classifier",
        public_search_probe.classify_block is block_detection.classify_block,
    )
    check(
        "I: captcha classified",
        public_search_probe.classify_block("CAPTCHA") == "captcha",
    )
    check(
        "I: ip block classified",
        public_search_probe.classify_block("HTTP 429 — доступ ограничен")
        == "ip_block",
    )
    check("I: empty reason", public_search_probe.classify_block(None) == "")

    # J — the UI exposes the pause in the experimental section.
    conn = fresh_db()
    avito_db.set_browser_settings(conn, captcha_pause_minutes=45)
    conn.close()
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    )
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        print("server did not start")
        return 1
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on(
                    "console",
                    lambda message: errors.append(message.text)
                    if message.type == "error"
                    and "favicon" not in message.text.lower()
                    else None,
                )
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(BASE + "/settings", wait_until="networkidle")
                page.click('.settings-nav-item[data-section="experimental"]')
                page.wait_for_selector("#browser-captcha-pause")
                check(
                    "J: input exists",
                    page.locator("#browser-captcha-pause").count() == 1,
                )
                check(
                    "J: saved value loaded",
                    page.input_value("#browser-captcha-pause") == "45",
                    page.input_value("#browser-captcha-pause"),
                )
                page.fill("#browser-captcha-pause", "75")
                with page.expect_response(
                    lambda response: "/api/settings/browser" in response.url
                    and response.request.method == "PUT"
                ):
                    page.click("#browser-form button[type=submit]")
                page.wait_for_timeout(300)
                conn = avito_db.connect(DB_PATH)
                try:
                    saved = avito_db.get_browser_settings(conn)
                finally:
                    conn.close()
                check(
                    "J: value saved from UI",
                    saved["captcha_pause_minutes"] == 75,
                    str(saved),
                )
                check("J: no JS errors", not errors, str(errors[:3]))
                page.close()
            finally:
                browser.close()
    finally:
        server.should_exit = True
        time.sleep(0.3)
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
