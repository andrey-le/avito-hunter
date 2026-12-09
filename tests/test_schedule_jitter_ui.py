#!/usr/bin/env python3
"""UI test for the polling-interval jitter field (NET-2)."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

PORT = 8792
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "jitter_ui.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        conn.close()
        app = web_app.create_app(db_path, start_scheduler=False, auth_required=False)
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
                errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(
                    f"http://127.0.0.1:{PORT}/settings",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#schedule-jitter")
                page.wait_for_timeout(500)
                check(
                    "A: default zero",
                    page.input_value("#schedule-jitter") == "0",
                    page.input_value("#schedule-jitter"),
                )
                page.fill("#schedule-jitter", "45")
                page.locator("#schedule-jitter-form button[type=submit]").click()
                page.wait_for_timeout(800)
                check(
                    "B: saved value",
                    page.input_value("#schedule-jitter") == "45",
                    page.input_value("#schedule-jitter"),
                )
                page.reload(wait_until="networkidle")
                page.wait_for_selector("#schedule-jitter")
                page.wait_for_timeout(500)
                check(
                    "C: persisted after reload",
                    page.input_value("#schedule-jitter") == "45",
                    page.input_value("#schedule-jitter"),
                )
                check("D: no JS errors", errors == [], str(errors))
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)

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
