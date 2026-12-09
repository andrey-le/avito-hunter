#!/usr/bin/env python3
"""Tests A–L for the UI-2 app shell, sidebar navigation and responsive menu.

The tests use a temporary database, a local uvicorn server and headless
Chromium.  They never call Avito, Telegram or an AI provider.
"""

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

DB_PATH = ROOT / "tests" / "_ui_shell.db"
PORT = 8781
BASE = f"http://127.0.0.1:{PORT}"

NAV = [
    ("dashboard", "/", "Главная"),
    ("searches", "/searches", "Поиски"),
    ("listings", "/listings", "Объявления"),
    ("ai_profiles", "/ai-profiles", "AI-профили"),
    ("history", "/history", "История"),
    ("scheduler", "/scheduler", "Планировщик"),
    ("settings", "/settings", "Настройки"),
]

PAGE_TITLES = {
    "/": "Главная",
    "/searches": "Поиски",
    "/listings": "Объявления",
    "/ai-profiles": "AI-профили",
    "/history": "История",
    "/scheduler": "Планировщик",
    "/settings": "Настройки",
}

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
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "Shell test", "https://example.test/shell", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "shell-1",
                    "title": "Роутер для shell",
                    "price": 1000,
                    "link": "https://www.avito.ru/item/shell-1",
                    "location": "Москва",
                    "reserved": False,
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
    finally:
        conn.close()


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def sidebar_width(page) -> float:
    return page.evaluate(
        "() => document.querySelector('#sidebar').getBoundingClientRect().width"
    )


def sidebar_left(page) -> float:
    return page.evaluate(
        "() => document.querySelector('#sidebar').getBoundingClientRect().left"
    )


def test_a_nav_items(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    check(
        "A: seven nav links",
        page.locator("#sidebar .sidebar-link").count() == len(NAV),
        str(page.locator("#sidebar .sidebar-link").count()),
    )
    for page_key, href, label in NAV:
        link = page.locator(f'#sidebar .sidebar-link[data-page="{page_key}"]')
        check(f"A: {page_key} present", link.count() == 1)
        check(f"A: {page_key} href", link.get_attribute("href") == href, str(link.get_attribute("href")))
        check(f"A: {page_key} label", link.inner_text().strip() == label, link.inner_text())
        check(f"A: {page_key} title", link.get_attribute("title") == label, str(link.get_attribute("title")))
        check(f"A: {page_key} aria-label", link.get_attribute("aria-label") == label, str(link.get_attribute("aria-label")))
    groups = page.locator("#sidebar .sidebar-group-label").all_inner_texts()
    check(
        "A: three groups",
        [item.upper() for item in groups]
        == ["МОНИТОРИНГ", "АНАЛИТИКА", "СИСТЕМА"],
        str(groups),
    )
    hrefs = page.locator("#sidebar .sidebar-link").evaluate_all(
        "links => links.map((link) => link.getAttribute('href'))"
    )
    check(
        "A: only real routes",
        set(hrefs) == {href for _, href, _ in NAV},
        str(hrefs),
    )
    context.close()


def test_b_active_state(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    for page_key, href, _ in NAV:
        goto(page, href)
        page.wait_for_selector("#sidebar .sidebar-link")
        active = page.locator("#sidebar .sidebar-link.active")
        check(
            f"B: {page_key} active",
            active.count() == 1
            and active.first.get_attribute("data-page") == page_key,
            str(active.count()),
        )
        check(
            f"B: {page_key} aria-current",
            active.first.get_attribute("aria-current") == "page",
            str(active.first.get_attribute("aria-current")),
        )
    goto(page, "/listings/shell-1")
    page.wait_for_selector("#listing-detail")
    active = page.locator("#sidebar .sidebar-link.active")
    check(
        "B: detail highlights listings",
        active.count() == 1
        and active.first.get_attribute("data-page") == "listings",
        str(active.count()),
    )
    context.close()


def test_c_collapse_persist(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    check("C: starts expanded", sidebar_width(page) > 200, str(sidebar_width(page)))
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    check(
        "C: collapsed class",
        page.locator("#app-shell.sidebar-collapsed").count() == 1,
    )
    check("C: collapsed width", sidebar_width(page) < 90, str(sidebar_width(page)))
    check(
        "C: labels hidden",
        page.locator("#sidebar .sidebar-label").first.is_hidden(),
    )
    check(
        "C: aria-expanded false",
        page.get_attribute("#sidebar-collapse", "aria-expanded") == "false",
        str(page.get_attribute("#sidebar-collapse", "aria-expanded")),
    )
    check(
        "C: stored collapsed",
        page.evaluate("() => localStorage.getItem('avito-sidebar-collapsed')") == "1",
        str(page.evaluate("() => localStorage.getItem('avito-sidebar-collapsed')")),
    )
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#sidebar .sidebar-link")
    check(
        "C: collapsed after reload",
        page.locator("#app-shell.sidebar-collapsed").count() == 1,
    )
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    check("C: expanded again", sidebar_width(page) > 200, str(sidebar_width(page)))
    check(
        "C: stored expanded",
        page.evaluate("() => localStorage.getItem('avito-sidebar-collapsed')") == "0",
        str(page.evaluate("() => localStorage.getItem('avito-sidebar-collapsed')")),
    )
    context.close()


def test_d_compact_tooltips(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    for page_key, _, label in NAV:
        link = page.locator(f'#sidebar .sidebar-link[data-page="{page_key}"]')
        check(
            f"D: {page_key} tooltip",
            link.get_attribute("title") == label,
            str(link.get_attribute("title")),
        )
        check(
            f"D: {page_key} icon visible",
            link.locator(".sidebar-icon svg").is_visible(),
        )
    status = page.locator("#sidebar-status")
    check(
        "D: status tooltip",
        bool(status.get_attribute("title")),
        str(status.get_attribute("title")),
    )
    check(
        "D: status text hidden",
        page.locator("#sidebar-status-text").is_hidden(),
    )
    context.close()


def test_e_mobile_menu(browser) -> None:
    context = browser.new_context(
        viewport={"width": 375, "height": 812}, color_scheme="light"
    )
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    check("E: menu button visible", page.locator("#sidebar-toggle").is_visible())
    check("E: sidebar off-canvas", sidebar_left(page) < -100, str(sidebar_left(page)))

    page.click("#sidebar-toggle")
    page.wait_for_timeout(350)
    check(
        "E: open class",
        page.locator("#app-shell.sidebar-open").count() == 1,
    )
    check("E: sidebar visible", abs(sidebar_left(page)) < 2, str(sidebar_left(page)))
    check(
        "E: overlay visible",
        page.locator("#sidebar-overlay").is_visible(),
    )
    check(
        "E: body locked",
        page.evaluate("() => getComputedStyle(document.body).overflow") == "hidden",
    )
    check(
        "E: aria-expanded true",
        page.get_attribute("#sidebar-toggle", "aria-expanded") == "true",
        str(page.get_attribute("#sidebar-toggle", "aria-expanded")),
    )
    check(
        "E: focus inside sidebar",
        page.evaluate(
            "() => Boolean(document.activeElement?.closest('#sidebar'))"
        ),
    )

    # Click the dimmed area to the right of the 240px sidebar.
    page.locator("#sidebar-overlay").click(position={"x": 350, "y": 400})
    page.wait_for_timeout(350)
    check(
        "E: overlay closes",
        page.locator("#app-shell.sidebar-open").count() == 0,
    )
    check(
        "E: body unlocked",
        page.evaluate("() => getComputedStyle(document.body).overflow") != "hidden",
    )

    page.click("#sidebar-toggle")
    page.wait_for_timeout(350)
    page.keyboard.press("Escape")
    page.wait_for_timeout(350)
    check(
        "E: Escape closes",
        page.locator("#app-shell.sidebar-open").count() == 0,
    )
    check(
        "E: focus returns to toggle",
        page.evaluate("() => document.activeElement?.id") == "sidebar-toggle",
        str(page.evaluate("() => document.activeElement?.id")),
    )

    page.click("#sidebar-toggle")
    page.wait_for_timeout(350)
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    check(
        "E: close button closes",
        page.locator("#app-shell.sidebar-open").count() == 0,
    )
    check(
        "E: mobile labels visible",
        page.locator("#sidebar .sidebar-label").first.is_visible(),
    )
    context.close()


def test_f_theme(browser) -> None:
    context = browser.new_context(
        viewport={"width": 1440, "height": 1000}, color_scheme="light"
    )
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    check(
        "F: starts light",
        page.evaluate("() => document.documentElement.dataset.theme") == "light",
    )
    page.click("#theme-toggle")
    page.wait_for_function(
        "() => document.documentElement.dataset.theme === 'dark'"
    )
    check(
        "F: dark applied",
        page.evaluate("() => document.documentElement.dataset.theme") == "dark",
    )
    check(
        "F: stored dark",
        page.evaluate("() => localStorage.getItem('avito-theme')") == "dark",
    )
    colors = page.evaluate(
        """() => ({
          sidebar: getComputedStyle(document.querySelector('#sidebar')).backgroundColor,
          topbar: getComputedStyle(document.querySelector('.topbar')).backgroundColor,
          body: getComputedStyle(document.body).backgroundColor,
        })"""
    )
    check(
        "F: dark surfaces differ",
        colors["sidebar"] != colors["body"] and colors["topbar"] != colors["body"],
        str(colors),
    )
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#sidebar .sidebar-link")
    check(
        "F: dark persists",
        page.evaluate("() => document.documentElement.dataset.theme") == "dark",
    )
    context.close()


def test_g_listing_detail_shell(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/listings/shell-1")
    page.wait_for_selector("#listing-detail")
    check("G: sidebar present", page.locator("#sidebar").count() == 1)
    check("G: topbar present", page.locator(".topbar").count() == 1)
    check("G: theme toggle present", page.locator("#theme-toggle").count() == 1)
    check(
        "G: listings nav active",
        page.locator('#sidebar .sidebar-link[data-page="listings"].active').count()
        == 1,
    )
    check(
        "G: detail title",
        page.locator(".topbar-title h1").inner_text().strip()
        == "Карточка объявления",
        page.locator(".topbar-title h1").inner_text(),
    )
    context.close()


def test_h_no_overflow(browser) -> None:
    paths = ["/", "/listings", "/settings", "/listings/shell-1"]
    for width in (1440, 1024, 768, 375):
        context = browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme="light"
        )
        page = context.new_page()
        for path in paths:
            goto(page, path)
            page.wait_for_timeout(150)
            metrics = page.evaluate(
                """() => ({
                  pageScrollWidth: document.documentElement.scrollWidth,
                  viewportWidth: window.innerWidth,
                })"""
            )
            check(
                f"H: {width}px {path} no overflow",
                metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                str(metrics),
            )
        context.close()


def test_i_no_js_errors(browser) -> None:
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
    for path in ["/", "/searches", "/listings", "/ai-profiles", "/history", "/scheduler", "/settings", "/listings/shell-1"]:
        goto(page, path)
        page.wait_for_timeout(150)
    page.click("#theme-toggle")
    page.wait_for_timeout(150)
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    check("I: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_j_pages_work(browser) -> None:
    selectors = {
        "/": "#events-new",
        "/searches": "#searches-table",
        "/listings": "#listings-table",
        "/ai-profiles": "#ai-profiles-table",
        "/history": "#scans-table",
        "/scheduler": "#scheduler-status",
        "/settings": "#telegram-form",
        "/listings/shell-1": "#listing-detail",
    }
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    for path, selector in selectors.items():
        goto(page, path)
        page.wait_for_selector(selector)
        check(f"J: {path} content", page.locator(selector).count() >= 1)
        if path in PAGE_TITLES:
            check(
                f"J: {path} title",
                page.locator(".topbar-title h1").inner_text().strip()
                == PAGE_TITLES[path],
                page.locator(".topbar-title h1").inner_text(),
            )
    context.close()


def test_k_status_block(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar-status-text")
    page.wait_for_function(
        "() => !document.querySelector('#sidebar-status-text').textContent.includes('—')"
    )
    text = page.locator("#sidebar-status-text").inner_text()
    check("K: status text", "Планировщик" in text and "Сбор" in text, text)
    dot_class = page.get_attribute("#sidebar-status-dot", "class") or ""
    check(
        "K: status dot class",
        any(name in dot_class for name in ("running", "stopped", "collecting", "unknown")),
        dot_class,
    )
    check(
        "K: status title",
        bool(page.get_attribute("#sidebar-status", "title")),
        str(page.get_attribute("#sidebar-status", "title")),
    )
    check(
        "K: status aria-label",
        bool(page.get_attribute("#sidebar-status", "aria-label")),
        str(page.get_attribute("#sidebar-status", "aria-label")),
    )
    page.click("#sidebar-collapse")
    page.wait_for_timeout(350)
    check(
        "K: collapsed status text hidden",
        page.locator("#sidebar-status-text").is_hidden(),
    )
    check(
        "K: collapsed status tooltip",
        bool(page.get_attribute("#sidebar-status", "title")),
        str(page.get_attribute("#sidebar-status", "title")),
    )
    context.close()


def test_l_keyboard(browser) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#sidebar .sidebar-link")
    page.locator("#sidebar-collapse").focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(350)
    check(
        "L: keyboard collapses",
        page.locator("#app-shell.sidebar-collapsed").count() == 1,
    )
    page.locator("#sidebar-collapse").focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(350)
    check(
        "L: keyboard expands",
        page.locator("#app-shell.sidebar-collapsed").count() == 0,
    )
    page.locator('#sidebar .sidebar-link[data-page="searches"]').focus()
    check(
        "L: nav link focusable",
        page.evaluate(
            "() => document.activeElement?.dataset?.page === 'searches'"
        ),
    )
    context.close()


def main() -> int:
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
                test_a_nav_items(browser)
                test_b_active_state(browser)
                test_c_collapse_persist(browser)
                test_d_compact_tooltips(browser)
                test_e_mobile_menu(browser)
                test_f_theme(browser)
                test_g_listing_detail_shell(browser)
                test_h_no_overflow(browser)
                test_i_no_js_errors(browser)
                test_j_pages_work(browser)
                test_k_status_block(browser)
                test_l_keyboard(browser)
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
