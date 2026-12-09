#!/usr/bin/env python3
"""Tests for the Telegram transport over the existing proxy list (TG-1).

The tests never touch the real Telegram API or real proxies: HTTP clients are
replaced by fakes through the transport's ``client_factory`` hook, and the web
endpoints are exercised with ``TestClient`` and a patched transport builder.
"""

from __future__ import annotations

import json
import logging
import shutil
import ssl
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import proxy_manager  # noqa: E402
import telegram_notifier  # noqa: E402
import telegram_transport  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_telegram_proxy.db"
TOKEN = "123456:AAH-test-token-value"
CHAT_ID = "12345"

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
    def __init__(self, status_code: int = 200, data: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class FakeClient:
    """Minimal httpx.Client replacement bound to one route."""

    def __init__(self, proxy_url, script):
        self.proxy_url = proxy_url
        self.script = script
        self.calls: list[tuple[str, str, dict]] = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.script(self.proxy_url, method, url)

    def close(self):
        self.closed = True


def make_factory(script):
    clients: list[FakeClient] = []

    def factory(proxy_url, timeout):
        client = FakeClient(proxy_url, script)
        clients.append(client)
        return client

    return factory, clients


def ok_script(proxy_url, method, url):
    if method == "GET":
        return FakeResponse(
            200, {"ok": True, "result": {"first_name": "Bot", "username": "bot"}}
        )
    return FakeResponse(200, {"ok": True, "result": {"message_id": 7}})


def fresh_db():
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def configure_telegram(conn, **overrides):
    values = {
        "bot_name": "@TestBot",
        "chat_id": CHAT_ID,
        "bot_token": TOKEN,
        "enabled": True,
        "notify_new": True,
    }
    values.update(overrides)
    return avito_db.set_telegram_settings(conn, **values)


def configure_proxies(conn, text, mode="direct", selected="", position=0):
    return avito_db.set_proxy_settings(
        conn,
        list_text=text,
        mode=mode,
        selected=selected,
        position=position,
    )


def build_fake_transport(conn, script, token=TOKEN):
    factory, clients = make_factory(script)
    settings = avito_db.get_telegram_settings(conn)
    proxy_settings = avito_db.get_proxy_settings(conn)
    entries = proxy_manager.parse_proxy_list(proxy_settings["list_text"])
    routes = telegram_transport.build_routes(
        settings,
        proxy_settings,
        entries,
        avito_db.get_proxy_check_results(conn),
    )
    transport = telegram_transport.TelegramTransport(
        routes, client_factory=factory, token=token
    )
    return transport, clients


def main() -> int:
    # A — direct connection.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="direct")
    configure_proxies(conn, "http://127.0.0.1:8080")
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("A: direct check ok", result["ok"] is True, str(result))
    check("A: direct route", result["route"] == "direct", str(result))
    check("A: direct client has no proxy", clients[0].proxy_url is None)
    check("A: direct mode ignores proxy list", len(clients) == 1)
    transport.close()
    conn.close()

    # B — HTTP proxy.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://user:pass@127.0.0.1:8080",
    )
    configure_proxies(conn, "http://user:pass@127.0.0.1:8080")
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("B: http proxy check ok", result["ok"] is True, str(result))
    check(
        "B: http proxy url passed to client",
        clients[0].proxy_url == "http://user:pass@127.0.0.1:8080",
        str(clients[0].proxy_url),
    )
    check(
        "B: route hides credentials",
        result["route"] == "http://127.0.0.1:8080",
        str(result["route"]),
    )
    transport.close()
    conn.close()

    # C — SOCKS5 proxy.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="socks5://127.0.0.1:1080",
    )
    configure_proxies(conn, "socks5://127.0.0.1:1080")
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("C: socks5 check ok", result["ok"] is True, str(result))
    check(
        "C: socks5 url passed to client",
        clients[0].proxy_url == "socks5://127.0.0.1:1080",
        str(clients[0].proxy_url),
    )
    transport.close()
    conn.close()

    # D — HTTPS proxy.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="https://127.0.0.1:8443",
    )
    configure_proxies(conn, "https://127.0.0.1:8443")
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("D: https proxy check ok", result["ok"] is True, str(result))
    check(
        "D: https url passed to client",
        clients[0].proxy_url == "https://127.0.0.1:8443",
        str(clients[0].proxy_url),
    )
    transport.close()
    conn.close()

    # E — automatic mode: direct fails, proxy succeeds.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="auto")
    configure_proxies(conn, "http://127.0.0.1:8080")

    def direct_blocked(proxy_url, method, url):
        if proxy_url is None:
            raise httpx.ConnectError("direct connection blocked")
        return ok_script(proxy_url, method, url)

    transport, clients = build_fake_transport(conn, direct_blocked)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("E: auto falls back to proxy", result["ok"] is True, str(result))
    check("E: auto used two attempts", result["attempts"] == 2, str(result))
    check("E: auto reports switch", result["switched"] is True, str(result))
    check(
        "E: auto route is the proxy",
        result["route"] == "http://127.0.0.1:8080",
        str(result["route"]),
    )
    transport.close()
    conn.close()

    # F — manual selection uses exactly the chosen proxy.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="socks5://127.0.0.1:1080",
    )
    configure_proxies(
        conn,
        "http://127.0.0.1:8080\nsocks5://127.0.0.1:1080",
        mode="auto",
    )
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("F: manual check ok", result["ok"] is True, str(result))
    check(
        "F: manual uses selected proxy",
        clients[0].proxy_url == "socks5://127.0.0.1:1080",
        str(clients[0].proxy_url),
    )
    check("F: manual creates one client", len(clients) == 1, str(len(clients)))
    transport.close()
    conn.close()

    # G — unavailable proxy fails over to the next one.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="proxy", proxy_selection="auto")
    configure_proxies(
        conn, "http://127.0.0.1:8080\nhttp://127.0.0.1:8081", mode="auto"
    )

    def first_proxy_dead(proxy_url, method, url):
        if proxy_url == "http://127.0.0.1:8080":
            raise httpx.ConnectError("connection refused")
        return ok_script(proxy_url, method, url)

    transport, clients = build_fake_transport(conn, first_proxy_dead)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("G: failover succeeds", result["ok"] is True, str(result))
    check(
        "G: failover route is second proxy",
        result["route"] == "http://127.0.0.1:8081",
        str(result["route"]),
    )
    check("G: failover attempts", result["attempts"] == 2, str(result))
    check("G: failover switched", result["switched"] is True, str(result))
    transport.close()
    conn.close()

    # H — proxy authentication error.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="proxy", proxy_selection="auto")
    configure_proxies(
        conn, "http://127.0.0.1:8080\nhttp://127.0.0.1:8081", mode="auto"
    )

    def proxy_auth(proxy_url, method, url):
        if proxy_url == "http://127.0.0.1:8080":
            raise httpx.ProxyError("407 Proxy Authentication Required")
        return ok_script(proxy_url, method, url)

    transport, clients = build_fake_transport(conn, proxy_auth)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("H: auth error fails over", result["ok"] is True, str(result))
    check(
        "H: auth error route",
        result["route"] == "http://127.0.0.1:8081",
        str(result["route"]),
    )
    transport.close()
    conn.close()

    # H2 — auth error without a fallback is classified.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(conn, "http://127.0.0.1:8080")

    def only_auth(proxy_url, method, url):
        raise httpx.ProxyError("407 Proxy Authentication Required")

    transport, clients = build_fake_transport(conn, only_auth)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("H2: auth error reported", result["ok"] is False, str(result))
    check(
        "H2: auth error type",
        result["error_type"] == telegram_transport.ERROR_PROXY_AUTH,
        str(result),
    )
    transport.close()
    conn.close()

    # I — timeout.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(conn, "http://127.0.0.1:8080")

    def timeout(proxy_url, method, url):
        raise httpx.ConnectTimeout("timed out")

    transport, clients = build_fake_transport(conn, timeout)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check(
        "I: timeout classified",
        result["error_type"] == telegram_transport.ERROR_TIMEOUT,
        str(result),
    )
    transport.close()
    conn.close()

    # J — TLS error.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="https://127.0.0.1:8443",
    )
    configure_proxies(conn, "https://127.0.0.1:8443")

    def tls_error(proxy_url, method, url):
        exc = httpx.ConnectError("certificate verify failed")
        exc.__cause__ = ssl.SSLError("certificate verify failed")
        raise exc

    transport, clients = build_fake_transport(conn, tls_error)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check(
        "J: tls classified",
        result["error_type"] == telegram_transport.ERROR_TLS,
        str(result),
    )
    transport.close()
    conn.close()

    # K — Telegram API error (400) is not a proxy error.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(conn, "http://127.0.0.1:8080")

    def api_error(proxy_url, method, url):
        return FakeResponse(
            400, {"ok": False, "description": "Bad Request: chat not found"}
        )

    transport, clients = build_fake_transport(conn, api_error)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("K: api error reported", result["ok"] is False, str(result))
    check(
        "K: api error type",
        result["error_type"] == telegram_transport.ERROR_API,
        str(result),
    )
    check(
        "K: api error keeps route",
        result["route"] == "http://127.0.0.1:8080",
        str(result["route"]),
    )
    send = telegram_notifier.send_message(
        TOKEN, CHAT_ID, "hello", transport=transport
    )
    check("K: api error is permanent", send.permanent is True, str(send))
    check(
        "K: api error type on send",
        send.error_type == telegram_transport.ERROR_API,
        str(send),
    )
    transport.close()
    conn.close()

    # L — invalid bot token.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="direct")

    def unauthorized(proxy_url, method, url):
        return FakeResponse(401, {"ok": False, "description": "Unauthorized"})

    transport, clients = build_fake_transport(conn, unauthorized)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check(
        "L: token error type",
        result["error_type"] == telegram_transport.ERROR_TOKEN,
        str(result),
    )
    send = telegram_notifier.send_message(
        TOKEN, CHAT_ID, "hello", transport=transport
    )
    check("L: token error is permanent", send.permanent is True, str(send))
    transport.close()
    conn.close()

    # M — rate limit.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="direct")

    def rate_limited(proxy_url, method, url):
        return FakeResponse(
            429,
            {
                "ok": False,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 12},
            },
        )

    transport, clients = build_fake_transport(conn, rate_limited)
    send = telegram_notifier.send_message(
        TOKEN, CHAT_ID, "hello", transport=transport
    )
    check(
        "M: rate limit type",
        send.error_type == telegram_transport.ERROR_RATE_LIMIT,
        str(send),
    )
    check("M: retry_after kept", send.retry_after == 12, str(send))
    transport.close()
    conn.close()

    # N — manual selection never fails over to another proxy.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(
        conn, "http://127.0.0.1:8080\nhttp://127.0.0.1:8081", mode="auto"
    )

    def manual_dead(proxy_url, method, url):
        raise httpx.ConnectError("connection refused")

    transport, clients = build_fake_transport(conn, manual_dead)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("N: manual failure reported", result["ok"] is False, str(result))
    check("N: manual single attempt", result["attempts"] == 1, str(result))
    check("N: manual no switch", result["switched"] is False, str(result))
    check(
        "N: manual only one client",
        len(clients) == 1 and clients[0].proxy_url == "http://127.0.0.1:8080",
        str([c.proxy_url for c in clients]),
    )
    transport.close()
    conn.close()

    # O — the UI check endpoint uses the transport and stores the result.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="direct")
    transport, clients = build_fake_transport(conn, ok_script)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    with patch.object(
        telegram_notifier,
        "build_transport",
        lambda conn, token=None, **kwargs: transport,
    ):
        response = client.post("/api/telegram/check")
    check("O: check endpoint 200", response.status_code == 200, response.text)
    payload = response.json()
    check("O: check endpoint ok", payload["ok"] is True, str(payload))
    check("O: check endpoint route", payload["route"] == "direct", str(payload))
    check("O: check endpoint mode", payload["mode"] == "direct", str(payload))
    check(
        "O: check endpoint duration",
        isinstance(payload.get("elapsed_ms"), int),
        str(payload),
    )
    settings = avito_db.get_telegram_settings(conn)
    check("O: last check stored", settings["last_check_ok"] is True, str(settings))
    check(
        "O: last check route stored",
        settings["last_check_route"] == "direct",
        str(settings),
    )
    check("O: last check time stored", bool(settings["last_check_at"]))
    conn.close()

    # P — the UI test endpoint sends through the same transport.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="proxy", proxy_selection="manual",
                       proxy_selected="http://127.0.0.1:8080")
    configure_proxies(conn, "http://127.0.0.1:8080")
    transport, clients = build_fake_transport(conn, ok_script)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    with patch.object(
        telegram_notifier,
        "build_transport",
        lambda conn, token=None, **kwargs: transport,
    ):
        response = client.post("/api/telegram/test")
    check("P: test endpoint 200", response.status_code == 200, response.text)
    payload = response.json()
    check("P: test message ok", payload["ok"] is True, str(payload))
    check("P: test message id", payload["message_id"] == "7", str(payload))
    check(
        "P: test message route",
        payload["route"] == "http://127.0.0.1:8080",
        str(payload),
    )
    check(
        "P: test message used proxy",
        clients[0].proxy_url == "http://127.0.0.1:8080",
        str(clients[0].proxy_url),
    )
    conn.close()

    # Q — secrets never reach the log.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://user:secret@127.0.0.1:8080",
    )
    configure_proxies(conn, "http://user:secret@127.0.0.1:8080")

    def leaky_error(proxy_url, method, url):
        raise httpx.ConnectError(
            f"cannot reach https://api.telegram.org/bot{TOKEN}/getMe "
            "through http://user:secret@127.0.0.1:8080"
        )

    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    logger = logging.getLogger(telegram_transport.LOGGER_NAME)
    handler = Capture()
    old_level, old_propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        transport, clients = build_fake_transport(conn, leaky_error)
        result = telegram_notifier.check_connection(TOKEN, transport=transport)
        transport.close()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
    text = "\n".join(records)
    check("Q: log captured", bool(records), str(len(records)))
    check("Q: token not in log", TOKEN not in text, text[:300])
    check("Q: token tail not in log", "AAH-test-token-value" not in text, text[:300])
    check("Q: proxy password not in log", "secret" not in text, text[:300])
    check("Q: proxy userinfo not in log", "user:secret@" not in text, text[:300])
    check(
        "Q: error still reported",
        result["error_type"] == telegram_transport.ERROR_PROXY_UNAVAILABLE,
        str(result),
    )
    conn.close()

    # R — settings persist and are validated.
    conn = fresh_db()
    configure_telegram(conn)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.put(
        "/api/settings/telegram",
        json={
            "bot_name": "@TestBot",
            "chat_id": CHAT_ID,
            "proxy_mode": "proxy",
            "proxy_selection": "manual",
            "proxy_selected": "socks5://127.0.0.1:1080",
            "proxy_require_check": True,
        },
    )
    check("R: save 200", response.status_code == 200, response.text)
    saved = response.json()
    check("R: mode saved", saved["proxy_mode"] == "proxy", str(saved))
    check("R: selection saved", saved["proxy_selection"] == "manual", str(saved))
    check(
        "R: selected saved",
        saved["proxy_selected"] == "socks5://127.0.0.1:1080",
        str(saved),
    )
    check("R: require check saved", saved["proxy_require_check"] is True, str(saved))
    response = client.put(
        "/api/settings/telegram",
        json={"bot_name": "@TestBot", "chat_id": CHAT_ID, "proxy_mode": "bogus"},
    )
    check("R: invalid mode rejected", response.status_code == 422, response.text)
    # An older client that does not send the new fields keeps them.
    response = client.put(
        "/api/settings/telegram",
        json={"bot_name": "@TestBot", "chat_id": CHAT_ID},
    )
    check("R: partial save 200", response.status_code == 200, response.text)
    check(
        "R: partial save keeps mode",
        response.json()["proxy_mode"] == "proxy",
        response.text,
    )
    conn.close()

    # S — only checked proxies are used when the option is on.
    conn = fresh_db()
    configure_telegram(
        conn, proxy_mode="proxy", proxy_selection="auto", proxy_require_check=True
    )
    configure_proxies(
        conn, "http://127.0.0.1:8080\nhttp://127.0.0.1:8081", mode="auto"
    )
    avito_db.set_proxy_check_results(
        conn,
        [
            {"raw": "http://127.0.0.1:8080", "ok": False, "status": "timeout"},
            {"raw": "http://127.0.0.1:8081", "ok": True, "status": "ok"},
        ],
    )
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("S: checked proxy used", result["ok"] is True, str(result))
    check(
        "S: unchecked proxy skipped",
        clients[0].proxy_url == "http://127.0.0.1:8081",
        str(clients[0].proxy_url),
    )
    check("S: one client only", len(clients) == 1, str(len(clients)))
    transport.close()
    conn.close()

    # T — the outbox uses the transport; the legacy http_client still works.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="proxy", proxy_selection="manual",
                       proxy_selected="http://127.0.0.1:8080")
    configure_proxies(conn, "http://127.0.0.1:8080")
    profile_id = avito_db.list_telegram_profiles(conn)[0]["id"]
    with conn:
        conn.execute(
            "INSERT INTO telegram_outbox(event_type, event_key, payload_json, "
            "status, attempts, created_at, profile_id) "
            "VALUES('test', 'tg1-t', ?, 'pending', 0, ?, ?)",
            (json.dumps({"text": "hello"}), avito_db.utcnow(), profile_id),
        )
    transport, clients = build_fake_transport(conn, ok_script)
    stats = telegram_notifier.process_outbox(conn, transport=transport)
    check("T: outbox sent via transport", stats["sent"] == 1, str(stats))
    check(
        "T: outbox used proxy",
        clients[0].proxy_url == "http://127.0.0.1:8080",
        str(clients[0].proxy_url),
    )
    check(
        "T: caller-owned transport stays open",
        len(transport._clients) == 1,
        str(transport._clients),
    )
    transport.close()
    check("T: caller closes the transport", transport._clients == {}, "clients kept")

    class LegacyClient:
        def __init__(self):
            self.calls = []

        def post(self, url, json=None, timeout=None):
            self.calls.append(url)
            return FakeResponse(200, {"ok": True, "result": {"message_id": 9}})

    with conn:
        conn.execute(
            "INSERT INTO telegram_outbox(event_type, event_key, payload_json, "
            "status, attempts, created_at, profile_id) "
            "VALUES('test', 'tg1-t2', ?, 'pending', 0, ?, ?)",
            (json.dumps({"text": "legacy"}), avito_db.utcnow(), profile_id),
        )
    legacy = LegacyClient()
    stats = telegram_notifier.process_outbox(conn, http_client=legacy)
    check("T: legacy http_client still works", stats["sent"] == 1, str(stats))
    check("T: legacy client called", len(legacy.calls) == 1, str(legacy.calls))
    conn.close()

    # U — automatic ordering follows the existing proxy position.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="proxy", proxy_selection="auto")
    configure_proxies(
        conn,
        "http://127.0.0.1:8080\nhttp://127.0.0.1:8081",
        mode="auto",
        position=1,
    )
    settings = avito_db.get_telegram_settings(conn)
    proxy_settings = avito_db.get_proxy_settings(conn)
    entries = proxy_manager.parse_proxy_list(proxy_settings["list_text"])
    routes = telegram_transport.build_routes(settings, proxy_settings, entries, {})
    check(
        "U: position starts the order",
        [route.label for route in routes]
        == ["http://127.0.0.1:8081", "http://127.0.0.1:8080"],
        str([route.label for route in routes]),
    )
    conn.close()

    # V — a Telegram API error does not mark the proxy as failed.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(conn, "http://127.0.0.1:8080")
    transport, clients = build_fake_transport(conn, api_error)
    first = telegram_notifier.send_message(TOKEN, CHAT_ID, "one", transport=transport)
    second = telegram_notifier.send_message(TOKEN, CHAT_ID, "two", transport=transport)
    check("V: both sends failed with api error", not first.ok and not second.ok)
    check("V: proxy reused after api error", len(clients) == 1, str(len(clients)))
    check(
        "V: proxy check results untouched",
        avito_db.get_proxy_check_results(conn) == {},
        str(avito_db.get_proxy_check_results(conn)),
    )
    transport.close()
    conn.close()

    # W — direct mode ignores the proxy list even when it is configured.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="direct")
    configure_proxies(conn, "http://127.0.0.1:8080", mode="auto")
    transport, clients = build_fake_transport(conn, ok_script)
    telegram_notifier.check_connection(TOKEN, transport=transport)
    check("W: direct only", [c.proxy_url for c in clients] == [None], str(clients))
    transport.close()
    conn.close()

    # X — automatic mode without proxies stays direct.
    conn = fresh_db()
    configure_telegram(conn, proxy_mode="auto")
    configure_proxies(conn, "")
    transport, clients = build_fake_transport(conn, ok_script)
    result = telegram_notifier.check_connection(TOKEN, transport=transport)
    check("X: auto without proxies ok", result["ok"] is True, str(result))
    check("X: auto without proxies direct", result["route"] == "direct", str(result))
    transport.close()
    conn.close()

    # Y — Telegram stores no second proxy list.
    conn = fresh_db()
    configure_telegram(
        conn,
        proxy_mode="proxy",
        proxy_selection="manual",
        proxy_selected="http://127.0.0.1:8080",
    )
    configure_proxies(conn, "http://127.0.0.1:8080")
    settings = avito_db.get_telegram_settings(conn)
    check(
        "Y: no proxy list in telegram settings",
        "proxy_list_text" not in settings and "list_text" not in settings,
        str(sorted(settings)),
    )
    entries = proxy_manager.parse_proxy_list(
        avito_db.get_proxy_settings(conn)["list_text"]
    )
    check(
        "Y: selection references existing entry",
        settings["proxy_selected"] in [entry.raw for entry in entries],
        settings["proxy_selected"],
    )
    conn.close()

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
