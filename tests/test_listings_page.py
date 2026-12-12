#!/usr/bin/env python3
"""Tests A–P for the UI-4 listings page.

The tests use temporary databases, a local uvicorn server and headless
Chromium.  They never call Avito, Telegram or an AI provider.
"""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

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

import avito_db  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_listings_page.db"
PORT = 8786
BASE = f"http://127.0.0.1:{PORT}"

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


def add_listing(
    conn,
    avito_id,
    title,
    *,
    price=1000,
    location="Москва",
    first_seen_at=None,
    reserved=False,
    shipping=True,
    ready=None,
    published_at=None,
    last_price_change_at=None,
):
    first_seen_at = first_seen_at or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    with conn:
        conn.execute(
            "INSERT INTO listings("
            "avito_id, title, price, url, location, published_at, "
            "first_seen_at, last_seen_at, last_price_change_at, status, "
            "is_reserved, shipping_available, ready_to_ship) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                avito_id,
                title,
                price,
                f"https://www.avito.ru/item/{avito_id}",
                location,
                published_at,
                first_seen_at,
                first_seen_at,
                last_price_change_at,
                None if reserved is None else int(reserved),
                None if shipping is None else int(shipping),
                None if ready is None else int(ready),
            ),
        )


def link(conn, avito_id, search_id):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO listing_searches("
            "avito_id, search_id, first_found_at, last_found_at) "
            "VALUES(?, ?, ?, ?)",
            (avito_id, search_id, now, now),
        )


def add_analysis(conn, profile_id, avito_id, score, verdict):
    avito_db.upsert_ai_analysis(
        conn,
        avito_id,
        profile_id,
        1,
        "m",
        "1.0",
        {
            "score": score,
            "verdict": verdict,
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


def prepare_db(count: int = 6) -> None:
    # The UI tests reuse one database while the local server is running, so
    # reset the tables instead of deleting the file (Windows keeps it locked).
    if DB_PATH.exists():
        conn = avito_db.connect(DB_PATH)
        try:
            with conn:
                for table in (
                    "telegram_outbox",
                    "ai_analyses",
                    "listing_searches",
                    "price_history",
                    "listing_status_history",
                    "scan_history",
                    "listings",
                    "search_queries",
                    "ai_profiles",
                ):
                    conn.execute(f"DELETE FROM {table}")
        finally:
            conn.close()
    else:
        conn = avito_db.connect(DB_PATH)
        try:
            avito_db.init_db(conn)
        finally:
            conn.close()
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.set_display_timezone(conn, "Europe/Moscow")
        profile_id = avito_db.create_ai_profile(conn, "router", "", "prompt")
        search_one = avito_db.create_search(
            conn, "Первый поиск", "https://example.test/1", 60
        )
        search_two = avito_db.create_search(
            conn, "Второй поиск", "https://example.test/2", 60
        )
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=3)).isoformat(timespec="seconds")
        recent = (now - timedelta(hours=2)).isoformat(timespec="seconds")
        for index in range(count):
            avito_id = f"list-{index + 1}"
            add_listing(
                conn,
                avito_id,
                f"Объявление {index + 1}",
                price=1000 + index * 100,
                location="Москва" if index % 2 == 0 else "Казань",
                first_seen_at=recent if index < 2 else old,
                reserved=index % 3 == 0,
                shipping=index % 3 != 1,
                ready=None if index % 2 else True,
                published_at="2026-12-01T00:00:00+03:00" if index % 2 == 0 else None,
                last_price_change_at=old if index == 0 else None,
            )
            link(conn, avito_id, search_one if index % 2 == 0 else search_two)
        add_analysis(conn, profile_id, "list-1", 80, "priority")
        add_analysis(conn, profile_id, "list-2", 65, "interesting")
        add_analysis(conn, profile_id, "list-3", 20, "uninteresting")
    finally:
        conn.close()


def api_listings(**params) -> dict:
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/listings", params=params)
    check(
        f"API: listings {params}",
        response.status_code == 200,
        response.text[:200],
    )
    return response.json()


def test_a_summary() -> None:
    prepare_db()
    data = api_listings(page_size=100)
    summary = data["summary"]
    check("A: summary total", summary["total"] == 6, str(summary))
    check("A: summary new 24h", summary["new_24h"] == 2, str(summary))
    check("A: summary reserved", summary["reserved"] == 2, str(summary))
    check("A: summary analyzed", summary["analyzed"] == 3, str(summary))
    filtered = api_listings(reserved="true", page_size=100)
    check(
        "A: summary independent of filters",
        filtered["summary"] == summary,
        f"{filtered['summary']} / {summary}",
    )


def test_b_filters() -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        search_ids = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM search_queries ORDER BY id"
            ).fetchall()
        ]
    finally:
        conn.close()
    first_search = search_ids[0]
    check(
        "B: search filter",
        api_listings(search_id=first_search, page_size=100)["total"] == 3,
        str(api_listings(search_id=first_search, page_size=100)["total"]),
    )
    check(
        "B: price min",
        api_listings(price_min=1200, page_size=100)["total"] == 4,
        str(api_listings(price_min=1200, page_size=100)["total"]),
    )
    check(
        "B: price max",
        api_listings(price_max=1200, page_size=100)["total"] == 3,
        str(api_listings(price_max=1200, page_size=100)["total"]),
    )
    check(
        "B: location",
        api_listings(location="Казань", page_size=100)["total"] == 3,
        str(api_listings(location="Казань", page_size=100)["total"]),
    )
    check(
        "B: reserved true",
        api_listings(reserved="true", page_size=100)["total"] == 2,
        str(api_listings(reserved="true", page_size=100)["total"]),
    )
    check(
        "B: reserved false",
        api_listings(reserved="false", page_size=100)["total"] == 4,
        str(api_listings(reserved="false", page_size=100)["total"]),
    )
    check(
        "B: shipping false",
        api_listings(shipping="false", page_size=100)["total"] == 2,
        str(api_listings(shipping="false", page_size=100)["total"]),
    )
    check(
        "B: ready true",
        api_listings(ready="true", page_size=100)["total"] == 3,
        str(api_listings(ready="true", page_size=100)["total"]),
    )
    check(
        "B: ai verdict",
        api_listings(ai_verdict="priority", page_size=100)["total"] == 1,
        str(api_listings(ai_verdict="priority", page_size=100)["total"]),
    )
    check(
        "B: ai score min",
        api_listings(ai_score_min=60, page_size=100)["total"] == 2,
        str(api_listings(ai_score_min=60, page_size=100)["total"]),
    )
    check(
        "B: ai score max",
        api_listings(ai_score_max=30, page_size=100)["total"] == 1,
        str(api_listings(ai_score_max=30, page_size=100)["total"]),
    )
    check(
        "B: ai analyzed true",
        api_listings(ai_analyzed="true", page_size=100)["total"] == 3,
        str(api_listings(ai_analyzed="true", page_size=100)["total"]),
    )
    check(
        "B: ai analyzed false",
        api_listings(ai_analyzed="false", page_size=100)["total"] == 3,
        str(api_listings(ai_analyzed="false", page_size=100)["total"]),
    )
    check(
        "B: new only",
        api_listings(new_only="true", page_size=100)["total"] == 2,
        str(api_listings(new_only="true", page_size=100)["total"]),
    )
    check(
        "B: price changed",
        api_listings(price_changed="true", page_size=100)["total"] == 1,
        str(api_listings(price_changed="true", page_size=100)["total"]),
    )


def test_c_sorting() -> None:
    prepare_db()
    first_seen = api_listings(sort="first_seen_desc", page_size=100)["items"]
    check(
        "C: first seen desc",
        first_seen[0]["avito_id"] == "list-1",
        str([item["avito_id"] for item in first_seen]),
    )
    price_asc = api_listings(sort="price_asc", page_size=100)["items"]
    check(
        "C: price asc",
        [item["price"] for item in price_asc]
        == sorted(item["price"] for item in price_asc),
        str([item["price"] for item in price_asc]),
    )
    price_desc = api_listings(sort="price_desc", page_size=100)["items"]
    check(
        "C: price desc",
        [item["price"] for item in price_desc]
        == sorted((item["price"] for item in price_desc), reverse=True),
        str([item["price"] for item in price_desc]),
    )
    published = api_listings(sort="published_desc", page_size=100)["items"]
    check(
        "C: published desc",
        published[0]["published_at"] is not None,
        str(published[0].get("published_at")),
    )


def test_d_pagination() -> None:
    prepare_db(count=30)
    first = api_listings(page=1, page_size=10)
    second = api_listings(page=2, page_size=10)
    check("D: total 30", first["total"] == 30, str(first["total"]))
    check("D: pages 3", first["pages"] == 3, str(first["pages"]))
    check("D: page 1 size", len(first["items"]) == 10, str(len(first["items"])))
    check("D: page 2 size", len(second["items"]) == 10, str(len(second["items"])))
    check(
        "D: pages differ",
        first["items"][0]["avito_id"] != second["items"][0]["avito_id"],
        f"{first['items'][0]['avito_id']} / {second['items'][0]['avito_id']}",
    )


def test_e_empty() -> None:
    prepare_db()
    data = api_listings(location="Несуществующий", page_size=100)
    check("E: empty total", data["total"] == 0, str(data["total"]))
    check("E: empty items", data["items"] == [], str(data["items"]))
    check("E: empty pages", data["pages"] == 0, str(data["pages"]))


def test_f_no_fake_filters() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    for params in (
        {"sort": "unknown"},
        {"ai_verdict": "unknown"},
        {"reserved": "maybe"},
        {"shipping": "maybe"},
        {"ready": "maybe"},
    ):
        response = client.get("/api/listings", params=params)
        check(
            f"F: rejects {params}",
            response.status_code == 422,
            str(response.status_code),
        )


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def test_g_ui_layout(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    check("G: summary visible", page.locator("#listings-summary").is_visible())
    check(
        "G: summary values",
        page.inner_text("#summary-total") == "6",
        page.inner_text("#summary-total"),
    )
    check(
        "G: eight headers",
        page.locator("#listings-table").locator(
            "xpath=ancestor::table"
        ).locator("th").count() == 8,
        str(
            page.locator("#listings-table")
            .locator("xpath=ancestor::table")
            .locator("th")
            .count()
        ),
    )
    check(
        "G: six rows",
        page.locator("#listings-table tr").count() == 6,
        str(page.locator("#listings-table tr").count()),
    )
    check(
        "G: status dots",
        page.locator("#listings-table .listing-status.compact").count() == 6,
        str(page.locator("#listings-table .listing-status.compact").count()),
    )
    check(
        "G: AI badges",
        page.locator("#listings-table .badge[title]").count() == 3,
        str(page.locator("#listings-table .badge[title]").count()),
    )
    check(
        "G: detail action",
        page.locator('#listings-table a[title="Открыть карточку"]').count() == 6,
        str(page.locator('#listings-table a[title="Открыть карточку"]').count()),
    )
    check(
        "G: Avito action",
        page.locator('#listings-table a[title="Открыть на Avito"]').count() == 6,
        str(page.locator('#listings-table a[title="Открыть на Avito"]').count()),
    )
    check("G: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_h_ui_filters(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    page.select_option("#filter-reserved", "true")
    page.click('#listing-filters button[type="submit"]')
    page.wait_for_timeout(300)
    check(
        "H: reserved filter rows",
        page.locator("#listings-table tr").count() == 2,
        str(page.locator("#listings-table tr").count()),
    )
    check(
        "H: active filter count",
        page.inner_text("#filter-count") == "1",
        page.inner_text("#filter-count"),
    )
    page.click("#reset-listing-filters")
    page.wait_for_timeout(300)
    check(
        "H: reset rows",
        page.locator("#listings-table tr").count() == 6,
        str(page.locator("#listings-table tr").count()),
    )
    check(
        "H: reset count hidden",
        page.locator("#filter-count").is_hidden(),
    )
    context.close()


def test_i_ui_advanced(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    check(
        "I: advanced hidden",
        page.locator("#advanced-filters").is_hidden(),
    )
    page.click("#toggle-advanced-filters")
    check(
        "I: advanced visible",
        page.locator("#advanced-filters").is_visible(),
    )
    page.select_option("#filter-ai-verdict", "priority")
    page.click('#listing-filters button[type="submit"]')
    page.wait_for_timeout(300)
    check(
        "I: advanced filter rows",
        page.locator("#listings-table tr").count() == 1,
        str(page.locator("#listings-table tr").count()),
    )
    check(
        "I: advanced count",
        page.inner_text("#filter-count") == "1",
        page.inner_text("#filter-count"),
    )
    context.close()


def test_j_ui_pagination(browser) -> None:
    prepare_db(count=60)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    check(
        "J: page 1 rows",
        page.locator("#listings-table tr").count() == 25,
        str(page.locator("#listings-table tr").count()),
    )
    page.select_option("#filter-reserved", "false")
    page.click('#listing-filters button[type="submit"]')
    page.wait_for_timeout(300)
    page.click('#listings-pagination button[data-page="2"]')
    page.wait_for_timeout(300)
    check(
        "J: page 2 rows",
        page.locator("#listings-table tr").count() > 0,
        str(page.locator("#listings-table tr").count()),
    )
    check(
        "J: filter kept",
        page.input_value("#filter-reserved") == "false",
        page.input_value("#filter-reserved"),
    )
    check(
        "J: pagination text",
        "Страница 2" in page.inner_text("#listings-pagination"),
        page.inner_text("#listings-pagination"),
    )
    context.close()


def test_k_ui_empty(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    page.fill("#filter-location", "Несуществующий")
    page.click('#listing-filters button[type="submit"]')
    page.wait_for_timeout(300)
    check(
        "K: empty state",
        "Ничего не найдено" in page.inner_text("#listings-table"),
        page.inner_text("#listings-table"),
    )
    check(
        "K: empty reset",
        page.locator("#empty-reset-filters").count() == 1,
    )
    page.click("#empty-reset-filters")
    page.wait_for_timeout(300)
    check(
        "K: reset from empty",
        page.locator("#listings-table tr").count() == 6,
        str(page.locator("#listings-table tr").count()),
    )
    context.close()


def test_l_ui_actions(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    detail = page.locator('#listings-table a[title="Открыть карточку"]').first
    check(
        "L: detail href",
        detail.get_attribute("href").startswith("/listings/"),
        str(detail.get_attribute("href")),
    )
    avito = page.locator('#listings-table a[title="Открыть на Avito"]').first
    check(
        "L: Avito href",
        avito.get_attribute("href").startswith("https://www.avito.ru/"),
        str(avito.get_attribute("href")),
    )
    check(
        "L: Avito new tab",
        avito.get_attribute("target") == "_blank",
        str(avito.get_attribute("target")),
    )
    check(
        "L: no delete action",
        page.locator('#listings-table [title="Удалить"]').count() == 0,
    )
    detail.click()
    page.wait_for_url(f"{BASE}/listings/list-1")
    check("L: detail navigation", page.url.endswith("/listings/list-1"), page.url)
    context.close()


def test_m_ui_themes(browser) -> None:
    prepare_db()
    colors = {}
    for scheme in ("light", "dark"):
        context = browser.new_context(
            color_scheme=scheme, viewport={"width": 1440, "height": 1000}
        )
        page = context.new_page()
        goto(page, "/listings")
        page.wait_for_selector("#listings-table tr")
        colors[scheme] = page.evaluate(
            """() => ({
              body: getComputedStyle(document.body).backgroundColor,
              summary: getComputedStyle(
                document.querySelector('.listings-summary')
              ).backgroundColor,
              row: getComputedStyle(document.querySelector('#listings-table tr')).backgroundColor,
            })"""
        )
        context.close()
    check(
        "M: themes differ",
        colors["light"]["body"] != colors["dark"]["body"],
        str(colors),
    )
    check(
        "M: summary differs",
        colors["light"]["summary"] != colors["dark"]["summary"],
        str(colors),
    )
    context.close()


def test_n_ui_responsive(browser) -> None:
    prepare_db()
    for width in (1440, 768, 375):
        context = browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme="light"
        )
        page = context.new_page()
        goto(page, "/listings")
        page.wait_for_selector("#listings-table tr")
        metrics = page.evaluate(
            """() => ({
              pageScrollWidth: document.documentElement.scrollWidth,
              viewportWidth: window.innerWidth,
              rows: document.querySelectorAll('#listings-table tr').length,
              summary: Boolean(document.querySelector('#listings-summary')),
              filters: Boolean(document.querySelector('#listing-filters')),
            })"""
        )
        check(
            f"N: {width}px no overflow",
            metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
            str(metrics),
        )
        check(f"N: {width}px rows", metrics["rows"] == 6, str(metrics))
        check(f"N: {width}px summary", metrics["summary"], str(metrics))
        check(f"N: {width}px filters", metrics["filters"], str(metrics))
        context.close()


def test_o_ui_no_js_errors(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console",
        lambda message: errors.append(message.text)
        if message.type == "error" and "favicon" not in message.text.lower()
        else None,
    )
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    page.click("#toggle-advanced-filters")
    page.select_option("#filter-ai-verdict", "priority")
    page.click('#listing-filters button[type="submit"]')
    page.wait_for_timeout(300)
    page.click("#reset-listing-filters")
    page.wait_for_timeout(300)
    page.click("#theme-toggle")
    page.wait_for_timeout(150)
    check("O: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_p_ui_no_dangerous_actions(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings")
    page.wait_for_selector("#listings-table tr")
    check(
        "P: no delete buttons",
        page.locator('#listings-table button[title="Удалить"]').count() == 0,
    )
    check(
        "P: no confirmation dialogs",
        page.locator("#listings-table [data-confirm]").count() == 0,
    )
    context.close()


def main() -> int:
    test_a_summary()
    test_b_filters()
    test_c_sorting()
    test_d_pagination()
    test_e_empty()
    test_f_no_fake_filters()

    prepare_db()
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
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
            try:
                test_g_ui_layout(browser)
                test_h_ui_filters(browser)
                test_i_ui_advanced(browser)
                test_j_ui_pagination(browser)
                test_k_ui_empty(browser)
                test_l_ui_actions(browser)
                test_m_ui_themes(browser)
                test_n_ui_responsive(browser)
                test_o_ui_no_js_errors(browser)
                test_p_ui_no_dangerous_actions(browser)
            finally:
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
