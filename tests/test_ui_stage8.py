#!/usr/bin/env python3
"""Stage 8 UI smoke test: status indicators and timezone rendering.

Runs a local uvicorn server with a temporary database and a headless Chromium.
It never calls Avito or Telegram.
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

DB_PATH = ROOT / "tests" / "_ui_stage8.db"
SHOTS = ROOT / "results"
PORT = 8765
UTC_STAMP = "2026-12-02T19:19:59+00:00"
MOSCOW_STAMP = "2026-12-02 22:19:59"
MOSCOW_STAMP_MINUTE = "2026-12-02 22:19"
PUBLISHED_ISO = "2026-11-30T00:00:00+05:00"
# ``published_at`` is a source wall-clock value: the calendar date is kept and
# only the offset is replaced.  The date comes from the search page, so the UI
# marks it as approximate with a leading "~".
PUBLISHED_DATE = "~2026-11-30"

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
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "UI stage 8", "https://example.test/ui", 60
    )
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    avito_db.set_scheduler_state(conn, "last_check_at", UTC_STAMP)
    with conn:
        conn.execute(
            "UPDATE search_queries SET next_run_at = ? WHERE id = ?",
            (UTC_STAMP, search_id),
        )
    scan_id = avito_db.start_scan(
        conn, started_at=UTC_STAMP, search_id=search_id
    )
    announcements = [
        {
            "id": "ui-red",
            "title": "Красный статус",
            "price": 100,
            "link": "https://www.avito.ru/item/ui-red",
            "location": "Новокузнецке",
            "published_at": PUBLISHED_ISO,
            "published_at_text": "3 дня назад",
            "reserved": True,
            "shipping_available": True,
            "ready_to_ship": None,
        },
        {
            "id": "ui-yellow",
            "title": "Жёлтый статус",
            "price": 200,
            "link": "https://www.avito.ru/item/ui-yellow",
            "location": "Москва",
            "reserved": False,
            "shipping_available": False,
            "ready_to_ship": None,
        },
        {
            "id": "ui-green",
            "title": "Зелёный статус",
            "price": 300,
            "link": "https://www.avito.ru/item/ui-green",
            "location": "Москва",
            "reserved": False,
            "shipping_available": True,
            "ready_to_ship": None,
        },
        {
            "id": "ui-gray",
            "title": "Неизвестная доставка",
            "price": 400,
            "link": "https://www.avito.ru/item/ui-gray",
            "location": "Москва",
            "reserved": None,
            "shipping_available": None,
            "ready_to_ship": None,
        },
    ]
    stats = avito_db.import_announcements(
        conn,
        announcements,
        scan_id,
        observed_at=UTC_STAMP,
        search_id=search_id,
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=4,
        new_listings=stats["new_listings"],
        updated_listings=stats["updated_listings"],
        price_changes=stats["price_changes"],
        status_changes=stats["status_changes"],
        errors=stats["errors"],
        finished_at=UTC_STAMP,
    )
    avito_db.update_search_run(
        conn,
        search_id,
        status="success",
        error=None,
        started_at=UTC_STAMP,
        finished_at=UTC_STAMP,
    )
    conn.close()


def main() -> int:
    prepare_db()
    SHOTS.mkdir(exist_ok=True)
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

            # Dashboard.
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.wait_for_selector("#events-new .listing-status")
            dashboard_statuses = page.locator("#events-new .listing-status").count()
            check("dashboard: four status indicators", dashboard_statuses >= 4, str(dashboard_statuses))
            check(
                "dashboard: red indicator",
                page.locator("#events-new .listing-status.red").count() >= 1,
            )
            check(
                "dashboard: yellow indicator",
                page.locator("#events-new .listing-status.yellow").count() >= 1,
            )
            check(
                "dashboard: green indicator",
                page.locator("#events-new .listing-status.green").count() >= 1,
            )
            check(
                "dashboard: no gray indicator",
                page.locator("#events-new .listing-status.gray").count() == 0,
            )
            check(
                "dashboard: unknown delivery is yellow",
                page.locator("#events-new .listing-status.yellow").count() >= 2,
            )
            check(
                "dashboard: tooltip present",
                bool(page.locator("#events-new .listing-status").first.get_attribute("title")),
            )
            dashboard_text = page.inner_text("#events-new")
            check(
                "dashboard: publication date",
                PUBLISHED_DATE in dashboard_text,
                dashboard_text[:300],
            )
            check(
                "dashboard: discovery time shown",
                MOSCOW_STAMP_MINUTE in dashboard_text,
                dashboard_text[:300],
            )
            check(
                "dashboard: city in nominative",
                "Новокузнецк" in dashboard_text
                and "Новокузнецке" not in dashboard_text,
                dashboard_text[:300],
            )
            page.screenshot(path=str(SHOTS / "stage8_dashboard.png"), full_page=True)

            # Listings.
            page.goto(f"http://127.0.0.1:{PORT}/listings", wait_until="networkidle")
            page.wait_for_selector("#listings-table .listing-status")
            headers = page.locator("#listings-table").locator("xpath=ancestor::table").locator("th").all_inner_texts()
            headers_upper = [item.upper() for item in headers]
            check("listings: status header", "СТАТУС" in headers_upper, str(headers))
            check("listings: no reserve header", "РЕЗЕРВ" not in headers_upper, str(headers))
            check("listings: no delivery header", "ДОСТАВКА" not in headers_upper, str(headers))
            check("listings: no ready header", "ГОТОВ" not in headers_upper, str(headers))
            check(
                "listings: four status indicators",
                page.locator("#listings-table .listing-status").count() == 4,
                str(page.locator("#listings-table .listing-status").count()),
            )
            check(
                "listings: Moscow time",
                MOSCOW_STAMP_MINUTE in page.inner_text("#listings-table"),
                page.inner_text("#listings-table")[:300],
            )
            listings_text = page.inner_text("#listings-table")
            check(
                "listings: city in nominative",
                "Новокузнецк" in listings_text
                and "Новокузнецке" not in listings_text,
                listings_text[:300],
            )
            page.screenshot(path=str(SHOTS / "stage8_listings.png"), full_page=True)

            # Detail.
            page.goto(
                f"http://127.0.0.1:{PORT}/listings/ui-red",
                wait_until="networkidle",
            )
            page.wait_for_selector("#listing-detail .listing-status")
            check(
                "detail: red status",
                page.locator("#listing-detail .listing-status.red").count() == 1,
            )
            check(
                "detail: status description",
                "Зарезервировано"
                in (
                    page.locator("#listing-detail .listing-status")
                    .first.get_attribute("title")
                    or ""
                ),
                str(
                    page.locator("#listing-detail .listing-status")
                    .first.get_attribute("title")
                ),
            )
            check(
                "detail: Moscow time",
                MOSCOW_STAMP_MINUTE in page.inner_text("#listing-detail"),
                page.inner_text("#listing-detail")[:300],
            )
            detail_text = page.inner_text("#listing-detail")
            check(
                "detail: city in nominative",
                "Новокузнецк" in detail_text
                and "Новокузнецке" not in detail_text,
                detail_text[:300],
            )
            page.screenshot(path=str(SHOTS / "stage8_detail.png"), full_page=True)

            # Settings.
            page.goto(f"http://127.0.0.1:{PORT}/settings", wait_until="networkidle")
            page.wait_for_function(
                "document.querySelectorAll('#timezone-select option').length > 0"
            )
            check(
                "settings: timezone value",
                page.input_value("#timezone-select") == "Europe/Moscow",
                page.input_value("#timezone-select"),
            )
            options = page.locator("#timezone-select option").all_inner_texts()
            check(
                "settings: Helsinki option",
                any("Хельсинки" in item for item in options),
                str(options[:5]),
            )
            check(
                "settings: reserved filter unchecked",
                page.is_checked("#telegram-exclude-reserved") is False,
            )
            check(
                "settings: delivery filter unchecked",
                page.is_checked("#telegram-exclude-delivery") is False,
            )
            check(
                "settings: filter block title",
                "Фильтрация уведомлений" in page.inner_text("#telegram-form"),
            )
            page.screenshot(path=str(SHOTS / "stage8_settings.png"), full_page=True)

            # Scheduler.
            page.goto(f"http://127.0.0.1:{PORT}/scheduler", wait_until="networkidle")
            page.wait_for_selector("#scheduler-status .stat")
            scheduler_text = page.inner_text("#scheduler-status")
            check(
                "scheduler: Moscow time",
                MOSCOW_STAMP in scheduler_text,
                scheduler_text[:300],
            )
            check(
                "scheduler: no raw UTC ISO",
                "T19:19:59+00:00" not in scheduler_text,
                scheduler_text[:300],
            )
            page.screenshot(path=str(SHOTS / "stage8_scheduler.png"), full_page=True)

            # History.
            page.goto(f"http://127.0.0.1:{PORT}/history", wait_until="networkidle")
            page.wait_for_selector("#scans-table tr")
            history_text = page.inner_text("#scans-table")
            check(
                "history: Moscow time",
                MOSCOW_STAMP in history_text,
                history_text[:300],
            )
            check(
                "history: no raw UTC ISO",
                "T19:19:59+00:00" not in history_text,
                history_text[:300],
            )
            page.screenshot(path=str(SHOTS / "stage8_history.png"), full_page=True)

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
