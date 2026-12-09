#!/usr/bin/env python3
"""Tests A-C for dashboard scan-event rendering order."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import uvicorn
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
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_test_dashboard_events_ui.db"
PORT = 8780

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


def add_scan(conn, started_at, finished_at, status, errors=None, cards=0, new=0):
    with conn:
        conn.execute(
            """
            INSERT INTO scan_history(
                started_at, finished_at, status, cards_found, new_listings,
                errors
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                started_at,
                finished_at,
                status,
                cards,
                new,
                json.dumps(errors or [], ensure_ascii=False),
            ),
        )


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    add_scan(
        conn,
        "2026-12-02T10:00:00+00:00",
        "2026-12-02T10:01:00+00:00",
        "success",
        cards=10,
        new=2,
    )
    add_scan(
        conn,
        "2026-12-02T11:00:00+00:00",
        "2026-12-02T11:02:00+00:00",
        "failed",
        errors=[
            "boom",
            '<img src=x onerror="window.__xss=1">',
        ],
    )
    add_scan(
        conn,
        "2026-12-02T12:00:00+00:00",
        "2026-12-02T12:01:00+00:00",
        "success",
        cards=20,
        new=3,
    )
    add_scan(
        conn,
        "2026-12-02T12:00:00+00:00",
        "2026-12-02T12:01:00+00:00",
        "error",
        errors=["same time"],
    )
    add_scan(
        conn,
        "2026-12-02T09:00:00+00:00",
        "2026-12-02T09:01:00+00:00",
        "success",
        cards=5,
        new=1,
    )
    add_scan(
        conn,
        "2026-12-02T08:00:00+00:00",
        None,
        "failed",
        errors=["no finish"],
    )
    conn.close()


def main() -> int:
    prepare_db()
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=PORT, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        print("server did not start")
        return 1

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-scan-events .event")

            # A — newest first; errors first only for equal timestamps.
            texts = page.locator("#events-scan-events .event").all_inner_texts()
            order = [
                f"Запуск #{text.split('Запуск #')[1].split(':')[0]}"
                for text in texts
            ]
            check(
                "A: combined order",
                order == [
                    "Запуск #4",
                    "Запуск #3",
                    "Запуск #2",
                    "Запуск #1",
                    "Запуск #5",
                    "Запуск #6",
                ],
                str(order),
            )
            check(
                "A: same time id desc",
                order.index("Запуск #4") < order.index("Запуск #3"),
                str(order),
            )

            # B — timezone and event details.
            by_id = {
                f"Запуск #{text.split('Запуск #')[1].split(':')[0]}": text
                for text in texts
            }
            check(
                "B: Moscow time",
                "2026-12-02 15:01:00" in by_id["Запуск #4"],
                by_id["Запуск #4"],
            )
            check(
                "B: error text",
                "same time" in by_id["Запуск #4"],
                by_id["Запуск #4"],
            )
            check(
                "B: success details",
                "карточек 20" in by_id["Запуск #3"]
                and "новых 3" in by_id["Запуск #3"],
                by_id["Запуск #3"],
            )
            check(
                "B: fallback time",
                "2026-12-02 11:00:00" in by_id["Запуск #6"],
                by_id["Запуск #6"],
            )

            # C — old separate containers are gone.
            check(
                "C: no old errors container",
                page.locator("#events-errors").count() == 0,
            )
            check(
                "C: no old scans container",
                page.locator("#events-scans").count() == 0,
            )

            # D — scan errors are rendered as text, not as HTML.
            check(
                "D: no injected element",
                page.locator("#events-scan-events img").count() == 0,
                str(page.locator("#events-scan-events img").count()),
            )
            check(
                "D: payload is text",
                "<img" in by_id["Запуск #2"],
                by_id["Запуск #2"],
            )
            check(
                "D: no script execution",
                page.evaluate("window.__xss") is None,
                str(page.evaluate("window.__xss")),
            )

            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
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
