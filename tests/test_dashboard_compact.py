#!/usr/bin/env python3
"""Tests A–D for the compact dashboard status/AI indicators.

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
PORT = 8799


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def prepare_db() -> Path:
    directory = temp_dir("dash_compact_")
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
                    "id": "dash-1",
                    "title": "Роутер тестовый",
                    "price": 1000,
                    "link": "https://www.avito.ru/item/dash-1",
                    "location": "Москва",
                    "reserved": True,
                    "shipping_available": True,
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=1,
            errors=[],
        )
        avito_db.upsert_ai_analysis(
            conn,
            "dash-1",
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
        )
    finally:
        conn.close()
    return db_path


# ----------------------------------------------------------------------
# A — source: dashboard uses the compact helpers
# ----------------------------------------------------------------------
def test_a_source() -> None:
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("A: dot helper", "function listingStatusDot" in js)
    check("A: ai score helper", "function aiScoreBadge" in js)
    start = js.index("async function loadDashboard")
    end = js.index("let searchesCache", start)
    dashboard = js[start:end]
    check("A: dashboard uses dot", "listingStatusDot(x.status)" in dashboard)
    check("A: dashboard uses score", "aiScoreBadge(x)" in dashboard)
    check(
        "A: dashboard has no text status",
        "listingStatus(x.status)" not in dashboard,
    )
    check("A: dashboard has no aiBadge", "aiBadge(x)" not in dashboard)
    check(
        "A: listings page uses dot",
        "listingStatusDot(x.status)" in js,
    )
    check("A: listings page uses score", "aiScoreBadge(x)" in js)


# ----------------------------------------------------------------------
# B — browser: compact dashboard
# ----------------------------------------------------------------------
def test_b_browser() -> None:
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
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-new .event")

            text = page.inner_text("#events-new")
            for label in ("Зарезервировано", "Доставка есть", "Без доставки"):
                check(f"B: no label {label}", label not in text, text[:300])

            dots = page.locator("#events-new .listing-status.compact")
            check("B: one dot", dots.count() == 1, str(dots.count()))
            title = dots.first.get_attribute("title") or ""
            check(
                "B: dot tooltip",
                "Зарезервировано" in title,
                title,
            )
            check(
                "B: dot has no text",
                dots.first.inner_text().strip() == "",
                dots.first.inner_text(),
            )

            badges = page.locator("#events-new .badge[title]")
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
                "B: no verdict text",
                "uninteresting" not in text,
                text[:300],
            )

            # The listings page uses the same compact dot.
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table .listing-status")
            listings_dots = page.locator("#listings-table .listing-status.compact")
            check(
                "B: listings use dot",
                listings_dots.count() >= 1,
                str(listings_dots.count()),
            )
            check(
                "B: listings dot tooltip",
                "Зарезервировано"
                in (listings_dots.first.get_attribute("title") or ""),
                str(listings_dots.first.get_attribute("title")),
            )

            # Mobile width: the events block does not overflow the page.
            page.set_viewport_size({"width": 480, "height": 900})
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-new .event")
            metrics = page.evaluate(
                """() => {
                  const block = document.querySelector('#events-new');
                  return {
                    pageScrollWidth: document.documentElement.scrollWidth,
                    viewportWidth: window.innerWidth,
                    blockScrollWidth: block.scrollWidth,
                    blockClientWidth: block.clientWidth,
                  };
                }"""
            )
            check(
                "B: mobile block fits",
                metrics["blockScrollWidth"] <= metrics["blockClientWidth"] + 1,
                str(metrics),
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ----------------------------------------------------------------------
# C — CSS keeps the dot visible
# ----------------------------------------------------------------------
def test_c_css() -> None:
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    check("C: compact rule", ".listing-status.compact" in css)
    check("C: dot rule", ".listing-status .dot" in css)
    for color in ("red", "yellow", "green", "gray"):
        check(
            f"C: color {color}",
            f".listing-status.{color} .dot" in css,
        )


# ----------------------------------------------------------------------
# D — API still returns the same status fields
# ----------------------------------------------------------------------
def test_d_api() -> None:
    db_path = prepare_db()
    from fastapi.testclient import TestClient

    app = web_app.create_app(db_path, auth_required=False)
    with TestClient(app) as client:
        data = client.get("/api/stats").json()
        item = data["events"]["new_listings"][0]
        check("D: status object", isinstance(item.get("status"), dict), str(item))
        check(
            "D: status label",
            item["status"]["label"] == "Зарезервировано",
            str(item["status"]),
        )
        check("D: ai score", item.get("ai_score") == 3, str(item))
        check("D: ai verdict", item.get("ai_verdict") == "uninteresting", str(item))


def main() -> int:
    test_a_source()
    test_b_browser()
    test_c_css()
    test_d_api()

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
