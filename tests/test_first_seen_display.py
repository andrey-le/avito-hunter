#!/usr/bin/env python3
"""Tests A–H for first_seen_at storage, API and display.

The tests use a temporary SQLite database and a local uvicorn server.  They
never call Avito, Telegram or an AI provider.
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
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_first_seen_display.db"
PORT = 8794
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
    first_seen_at,
    published_at=None,
    published_at_precision=None,
):
    with conn:
        conn.execute(
            "INSERT INTO listings("
            "avito_id, title, price, url, location, published_at, "
            "published_at_precision, first_seen_at, last_seen_at, status, "
            "is_reserved, shipping_available) VALUES(?, ?, 1000, ?, 'Москва', "
            "?, ?, ?, ?, 'active', 0, 1)",
            (
                avito_id,
                f"Объявление {avito_id}",
                f"https://www.avito.ru/item/{avito_id}",
                published_at,
                published_at_precision,
                first_seen_at,
                first_seen_at,
            ),
        )


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.init_db(conn)
        avito_db.set_display_timezone(conn, "Europe/Moscow")
        add_listing(
            conn,
            "fs-1",
            "2026-12-02T14:37:25+00:00",
            "2026-12-01T00:00:00+05:00",
            "day",
        )
        add_listing(conn, "fs-2", "2026-12-03T09:15:00+00:00")
        # Historical record without a time part: must not invent 00:00:00.
        add_listing(conn, "fs-3", "2026-12-02")
        add_listing(conn, "fs-4", "2026-12-04T00:00:00+00:00")
        # Hour precision carries a real publication time and must keep it.
        add_listing(
            conn,
            "fs-5",
            "2026-12-02T10:00:00+00:00",
            "2026-12-01T14:37:25+05:00",
            "hour",
        )
    finally:
        conn.close()


def test_a_storage() -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT first_seen_at FROM listings WHERE avito_id = 'fs-1'"
        ).fetchone()
        check(
            "A: SQLite keeps full time",
            row["first_seen_at"] == "2026-12-02T14:37:25+00:00",
            str(row["first_seen_at"]),
        )
        row = conn.execute(
            "SELECT first_seen_at FROM listings WHERE avito_id = 'fs-3'"
        ).fetchone()
        check(
            "A: historical date-only kept",
            row["first_seen_at"] == "2026-12-02",
            str(row["first_seen_at"]),
        )
    finally:
        conn.close()


def test_b_api() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/listings", params={"page_size": 100})
    check("B: listings 200", response.status_code == 200, response.text[:200])
    items = {item["avito_id"]: item for item in response.json()["items"]}
    check(
        "B: API keeps full time",
        items["fs-1"]["first_seen_at"] == "2026-12-02T17:37:25+03:00",
        str(items["fs-1"]["first_seen_at"]),
    )
    check(
        "B: API localizes time",
        items["fs-2"]["first_seen_at"] == "2026-12-03T12:15:00+03:00",
        str(items["fs-2"]["first_seen_at"]),
    )
    check(
        "B: API keeps date-only historical",
        items["fs-3"]["first_seen_at"] == "2026-12-02",
        str(items["fs-3"]["first_seen_at"]),
    )
    detail = client.get("/api/listings/fs-1").json()
    check(
        "B: detail keeps full time",
        detail["listing"]["first_seen_at"] == "2026-12-02T17:37:25+03:00",
        str(detail["listing"]["first_seen_at"]),
    )


def test_c_listings_ui(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE + "/listings", wait_until="networkidle")
    page.wait_for_selector("#listings-table tr")
    rows = page.locator("#listings-table tr").all()
    by_title = {}
    for row in rows:
        cells = row.locator("td").all_inner_texts()
        by_title[cells[1].split("\n")[0]] = cells
    check(
        "C: discovery time shown",
        by_title["Объявление fs-1"][4] == "2026-12-02 17:37",
        str(by_title["Объявление fs-1"]),
    )
    check(
        "C: second discovery time shown",
        by_title["Объявление fs-2"][4] == "2026-12-03 12:15",
        str(by_title["Объявление fs-2"]),
    )
    check(
        "C: historical date-only not invented",
        by_title["Объявление fs-3"][4] == "2026-12-02",
        str(by_title["Объявление fs-3"]),
    )
    check(
        "C: real midnight kept",
        by_title["Объявление fs-4"][4] == "2026-12-04 03:00",
        str(by_title["Объявление fs-4"]),
    )
    check(
        "C: publication date without midnight",
        "опубл. ~2026-12-01" in by_title["Объявление fs-1"][1]
        and "00:00:00" not in by_title["Объявление fs-1"][1],
        str(by_title["Объявление fs-1"]),
    )
    check(
        "C: hour-precision publication keeps time",
        "опубл. ~2026-12-01 14:37" in by_title["Объявление fs-5"][1],
        str(by_title["Объявление fs-5"]),
    )
    context.close()


def test_d_detail_ui(browser) -> None:
    prepare_db()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE + "/listings/fs-1", wait_until="networkidle")
    page.wait_for_selector("#listing-detail .panel")
    text = page.inner_text("#listing-detail")
    check(
        "D: detail discovery time",
        "2026-12-02 17:37" in text,
        text[:500],
    )
    check(
        "D: detail publication date",
        "~2026-12-01" in text and "2026-12-01 00:00:00" not in text,
        text[:500],
    )
    page.goto(BASE + "/listings/fs-5", wait_until="networkidle")
    page.wait_for_selector("#listing-detail .panel")
    text = page.inner_text("#listing-detail")
    check(
        "D: detail hour-precision publication time",
        "~2026-12-01 14:37" in text,
        text[:500],
    )
    context.close()


def test_e_timezone() -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.set_display_timezone(conn, "Asia/Yekaterinburg")
    finally:
        conn.close()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    items = {
        item["avito_id"]: item
        for item in client.get("/api/listings", params={"page_size": 100}).json()[
            "items"
        ]
    }
    check(
        "E: Yekaterinburg time",
        items["fs-1"]["first_seen_at"] == "2026-12-02T19:37:25+05:00",
        str(items["fs-1"]["first_seen_at"]),
    )


def test_f_no_artificial_midnight() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    items = {
        item["avito_id"]: item
        for item in client.get("/api/listings", params={"page_size": 100}).json()[
            "items"
        ]
    }
    check(
        "F: fs-1 not midnight",
        not items["fs-1"]["first_seen_at"].endswith("T00:00:00+03:00"),
        str(items["fs-1"]["first_seen_at"]),
    )
    check(
        "F: fs-2 not midnight",
        not items["fs-2"]["first_seen_at"].endswith("T00:00:00+03:00"),
        str(items["fs-2"]["first_seen_at"]),
    )
    check(
        "F: fs-4 is a real midnight",
        items["fs-4"]["first_seen_at"] == "2026-12-04T03:00:00+03:00",
        str(items["fs-4"]["first_seen_at"]),
    )


def test_g_js_helpers() -> None:
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("G: fmtDate helper", "function fmtDate(value)" in js)
    check("G: fmtDateMinute helper", "function fmtDateMinute(value)" in js)
    check("G: fmtDateOnly helper", "function fmtDateOnly(value)" in js)
    check(
        "G: listings use fmtDateMinute(first_seen_at)",
        "fmtDateMinute(x.first_seen_at)" in js,
    )
    check(
        "G: detail uses fmtDateMinute(first_seen_at)",
        "fmtDateMinute(l.first_seen_at)" in js,
    )
    check(
        "G: publication uses fmtPublishedDate",
        "fmtPublishedDate(x)" in js and "fmtPublishedDate(l)" in js,
    )
    check(
        "G: day precision uses fmtDateOnly",
        "fmtDateOnly(item.published_at)" in js,
    )


def test_h_no_regression() -> None:
    prepare_db()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/listings", params={"page_size": 100})
    check("H: listings 200", response.status_code == 200, response.text[:200])
    items = response.json()["items"]
    check("H: five listings", len(items) == 5, str(len(items)))
    check(
        "H: first_seen_at present",
        all(item.get("first_seen_at") for item in items),
        str([item.get("first_seen_at") for item in items]),
    )


def main() -> int:
    test_a_storage()
    test_b_api()
    test_e_timezone()
    test_f_no_artificial_midnight()
    test_g_js_helpers()
    test_h_no_regression()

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
                test_c_listings_ui(browser)
                test_d_detail_ui(browser)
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
