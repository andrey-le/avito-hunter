#!/usr/bin/env python3
"""Tests A-H for the AI provider settings UI.

Runs a local uvicorn server with a temporary database and headless Chromium.
No real AI provider is contacted.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import httpx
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

DB_PATH = ROOT / "tests" / "_test_ai_ui.db"
PORT = 8768
TOKEN = "secret-ai-ui-key"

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
            page.goto(f"http://127.0.0.1:{PORT}/settings", wait_until="networkidle")
            page.wait_for_selector("#ai-settings")

            # A — defaults and fields.
            check("A: AI panel visible", page.locator("#ai-settings").is_visible())
            check(
                "A: default temperature",
                page.input_value("#ai-temperature") == "0.1",
                page.input_value("#ai-temperature"),
            )
            check(
                "A: default max tokens",
                page.input_value("#ai-max-tokens") == "4096",
                page.input_value("#ai-max-tokens"),
            )
            check(
                "A: default timeout",
                page.input_value("#ai-timeout") == "120",
                page.input_value("#ai-timeout"),
            )
            check(
                "A: key field is password",
                page.get_attribute("#ai-api-key", "type") == "password",
            )
            check(
                "A: key not configured",
                page.get_attribute("#ai-api-key", "placeholder") == "Не настроено",
                page.get_attribute("#ai-api-key", "placeholder"),
            )
            check(
                "A: check button",
                page.locator("#ai-check").is_visible(),
            )
            check(
                "A: models button",
                page.locator("#ai-models").is_visible(),
            )

            # B — save settings through the UI.
            page.fill("#ai-provider-name", "Local UI AI")
            page.fill("#ai-base-url", "http://127.0.0.1:8080/v1")
            page.fill("#ai-model", "ui-model")
            page.fill("#ai-temperature", "0.3")
            page.fill("#ai-max-tokens", "1024")
            page.fill("#ai-timeout", "30")
            page.click("#ai-form button[type=submit]")
            page.wait_for_function(
                "document.querySelector('#toast').textContent.includes('AI-провайдера')"
            )
            check("B: save toast", True)

            # C — values persist after reload.
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#ai-settings")
            check(
                "C: provider persisted",
                page.input_value("#ai-provider-name") == "Local UI AI",
                page.input_value("#ai-provider-name"),
            )
            check(
                "C: base URL persisted",
                page.input_value("#ai-base-url") == "http://127.0.0.1:8080/v1",
                page.input_value("#ai-base-url"),
            )
            check(
                "C: model persisted",
                page.input_value("#ai-model") == "ui-model",
                page.input_value("#ai-model"),
            )
            check(
                "C: temperature persisted",
                page.input_value("#ai-temperature") == "0.3",
                page.input_value("#ai-temperature"),
            )

            # D — saved key is shown only as a configured placeholder.
            response = httpx.put(
                f"http://127.0.0.1:{PORT}/api/settings/ai",
                json={
                    "provider_name": "Local UI AI",
                    "base_url": "http://127.0.0.1:8080/v1",
                    "model": "ui-model",
                    "temperature": 0.3,
                    "max_tokens": 1024,
                    "timeout_seconds": 30,
                    "api_key": TOKEN,
                    "clear_api_key": False,
                },
                timeout=10,
            )
            check("D: key save 200", response.status_code == 200, response.text)
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#ai-settings")
            check(
                "D: key configured placeholder",
                page.get_attribute("#ai-api-key", "placeholder")
                == "Сохранён (не отображается)",
                page.get_attribute("#ai-api-key", "placeholder"),
            )
            check(
                "D: key not in page",
                TOKEN not in page.content(),
            )

            # E — clear key through the UI.
            page.on("dialog", lambda dialog: dialog.accept())
            page.click("#ai-clear-key")
            page.wait_for_function(
                "document.querySelector('#ai-api-key').placeholder === 'Не настроено'"
            )
            check("E: key cleared", True)

            # F — model datalist exists for manual/automatic selection.
            check(
                "F: model datalist",
                page.locator("#ai-model-options").count() == 1,
            )
            check(
                "F: model input uses datalist",
                page.get_attribute("#ai-model", "list") == "ai-model-options",
            )

            # G — narrow screen keeps the form usable.
            page.set_viewport_size({"width": 480, "height": 800})
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#ai-settings")
            narrow = page.evaluate(
                """() => ({
                  pageScrollWidth: document.documentElement.scrollWidth,
                  viewportWidth: window.innerWidth,
                  panelVisible: !!document.querySelector('#ai-settings'),
                })"""
            )
            check(
                "G: narrow page has no horizontal scroll",
                narrow["pageScrollWidth"] <= narrow["viewportWidth"] + 1,
                str(narrow),
            )
            check("G: narrow panel visible", narrow["panelVisible"] is True)

            # H — no automatic AI request on page load.
            # The page only calls /api/settings/ai; check that no check/models
            # request was made by inspecting the server-side outbox is not
            # possible here, so verify the UI status is still empty.
            check(
                "H: no automatic check result",
                page.inner_text("#ai-connection") == "",
                page.inner_text("#ai-connection"),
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
