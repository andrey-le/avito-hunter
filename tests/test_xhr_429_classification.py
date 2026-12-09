#!/usr/bin/env python3
"""Tests A–J for XHR/fetch 429 classification and dashboard consistency.

The collector tests use a local HTTP server and headless Chromium.  The
dashboard/history tests use a temporary SQLite database and a local uvicorn
server.  No real Avito, Telegram or AI requests are made.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from _tempdirs import temp_dir  # noqa: E402

DB_PATH = ROOT / "tests" / "_xhr_429.db"
PORT = 8792
BASE = f"http://127.0.0.1:{PORT}"
COLLECTOR_PORT = 8793
COLLECTOR_BASE = f"http://127.0.0.1:{COLLECTOR_PORT}"
XHR_MESSAGE = "XHR/fetch returned 429; no retry attempted"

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


def add_scan(conn, status, errors, cards=1, new=1, started_at=None):
    started_at = started_at or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    with conn:
        cursor = conn.execute(
            "INSERT INTO scan_history("
            "started_at, finished_at, status, cards_found, new_listings, errors"
            ") VALUES(?, ?, ?, ?, ?, ?)",
            (
                started_at,
                started_at,
                status,
                cards,
                new,
                json.dumps(errors, ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)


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


def test_a_classify_scan_event() -> None:
    cases = [
        ("success", [], "success"),
        ("success", [f"warning: {XHR_MESSAGE}"], "warning"),
        ("success", [XHR_MESSAGE], "warning"),
        ("success", ["networkidle timeout"], "error"),
        ("success", [f"warning: {XHR_MESSAGE}", "networkidle timeout"], "error"),
        ("failed", [f"warning: {XHR_MESSAGE}"], "error"),
        ("error", [], "error"),
        ("failed", ["boom"], "error"),
    ]
    for status, errors, expected in cases:
        actual = avito_db.classify_scan_event(
            status, json.dumps(errors, ensure_ascii=False)
        )
        check(
            f"A: {status} {errors} -> {expected}",
            actual == expected,
            actual,
        )
    check(
        "A: malformed errors is an error",
        avito_db.classify_scan_event("success", "not-json") == "error",
    )


class CollectorHandler(BaseHTTPRequestHandler):
    page_html = ""
    document_status = 200

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/web/1/js/items"):
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"rate limited"}')
            return
        if self.path.startswith("/blocked"):
            self.send_response(429)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body>HTTP 429</body></html>")
            return
        if self.path.startswith("/favicon"):
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(self.document_status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(self.page_html.encode("utf-8"))


def start_collector_server(page_html: str) -> ThreadingHTTPServer:
    CollectorHandler.page_html = page_html
    server = ThreadingHTTPServer(("127.0.0.1", COLLECTOR_PORT), CollectorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


CARD_PAGE = """
<!doctype html>
<html><head><title>1 объявление</title></head>
<body>
<div data-marker="item" data-item-id="429-1">
  <a data-marker="item-title" href="/item/429-1"
     title="Роутер в Москве">Роутер</a>
  <img alt="Роутер, Москва">
  <div data-marker="item-location">Москве</div>
  <div data-marker="item-price">
    <meta itemprop="price" content="1000">
    <meta itemprop="priceCurrency" content="RUB">
    <span data-marker="item-price-value">1 000 ₽</span>
  </div>
</div>
<script>fetch('/web/1/js/items').catch(() => {});</script>
</body></html>
"""

EMPTY_PAGE = """
<!doctype html>
<html><head><title>0 объявлений</title></head>
<body>
<p>Нет карточек</p>
<script>fetch('/web/1/js/items').catch(() => {});</script>
</body></html>
"""


def test_b_collector_xhr_429_success() -> None:
    server = start_collector_server(CARD_PAGE)
    results_dir = temp_dir("xhr429_ok_")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                result = public_search_probe.collect_page(
                    page=page,
                    page_number=1,
                    url=COLLECTOR_BASE + "/",
                    results_dir=results_dir,
                    timeout_ms=15000,
                    wait_ms=100,
                )
            finally:
                browser.close()
        check(
            "B: XHR 429 is a warning",
            XHR_MESSAGE in result["warnings"],
            str(result["warnings"]),
        )
        check(
            "B: XHR 429 is not a fatal error",
            XHR_MESSAGE not in result["errors"],
            str(result["errors"]),
        )
        check(
            "B: cards extracted",
            len(result["announcements"]) == 1,
            str(len(result["announcements"])),
        )
        check(
            "B: http 429 observed",
            result["http_429_observed"] is True,
            str(result["http_429_observed"]),
        )
        check(
            "B: page not blocked",
            result["blocked"] is False,
            str(result["block_reason"]),
        )
    finally:
        server.shutdown()
        server.server_close()


def test_c_collector_xhr_429_no_cards() -> None:
    server = start_collector_server(EMPTY_PAGE)
    results_dir = temp_dir("xhr429_empty_")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                result = public_search_probe.collect_page(
                    page=page,
                    page_number=1,
                    url=COLLECTOR_BASE + "/",
                    results_dir=results_dir,
                    timeout_ms=3000,
                    wait_ms=100,
                )
            finally:
                browser.close()
        check(
            "C: XHR 429 warning kept",
            XHR_MESSAGE in result["warnings"],
            str(result["warnings"]),
        )
        check(
            "C: missing cards is a fatal error",
            any("cards did not appear" in item for item in result["errors"]),
            str(result["errors"]),
        )
        check(
            "C: no announcements",
            result["announcements"] == [],
            str(result["announcements"]),
        )
        combined = result["errors"] + [
            f"warning: {item}" for item in result["warnings"]
        ]
        check(
            "C: scan classified as error",
            avito_db.classify_scan_event(
                "success", json.dumps(combined, ensure_ascii=False)
            )
            == "error",
            str(combined),
        )
    finally:
        server.shutdown()
        server.server_close()


def test_d_collector_document_429() -> None:
    server = start_collector_server("<html><body>blocked</body></html>")
    results_dir = temp_dir("xhr429_blocked_")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                result = public_search_probe.collect_page(
                    page=page,
                    page_number=1,
                    url=COLLECTOR_BASE + "/blocked",
                    results_dir=results_dir,
                    timeout_ms=3000,
                    wait_ms=100,
                )
            finally:
                browser.close()
        check(
            "D: document 429 is blocked",
            result["blocked"] is True,
            str(result["block_reason"]),
        )
        check(
            "D: block reason mentions 429",
            "429" in str(result["block_reason"]),
            str(result["block_reason"]),
        )
        check(
            "D: block kind ip_block",
            result["block_kind"] == "ip_block",
            str(result["block_kind"]),
        )
    finally:
        server.shutdown()
        server.server_close()


def test_e_dashboard_api() -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        now = datetime.now(timezone.utc)
        add_scan(
            conn,
            "success",
            [f"warning: {XHR_MESSAGE}"],
            started_at=(now - timedelta(minutes=1)).isoformat(timespec="seconds"),
        )
        add_scan(
            conn,
            "success",
            ["networkidle timeout"],
            started_at=(now - timedelta(minutes=2)).isoformat(timespec="seconds"),
        )
        add_scan(
            conn,
            "failed",
            ["boom"],
            started_at=(now - timedelta(minutes=3)).isoformat(timespec="seconds"),
        )
        add_scan(
            conn,
            "success",
            [],
            started_at=(now - timedelta(minutes=4)).isoformat(timespec="seconds"),
        )
    finally:
        conn.close()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.get("/api/stats")
    check("E: stats 200", response.status_code == 200, response.text[:200])
    events = response.json()["events"]["scan_events"]
    kinds = [item["event_kind"] for item in events]
    check(
        "E: warning/success/error/success",
        kinds == ["warning", "error", "error", "success"],
        str(kinds),
    )
    check(
        "E: warning keeps diagnostic",
        XHR_MESSAGE in str(events[0].get("errors")),
        str(events[0].get("errors")),
    )
    check(
        "E: warning status is success",
        events[0]["status"] == "success",
        str(events[0]["status"]),
    )


def test_f_dashboard_ui(browser) -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        add_scan(conn, "success", [f"warning: {XHR_MESSAGE}"])
    finally:
        conn.close()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector("#events-scan-events .event")
    text = page.inner_text("#events-scan-events")
    check("F: warning badge", "предупреждение" in text, text[:300])
    check("F: success badge", "успех" in text, text[:300])
    check("F: no red error badge", "ошибка" not in text, text[:300])
    check("F: diagnostic text", XHR_MESSAGE in text, text[:300])
    check("F: calm no-errors line", "Ошибок нет" in text, text[:300])
    context.close()


def test_g_history_ui(browser) -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        add_scan(conn, "success", [f"warning: {XHR_MESSAGE}"])
    finally:
        conn.close()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE + "/history", wait_until="networkidle")
    page.wait_for_selector("#scans-table tr")
    text = page.inner_text("#scans-table")
    check("G: history success", "успех" in text, text[:300])
    check(
        "G: history warning",
        "warn"
        in page.locator("#scans-table .badge.warn").first.get_attribute("class"),
        text[:300],
    )
    check("G: history diagnostic", XHR_MESSAGE in text, text[:300])
    check(
        "G: no red error badge",
        page.locator("#scans-table .badge.danger").count() == 0,
        str(page.locator("#scans-table .badge.danger").count()),
    )
    context.close()


def test_h_old_records() -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        add_scan(conn, "success", [XHR_MESSAGE])
    finally:
        conn.close()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    events = client.get("/api/stats").json()["events"]["scan_events"]
    check(
        "H: old raw XHR 429 is warning",
        events[0]["event_kind"] == "warning",
        str(events[0]["event_kind"]),
    )
    check(
        "H: old record status success",
        events[0]["status"] == "success",
        str(events[0]["status"]),
    )


def test_i_real_errors(browser) -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        add_scan(conn, "failed", ["boom"])
    finally:
        conn.close()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    events = client.get("/api/stats").json()["events"]["scan_events"]
    check(
        "I: failed scan is error",
        events[0]["event_kind"] == "error",
        str(events[0]["event_kind"]),
    )
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector("#events-scan-events .event")
    text = page.inner_text("#events-scan-events")
    check("I: dashboard red error", "ошибка" in text, text[:300])
    check("I: dashboard error text", "boom" in text, text[:300])
    context.close()


def test_j_no_regression(browser) -> None:
    prepare_db()
    conn = avito_db.connect(DB_PATH)
    try:
        add_scan(conn, "success", [])
    finally:
        conn.close()
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    events = client.get("/api/stats").json()["events"]["scan_events"]
    check(
        "J: clean success stays success",
        events[0]["event_kind"] == "success",
        str(events[0]["event_kind"]),
    )
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector("#events-scan-events .event")
    text = page.inner_text("#events-scan-events")
    check("J: dashboard success", "сбор" in text, text[:300])
    check("J: no warning", "предупреждение" not in text, text[:300])
    context.close()


def main() -> int:
    test_a_classify_scan_event()
    test_b_collector_xhr_429_success()
    test_c_collector_xhr_429_no_cards()
    test_d_collector_document_429()
    test_e_dashboard_api()
    test_h_old_records()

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
                test_f_dashboard_ui(browser)
                test_g_history_ui(browser)
                test_i_real_errors(browser)
                test_j_no_regression(browser)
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
