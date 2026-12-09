#!/usr/bin/env python3
"""Tests A–N for the UI-5 searches, AI profiles and history pages.

The tests use temporary databases, a local uvicorn server and headless
Chromium.  They never call Avito, Telegram or an AI provider.
"""

from __future__ import annotations

import json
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

DB_PATH = ROOT / "tests" / "_ui_pages.db"
PORT = 8788
BASE = f"http://127.0.0.1:{PORT}"
API_KEY = "secret-key-ui5"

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


def add_scan(conn, started_at, finished_at, status, errors=None, cards=0, new=0):
    with conn:
        conn.execute(
            "INSERT INTO scan_history("
            "started_at, finished_at, status, cards_found, new_listings, errors"
            ") VALUES(?, ?, ?, ?, ?, ?)",
            (
                started_at,
                finished_at,
                status,
                cards,
                new,
                json.dumps(errors or [], ensure_ascii=False),
            ),
        )


def prepare_db() -> None:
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
        avito_db.set_ai_settings(
            conn,
            provider_name="Local",
            base_url="http://127.0.0.1:8080/v1",
            model="test-model",
            api_key=API_KEY,
        )
        profile_id = avito_db.create_ai_profile(
            conn,
            "UI Routers",
            "MediaTek Filogic",
            "Интересуют роутеры на MediaTek Filogic с OpenWrt.",
        )
        search_one = avito_db.create_search(
            conn,
            "Первый поиск",
            "https://example.test/1",
            60,
            ai_profile_id=profile_id,
            telegram_enabled=True,
            ai_filter_enabled=True,
            ai_min_score=30,
        )
        avito_db.create_search(
            conn,
            "Второй поиск",
            "https://example.test/2",
            120,
            enabled=False,
            telegram_enabled=False,
        )
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(hours=1)).isoformat(timespec="seconds")
        old = (now - timedelta(days=2)).isoformat(timespec="seconds")
        with conn:
            conn.execute(
                "INSERT INTO listings("
                "avito_id, title, price, url, location, first_seen_at, "
                "last_seen_at, status, is_reserved, shipping_available) "
                "VALUES('ui5-1', 'Роутер UI5', 1000, "
                "'https://www.avito.ru/item/ui5-1', 'Москва', ?, ?, "
                "'active', 0, 1)",
                (recent, recent),
            )
            conn.execute(
                "INSERT OR IGNORE INTO listing_searches("
                "avito_id, search_id, first_found_at, last_found_at) "
                "VALUES('ui5-1', ?, ?, ?)",
                (search_one, recent, recent),
            )
        add_scan(conn, old, old, "success", cards=10, new=2)
        add_scan(conn, recent, recent, "failed", errors=["boom"], cards=0, new=0)
        add_scan(conn, recent, None, "running", cards=0, new=0)
    finally:
        conn.close()


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def test_a_searches_api() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/searches")
    check("A: searches 200", response.status_code == 200, response.text[:200])
    searches = response.json()
    check("A: two searches", len(searches) == 2, str(len(searches)))
    first = searches[0]
    check("A: listing count", first["listing_count"] == 1, str(first))
    check("A: telegram flag", first["telegram_enabled"] is True, str(first))
    check("A: ai filter flag", first["ai_filter_enabled"] is True, str(first))
    check("A: ai profile name", first["ai_profile_name"] == "UI Routers", str(first))
    check(
        "A: disabled search",
        not searches[1]["enabled"],
        str(searches[1]),
    )


def test_b_scans_api() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/scans")
    check("B: scans 200", response.status_code == 200, response.text[:200])
    data = response.json()
    summary = data["summary"]
    check("B: summary total", summary["total"] == 3, str(summary))
    check("B: summary success", summary["success"] == 1, str(summary))
    check("B: summary failed", summary["failed"] == 1, str(summary))
    check("B: summary running", summary["running"] == 1, str(summary))
    check("B: three items", len(data["items"]) == 3, str(len(data["items"])))


def test_c_ai_profiles_api() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/ai/profiles")
    check("C: profiles 200", response.status_code == 200, response.text[:200])
    profiles = response.json()
    check("C: one profile", len(profiles) == 1, str(len(profiles)))
    check("C: usage count", profiles[0]["usage_count"] == 1, str(profiles[0]))
    check("C: prompt present in API", "prompt" in profiles[0], str(profiles[0].keys()))


def test_d_secrets_api() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/settings/ai")
    check("D: settings 200", response.status_code == 200, response.text[:200])
    data = response.json()
    check("D: key configured", data["api_key_configured"] is True, str(data))
    check("D: no key in response", API_KEY not in response.text, response.text[:200])


def test_e_searches_ui(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/searches")
    page.wait_for_selector("#searches-table tr")
    check(
        "E: summary total",
        page.inner_text("#searches-total") == "2",
        page.inner_text("#searches-total"),
    )
    check(
        "E: summary active",
        page.inner_text("#searches-active") == "1",
        page.inner_text("#searches-active"),
    )
    check(
        "E: summary disabled",
        page.inner_text("#searches-disabled") == "1",
        page.inner_text("#searches-disabled"),
    )
    check(
        "E: summary listings",
        page.inner_text("#searches-listings") == "1",
        page.inner_text("#searches-listings"),
    )
    check(
        "E: listing count in row",
        "1 объявлений" in page.inner_text("#searches-table"),
        page.inner_text("#searches-table")[:300],
    )
    check(
        "E: telegram badge",
        "TG вкл" in page.inner_text("#searches-table"),
        page.inner_text("#searches-table")[:300],
    )
    check(
        "E: ai filter badge",
        "AI-фильтр" in page.inner_text("#searches-table"),
        page.inner_text("#searches-table")[:300],
    )
    check(
        "E: ai profile name",
        "UI Routers" in page.inner_text("#searches-table"),
        page.inner_text("#searches-table")[:300],
    )
    check(
        "E: four actions",
        page.locator("#searches-table .icon-btn").count() == 8,
        str(page.locator("#searches-table .icon-btn").count()),
    )
    check("E: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_f_searches_actions(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/searches")
    page.wait_for_selector("#searches-table tr")
    page.click("#add-search")
    page.wait_for_selector("#search-modal:not(.hidden)")
    page.fill("#search-name", "Новый поиск")
    page.fill("#search-url", "https://example.test/new")
    page.click("#search-form button[type=submit]")
    page.wait_for_function(
        "document.querySelector('#searches-table').textContent.includes('Новый поиск')"
    )
    check("F: search created", True)
    row = page.locator("#searches-table tr", has_text="Новый поиск")
    row.locator('button[data-action="toggle"]').click()
    page.wait_for_function(
        "document.querySelector('#searches-table').textContent.includes('выкл')"
    )
    check("F: search toggled", True)
    page.on("dialog", lambda dialog: dialog.accept())
    row = page.locator("#searches-table tr", has_text="Новый поиск")
    row.locator('button[data-action="delete"]').click()
    page.wait_for_function(
        "!document.querySelector('#searches-table').textContent.includes('Новый поиск')"
    )
    check("F: search deleted", True)
    context.close()


def test_g_ai_profiles_ui(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/ai-profiles")
    page.wait_for_selector("#ai-profiles-table .ai-profile-card")
    check(
        "G: summary total",
        page.inner_text("#ai-profiles-total") == "1",
        page.inner_text("#ai-profiles-total"),
    )
    check(
        "G: summary used",
        page.inner_text("#ai-profiles-used") == "1",
        page.inner_text("#ai-profiles-used"),
    )
    check(
        "G: provider model",
        "test-model" in page.inner_text("#ai-provider-state"),
        page.inner_text("#ai-provider-state"),
    )
    check(
        "G: provider endpoint",
        "127.0.0.1:8080" in page.inner_text("#ai-provider-state"),
        page.inner_text("#ai-provider-state"),
    )
    check(
        "G: no API key",
        API_KEY not in page.content(),
        "secret leaked",
    )
    check(
        "G: profile card",
        page.locator("#ai-profiles-table .ai-profile-card").count() == 1,
        str(page.locator("#ai-profiles-table .ai-profile-card").count()),
    )
    card_text = page.inner_text("#ai-profiles-table")
    check("G: profile name", "UI Routers" in card_text, card_text[:300])
    check("G: usage count", "Поисков: 1" in card_text, card_text[:300])
    check(
        "G: prompt not fully shown",
        "Интересуют роутеры на MediaTek Filogic с OpenWrt." not in card_text,
        card_text[:300],
    )
    check(
        "G: four actions",
        page.locator("#ai-profiles-table button[data-ai-action]").count() == 4,
        str(page.locator("#ai-profiles-table button[data-ai-action]").count()),
    )
    check("G: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_h_ai_profiles_actions(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/ai-profiles")
    page.wait_for_selector("#ai-profiles-table .ai-profile-card")
    page.click("#add-ai-profile")
    page.wait_for_selector("#ai-profile-modal:not(.hidden)")
    page.fill("#ai-profile-name", "Новый профиль")
    page.fill("#ai-profile-description", "Описание")
    page.fill("#ai-profile-prompt", "Критерии нового профиля")
    page.click("#ai-profile-form button[type=submit]")
    page.wait_for_function(
        "document.querySelector('#ai-profiles-table').textContent.includes('Новый профиль')"
    )
    check("H: profile created", True)
    card = page.locator(
        "#ai-profiles-table .ai-profile-card", has_text="Новый профиль"
    )
    card.locator('button[data-ai-action="toggle"]').click()
    page.wait_for_function(
        "document.querySelector('#ai-profiles-table').textContent.includes('выкл')"
    )
    check("H: profile toggled", True)
    page.on("dialog", lambda dialog: dialog.accept())
    card = page.locator(
        "#ai-profiles-table .ai-profile-card", has_text="Новый профиль"
    )
    card.locator('button[data-ai-action="delete"]').click()
    page.wait_for_function(
        "!document.querySelector('#ai-profiles-table').textContent.includes('Новый профиль')"
    )
    check("H: profile deleted", True)
    context.close()


def test_i_history_ui(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/history")
    page.wait_for_selector("#scans-table tr")
    check(
        "I: summary total",
        page.inner_text("#history-total") == "3",
        page.inner_text("#history-total"),
    )
    check(
        "I: summary success",
        page.inner_text("#history-success") == "1",
        page.inner_text("#history-success"),
    )
    check(
        "I: summary failed",
        page.inner_text("#history-failed") == "1",
        page.inner_text("#history-failed"),
    )
    check(
        "I: summary running",
        page.inner_text("#history-running") == "1",
        page.inner_text("#history-running"),
    )
    text = page.inner_text("#scans-table")
    check("I: success badge", "успех" in text, text[:300])
    check("I: error badge", "ошибка" in text, text[:300])
    check("I: running badge", "выполняется" in text, text[:300])
    check("I: error text", "boom" in text, text[:300])
    check("I: result text", "карточек" in text, text[:300])
    check("I: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_j_history_filters(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/history")
    page.wait_for_selector("#scans-table tr")
    page.select_option("#scan-status", "failed")
    page.click('#scan-filters button[type="submit"]')
    page.wait_for_timeout(300)
    check(
        "J: failed filter rows",
        page.locator("#scans-table tr").count() == 1,
        str(page.locator("#scans-table tr").count()),
    )
    check(
        "J: failed filter text",
        "ошибка" in page.inner_text("#scans-table"),
        page.inner_text("#scans-table")[:200],
    )
    page.click("#reset-scan-filters")
    page.wait_for_timeout(300)
    check(
        "J: reset rows",
        page.locator("#scans-table tr").count() == 3,
        str(page.locator("#scans-table tr").count()),
    )
    check(
        "J: reset status",
        page.input_value("#scan-status") == "",
        page.input_value("#scan-status"),
    )
    context.close()


def test_k_themes(browser) -> None:
    prepare_db()
    for path in ("/searches", "/ai-profiles", "/history"):
        colors = {}
        for scheme in ("light", "dark"):
            context = browser.new_context(
                color_scheme=scheme, viewport={"width": 1440, "height": 1000}
            )
            page = context.new_page()
            goto(page, path)
            page.wait_for_timeout(200)
            colors[scheme] = page.evaluate(
                "() => getComputedStyle(document.body).backgroundColor"
            )
            context.close()
        check(
            f"K: {path} themes differ",
            colors["light"] != colors["dark"],
            str(colors),
        )


def test_l_responsive(browser) -> None:
    prepare_db()
    for width in (1440, 768, 375):
        for path in ("/searches", "/ai-profiles", "/history"):
            context = browser.new_context(
                viewport={"width": width, "height": 900}, color_scheme="light"
            )
            page = context.new_page()
            goto(page, path)
            page.wait_for_timeout(200)
            metrics = page.evaluate(
                """() => ({
                  pageScrollWidth: document.documentElement.scrollWidth,
                  viewportWidth: window.innerWidth,
                })"""
            )
            check(
                f"L: {width}px {path} no overflow",
                metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                str(metrics),
            )
            context.close()


def test_m_no_js_errors(browser) -> None:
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
    for path in ("/searches", "/ai-profiles", "/history"):
        goto(page, path)
        page.wait_for_timeout(200)
    page.click("#theme-toggle")
    page.wait_for_timeout(150)
    check("M: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_n_secrets(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/ai-profiles")
    page.wait_for_selector("#ai-profiles-table .ai-profile-card")
    content = page.content()
    check("N: no API key in HTML", API_KEY not in content, "secret leaked")
    check(
        "N: no API key in JS",
        API_KEY not in (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8"),
        "secret leaked",
    )
    context.close()


def test_o_url_schemes(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/searches")
    page.wait_for_selector("#searches-table")
    check(
        "O: javascript rejected",
        page.evaluate("avitoUrl('javascript:alert(1)')") == "",
        str(page.evaluate("avitoUrl('javascript:alert(1)')")),
    )
    check(
        "O: data rejected",
        page.evaluate("avitoUrl('data:text/html,<b>x</b>')") == "",
        str(page.evaluate("avitoUrl('data:text/html,<b>x</b>')")),
    )
    check(
        "O: https kept",
        page.evaluate("avitoUrl('https://example.test/1')")
        == "https://example.test/1",
    )
    check(
        "O: relative prefixed",
        page.evaluate("avitoUrl('/item/1')")
        == "https://www.avito.ru/item/1",
    )
    context.close()


def main() -> int:
    test_a_searches_api()
    test_b_scans_api()
    test_c_ai_profiles_api()
    test_d_secrets_api()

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
                test_e_searches_ui(browser)
                test_f_searches_actions(browser)
                test_g_ai_profiles_ui(browser)
                test_h_ai_profiles_actions(browser)
                test_i_history_ui(browser)
                test_j_history_filters(browser)
                test_k_themes(browser)
                test_l_responsive(browser)
                test_m_no_js_errors(browser)
                test_n_secrets(browser)
                test_o_url_schemes(browser)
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
