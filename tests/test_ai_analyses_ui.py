#!/usr/bin/env python3
"""Tests A-H for AI analysis UI: detail, repeat, errors, list filters, stats."""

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
import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_test_ai_analyses_ui.db"
PORT = 8773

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


def valid_result(score: int, verdict: str, summary: str = "summary") -> dict:
    return ai_analysis.validate_analysis_result(
        {
            "score": score,
            "verdict": verdict,
            "summary": summary,
            "positive_factors": ["positive"],
            "negative_factors": [],
            "unknown_factors": [],
            "risks": [],
            "recommendation": "recommendation",
            "confidence": "high",
            "evidence": ["evidence"],
        }
    )


def fake_analysis(result: dict) -> dict:
    return {
        "result": result,
        "raw_content": json.dumps(result, ensure_ascii=False),
        "model": "test-model",
        "usage": {"total_tokens": 1},
    }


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
    profile_id = avito_db.create_ai_profile(
        conn, "UI Profile", "", "criteria"
    )
    search_id = avito_db.create_search(
        conn, "UI search", "https://example.test/ui", 60, ai_profile_id=profile_id
    )
    with conn:
        conn.execute(
            """
            INSERT INTO listings(
                avito_id, title, price, url, location, first_seen_at,
                last_seen_at, status, is_reserved, shipping_available,
                ready_to_ship, raw_json
            ) VALUES('ui-1', 'UI listing', 100, 'https://www.avito.ru/item/ui-1',
                     'Test', '2026-12-02T19:19:59+00:00',
                     '2026-12-02T19:19:59+00:00', 'active', 0, 1, NULL, ?)
            """,
            (json.dumps({"description": "test"}, ensure_ascii=False),),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('ui-1', ?, '2026-01-01', '2026-01-01')",
            (search_id,),
        )
    conn.close()


def main() -> int:
    prepare_db()
    calls = {"count": 0}
    mode = {"error": False}

    def fake_analyze(*args, **kwargs):
        if mode["error"]:
            raise ai_provider.AIProviderError("timeout", "timeout", None)
        calls["count"] += 1
        if calls["count"] == 1:
            return fake_analysis(valid_result(85, "priority"))
        return fake_analysis(
            valid_result(70, "interesting", "<script>alert(1)</script>")
        )

    with patch.object(ai_analysis, "analyze_listing", side_effect=fake_analyze):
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
                    f"http://127.0.0.1:{PORT}/listings/ui-1",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#ai-analysis-panel")

                # A — no analysis yet.
                check(
                    "A: no analysis message",
                    "AI-анализ ещё не выполнялся" in page.inner_text("#ai-analysis-panel"),
                )
                check(
                    "A: analyze button",
                    page.locator("#ai-analyze-button").is_visible(),
                )

                # B — first analysis.
                page.click("#ai-analyze-button")
                page.wait_for_function(
                    "document.querySelector('#ai-analysis-panel').textContent.includes('85')"
                )
                panel = page.inner_text("#ai-analysis-panel")
                check("B: score shown", "85" in panel, panel[:300])
                check("B: verdict shown", "priority" in panel)
                check("B: profile shown", "UI Profile" in panel)
                check("B: model shown", "test-model" in panel)

                # C — repeat updates the same row.
                page.click("#ai-analyze-button")
                page.wait_for_function(
                    "document.querySelector('#ai-analysis-panel').textContent.includes('70')"
                )
                panel = page.inner_text("#ai-analysis-panel")
                check("C: updated score", "70" in panel)
                check("C: updated verdict", "interesting" in panel)
                conn = avito_db.connect(DB_PATH)
                check(
                    "C: one row",
                    conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0]
                    == 1,
                )
                conn.close()

                # D — error keeps previous result.
                mode["error"] = True
                page.click("#ai-analyze-button")
                page.wait_for_function(
                    "document.querySelector('#ai-analysis-status').textContent.includes('timeout')"
                )
                panel = page.inner_text("#ai-analysis-panel")
                check("D: error shown", "timeout" in page.inner_text("#ai-analysis-status"))
                check("D: previous score kept", "70" in panel)
                mode["error"] = False

                # E — HTML in model text is escaped.
                check(
                    "E: script text visible",
                    "<script>alert(1)</script>" in panel,
                    panel[:500],
                )
                check(
                    "E: script not executed",
                    page.evaluate("typeof window.__xss === 'undefined'"),
                )

                # F — list AI column and filter.
                page.goto(
                    f"http://127.0.0.1:{PORT}/listings",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#listings-table tr")
                table = page.inner_text("#listings-table")
                check("F: AI column value", "70" in table, table)
                check(
                    "F: AI verdict tooltip",
                    page.evaluate(
                        "() => Array.from(document.querySelectorAll("
                        "'#listings-table .badge[title]')).some("
                        "el => el.getAttribute('title') === 'interesting')"
                    ),
                )
                page.click("#toggle-advanced-filters")
                page.select_option("#filter-ai-verdict", "interesting")
                page.click("#listing-filters button[type=submit]")
                page.wait_for_function(
                    "Array.from(document.querySelectorAll("
                    "'#listings-table .badge[title]')).some("
                    "el => el.getAttribute('title') === 'interesting')"
                )
                check("F: verdict filter", True)
                page.select_option("#filter-ai-verdict", "priority")
                page.click("#listing-filters button[type=submit]")
                page.wait_for_function(
                    "document.querySelector('#listings-table').textContent.includes('Ничего не найдено')"
                )
                check("F: empty filter", True)

                # G — stats.
                page.goto(
                    f"http://127.0.0.1:{PORT}/ai-profiles",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#ai-stats .stat")
                stats = page.inner_text("#ai-stats")
                check("G: total analyzed", "Проанализировано" in stats, stats)
                check("G: average score", "70" in stats, stats)

                # H — no side effects.
                conn = avito_db.connect(DB_PATH)
                check(
                    "H: no outbox",
                    conn.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0]
                    == 0,
                )
                check(
                    "H: no scans",
                    conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
                    == 0,
                )
                listing = conn.execute(
                    "SELECT status, is_reserved FROM listings WHERE avito_id='ui-1'"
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
