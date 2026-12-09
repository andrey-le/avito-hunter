#!/usr/bin/env python3
"""Tests A-H for the AI profiles UI and search binding UI.

Runs a local uvicorn server with a temporary database and headless Chromium.
The AI analysis call is mocked; no real provider is contacted.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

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

import ai_analysis  # noqa: E402
import avito_db  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_test_ai_profiles_ui.db"
PORT = 8771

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


def valid_result() -> dict:
    return ai_analysis.validate_analysis_result(
        {
            "score": 85,
            "verdict": "priority",
            "summary": "Подходит по критериям.",
            "positive_factors": ["MediaTek Filogic"],
            "negative_factors": [],
            "unknown_factors": [],
            "risks": [],
            "recommendation": "Проверить версию прошивки.",
            "confidence": "high",
            "evidence": ["В описании указан MediaTek Filogic"],
        }
    )


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_ai_settings(
        conn,
        provider_name="Local",
        base_url="http://127.0.0.1:8080/v1",
        model="test-model",
        temperature=0.1,
        max_tokens=4096,
        timeout_seconds=30,
    )
    avito_db.create_search(
        conn, "UI search", "https://example.test/ui", 60
    )
    with conn:
        conn.execute(
            """
            INSERT INTO listings(
                avito_id, title, price, url, location, first_seen_at,
                last_seen_at, status, is_reserved, shipping_available,
                ready_to_ship, raw_json
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 'active', 0, 1, NULL, ?)
            """,
            (
                "ui-listing",
                "MediaTek Filogic router",
                5000,
                "https://www.avito.ru/item/ui-listing",
                "Москва",
                "2026-12-02T19:19:59+00:00",
                "2026-12-02T19:19:59+00:00",
                json.dumps(
                    {"description": "MediaTek Filogic 820, OpenWrt"},
                    ensure_ascii=False,
                ),
            ),
        )
    conn.close()


def main() -> int:
    prepare_db()
    fake = {
        "result": valid_result(),
        "raw_content": json.dumps(valid_result(), ensure_ascii=False),
        "model": "test-model",
        "usage": {"total_tokens": 10},
    }
    with patch.object(ai_analysis, "analyze_listing", return_value=fake):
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
                    f"http://127.0.0.1:{PORT}/ai-profiles",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#ai-profiles-table")

                # A — provider state is shown separately.
                provider_text = page.inner_text("#ai-provider-state")
                check(
                    "A: provider configured",
                    "test-model" in provider_text,
                    provider_text,
                )

                # B — create profile.
                page.click("#add-ai-profile")
                page.wait_for_selector("#ai-profile-modal:not(.hidden)")
                page.fill("#ai-profile-name", "UI Routers")
                page.fill("#ai-profile-description", "MediaTek Filogic")
                page.fill(
                    "#ai-profile-prompt",
                    "Интересуют роутеры на MediaTek Filogic с OpenWrt.",
                )
                page.click("#ai-profile-form button[type=submit]")
                page.wait_for_function(
                    "document.querySelector('#ai-profiles-table').textContent.includes('UI Routers')"
                )
                check("B: profile created", True)

                # C — edit prompt bumps version.
                page.click(
                    "#ai-profiles-table button[data-ai-action=edit]"
                )
                page.wait_for_selector("#ai-profile-modal:not(.hidden)")
                page.fill(
                    "#ai-profile-prompt",
                    "Интересуют роутеры на Qualcomm IPQ с OpenWrt.",
                )
                page.click("#ai-profile-form button[type=submit]")
                page.wait_for_function(
                    "document.querySelector('#ai-profiles-table').textContent.includes('UI Routers')"
                )
                row_text = page.inner_text("#ai-profiles-table")
                check("C: version bumped", "2" in row_text, row_text)

                # D — toggle profile.
                page.click(
                    "#ai-profiles-table button[data-ai-action=toggle]"
                )
                page.wait_for_function(
                    "document.querySelector('#ai-profiles-table').textContent.includes('выкл')"
                )
                check("D: profile disabled", True)
                page.click(
                    "#ai-profiles-table button[data-ai-action=toggle]"
                )
                page.wait_for_function(
                    "document.querySelector('#ai-profiles-table').textContent.includes('вкл')"
                )
                check("D: profile enabled", True)

                # E — test profile on an existing listing.
                page.click(
                    "#ai-profiles-table button[data-ai-action=test]"
                )
                page.wait_for_selector("#ai-test-modal:not(.hidden)")
                page.wait_for_function(
                    "document.querySelectorAll('#ai-test-listing option').length > 0"
                )
                page.select_option("#ai-test-listing", "ui-listing")
                page.click("#ai-test-run")
                page.wait_for_function(
                    "document.querySelector('#ai-test-result').textContent.includes('85')"
                )
                result_text = page.inner_text("#ai-test-result")
                check("E: score shown", "85" in result_text, result_text[:300])
                check("E: verdict shown", "priority" in result_text)
                check("E: summary shown", "Подходит по критериям" in result_text)
                check(
                    "E: JSON valid status",
                    "JSON валиден" in page.inner_text("#ai-test-status"),
                    page.inner_text("#ai-test-status"),
                )
                page.click("#ai-test-close")

                # F — search binding UI.
                page.goto(
                    f"http://127.0.0.1:{PORT}/searches",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#searches-table tr")
                page.click("#searches-table button[data-action=edit]")
                page.wait_for_selector("#search-modal:not(.hidden)")
                page.select_option("#search-ai-profile", label="UI Routers")
                page.click("#search-form button[type=submit]")
                page.wait_for_function(
                    "document.querySelector('#searches-table').textContent.includes('UI Routers')"
                )
                check("F: search profile bound", True)

                # G — delete profile with linked search.
                page.goto(
                    f"http://127.0.0.1:{PORT}/ai-profiles",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#ai-profiles-table")
                page.on("dialog", lambda dialog: dialog.accept())
                page.click(
                    "#ai-profiles-table button[data-ai-action=delete]"
                )
                page.wait_for_function(
                    "!document.querySelector('#ai-profiles-table').textContent.includes('UI Routers')"
                )
                check("G: profile deleted", True)

                # H — no side effects from the test analysis.
                conn = avito_db.connect(DB_PATH)
                check(
                    "H: no outbox",
                    conn.execute(
                        "SELECT COUNT(*) FROM telegram_outbox"
                    ).fetchone()[0]
                    == 0,
                )
                check(
                    "H: no scans",
                    conn.execute(
                        "SELECT COUNT(*) FROM scan_history"
                    ).fetchone()[0]
                    == 0,
                )
                listing = conn.execute(
                    "SELECT status, is_reserved FROM listings "
                    "WHERE avito_id='ui-listing'"
                ).fetchone()
                check(
                    "H: listing unchanged",
                    listing["status"] == "active" and listing["is_reserved"] == 0,
                )
                conn.close()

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
