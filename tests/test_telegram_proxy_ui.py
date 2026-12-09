#!/usr/bin/env python3
"""Browser test for the Telegram proxy controls (TG-1).

The test uses a temporary database, a local uvicorn server and headless
Chromium.  The Telegram transport is replaced by a fake, so no request ever
reaches the real Bot API or a real proxy.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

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
import proxy_manager  # noqa: E402
import telegram_notifier  # noqa: E402
import telegram_transport  # noqa: E402
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_telegram_proxy_ui.db"
PORT = 8793
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "123456:secret-telegram-token-tg1"
PROXY_ONE = "http://user:secret@127.0.0.1:8080"
PROXY_TWO = "socks5://127.0.0.1:1080"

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


class FakeResponse:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data or {}

    def json(self):
        return self._data


class FakeClient:
    def __init__(self, proxy_url):
        self.proxy_url = proxy_url
        self.closed = False

    def request(self, method, url, **kwargs):
        if method == "GET":
            return FakeResponse(
                200,
                {"ok": True, "result": {"first_name": "Bot", "username": "bot"}},
            )
        return FakeResponse(200, {"ok": True, "result": {"message_id": 11}})

    def close(self):
        self.closed = True


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.init_db(conn)
        avito_db.set_telegram_settings(
            conn,
            bot_name="@TestBot",
            chat_id="12345",
            bot_token=TOKEN,
            enabled=True,
            notify_new=True,
        )
        avito_db.set_proxy_settings(
            conn,
            list_text=f"{PROXY_ONE}\n{PROXY_TWO}",
            mode="auto",
        )
    finally:
        conn.close()


def fake_transport(conn) -> telegram_transport.TelegramTransport:
    settings = avito_db.get_telegram_settings(conn)
    proxy_settings = avito_db.get_proxy_settings(conn)
    entries = proxy_manager.parse_proxy_list(proxy_settings["list_text"])
    routes = telegram_transport.build_routes(
        settings, proxy_settings, entries, {}
    )
    return telegram_transport.TelegramTransport(
        routes, client_factory=lambda proxy_url, timeout: FakeClient(proxy_url)
    )


def goto(page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def open_telegram(page) -> None:
    goto(page, "/settings")
    page.wait_for_selector("#telegram-form")
    page.click('.settings-nav-item[data-section="telegram"]')
    page.wait_for_selector("#telegram-proxy-mode")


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
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on(
                    "console",
                    lambda message: errors.append(message.text)
                    if message.type == "error"
                    and "favicon" not in message.text.lower()
                    else None,
                )
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                open_telegram(page)

                # A — the controls exist and are populated from the proxy list.
                for element in (
                    "telegram-proxy-mode",
                    "telegram-proxy-selection",
                    "telegram-proxy-selected",
                    "telegram-proxy-require-check",
                ):
                    check(f"A: control {element}", page.locator(f"#{element}").count() == 1)
                options = page.locator("#telegram-proxy-selected option").all_inner_texts()
                check(
                    "A: proxy options from existing list",
                    options == ["http://127.0.0.1:8080", "socks5://127.0.0.1:1080"],
                    str(options),
                )
                check(
                    "A: no credentials in options",
                    all("secret" not in text and "user:" not in text for text in options),
                    str(options),
                )
                check(
                    "A: default mode auto",
                    page.input_value("#telegram-proxy-mode") == "auto",
                    page.input_value("#telegram-proxy-mode"),
                )

                # B — manual selection reveals the proxy dropdown.
                page.select_option("#telegram-proxy-mode", "proxy")
                page.select_option("#telegram-proxy-selection", "manual")
                page.wait_for_timeout(100)
                check(
                    "B: selected row visible",
                    page.locator("#telegram-proxy-selected-row").is_visible(),
                )
                page.select_option("#telegram-proxy-selected", PROXY_TWO)
                with page.expect_response(
                    lambda response: "/api/settings/telegram" in response.url
                    and response.request.method == "PUT"
                ):
                    page.click("#telegram-form button[type=submit]")
                page.wait_for_timeout(300)
                conn = avito_db.connect(DB_PATH)
                try:
                    saved = avito_db.get_telegram_settings(conn)
                finally:
                    conn.close()
                check("B: mode saved", saved["proxy_mode"] == "proxy", str(saved))
                check(
                    "B: selection saved",
                    saved["proxy_selection"] == "manual",
                    str(saved),
                )
                check(
                    "B: proxy saved",
                    saved["proxy_selected"] == PROXY_TWO,
                    str(saved),
                )

                # C — the connection check uses the transport and shows details.
                conn = avito_db.connect(DB_PATH)
                try:
                    transport = fake_transport(conn)
                finally:
                    conn.close()
                with patch.object(
                    telegram_notifier,
                    "build_transport",
                    lambda conn, token=None, **kwargs: transport,
                ):
                    with page.expect_response(
                        lambda response: "/api/telegram/check" in response.url
                    ):
                        page.click("#telegram-check")
                page.wait_for_timeout(300)
                status = page.inner_text("#telegram-connection")
                check("C: success text", "Подключение успешно" in status, status)
                check("C: mode shown", "режим" in status, status)
                check("C: route shown", "маршрут" in status, status)
                check("C: duration shown", "мс" in status, status)
                check(
                    "C: route is the selected proxy",
                    "socks5://127.0.0.1:1080" in status,
                    status,
                )
                transport_status = page.inner_text("#telegram-transport-status")
                check(
                    "C: transport status shows last check",
                    "последняя проверка" in transport_status,
                    transport_status,
                )
                check(
                    "C: transport status shows mode",
                    "только через прокси" in transport_status,
                    transport_status,
                )

                # D — no proxy credentials anywhere on the page.
                body = page.inner_text("body")
                check("D: no proxy password", "secret" not in body, "secret leaked")
                check("D: no token", TOKEN not in body, "token leaked")

                # E — direct mode hides the proxy selection.
                page.select_option("#telegram-proxy-mode", "direct")
                page.wait_for_timeout(100)
                check(
                    "E: selection hidden in direct mode",
                    not page.locator("#telegram-proxy-selection-row").is_visible(),
                )
                check(
                    "E: proxy row hidden in direct mode",
                    not page.locator("#telegram-proxy-selected-row").is_visible(),
                )
                check(
                    "E: hint explains direct mode",
                    "Прокси не используется" in page.inner_text("#telegram-proxy-hint"),
                    page.inner_text("#telegram-proxy-hint"),
                )

                # F — the test message goes through the same transport.
                page.select_option("#telegram-proxy-mode", "proxy")
                page.select_option("#telegram-proxy-selection", "manual")
                page.wait_for_timeout(100)
                conn = avito_db.connect(DB_PATH)
                try:
                    transport = fake_transport(conn)
                finally:
                    conn.close()
                with patch.object(
                    telegram_notifier,
                    "build_transport",
                    lambda conn, token=None, **kwargs: transport,
                ):
                    with page.expect_response(
                        lambda response: "/api/telegram/test" in response.url
                    ):
                        page.click("#telegram-test")
                page.wait_for_timeout(300)
                test_status = page.inner_text("#telegram-connection")
                check(
                    "F: test message sent",
                    "Тестовое сообщение отправлено" in test_status,
                    test_status,
                )
                check(
                    "F: test message route",
                    "маршрут" in test_status,
                    test_status,
                )

                check("G: no JS errors", not errors, str(errors[:3]))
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
