#!/usr/bin/env python3
"""Tests A-J for the compact Telegram delivery history block.

Runs a local uvicorn server with a temporary database and headless Chromium.
No real Telegram message is sent.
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

DB_PATH = ROOT / "tests" / "_test_telegram_history_ui.db"
PORT = 8766
UTC_STAMP = "2026-12-02T19:19:59+00:00"
LONG_TEXT = (
    "Очень длинное сообщение Telegram для проверки компактной истории. "
    "Оно не должно растягивать блок по горизонтали или вертикали. "
    "Полный текст доступен через раскрытие строки. " * 4
)
LONG_ERROR = (
    "Telegram API returned a very long diagnostic error that must be "
    "truncated in the table cell and available through the title tooltip. " * 3
)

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


def insert_history(conn, count: int, start_id: int = 1) -> None:
    statuses = ["pending", "sending", "sent", "failed"]
    profile = avito_db.list_telegram_profiles(conn)[0]
    with conn:
        for index in range(count):
            row_id = start_id + index
            status = statuses[index % len(statuses)]
            payload = {
                "avito_id": f"item-{row_id}",
                "title": f"Объявление {row_id}",
                "search_name": "Тестовый поиск",
                "text": f"{LONG_TEXT} #{row_id}",
            }
            sent_at = UTC_STAMP if status == "sent" else None
            message_id = str(1000 + row_id) if status == "sent" else None
            last_error = LONG_ERROR if status == "failed" else None
            cursor = conn.execute(
                """
                INSERT INTO telegram_outbox(
                    event_type, event_key, payload_json, status, attempts,
                    created_at, next_attempt_at, sent_at, last_error,
                    telegram_message_id, profile_id
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "new_listing",
                    f"new_listing:item-{row_id}",
                    json.dumps(payload, ensure_ascii=False),
                    status,
                    1 if status != "pending" else 0,
                    UTC_STAMP,
                    UTC_STAMP,
                    sent_at,
                    last_error,
                    message_id,
                    profile["id"],
                ),
            )
            if status in ("sent", "failed"):
                conn.execute(
                    """
                    INSERT INTO telegram_delivery_history(
                        outbox_id, profile_id, attempted_at, status,
                        http_status, error, error_type, route, elapsed_ms,
                        attempt
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(cursor.lastrowid),
                        profile["id"],
                        UTC_STAMP,
                        status,
                        200 if status == "sent" else 500,
                        None if status == "sent" else LONG_ERROR,
                        None if status == "sent" else "api",
                        "direct",
                        5 if status == "sent" else 10,
                        1,
                    ),
                )


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_display_timezone(conn, "Europe/Moscow")
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="123:test-token",
        enabled=True,
        notify_new=True,
    )
    insert_history(conn, 60)
    conn.close()


def main() -> int:
    prepare_db()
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
            page.goto(f"http://127.0.0.1:{PORT}/settings", wait_until="networkidle")
            page.wait_for_selector("#telegram-history-table tr")

            # A — the block is bounded and scrolls internally.
            scroll = page.locator(".telegram-history-scroll")
            check("A: scroll container exists", scroll.count() == 1)
            metrics = page.evaluate(
                """() => {
                  const el = document.querySelector('.telegram-history-scroll');
                  const style = getComputedStyle(el);
                  return {
                    maxHeight: style.maxHeight,
                    overflowY: style.overflowY,
                    clientHeight: el.clientHeight,
                    scrollHeight: el.scrollHeight,
                    pageScrollWidth: document.documentElement.scrollWidth,
                    viewportWidth: window.innerWidth,
                  };
                }"""
            )
            check(
                "A: max height 380px",
                metrics["maxHeight"] == "380px",
                str(metrics),
            )
            check(
                "A: vertical scroll enabled",
                metrics["overflowY"] in ("auto", "scroll"),
                str(metrics),
            )
            check(
                "A: large history scrolls",
                metrics["scrollHeight"] > metrics["clientHeight"],
                str(metrics),
            )
            check(
                "A: block height bounded",
                metrics["clientHeight"] <= 400,
                str(metrics),
            )
            check(
                "A: no page horizontal scroll",
                metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                str(metrics),
            )

            # B — sticky header and status colours.
            header_position = page.evaluate(
                "getComputedStyle(document.querySelector('.telegram-history-table thead th')).position"
            )
            check("B: sticky table header", header_position == "sticky", header_position)
            check(
                "B: sent badge",
                page.locator("#telegram-history-table .badge.ok").count() > 0,
            )
            check(
                "B: failed badge",
                page.locator("#telegram-history-table .badge.danger").count() > 0,
            )
            check(
                "B: pending/sending badge",
                page.locator("#telegram-history-table .badge.warn").count() > 0,
            )

            # C — long text is truncated and the full text is available.
            first_summary = page.locator(
                "#telegram-history-table .history-text summary"
            ).first
            summary_text = first_summary.inner_text()
            summary_title = first_summary.get_attribute("title") or ""
            check(
                "C: preview is truncated",
                len(summary_text) <= 91,
                str(len(summary_text)),
            )
            check(
                "C: full text in tooltip",
                len(summary_title) > len(summary_text),
                str(len(summary_title)),
            )
            first_summary.click()
            page.wait_for_selector("#telegram-history-table .history-text pre.log")
            full_text = page.locator(
                "#telegram-history-table .history-text pre.log"
            ).first.inner_text()
            check(
                "C: full text expandable",
                len(full_text) > len(summary_text),
                str(len(full_text)),
            )
            check(
                "C: long text does not break page width",
                page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth + 1"
                ),
            )

            # D — object and error cells are compact.
            object_cell = page.locator(
                "#telegram-history-table td.history-object"
            ).first
            check(
                "D: object cell has tooltip",
                bool(object_cell.get_attribute("title")),
            )
            error_cell = page.locator(
                "#telegram-history-table td.history-error"
            ).first
            check(
                "D: error cell has tooltip",
                bool(error_cell.get_attribute("title")),
            )

            # D2 — profile cards, filters and attempt details.
            page.wait_for_selector(".telegram-profile-card")
            check(
                "D2: profile cards",
                page.locator(".telegram-profile-card").count() >= 1,
            )
            check(
                "D2: profile state badge",
                page.locator(".telegram-profile-card .badge").count() >= 1,
            )
            check(
                "D2: profile counters",
                page.locator(".telegram-profile-counters").count() >= 1,
            )
            check(
                "D2: history profile filter",
                page.locator("#telegram-history-profile option").count() >= 2,
            )
            page.select_option("#telegram-history-profile", "1")
            page.click("#telegram-history-apply")
            page.wait_for_timeout(500)
            check(
                "D2: history filtered by profile",
                page.evaluate(
                    """() => Array.from(
                      document.querySelectorAll('#telegram-history-table tr')
                    ).every((row) => row.children[2]?.textContent.trim() === 'Основной')"""
                ),
            )
            page.locator(
                "#telegram-history-table tr:has(.badge.ok) button[data-attempts]"
            ).first.click()
            page.wait_for_selector("#telegram-attempts-modal:not(.hidden)")
            page.wait_for_selector(".telegram-attempts-table tbody tr")
            check(
                "D2: attempts modal",
                page.locator(".telegram-attempts-table tbody tr").count() >= 1,
            )
            page.click("#telegram-attempts-modal [data-close-modal]")
            page.locator(
                ".telegram-profile-card [data-profile-action=details]"
            ).first.click()
            check(
                "D2: details selects profile",
                page.input_value("#telegram-history-profile") == "1",
            )

            # E — retry action still works.
            retry = page.locator("#telegram-history-table button[data-retry]").first
            check("E: retry button exists", retry.count() == 1)
            retry_id = retry.get_attribute("data-retry")
            retry.click()
            page.wait_for_function(
                """(id) => {
                  const rows = Array.from(document.querySelectorAll('#telegram-history-table tr'));
                  const row = rows.find((item) => item.children[0]?.textContent.trim() === id);
                  return row && row.querySelector('.badge.warn')?.textContent.trim() === 'pending';
                }""",
                arg=retry_id,
            )
            check("E: retry returns row to pending", True)

            # F — new records appear after a refresh.
            conn = avito_db.connect(DB_PATH)
            insert_history(conn, 1, start_id=9999)
            conn.close()
            page.evaluate("loadTelegramHistory()")
            page.wait_for_function(
                "document.querySelector('#telegram-history-table').textContent.includes('9999')"
            )
            check("F: new record appears", True)

            # G — short history does not create a scrollbar.
            conn = avito_db.connect(DB_PATH)
            with conn:
                conn.execute(
                    "DELETE FROM telegram_outbox WHERE id NOT IN "
                    "(SELECT id FROM telegram_outbox ORDER BY id DESC LIMIT 2)"
                )
            conn.close()
            page.evaluate("loadTelegramHistory()")
            page.wait_for_function(
                "document.querySelectorAll('#telegram-history-table tr').length === 2"
            )
            short_metrics = page.evaluate(
                """() => {
                  const el = document.querySelector('.telegram-history-scroll');
                  return {clientHeight: el.clientHeight, scrollHeight: el.scrollHeight};
                }"""
            )
            check(
                "G: short history fits",
                short_metrics["scrollHeight"] <= short_metrics["clientHeight"] + 1,
                str(short_metrics),
            )

            # H — narrow screen keeps the page width and the block bounded.
            page.set_viewport_size({"width": 480, "height": 800})
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#telegram-history-table tr")
            narrow = page.evaluate(
                """() => {
                  const el = document.querySelector('.telegram-history-scroll');
                  return {
                    pageScrollWidth: document.documentElement.scrollWidth,
                    viewportWidth: window.innerWidth,
                    clientHeight: el.clientHeight,
                    maxHeight: getComputedStyle(el).maxHeight,
                  };
                }"""
            )
            check(
                "H: narrow page has no horizontal scroll",
                narrow["pageScrollWidth"] <= narrow["viewportWidth"] + 1,
                str(narrow),
            )
            check(
                "H: narrow block bounded",
                narrow["clientHeight"] <= 400 and narrow["maxHeight"] == "380px",
                str(narrow),
            )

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
