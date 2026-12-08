#!/usr/bin/env python3
"""Tests A–P for the UI-6 settings page.

The tests use temporary databases, a local uvicorn server and headless
Chromium.  They never call Avito, Telegram or an AI provider.
"""

from __future__ import annotations

import sys
import threading
import time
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
import public_search_probe  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_settings_page.db"
PORT = 8790
BASE = f"http://127.0.0.1:{PORT}"
AI_KEY = "secret-ai-key-ui6"
TG_TOKEN = "123456:secret-telegram-token-ui6"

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


def prepare_db(configured: bool = True) -> None:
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
        if configured:
            avito_db.set_ai_settings(
                conn,
                provider_name="Local",
                base_url="http://127.0.0.1:8080/v1",
                model="test-model",
                api_key=AI_KEY,
            )
            avito_db.set_telegram_settings(
                conn,
                bot_name="@TestBot",
                chat_id="12345",
                bot_token=TG_TOKEN,
                enabled=True,
                notify_new=True,
            )
        else:
            avito_db.set_ai_settings(
                conn,
                provider_name="",
                base_url="",
                model="",
                clear_api_key=True,
            )
            avito_db.set_telegram_settings(
                conn,
                bot_name="",
                chat_id="",
                enabled=False,
                clear_token=True,
            )
        avito_db.set_ai_auto_settings(conn, True, 5, 120)
        avito_db.set_storage_settings(
            conn,
            log_max_bytes=5 * 1024 * 1024,
            log_backup_count=5,
            results_retention_days=7,
            results_max_bytes=5 * 1024 ** 3,
            backups_retention_days=30,
            backups_keep_last=3,
        )
        avito_db.set_browser_settings(
            conn,
            ua_override=False,
            user_agent="",
            visible=False,
        )
    finally:
        conn.close()


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def save_and_wait(page, selector: str, url_part: str) -> None:
    """Click a submit button and wait for the settings request to finish."""
    with page.expect_response(
        lambda response: url_part in response.url
        and response.request.method in ("PUT", "POST")
    ) as response_info:
        page.click(selector)
    response_info.value


def test_a_sections() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False))
    response = client.get("/settings")
    check("A: settings 200", response.status_code == 200, response.text[:200])
    html = response.text
    for section in (
        "general",
        "collection",
        "ai-provider",
        "ai-analysis",
        "telegram",
        "storage",
        "maintenance",
        "backup",
        "experimental",
    ):
        check(f"A: section {section}", f'id="settings-{section}"' in html)
    for element in (
        "timezone-form",
        "ai-form",
        "ai-auto-form",
        "telegram-form",
        "storage-form",
        "browser-form",
        "db-cleanup",
        "storage-prune",
        "cleanup-modal",
        "storage-prune-modal",
        "backup-export-button",
        "backup-inspect-button",
        "backup-import-button",
    ):
        check(f"A: element {element}", f'id="{element}"' in html)
    check(
        "A: nav items",
        html.count('class="settings-nav-item') == 10,
        str(html.count('class="settings-nav-item')),
    )
    check("A: mobile select", 'id="settings-section-select"' in html)


def test_b_secrets() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False))
    response = client.get("/settings")
    check("B: no AI key in HTML", AI_KEY not in response.text, "secret leaked")
    check("B: no Telegram token in HTML", TG_TOKEN not in response.text, "secret leaked")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("B: no AI key in JS", AI_KEY not in js, "secret leaked")
    check("B: no Telegram token in JS", TG_TOKEN not in js, "secret leaked")
    ai = client.get("/api/settings/ai").json()
    check("B: AI key configured", ai["api_key_configured"] is True, str(ai))
    check("B: AI key not returned", AI_KEY not in str(ai), str(ai))
    telegram = client.get("/api/settings/telegram").json()
    check("B: Telegram token configured", telegram["token_configured"] is True, str(telegram))
    check("B: Telegram token not returned", TG_TOKEN not in str(telegram), str(telegram))


def test_c_ui_sections(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/settings")
    page.wait_for_selector("#settings-summary")
    check(
        "C: AI summary configured",
        page.inner_text("#settings-ai-state") == "Настроен",
        page.inner_text("#settings-ai-state"),
    )
    check(
        "C: Telegram summary configured",
        page.inner_text("#settings-telegram-state") == "Настроен",
        page.inner_text("#settings-telegram-state"),
    )
    check(
        "C: ten nav items",
        page.locator(".settings-nav-item").count() == 10,
        str(page.locator(".settings-nav-item").count()),
    )
    check(
        "C: ten sections",
        page.locator(".settings-section").count() == 10,
        str(page.locator(".settings-section").count()),
    )
    check(
        "C: extensions section",
        page.locator("#settings-extensions").count() == 1,
    )
    check(
        "C: extensions tabs",
        page.locator("#extensions-tabs .segmented-btn").count() == 5,
        str(page.locator("#extensions-tabs .segmented-btn").count()),
    )
    check(
        "C: extensions settings form",
        page.locator("#extensions-settings-form").count() == 1,
    )
    check(
        "C: AI status masked",
        "API Key сохранён" in page.inner_text("#ai-status"),
        page.inner_text("#ai-status"),
    )
    check(
        "C: Telegram status masked",
        "Токен сохранён" in page.inner_text("#telegram-status"),
        page.inner_text("#telegram-status"),
    )
    check(
        "C: AI key placeholder",
        "Сохранён" in page.get_attribute("#ai-api-key", "placeholder"),
        str(page.get_attribute("#ai-api-key", "placeholder")),
    )
    check(
        "C: Telegram token placeholder",
        "Сохранён" in page.get_attribute("#telegram-token", "placeholder"),
        str(page.get_attribute("#telegram-token", "placeholder")),
    )
    page.fill("#telegram-token", "999:typed-token")
    page.click("#toggle-token")
    check(
        "C: typed token revealed",
        page.get_attribute("#telegram-token", "type") == "text"
        and page.input_value("#telegram-token") == "999:typed-token",
        page.get_attribute("#telegram-token", "type"),
    )
    page.click("#toggle-token")
    check(
        "C: typed token hidden again",
        page.get_attribute("#telegram-token", "type") == "password",
        page.get_attribute("#telegram-token", "type"),
    )
    page.fill("#telegram-token", "")
    page.click("#toggle-token")
    check(
        "C: saved token is not revealed",
        page.get_attribute("#telegram-token", "type") == "password"
        and "не отображается" in page.inner_text("#toast"),
        page.inner_text("#toast"),
    )
    check("C: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_d_ui_unconfigured(browser) -> None:
    prepare_db(configured=False)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#settings-summary")
    check(
        "D: AI summary not configured",
        page.inner_text("#settings-ai-state") == "Не настроен",
        page.inner_text("#settings-ai-state"),
    )
    check(
        "D: Telegram summary not configured",
        page.inner_text("#settings-telegram-state") == "Не настроен",
        page.inner_text("#settings-telegram-state"),
    )
    check(
        "D: AI status neutral",
        "не настроен" in page.inner_text("#ai-status").lower(),
        page.inner_text("#ai-status"),
    )
    check(
        "D: Telegram status neutral",
        "Не настроено" in page.inner_text("#telegram-status"),
        page.inner_text("#telegram-status"),
    )
    context.close()


def test_e_nav_switch(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#settings-summary")
    page.fill("#ai-provider-name", "Unsaved provider")
    page.click('.settings-nav-item[data-section="telegram"]')
    page.wait_for_timeout(300)
    check(
        "E: Telegram active",
        page.locator('.settings-nav-item[data-section="telegram"].active').count() == 1,
    )
    check(
        "E: hash updated",
        page.evaluate("() => location.hash") == "#settings-telegram",
        page.evaluate("() => location.hash"),
    )
    page.click('.settings-nav-item[data-section="ai-provider"]')
    page.wait_for_timeout(300)
    check(
        "E: unsaved value kept",
        page.input_value("#ai-provider-name") == "Unsaved provider",
        page.input_value("#ai-provider-name"),
    )
    check(
        "E: AI active",
        page.locator('.settings-nav-item[data-section="ai-provider"].active').count() == 1,
    )
    context.close()


def test_f_save_ai(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#ai-form")
    page.fill("#ai-provider-name", "Saved provider")
    page.fill("#ai-base-url", "http://127.0.0.1:9090/v1")
    page.fill("#ai-model", "saved-model")
    save_and_wait(page, "#ai-form button[type=submit]", "/api/settings/ai")
    conn = avito_db.connect(DB_PATH)
    try:
        settings = avito_db.get_ai_settings(conn)
    finally:
        conn.close()
    check("F: provider saved", settings["provider_name"] == "Saved provider", str(settings))
    check("F: base url saved", settings["base_url"] == "http://127.0.0.1:9090/v1", str(settings))
    check("F: model saved", settings["model"] == "saved-model", str(settings))
    check(
        "F: key still configured",
        settings["api_key_configured"] is True,
        str(settings),
    )
    context.close()


def test_g_save_ai_auto(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#ai-auto-form")
    page.fill("#ai-auto-max-per-cycle", "7")
    page.fill("#ai-auto-timeout", "90")
    save_and_wait(page, "#ai-auto-form button[type=submit]", "/api/settings/ai/auto")
    conn = avito_db.connect(DB_PATH)
    try:
        settings = avito_db.get_ai_auto_settings(conn)
    finally:
        conn.close()
    check("G: max per cycle saved", settings["max_per_cycle"] == 7, str(settings))
    check("G: timeout saved", settings["timeout_seconds"] == 90, str(settings))
    context.close()


def test_h_save_telegram(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#telegram-form")
    page.fill("#telegram-bot-name", "@SavedBot")
    page.fill("#telegram-chat-id", "999")
    save_and_wait(page, "#telegram-form button[type=submit]", "/api/settings/telegram")
    conn = avito_db.connect(DB_PATH)
    try:
        settings = avito_db.get_telegram_settings(conn)
    finally:
        conn.close()
    check("H: bot name saved", settings["bot_name"] == "@SavedBot", str(settings))
    check("H: chat id saved", settings["chat_id"] == "999", str(settings))
    check("H: token still configured", settings["token_configured"] is True, str(settings))
    context.close()


def test_i_save_timezone(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#timezone-select")
    page.select_option("#timezone-select", "Asia/Yekaterinburg")
    save_and_wait(page, "#timezone-form button[type=submit]", "/api/settings/timezone")
    conn = avito_db.connect(DB_PATH)
    try:
        timezone = avito_db.get_display_timezone_name(conn)
    finally:
        conn.close()
    check("I: timezone saved", timezone == "Asia/Yekaterinburg", timezone)
    context.close()


def test_j_save_storage(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#storage-form")
    page.fill("#storage-log-mb", "8")
    page.fill("#storage-log-count", "4")
    save_and_wait(page, "#storage-form button[type=submit]", "/api/settings/storage")
    conn = avito_db.connect(DB_PATH)
    try:
        settings = avito_db.get_storage_settings(conn)
    finally:
        conn.close()
    check(
        "J: log size saved",
        settings["log_max_bytes"] == 8 * 1024 * 1024,
        str(settings),
    )
    check("J: log count saved", settings["log_backup_count"] == 4, str(settings))
    context.close()


def test_k_save_browser(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#browser-form")
    page.check("#browser-ua-override")
    page.select_option("#browser-ua-preset", "custom")
    page.fill("#browser-ua-value", "Mozilla/5.0 Test")
    save_and_wait(page, "#browser-form button[type=submit]", "/api/settings/browser")
    conn = avito_db.connect(DB_PATH)
    try:
        settings = avito_db.get_browser_settings(conn)
    finally:
        conn.close()
    check("K: UA override saved", settings["ua_override"] is True, str(settings))
    check("K: UA saved", settings["user_agent"] == "Mozilla/5.0 Test", str(settings))
    context.close()


def test_l_validation(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()

    def fail_put(route):
        if route.request.method == "PUT":
            route.fulfill(
                status=422,
                content_type="application/json",
                body='{"detail":"test validation error"}',
            )
        else:
            route.continue_()

    page.route("**/api/settings/ai", fail_put)
    page.route("**/api/settings/storage", fail_put)
    goto(page, "/settings")
    page.wait_for_selector("#ai-form")
    save_and_wait(page, "#ai-form button[type=submit]", "/api/settings/ai")
    check(
        "L: AI validation toast",
        "test validation error" in page.inner_text("#toast"),
        page.inner_text("#toast"),
    )
    save_and_wait(page, "#storage-form button[type=submit]", "/api/settings/storage")
    check(
        "L: storage validation status",
        "Ошибка" in page.inner_text("#storage-status"),
        page.inner_text("#storage-status"),
    )
    context.close()


def test_m_maintenance(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/settings")
    page.wait_for_selector("#db-cleanup")
    page.click("#db-cleanup")
    page.wait_for_selector("#cleanup-modal:not(.hidden)")
    check("M: cleanup modal", page.locator("#cleanup-modal").is_visible())
    page.click("#cleanup-cancel")
    check(
        "M: cleanup modal closed",
        page.locator("#cleanup-modal.hidden").count() == 1,
    )
    page.click("#storage-prune")
    page.wait_for_selector("#storage-prune-modal:not(.hidden)")
    check("M: prune modal", page.locator("#storage-prune-modal").is_visible())
    page.click("#storage-prune-cancel")
    check(
        "M: prune modal closed",
        page.locator("#storage-prune-modal.hidden").count() == 1,
    )
    context.close()


def test_n_themes(browser) -> None:
    prepare_db()
    colors = {}
    for scheme in ("light", "dark"):
        context = browser.new_context(
            color_scheme=scheme, viewport={"width": 1440, "height": 1000}
        )
        page = context.new_page()
        goto(page, "/settings")
        page.wait_for_selector("#settings-summary")
        colors[scheme] = page.evaluate(
            """() => ({
              body: getComputedStyle(document.body).backgroundColor,
              summary: getComputedStyle(
                document.querySelector('.settings-summary')
              ).backgroundColor,
              nav: getComputedStyle(
                document.querySelector('.settings-nav')
              ).backgroundColor,
            })"""
        )
        context.close()
    check(
        "N: themes differ",
        colors["light"]["body"] != colors["dark"]["body"],
        str(colors),
    )
    check(
        "N: summary differs",
        colors["light"]["summary"] != colors["dark"]["summary"],
        str(colors),
    )
    check(
        "N: nav differs",
        colors["light"]["nav"] != colors["dark"]["nav"],
        str(colors),
    )


def test_o_responsive(browser) -> None:
    prepare_db()
    for width in (1440, 768, 375):
        context = browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme="light"
        )
        page = context.new_page()
        goto(page, "/settings")
        page.wait_for_selector("#settings-summary")
        metrics = page.evaluate(
            """() => ({
              pageScrollWidth: document.documentElement.scrollWidth,
              viewportWidth: window.innerWidth,
              navVisible: Boolean(
                document.querySelector('.settings-nav') &&
                document.querySelector('.settings-nav').offsetParent !== null
              ),
              selectVisible: Boolean(
                document.querySelector('#settings-section-select') &&
                document.querySelector('#settings-section-select').offsetParent !== null
              ),
            })"""
        )
        check(
            f"O: {width}px no overflow",
            metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
            str(metrics),
        )
        if width > 900:
            check(f"O: {width}px nav visible", metrics["navVisible"], str(metrics))
            check(f"O: {width}px select hidden", not metrics["selectVisible"], str(metrics))
        else:
            check(f"O: {width}px nav hidden", not metrics["navVisible"], str(metrics))
            check(f"O: {width}px select visible", metrics["selectVisible"], str(metrics))
        context.close()


def test_p_no_js_errors(browser) -> None:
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
    goto(page, "/settings")
    page.wait_for_selector("#settings-summary")
    for section in (
        "general",
        "collection",
        "ai-provider",
        "ai-analysis",
        "telegram",
        "storage",
        "maintenance",
        "backup",
        "experimental",
    ):
        page.click(f'.settings-nav-item[data-section="{section}"]')
        page.wait_for_timeout(100)
    page.click("#theme-toggle")
    page.wait_for_timeout(150)
    check("P: no JS errors", not errors, str(errors[:3]))
    context.close()


def main() -> int:
    test_a_sections()
    test_b_secrets()

    # Playwright creates its artifact directory in %TEMP%; on some Windows
    # setups that directory is not writable for the Python process.
    public_search_probe.ensure_writable_temp_dir()

    prepare_db()
    app = web_app.create_app(DB_PATH, start_scheduler=False)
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
                test_c_ui_sections(browser)
                test_d_ui_unconfigured(browser)
                test_e_nav_switch(browser)
                test_f_save_ai(browser)
                test_g_save_ai_auto(browser)
                test_h_save_telegram(browser)
                test_i_save_timezone(browser)
                test_j_save_storage(browser)
                test_k_save_browser(browser)
                test_l_validation(browser)
                test_m_maintenance(browser)
                test_n_themes(browser)
                test_o_responsive(browser)
                test_p_no_js_errors(browser)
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
