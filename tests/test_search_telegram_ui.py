#!/usr/bin/env python3
"""Tests A-D for per-search Telegram settings UI."""

from __future__ import annotations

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

DB_PATH = ROOT / "tests" / "_test_search_telegram_ui.db"
PORT = 8775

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


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.create_search(
        conn, "UI search", "https://example.test/ui", 60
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
            page.goto(
                f"http://127.0.0.1:{PORT}/searches",
                wait_until="networkidle",
            )
            page.wait_for_selector("#searches-table tr")
            page.click("#searches-table button[data-action=edit]")
            page.wait_for_selector("#search-modal:not(.hidden)")

            # A — defaults.
            check(
                "A: telegram enabled default",
                page.is_checked("#search-telegram-enabled") is True,
            )
            check(
                "A: ai filter default off",
                page.is_checked("#search-ai-filter-enabled") is False,
            )
            check(
                "A: min score empty",
                page.input_value("#search-ai-min-score") == "",
            )
            check(
                "A: policy send",
                page.input_value("#search-ai-unanalyzed-policy") == "send",
            )
            check(
                "A: hint present",
                "последующий ручной AI-анализ" in page.inner_text("#search-modal"),
            )

            # B — save settings.
            page.uncheck("#search-telegram-enabled")
            page.check("#search-ai-filter-enabled")
            page.fill("#search-ai-min-score", "70")
            page.select_option("#search-ai-unanalyzed-policy", "skip")
            page.check('.search-ai-verdict[value="priority"]')
            page.check('.search-ai-verdict[value="interesting"]')
            page.click("#search-form button[type=submit]")
            page.wait_for_function(
                "document.querySelector('#search-modal').classList.contains('hidden')"
            )
            check("B: saved", True)

            # C — values persist after reload.
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#searches-table tr")
            page.click("#searches-table button[data-action=edit]")
            page.wait_for_selector("#search-modal:not(.hidden)")
            check(
                "C: telegram disabled persisted",
                page.is_checked("#search-telegram-enabled") is False,
            )
            check(
                "C: ai filter persisted",
                page.is_checked("#search-ai-filter-enabled") is True,
            )
            check(
                "C: min score persisted",
                page.input_value("#search-ai-min-score") == "70",
            )
            check(
                "C: policy persisted",
                page.input_value("#search-ai-unanalyzed-policy") == "skip",
            )
            check(
                "C: priority persisted",
                page.is_checked('.search-ai-verdict[value="priority"]') is True,
            )
            check(
                "C: interesting persisted",
                page.is_checked('.search-ai-verdict[value="interesting"]') is True,
            )
            check(
                "C: questionable unchecked",
                page.is_checked('.search-ai-verdict[value="questionable"]') is False,
            )

            # D — narrow screen keeps the modal usable.
            page.set_viewport_size({"width": 480, "height": 800})
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#searches-table tr")
            page.click("#searches-table button[data-action=edit]")
            page.wait_for_selector("#search-modal:not(.hidden)")
            narrow = page.evaluate(
                """() => ({
                  pageScrollWidth: document.documentElement.scrollWidth,
                  viewportWidth: window.innerWidth,
                  modalVisible: !!document.querySelector('#search-modal:not(.hidden)'),
                })"""
            )
            check(
                "D: narrow no horizontal scroll",
                narrow["pageScrollWidth"] <= narrow["viewportWidth"] + 1,
                str(narrow),
            )
            check("D: narrow modal visible", narrow["modalVisible"] is True)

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
