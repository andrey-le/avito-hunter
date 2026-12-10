#!/usr/bin/env python3
"""Tests A–P for the UI-3 dashboard overview.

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
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_dashboard_overview.db"
PORT = 8784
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
    avito_id: str,
    title: str,
    first_seen_at: str,
    *,
    reserved=False,
    shipping=True,
    published_at=None,
):
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO listings("
            "avito_id, title, price, url, location, published_at, "
            "first_seen_at, last_seen_at, status, is_reserved, "
            "shipping_available) VALUES(?, ?, 1000, ?, 'Москва', ?, ?, ?, "
            "'active', ?, ?)",
            (
                avito_id,
                title,
                f"https://www.avito.ru/item/{avito_id}",
                published_at,
                first_seen_at,
                first_seen_at,
                int(bool(reserved)),
                int(bool(shipping)),
            ),
        )


def add_scan(conn, started_at, finished_at, status, errors=None, cards=0, new=0):
    with conn:
        cursor = conn.execute(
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
        return int(cursor.lastrowid)


def add_analysis(conn, profile_id, avito_id, score, verdict, analyzed_at):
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
        analyzed_at=analyzed_at,
    )


def prepare_db(populated: bool = True, failed_scan: bool = False) -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.init_db(conn)
        avito_db.set_display_timezone(conn, "Europe/Moscow")
        if not populated:
            return
        profile_id = avito_db.create_ai_profile(conn, "router", "", "prompt")
        search_id = avito_db.create_search(
            conn, "S", "https://example.test/1", 60, ai_profile_id=profile_id
        )
        avito_db.create_search(
            conn, "Disabled", "https://example.test/2", 60, enabled=False
        )
        now = datetime.now(timezone.utc)
        today = now.isoformat(timespec="seconds")
        yesterday = (now - timedelta(days=1)).isoformat(timespec="seconds")
        add_listing(
            conn,
            "dash-1",
            "Роутер сегодня",
            today,
            reserved=False,
            shipping=True,
            published_at="2026-12-03T09:00:00+03:00",
        )
        add_listing(
            conn,
            "dash-2",
            "Усилитель вчера",
            yesterday,
            reserved=True,
            shipping=True,
        )
        add_listing(
            conn,
            "dash-3",
            "Ресивер без даты",
            yesterday,
            reserved=None,
            shipping=None,
        )
        add_scan(
            conn,
            yesterday,
            yesterday,
            "success",
            cards=10,
            new=2,
        )
        if failed_scan:
            add_scan(
                conn,
                today,
                today,
                "failed",
                errors=["boom"],
                cards=0,
                new=0,
            )
        else:
            add_scan(
                conn,
                today,
                today,
                "success",
                cards=5,
                new=1,
            )
        add_analysis(conn, profile_id, "dash-1", 80, "priority", today)
        add_analysis(conn, profile_id, "dash-2", 20, "uninteresting", yesterday)
        avito_db.set_ai_settings(
            conn,
            provider_name="p",
            base_url="http://127.0.0.1:1/v1",
            model="m",
            api_key="secret",
        )
        avito_db.set_ai_auto_settings(conn, True, 5, 120)
        avito_db.set_ai_auto_enabled_at(conn, yesterday)
        avito_db.set_telegram_settings(
            conn,
            bot_name="bot",
            chat_id="1",
            bot_token="token",
            enabled=True,
            notify_new=True,
        )
        with conn:
            for status, count in (("pending", 2), ("held", 1), ("failed", 1)):
                for index in range(count):
                    conn.execute(
                        "INSERT INTO telegram_outbox("
                        "event_type, event_key, payload_json, status, attempts, "
                        "created_at, next_attempt_at) "
                        "VALUES('new_listing', ?, '{}', ?, 0, ?, ?)",
                        (
                            f"{status}:{index}",
                            status,
                            today,
                            today,
                        ),
                    )
    finally:
        conn.close()


def api_stats() -> dict:
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/stats")
    check("API: stats 200", response.status_code == 200, response.text[:200])
    return response.json()


def test_a_empty_db() -> None:
    prepare_db(populated=False)
    data = api_stats()
    stats = data["stats"]
    check("A: empty total", stats["total_listings"] == 0, str(stats))
    check("A: empty new today", stats["new_today"] == 0, str(stats))
    check("A: empty searches", stats["enabled_searches"] == 0, str(stats))
    check(
        "A: chart 30 points",
        len(data["chart"]["points"]) == 30,
        str(len(data["chart"]["points"])),
    )
    check(
        "A: chart all zero",
        all(point["count"] == 0 for point in data["chart"]["points"]),
        str(data["chart"]["points"][:3]),
    )
    check("A: ai not configured", data["ai"]["configured"] is False, str(data["ai"]))
    check("A: ai zero", data["ai"]["total_analyzed"] == 0, str(data["ai"]))
    check(
        "A: telegram not configured",
        data["telegram"]["configured"] is False,
        str(data["telegram"]),
    )
    check(
        "A: telegram zero",
        data["telegram"]["pending"] == 0 and data["telegram"]["failed"] == 0,
        str(data["telegram"]),
    )
    check(
        "A: scheduler stopped",
        data["system"]["scheduler"]["running"] is False,
        str(data["system"]["scheduler"]),
    )


def test_b_populated() -> None:
    prepare_db(populated=True)
    data = api_stats()
    stats = data["stats"]
    check("B: total listings", stats["total_listings"] == 3, str(stats))
    check("B: enabled searches", stats["enabled_searches"] == 1, str(stats))
    check("B: total searches", stats["search_queries"] == 2, str(stats))
    check("B: new today", stats["new_today"] >= 1, str(stats))
    check("B: ai analyzed", data["ai"]["total_analyzed"] == 2, str(data["ai"]))
    check("B: ai today", data["ai"]["analyzed_today"] >= 1, str(data["ai"]))
    check("B: ai configured", data["ai"]["configured"] is True, str(data["ai"]))
    check(
        "B: telegram configured",
        data["telegram"]["configured"] is True,
        str(data["telegram"]),
    )
    check("B: telegram pending", data["telegram"]["pending"] == 2, str(data["telegram"]))
    check("B: telegram held", data["telegram"]["held"] == 1, str(data["telegram"]))
    check("B: telegram failed", data["telegram"]["failed"] == 1, str(data["telegram"]))
    check(
        "B: chart has findings",
        sum(point["count"] for point in data["chart"]["points"]) == 3,
        str(data["chart"]["points"]),
    )
    check(
        "B: latest listings",
        len(data["events"]["new_listings"]) == 3,
        str(len(data["events"]["new_listings"])),
    )
    check(
        "B: scan events",
        len(data["events"]["scan_events"]) == 2,
        str(len(data["events"]["scan_events"])),
    )


def test_c_timezone() -> None:
    prepare_db(populated=False)
    # A fixed calendar date would fall out of the 30-day window over time, so
    # the boundary instant is derived from "yesterday".
    stamp = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
        hour=19, minute=30, second=0, microsecond=0
    )
    moscow_day = stamp.date().isoformat()
    yekaterinburg_day = (stamp + timedelta(hours=5)).date().isoformat()
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.set_display_timezone(conn, "Europe/Moscow")
        add_listing(
            conn,
            "tz-1",
            "Пограничная дата",
            stamp.isoformat(),
        )
        moscow = avito_db.get_dashboard_chart(conn, 30)
        avito_db.set_display_timezone(conn, "Asia/Yekaterinburg")
        yekaterinburg = avito_db.get_dashboard_chart(conn, 30)
    finally:
        conn.close()
    moscow_points = {point["date"]: point["count"] for point in moscow["points"]}
    yekaterinburg_points = {
        point["date"]: point["count"] for point in yekaterinburg["points"]
    }
    check(
        "C: Moscow day",
        moscow_points.get(moscow_day) == 1,
        str(moscow_points.get(moscow_day)),
    )
    check(
        "C: Yekaterinburg day",
        yekaterinburg_points.get(yekaterinburg_day) == 1,
        str(yekaterinburg_points.get(yekaterinburg_day)),
    )
    check(
        "C: timezone name",
        moscow["timezone"] == "Europe/Moscow"
        and yekaterinburg["timezone"] == "Asia/Yekaterinburg",
        f"{moscow['timezone']} / {yekaterinburg['timezone']}",
    )


def test_d_scan_error() -> None:
    prepare_db(populated=True, failed_scan=True)
    data = api_stats()
    scan_events = data["events"]["scan_events"]
    check("D: scan events", len(scan_events) >= 1, str(len(scan_events)))
    check(
        "D: latest is error",
        scan_events[0]["event_kind"] == "error",
        str(scan_events[0]),
    )
    check(
        "D: error text",
        "boom" in str(scan_events[0].get("errors")),
        str(scan_events[0].get("errors")),
    )


def test_e_missing_config() -> None:
    prepare_db(populated=False)
    data = api_stats()
    check("E: ai neutral", data["ai"]["configured"] is False, str(data["ai"]))
    check(
        "E: telegram neutral",
        data["telegram"]["configured"] is False,
        str(data["telegram"]),
    )
    check(
        "E: no fake ai counts",
        data["ai"]["total_analyzed"] == 0 and data["ai"]["pending"] == 0,
        str(data["ai"]),
    )
    check(
        "E: no fake telegram counts",
        data["telegram"]["pending"] == 0 and data["telegram"]["failed"] == 0,
        str(data["telegram"]),
    )


def test_f_chart_empty_days() -> None:
    prepare_db(populated=False)
    conn = avito_db.connect(DB_PATH)
    try:
        add_listing(
            conn,
            "chart-1",
            "Один день",
            (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(
                timespec="seconds"
            ),
        )
        chart = avito_db.get_dashboard_chart(conn, 7)
    finally:
        conn.close()
    check("F: seven points", len(chart["points"]) == 7, str(len(chart["points"])))
    check(
        "F: one non-zero",
        sum(1 for point in chart["points"] if point["count"] > 0) == 1,
        str(chart["points"]),
    )
    check(
        "F: zero days present",
        any(point["count"] == 0 for point in chart["points"]),
        str(chart["points"]),
    )


def test_g_links() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    for href in ("/searches", "/listings", "/history", "/settings"):
        check(f"G: quick link {href}", f'href="{href}"' in html)
    check("G: chart range 7", 'data-days="7"' in html)
    check("G: chart range 30", 'data-days="30"' in html)


def test_h_no_fake_values() -> None:
    prepare_db(populated=False)
    data = api_stats()
    for key in ("total_listings", "new_today", "enabled_searches"):
        check(
            f"H: {key} is int",
            isinstance(data["stats"][key], int),
            str(type(data["stats"][key])),
        )
    check(
        "H: ai configured is bool",
        isinstance(data["ai"]["configured"], bool),
        str(type(data["ai"]["configured"])),
    )
    check(
        "H: telegram configured is bool",
        isinstance(data["telegram"]["configured"], bool),
        str(type(data["telegram"]["configured"])),
    )


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def test_i_ui_empty(browser) -> None:
    prepare_db(populated=False)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    goto(page, "/")
    page.wait_for_selector("#dashboard-system")
    check("I: system block", page.locator("#dashboard-system").count() == 1)
    check(
        "I: app works",
        "Приложение работает" in page.inner_text("#system-app-text"),
        page.inner_text("#system-app-text"),
    )
    check(
        "I: five stat cards",
        page.locator("#stats-grid .dashboard-stat").count() == 5,
        str(page.locator("#stats-grid .dashboard-stat").count()),
    )
    check("I: chart svg", page.locator("#dashboard-chart svg").count() == 1)
    check(
        "I: empty listings",
        "Объявлений пока нет" in page.inner_text("#events-new"),
        page.inner_text("#events-new"),
    )
    check(
        "I: two subsystem cards",
        page.locator("#dashboard-subsystems .subsystem-card").count() == 2,
        str(page.locator("#dashboard-subsystems .subsystem-card").count()),
    )
    check("I: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_j_ui_populated(browser) -> None:
    prepare_db(populated=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#events-new .dashboard-listing")
    check(
        "J: scheduler stopped",
        "Остановлен" in page.inner_text("#system-scheduler"),
        page.inner_text("#system-scheduler"),
    )
    check(
        "J: collection idle",
        "Сбор не идёт" in page.inner_text("#system-collecting"),
        page.inner_text("#system-collecting"),
    )
    check(
        "J: last scan shown",
        page.inner_text("#system-last-scan") != "—",
        page.inner_text("#system-last-scan"),
    )
    check(
        "J: result shown",
        "Карточек" in page.inner_text("#system-last-result"),
        page.inner_text("#system-last-result"),
    )
    check(
        "J: three listings",
        page.locator("#events-new .dashboard-listing").count() == 3,
        str(page.locator("#events-new .dashboard-listing").count()),
    )
    check(
        "J: AI badges",
        page.locator("#events-new .badge[title]").count() >= 2,
        str(page.locator("#events-new .badge[title]").count()),
    )
    check(
        "J: no errors calm",
        "Ошибок нет" in page.inner_text("#events-scan-events"),
        page.inner_text("#events-scan-events")[:200],
    )
    check(
        "J: AI configured",
        "Настроен" in page.inner_text("#dashboard-subsystems"),
        page.inner_text("#dashboard-subsystems")[:300],
    )
    check(
        "J: Telegram configured",
        "Telegram" in page.inner_text("#dashboard-subsystems"),
        page.inner_text("#dashboard-subsystems")[:300],
    )
    check(
        "J: chart bars 7",
        page.locator("#dashboard-chart .dashboard-chart-bar").count() == 7,
        str(page.locator("#dashboard-chart .dashboard-chart-bar").count()),
    )
    page.click('#chart-range .segmented-btn[data-days="30"]')
    page.wait_for_timeout(150)
    check(
        "J: chart bars 30",
        page.locator("#dashboard-chart .dashboard-chart-bar").count() == 30,
        str(page.locator("#dashboard-chart .dashboard-chart-bar").count()),
    )
    context.close()


def test_k_ui_error(browser) -> None:
    prepare_db(populated=True, failed_scan=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#events-new .dashboard-listing")
    check(
        "K: error visible",
        page.locator("#system-last-error").is_visible(),
    )
    check(
        "K: error text",
        "boom" in page.inner_text("#system-last-error"),
        page.inner_text("#system-last-error"),
    )
    check(
        "K: result error",
        "Ошибка" in page.inner_text("#system-last-result"),
        page.inner_text("#system-last-result"),
    )
    check(
        "K: page not fully red",
        page.locator("#dashboard-system.dashboard-stale").count() == 0,
    )
    context.close()


def test_l_ui_themes(browser) -> None:
    prepare_db(populated=True)
    colors = {}
    for scheme in ("light", "dark"):
        context = browser.new_context(
            color_scheme=scheme, viewport={"width": 1440, "height": 1000}
        )
        page = context.new_page()
        goto(page, "/")
        page.wait_for_selector("#events-new .dashboard-listing")
        colors[scheme] = page.evaluate(
            """() => ({
              body: getComputedStyle(document.body).backgroundColor,
              panel: getComputedStyle(document.querySelector('.dashboard-system')).backgroundColor,
              card: getComputedStyle(document.querySelector('.dashboard-stat')).backgroundColor,
            })"""
        )
        context.close()
    check(
        "L: themes differ",
        colors["light"]["body"] != colors["dark"]["body"],
        str(colors),
    )
    check(
        "L: panels differ",
        colors["light"]["panel"] != colors["dark"]["panel"],
        str(colors),
    )
    check(
        "L: cards differ",
        colors["light"]["card"] != colors["dark"]["card"],
        str(colors),
    )


def test_m_ui_responsive(browser) -> None:
    prepare_db(populated=True)
    for width in (1440, 768, 375):
        context = browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme="light"
        )
        page = context.new_page()
        goto(page, "/")
        page.wait_for_selector("#events-new .dashboard-listing")
        metrics = page.evaluate(
            """() => ({
              pageScrollWidth: document.documentElement.scrollWidth,
              viewportWidth: window.innerWidth,
              cards: document.querySelectorAll('#stats-grid .dashboard-stat').length,
              chart: Boolean(document.querySelector('#dashboard-chart svg')),
            })"""
        )
        check(
            f"M: {width}px no overflow",
            metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
            str(metrics),
        )
        check(f"M: {width}px cards", metrics["cards"] == 5, str(metrics))
        check(f"M: {width}px chart", metrics["chart"], str(metrics))
        context.close()


def test_n_ui_dynamic_update(browser) -> None:
    prepare_db(populated=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#events-new .dashboard-listing")
    before = page.inner_text("#stats-grid")
    conn = avito_db.connect(DB_PATH)
    try:
        add_listing(
            conn,
            "dash-new",
            "Новое объявление",
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    finally:
        conn.close()
    page.evaluate("() => loadDashboard()")
    page.wait_for_timeout(300)
    after = page.inner_text("#stats-grid")
    check("N: stats updated", before != after, f"{before[:80]} / {after[:80]}")
    check(
        "N: new listing visible",
        "Новое объявление" in page.inner_text("#events-new"),
        page.inner_text("#events-new")[:300],
    )
    context.close()


def test_o_ui_no_js_errors(browser) -> None:
    prepare_db(populated=True)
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
    goto(page, "/")
    page.wait_for_selector("#events-new .dashboard-listing")
    page.click('#chart-range .segmented-btn[data-days="30"]')
    page.wait_for_timeout(150)
    page.click("#theme-toggle")
    page.wait_for_timeout(150)
    check("O: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_p_ui_links(browser) -> None:
    prepare_db(populated=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    goto(page, "/")
    page.wait_for_selector("#events-new .dashboard-listing")
    links = page.locator(".dashboard-actions a").evaluate_all(
        "items => items.map((item) => item.getAttribute('href'))"
    )
    check(
        "P: quick links",
        links == ["/searches", "/listings", "/history", "/settings"],
        str(links),
    )
    page.click('.dashboard-actions a[href="/listings"]')
    page.wait_for_url(f"{BASE}/listings")
    check("P: listings navigation", page.url.endswith("/listings"), page.url)
    context.close()


def main() -> int:
    test_a_empty_db()
    test_b_populated()
    test_c_timezone()
    test_d_scan_error()
    test_e_missing_config()
    test_f_chart_empty_days()
    test_g_links()
    test_h_no_fake_values()

    prepare_db(populated=True)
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
                test_i_ui_empty(browser)
                test_j_ui_populated(browser)
                test_k_ui_error(browser)
                test_l_ui_themes(browser)
                test_m_ui_responsive(browser)
                test_n_ui_dynamic_update(browser)
                test_o_ui_no_js_errors(browser)
                test_p_ui_links(browser)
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
