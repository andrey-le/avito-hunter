#!/usr/bin/env python3
"""Tests for the mobile dashboard block order (UI-2).

Mobile/tablet: system state → stats → listings → events → subsystems → chart.
Desktop: the original order (chart and events side by side, then listings).
"""

from __future__ import annotations

import json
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

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_dashboard_order.db"
FIXTURE = TESTS_DIR / "fixtures" / "listings_40.json"
PORT = 8795
BASE = f"http://127.0.0.1:{PORT}"

RESULTS: list[tuple[str, bool, str]] = []

SELECTORS = {
    "system": ".dashboard-system",
    "stats": "#stats-grid",
    "listings": ".dashboard-listings-panel",
    "events": ".dashboard-events-panel",
    "subsystems": ".dashboard-subsystems-panel",
    "chart": ".dashboard-chart-panel",
}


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
            conn, "Order test", "https://www.avito.ru/test?q=router", 60
        )
        announcements = json.loads(
            FIXTURE.read_text(encoding="utf-8")
        )["announcements"]
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        stats = avito_db.import_announcements(
            conn, announcements, scan_id, search_id=search_id
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=len(announcements),
            new_listings=stats["new_listings"],
            updated_listings=stats["updated_listings"],
            price_changes=stats["price_changes"],
            status_changes=stats["status_changes"],
            errors=stats["errors"],
        )
    finally:
        conn.close()


def tops(page) -> dict[str, float]:
    return page.evaluate(
        """(selectors) => {
            const result = {};
            for (const [key, selector] of Object.entries(selectors)) {
                const el = document.querySelector(selector);
                result[key] = el ? el.getBoundingClientRect().top : null;
            }
            return result;
        }""",
        SELECTORS,
    )


def ordered(values: dict[str, float], keys: list[str]) -> bool:
    if any(values.get(key) is None for key in keys):
        return False
    return all(values[keys[i]] < values[keys[i + 1]] for i in range(len(keys) - 1))


def main() -> int:
    prepare_db()
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    )
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        print("server did not start")
        return 1

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for width in (320, 375, 768):
                    page = browser.new_page(
                        viewport={"width": width, "height": 900}
                    )
                    page.on(
                        "console",
                        lambda message: errors.append(message.text)
                        if message.type == "error"
                        and "favicon" not in message.text.lower()
                        else None,
                    )
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(BASE + "/", wait_until="networkidle")
                    page.wait_for_selector("#events-new .dashboard-listing")
                    values = tops(page)
                    check(
                        f"{width}px: mobile order",
                        ordered(
                            values,
                            ["system", "stats", "listings", "events",
                             "subsystems", "chart"],
                        ),
                        str(values),
                    )
                    check(
                        f"{width}px: chart is last",
                        values["chart"] == max(
                            value for value in values.values()
                            if value is not None
                        ),
                        str(values),
                    )
                    overflow = page.evaluate(
                        "() => document.documentElement.scrollWidth - window.innerWidth"
                    )
                    check(f"{width}px: no horizontal overflow", overflow <= 0, str(overflow))
                    counts = page.evaluate(
                        """() => ({
                            listings: document.querySelectorAll('#events-new').length,
                            events: document.querySelectorAll('#events-scan-events').length,
                            chart: document.querySelectorAll('#dashboard-chart').length,
                            subsystems: document.querySelectorAll('#dashboard-subsystems').length,
                        })"""
                    )
                    check(
                        f"{width}px: no duplicated blocks",
                        all(value == 1 for value in counts.values()),
                        str(counts),
                    )
                    check(
                        f"{width}px: listings rendered",
                        page.locator("#events-new .dashboard-listing").count() > 0,
                    )
                    check(
                        f"{width}px: events rendered",
                        page.locator("#events-scan-events .dashboard-event").count() > 0,
                    )
                    page.close()

                # Just above the breakpoint the desktop layout must be back.
                page = browser.new_page(viewport={"width": 1101, "height": 900})
                page.goto(BASE + "/", wait_until="networkidle")
                page.wait_for_selector("#events-new .dashboard-listing")
                values = tops(page)
                check(
                    "1101px: desktop layout restored",
                    abs(values["chart"] - values["events"]) < 5
                    and values["chart"] < values["listings"],
                    str(values),
                )
                page.close()

                # Desktop keeps the original order.
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on(
                    "console",
                    lambda message: errors.append(message.text)
                    if message.type == "error"
                    and "favicon" not in message.text.lower()
                    else None,
                )
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(BASE + "/", wait_until="networkidle")
                page.wait_for_selector("#events-new .dashboard-listing")
                values = tops(page)
                check(
                    "1440px: system and stats first",
                    ordered(values, ["system", "stats"]),
                    str(values),
                )
                check(
                    "1440px: chart and events share a row",
                    abs(values["chart"] - values["events"]) < 5,
                    str(values),
                )
                check(
                    "1440px: listings and subsystems share a row",
                    abs(values["listings"] - values["subsystems"]) < 5,
                    str(values),
                )
                check(
                    "1440px: chart row above listings row",
                    values["chart"] < values["listings"],
                    str(values),
                )
                check(
                    "1440px: original order kept",
                    values["stats"] < values["chart"] < values["listings"],
                    str(values),
                )
                overflow = page.evaluate(
                    "() => document.documentElement.scrollWidth - window.innerWidth"
                )
                check("1440px: no horizontal overflow", overflow <= 0, str(overflow))

                # Interactive elements still work.
                check(
                    "desktop: chart range buttons",
                    page.locator("#chart-range .segmented-btn").count() == 2,
                )
                page.click('#chart-range .segmented-btn[data-days="30"]')
                page.wait_for_timeout(200)
                check(
                    "desktop: 30-day range active",
                    page.locator(
                        '#chart-range .segmented-btn[data-days="30"].active'
                    ).count() == 1,
                )
                check(
                    "desktop: listings link",
                    page.locator(
                        '.dashboard-listings-panel a[href="/listings"]'
                    ).count() == 1,
                )
                check(
                    "desktop: events link",
                    page.locator(
                        '.dashboard-events-panel a[href="/history"]'
                    ).count() == 1,
                )
                check("no JS errors", not errors, str(errors[:3]))
                page.close()
            finally:
                browser.close()
    finally:
        server.should_exit = True
        time.sleep(0.3)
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
