#!/usr/bin/env python3
"""UI tests for per-binding Telegram filters (TG-MULTI-2)."""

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

DB_PATH = ROOT / "tests" / "_test_telegram_binding_ui.db"
PORT = 8776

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
    first = avito_db.create_telegram_profile(
        conn, "Основной", "111", "111:token"
    )
    avito_db.create_telegram_profile(conn, "Роутеры", "222", "222:token")
    search_id = avito_db.create_search(
        conn, "UI search", "https://example.test/ui", 60
    )
    avito_db.set_search_telegram_bindings(
        conn, search_id, [{"profile_id": first["id"]}]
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
            page.wait_for_selector(".telegram-binding")

            first = page.locator('.telegram-binding[data-profile-id="1"]')
            second = page.locator('.telegram-binding[data-profile-id="2"]')

            check(
                "A: two profile bindings",
                page.locator(".telegram-binding").count() == 2,
            )
            check(
                "A: first selected",
                first.locator(".search-telegram-profile").is_checked(),
            )
            check(
                "A: first details visible",
                first.locator(".telegram-binding-details").is_visible(),
            )
            check(
                "A: first new listings on",
                first.locator(".binding-new").is_checked(),
            )
            check(
                "A: first AI hold off",
                not first.locator(".binding-ai-analyzed").is_checked(),
            )
            check(
                "A: AI passed disabled without global filter",
                first.locator(".binding-ai-passed").is_disabled(),
            )
            check(
                "A: AI passed hint shown",
                not first.locator(".binding-hint").evaluate(
                    "el => el.classList.contains('hidden')"
                ),
            )
            check(
                "A: second not selected",
                not second.locator(".search-telegram-profile").is_checked(),
            )
            check(
                "A: second details hidden",
                not second.locator(".telegram-binding-details").is_visible(),
            )

            # B — enable the second profile with its own filters.
            page.check("#search-ai-filter-enabled")
            page.fill("#search-ai-min-score", "50")
            check(
                "B: AI passed enabled with criteria",
                second.locator(".binding-ai-passed").is_enabled(),
            )
            second.locator(".search-telegram-profile").check()
            check(
                "B: second details shown",
                second.locator(".telegram-binding-details").is_visible(),
            )
            second.locator(".telegram-binding-details summary").click()
            second.locator(".binding-ai-analyzed").check()
            second.locator(".binding-ai-passed").check()
            second.locator(".binding-min-score").fill("70")
            second.locator(".binding-price-drop").uncheck()
            page.click("#search-form button[type=submit]")
            page.wait_for_function(
                "document.querySelector('#search-modal').classList.contains('hidden')"
            )
            check("B: saved", True)

            # C — filters persist after reload.
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#searches-table tr")
            page.click("#searches-table button[data-action=edit]")
            page.wait_for_selector("#search-modal:not(.hidden)")
            page.wait_for_selector(".telegram-binding")
            first = page.locator('.telegram-binding[data-profile-id="1"]')
            second = page.locator('.telegram-binding[data-profile-id="2"]')
            check(
                "C: second selected persisted",
                second.locator(".search-telegram-profile").is_checked(),
            )
            check(
                "C: AI hold persisted",
                second.locator(".binding-ai-analyzed").is_checked(),
            )
            check(
                "C: AI passed persisted",
                second.locator(".binding-ai-passed").is_checked(),
            )
            check(
                "C: AI passed enabled persisted",
                second.locator(".binding-ai-passed").is_enabled(),
            )
            check(
                "C: min score persisted",
                second.locator(".binding-min-score").input_value() == "70",
            )
            check(
                "C: price drop persisted",
                not second.locator(".binding-price-drop").is_checked(),
            )
            check(
                "C: first defaults kept",
                first.locator(".binding-new").is_checked()
                and not first.locator(".binding-ai-analyzed").is_checked(),
            )

            # D — the API does not expose the raw Chat ID.
            payload = page.evaluate(
                "async () => (await (await fetch('/api/searches')).json())[0]"
            )
            bindings = payload.get("telegram_bindings") or []
            check(
                "D: two bindings in API",
                len(bindings) == 2,
                str(bindings),
            )
            check(
                "D: no raw chat id",
                all("chat_id" not in binding for binding in bindings),
                str(bindings),
            )
            check(
                "D: profile ids kept",
                sorted(binding["profile_id"] for binding in bindings)
                == [1, 2],
                str(bindings),
            )
            check(
                "D: AI passed saved",
                bindings[1]["notify_ai_passed"] is True,
                str(bindings),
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
