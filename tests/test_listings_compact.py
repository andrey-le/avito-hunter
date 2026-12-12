#!/usr/bin/env python3
"""Tests A–E for the compact status/AI indicators on the listings tab.

All tests use a temporary database and a local server.  No real Avito,
Telegram or AI requests are made.
"""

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

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import web_app  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
PORT = 8805


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def prepare_db() -> Path:
    directory = temp_dir("listings_compact_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        profile_id = avito_db.create_ai_profile(conn, "router", "", "prompt")
        search_id = avito_db.create_search(
            conn,
            "S",
            "https://example.test/1",
            60,
            ai_profile_id=profile_id,
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "list-1",
                    "title": "Роутер зарезервированный",
                    "price": 1000,
                    "link": "https://www.avito.ru/item/list-1",
                    "location": "Москва",
                    "reserved": True,
                    "shipping_available": True,
                },
                {
                    "id": "list-2",
                    "title": "Роутер без доставки",
                    "price": 2000,
                    "link": "https://www.avito.ru/item/list-2",
                    "location": "Пермь",
                    "reserved": False,
                    "shipping_available": False,
                },
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=2,
            new_listings=2,
            errors=[],
        )
        attempt_id = avito_db.record_ai_analysis_attempt(
            conn,
            "list-1",
            profile_id,
            1,
            "m",
            "ok",
            prompt_tokens=1000,
            completion_tokens=200,
            total_tokens=1200,
            reasoning_tokens=150,
            finish_reason="stop",
            duration_ms=300,
        )
        avito_db.upsert_ai_analysis(
            conn,
            "list-1",
            profile_id,
            1,
            "m",
            "1.0",
            {
                "score": 3,
                "verdict": "uninteresting",
                "confidence": "high",
                "summary": "s",
                "positive_factors": [],
                "negative_factors": [],
                "unknown_factors": [],
                "risks": [],
                "recommendation": "r",
                "evidence": [],
                "schema_version": "1.0",
            },
            attempt_id=attempt_id,
        )
    finally:
        conn.close()
    return db_path


# ----------------------------------------------------------------------
# A — source: the listings page uses the compact helpers
# ----------------------------------------------------------------------
def test_a_source() -> None:
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    start = js.index("async function loadListings")
    end = js.index("function renderPagination", start)
    listings = js[start:end]
    check("A: list uses dot", "listingStatusDot(x.status)" in listings)
    check("A: list uses score", "aiScoreBadge(x)" in listings)
    check("A: list has no text status", "listingStatus(x.status)" not in listings)
    check("A: list has no aiBadge", "aiBadge(x)" not in listings)
    detail_start = js.index("async function loadListingDetail")
    detail_end = js.index("function renderAIAnalysisPanel", detail_start)
    detail = js[detail_start:detail_end]
    check("A: detail uses dot", "listingStatusDot(l.status)" in detail)
    check("A: detail has no text status", "listingStatus(l.status)" not in detail)


# ----------------------------------------------------------------------
# B — browser: listings table
# ----------------------------------------------------------------------
def test_b_listings() -> None:
    db_path = prepare_db()
    app = web_app.create_app(db_path, auth_required=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        check("B: server started", False)
        return
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table .listing-status")

            text = page.inner_text("#listings-table")
            for label in ("Зарезервировано", "Доставка есть", "Без доставки"):
                check(f"B: no label {label}", label not in text, text[:400])
            check("B: no verdict text", "uninteresting" not in text, text[:400])

            dots = page.locator("#listings-table .listing-status.compact")
            check("B: two dots", dots.count() == 2, str(dots.count()))
            titles = [
                dots.nth(index).get_attribute("title") or ""
                for index in range(dots.count())
            ]
            labels = [
                dots.nth(index).get_attribute("aria-label") or ""
                for index in range(dots.count())
            ]
            check(
                "B: reserved tooltip",
                any("Зарезервировано" in item for item in titles),
                str(titles),
            )
            check(
                "B: no delivery tooltip",
                any("Доставка недоступна" in item for item in titles),
                str(titles),
            )
            check(
                "B: aria-label set",
                all(item for item in labels),
                str(labels),
            )
            check(
                "B: dot has no text",
                all(
                    dots.nth(index).inner_text().strip() == ""
                    for index in range(dots.count())
                ),
                str([dots.nth(i).inner_text() for i in range(dots.count())]),
            )

            badges = page.locator("#listings-table .badge[title]")
            check("B: one ai badge", badges.count() == 1, str(badges.count()))
            check(
                "B: ai badge is a number",
                badges.first.inner_text().strip() == "3",
                badges.first.inner_text(),
            )
            check(
                "B: ai tooltip",
                badges.first.get_attribute("title") == "uninteresting",
                str(badges.first.get_attribute("title")),
            )
            check(
                "B: ai color",
                "danger" in (badges.first.get_attribute("class") or ""),
                str(badges.first.get_attribute("class")),
            )
            check(
                "B: ai tokens header",
                page.locator("th.col-ai-tokens").count() == 1,
            )
            token_row = page.locator("#listings-table tr").filter(
                has_text="Роутер зарезервированный"
            )
            token_cell = token_row.locator(".listing-ai-tokens-cell")
            check(
                "B: ai tokens value",
                token_cell.inner_text().strip() == "1200",
                token_cell.inner_text(),
            )
            check("B: no analysis dash", "—" in text, text[:400])

            # Detail page: compact dot, no text label.
            page.goto(
                f"http://127.0.0.1:{PORT}/listings/list-1",
                wait_until="networkidle",
            )
            page.wait_for_selector("#listing-detail .listing-status")
            detail_dots = page.locator("#listing-detail .listing-status.compact")
            check("B: detail dot", detail_dots.count() == 1, str(detail_dots.count()))
            check(
                "B: detail tooltip",
                "Зарезервировано"
                in (detail_dots.first.get_attribute("title") or ""),
                str(detail_dots.first.get_attribute("title")),
            )
            status_item = page.locator("#listing-detail .item").filter(
                has_text="Статус"
            ).first
            check(
                "B: detail no text label",
                "Зарезервировано" not in status_item.inner_text(),
                status_item.inner_text(),
            )

            # Dashboard is unchanged.
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-new .event")
            check(
                "B: dashboard dot",
                page.locator("#events-new .listing-status.compact").count() >= 1,
            )
            check(
                "B: dashboard ai number",
                page.locator("#events-new .badge[title]").first.inner_text().strip()
                == "3",
            )

            # Mobile: the table scrolls inside its wrapper, not the page.
            page.set_viewport_size({"width": 480, "height": 900})
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table .listing-status")
            metrics = page.evaluate(
                """() => ({
                  pageScrollWidth: document.documentElement.scrollWidth,
                  viewportWidth: window.innerWidth,
                  wrapOverflow: getComputedStyle(
                    document.querySelector('.table-wrap')
                  ).overflowX,
                })"""
            )
            check(
                "B: mobile no page scroll",
                metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                str(metrics),
            )
            check(
                "B: mobile table scrolls in wrapper",
                metrics["wrapOverflow"] in ("auto", "scroll"),
                str(metrics),
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ----------------------------------------------------------------------
# C — API still returns the same fields
# ----------------------------------------------------------------------
def test_c_api() -> None:
    db_path = prepare_db()
    from fastapi.testclient import TestClient

    app = web_app.create_app(db_path, auth_required=False)
    with TestClient(app) as client:
        data = client.get("/api/listings").json()
        by_id = {item["avito_id"]: item for item in data["items"]}
        check("C: status object", isinstance(by_id["list-1"]["status"], dict))
        check(
            "C: status label",
            by_id["list-1"]["status"]["label"] == "Зарезервировано",
            str(by_id["list-1"]["status"]),
        )
        check("C: ai score", by_id["list-1"]["ai_score"] == 3)
        check("C: ai verdict", by_id["list-1"]["ai_verdict"] == "uninteresting")
        check("C: ai tokens", by_id["list-1"]["ai_tokens"] == 1200)
        check("C: no analysis", by_id["list-2"]["ai_verdict"] is None)
        check("C: no analysis tokens", by_id["list-2"]["ai_tokens"] is None)


def main() -> int:
    test_a_source()
    test_b_listings()
    test_c_api()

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
