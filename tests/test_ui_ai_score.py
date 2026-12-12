#!/usr/bin/env python3
"""Tests A–H for the UI fixes: listings column and dashboard AI score.

No real Avito, Telegram or AI requests are made.  The AI provider is patched
out and must never be called by the dashboard endpoints.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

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

import ai_analysis_service  # noqa: E402
import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ui_ai_score.db"
PORT = 8791

RESULTS: list[tuple[str, bool, str]] = []

VERDICTS = (
    ("ui-priority", 90, "priority", "ok"),
    ("ui-interesting", 70, "interesting", "ok"),
    ("ui-questionable", 50, "questionable", "warn"),
    ("ui-uninteresting", 20, "uninteresting", "danger"),
)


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


def analysis_result(score: int, verdict: str) -> dict:
    return {
        "schema_version": "1.0",
        "score": score,
        "verdict": verdict,
        "summary": "summary",
        "positive_factors": [],
        "negative_factors": [],
        "unknown_factors": [],
        "risks": [],
        "recommendation": "recommendation",
        "confidence": "high",
        "evidence": [],
    }


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    search_id = avito_db.create_search(
        conn, "UI AI score", "https://example.test/ui", 60
    )
    profile_id = avito_db.create_ai_profile(
        conn, "UI profile", "", "Интересуют сетевые устройства"
    )
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    announcements = [
        {
            "id": avito_id,
            "title": f"Listing {avito_id}",
            "price": 1000 + index,
            "link": f"https://www.avito.ru/item/{avito_id}",
            "location": "Уфа",
            "reserved": False,
            "shipping_available": True,
        }
        for index, (avito_id, _, _, _) in enumerate(VERDICTS)
    ]
    announcements.append(
        {
            "id": "ui-none",
            "title": "Listing ui-none",
            "price": 2000,
            "link": "https://www.avito.ru/item/ui-none",
            "location": "Уфа",
            "reserved": False,
            "shipping_available": True,
        }
    )
    stats = avito_db.import_announcements(
        conn, announcements, scan_id, search_id=search_id
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=len(announcements),
        new_listings=stats["new_listings"],
        errors=[],
    )
    for avito_id, score, verdict, _ in VERDICTS:
        avito_db.upsert_ai_analysis(
            conn,
            avito_id,
            profile_id,
            1,
            "stub-model",
            "1.0",
            analysis_result(score, verdict),
        )
    conn.close()


def ai_rows() -> list[tuple]:
    conn = avito_db.connect(DB_PATH)
    try:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT listing_id, profile_id, profile_version, model, "
                "schema_version, score, verdict, confidence, result_json, "
                "analyzed_at FROM ai_analyses ORDER BY listing_id"
            ).fetchall()
        ]
    finally:
        conn.close()


# ----------------------------------------------------------------------
# A — recent events expose AI score and verdict
# ----------------------------------------------------------------------
def test_a_events() -> None:
    conn = avito_db.connect(DB_PATH)
    try:
        events = avito_db.get_recent_events(conn)
    finally:
        conn.close()
    by_id = {item["avito_id"]: item for item in events["new_listings"]}
    for avito_id, score, verdict, _ in VERDICTS:
        item = by_id.get(avito_id)
        check(f"A: {avito_id} present", item is not None)
        if item is None:
            continue
        check(f"A: {avito_id} score", item.get("ai_score") == score, str(item.get("ai_score")))
        check(f"A: {avito_id} verdict", item.get("ai_verdict") == verdict, str(item.get("ai_verdict")))
    none_item = by_id.get("ui-none")
    check("A: unanalyzed present", none_item is not None)
    if none_item is not None:
        check("A: unanalyzed score is None", none_item.get("ai_score") is None)
        check("A: unanalyzed verdict is None", none_item.get("ai_verdict") is None)
    check(
        "A: price changes expose ai fields",
        all("ai_score" in item and "ai_verdict" in item for item in events["price_changes"]),
    )
    check(
        "A: reservation changes expose ai fields",
        all(
            "ai_score" in item and "ai_verdict" in item
            for item in events["reservation_changes"]
        ),
    )


# ----------------------------------------------------------------------
# B — /api/stats returns the same AI fields
# ----------------------------------------------------------------------
def test_b_api() -> None:
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.get("/api/stats")
    check("B: stats 200", response.status_code == 200, response.text)
    events = response.json()["events"]
    by_id = {item["avito_id"]: item for item in events["new_listings"]}
    for avito_id, score, verdict, _ in VERDICTS:
        item = by_id.get(avito_id, {})
        check(f"B: {avito_id} score", item.get("ai_score") == score, str(item.get("ai_score")))
        check(f"B: {avito_id} verdict", item.get("ai_verdict") == verdict, str(item.get("ai_verdict")))
    check(
        "B: unanalyzed score is None",
        by_id.get("ui-none", {}).get("ai_score") is None,
    )
    check(
        "B: unanalyzed verdict is None",
        by_id.get("ui-none", {}).get("ai_verdict") is None,
    )


# ----------------------------------------------------------------------
# C — the "Готов к отправке" column is gone
# ----------------------------------------------------------------------
def test_c_column_removed() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    # The listings table header only (the filter label keeps its own text).
    start = html.index('id="listings-table"')
    header_start = html.rindex("<thead>", 0, start)
    header_end = html.index("</thead>", header_start)
    header = html[header_start:header_end]
    check(
        "C: no ready header",
        "Готов" not in header,
        header,
    )
    check(
        "C: no ready cell in listings row",
        "triBadge(x.ready_to_ship)" not in js,
        "row cell still present",
    )
    check("C: colspan is 8", 'colspan="8"' in js, "colspan not updated")
    check(
        "C: ready filter kept",
        'id="filter-ready"' in html,
        "filter must stay",
    )
    check(
        "C: ready data still in detail card",
        "Готов к отправке" in js and "triBadge(l.ready_to_ship)" in js,
        "detail card must keep the value",
    )
    check(
        "C: eight header cells",
        header.count("<th class=") == 8,
        str(header.count("<th class=")),
    )


# ----------------------------------------------------------------------
# D — the dashboard renders the AI badge
# ----------------------------------------------------------------------
def test_d_dashboard_js() -> None:
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    start = js.index("async function loadDashboard")
    end = js.index("let searchesCache", start)
    dashboard = js[start:end]
    check(
        "D: new listings use aiScoreBadge",
        "aiScoreBadge(x)" in dashboard,
        "aiScoreBadge missing",
    )
    check(
        "D: three event lists use aiScoreBadge",
        dashboard.count("aiScoreBadge(x)") >= 3,
        str(dashboard.count("aiScoreBadge(x)")),
    )
    check(
        "D: aiBadge helper exists",
        "function aiBadge" in js,
    )
    for verdict, cls in (
        ("priority", "ok"),
        ("interesting", "ok"),
        ("questionable", "warn"),
        ("uninteresting", "danger"),
    ):
        check(
            f"D: {verdict} class {cls}",
            f'{verdict}: "{cls}"' in js,
            "class map missing",
        )
    check(
        "D: neutral placeholder",
        'if (!item.ai_verdict) return `<span class="muted">—</span>`;' in js,
        "placeholder missing",
    )


# ----------------------------------------------------------------------
# E — AI data is not modified and the provider is not called
# ----------------------------------------------------------------------
def test_e_no_side_effects() -> None:
    before = ai_rows()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    with patch.object(
        ai_provider, "chat_completion", side_effect=AssertionError("AI called")
    ) as chat_mock, patch.object(
        ai_analysis_service,
        "analyze_listing_and_save",
        side_effect=AssertionError("AI called"),
    ) as analyze_mock:
        for _ in range(3):
            response = client.get("/api/stats")
            check("E: stats 200", response.status_code == 200, response.text)
        response = client.get("/listings")
        check("E: listings page 200", response.status_code == 200)
    check("E: provider not called", chat_mock.call_count == 0, str(chat_mock.call_count))
    check("E: analysis not called", analyze_mock.call_count == 0, str(analyze_mock.call_count))
    after = ai_rows()
    check("E: ai_analyses unchanged", before == after, f"{len(before)} -> {len(after)}")
    check("E: five analyses", len(after) == 4, str(len(after)))


# ----------------------------------------------------------------------
# F — browser: dashboard shows score, verdict and neutral placeholder
# ----------------------------------------------------------------------
def test_f_browser() -> None:
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        check("F: server started", False)
        return
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-new .event")

            texts = page.locator("#events-new .event").all_inner_texts()
            joined = "\n".join(texts)
            badges = page.locator("#events-new .badge[title]")
            check("F: four AI badges", badges.count() == 4, str(badges.count()))
            badge_texts = [
                badges.nth(index).inner_text().strip()
                for index in range(badges.count())
            ]
            for _, score, verdict, _ in VERDICTS:
                check(
                    f"F: {verdict} score badge",
                    any(
                        badge_texts[i] == str(score)
                        and (badges.nth(i).get_attribute("title") or "")
                        == verdict
                        for i in range(badges.count())
                    ),
                    str(badge_texts),
                )
            check(
                "F: unanalyzed shows dash",
                "Listing ui-none" in joined and "—" in joined,
                joined[:400],
            )

            classes = [
                badges.nth(index).get_attribute("class") or ""
                for index in range(badges.count())
            ]
            for _, _, verdict, cls in VERDICTS:
                check(
                    f"F: {verdict} badge class",
                    any(verdict in (badges.nth(i).get_attribute("title") or "")
                        and cls in classes[i]
                        for i in range(badges.count())),
                    str(classes),
                )

            # The listings page must not render the removed column.
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table tr")
            headers = page.locator("#listings-table").locator(
                "xpath=ancestor::table"
            ).locator("th").all_inner_texts()
            headers_upper = [item.upper() for item in headers]
            check(
                "F: no ready header in browser",
                not any("ГОТОВ" in item for item in headers_upper),
                str(headers),
            )
            check(
                "F: eight columns in browser",
                len(headers) == 8,
                str(len(headers)),
            )
            check(
                "F: AI column present",
                "AI" in headers_upper,
                str(headers),
            )

            # Narrow viewport: the table scrolls inside its wrapper, the page
            # itself must not gain a horizontal scrollbar.
            page.set_viewport_size({"width": 480, "height": 900})
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table tr")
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
                "F: narrow no page scroll",
                metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                str(metrics),
            )
            check(
                "F: narrow table scrolls in wrapper",
                metrics["wrapOverflow"] in ("auto", "scroll"),
                str(metrics),
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def main() -> int:
    prepare_db()
    try:
        test_a_events()
        test_b_api()
        test_c_column_removed()
        test_d_dashboard_js()
        test_e_no_side_effects()
        test_f_browser()
    finally:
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
