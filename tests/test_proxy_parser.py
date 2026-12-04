#!/usr/bin/env python3
"""Tests for NET-1 proxy parsing, checking and mode selection."""

from __future__ import annotations

import socketserver
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import proxy_manager as pm  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


class FakeClient:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.closed = False

    def get(self, url):
        if self.exc is not None:
            raise self.exc
        return self.response

    def close(self):
        self.closed = True


def factory(response=None, exc=None):
    def make(proxy_url, timeout):
        return FakeClient(response=response, exc=exc)

    return make


def test_parser() -> None:
    text = """# SOCKS5
socks5://192.168.1.10:1080
socks5://user:password@10.0.0.5:1080

# HTTP
http://proxy1.example.com:8080
http://login:password@proxy2.example.com:8080

# HTTPS
https://proxy3.example.com:8443
http://proxy1.example.com:8080
http://bad
ftp://x:1
http://host:99999
http://host:8080/path
"""
    entries = pm.parse_proxy_list(text)
    check("A: entries count", len(entries) == 10, str(len(entries)))
    check(
        "A: socks5 no auth",
        entries[0].scheme == "socks5"
        and entries[0].host == "192.168.1.10"
        and entries[0].port == 1080
        and entries[0].username is None,
    )
    check(
        "A: socks5 auth",
        entries[1].username == "user" and entries[1].password == "password",
    )
    check(
        "A: http no auth",
        entries[2].scheme == "http"
        and entries[2].host == "proxy1.example.com"
        and entries[2].port == 8080,
    )
    check(
        "A: http auth",
        entries[3].username == "login" and entries[3].password == "password",
    )
    check(
        "A: https",
        entries[4].scheme == "https" and entries[4].port == 8443,
    )
    check("A: duplicate marked", entries[5].duplicate is True)
    check(
        "A: missing port invalid",
        entries[6].valid is False and "Порт" in (entries[6].error or ""),
    )
    check(
        "A: unsupported scheme invalid",
        entries[7].valid is False and "socks5" in (entries[7].error or ""),
    )
    check(
        "A: invalid port invalid",
        entries[8].valid is False
        and "порт" in (entries[8].error or "").lower(),
    )
    check(
        "A: path invalid",
        pm.parse_proxy_line("http://host:8080/path").valid is False,
    )
    check(
        "A: empty host invalid",
        pm.parse_proxy_line("http://:8080").valid is False,
    )
    check(
        "A: comments and blanks ignored",
        len(pm.parse_proxy_list("# c\n\n  \nhttp://h:1")) == 1,
    )


def test_check() -> None:
    entry = pm.parse_proxy_line("http://user:pass@host:8080")
    result = pm.check_proxy(entry, client_factory=factory(FakeResponse(200)))
    check("B: ok", result["ok"] is True and result["status"] == "ok", str(result))
    result = pm.check_proxy(entry, client_factory=factory(FakeResponse(407)))
    check(
        "B: auth error",
        result["status"] == "auth_error",
        str(result),
    )
    result = pm.check_proxy(entry, client_factory=factory(FakeResponse(500)))
    check(
        "B: http error",
        result["status"] == "http_error",
        str(result),
    )
    result = pm.check_proxy(
        entry, client_factory=factory(exc=httpx.TimeoutException("timeout"))
    )
    check("B: timeout", result["status"] == "timeout", str(result))
    result = pm.check_proxy(
        entry, client_factory=factory(exc=httpx.ProxyError("proxy failed"))
    )
    check(
        "B: proxy error",
        result["status"] == "connection_error",
        str(result),
    )
    result = pm.check_proxy(
        entry, client_factory=factory(exc=httpx.ConnectError("connect failed"))
    )
    check(
        "B: connect error",
        result["status"] == "connection_error",
        str(result),
    )
    invalid = pm.parse_proxy_line("http://bad")
    result = pm.check_proxy(invalid)
    check("B: invalid", result["status"] == "invalid", str(result))


def test_sanitize() -> None:
    check(
        "C: http credentials removed",
        pm.sanitize_proxy_text("http://user:pass@host:8080 failed")
        == "http://host:8080 failed",
    )
    check(
        "C: socks credentials removed",
        pm.sanitize_proxy_text("socks5://u:p@h:1")
        == "socks5://h:1",
    )
    check(
        "C: no credentials unchanged",
        pm.sanitize_proxy_text("http://host:8080") == "http://host:8080",
    )


def test_modes() -> None:
    entries = pm.parse_proxy_list(
        "http://p1:1\nhttp://p2:2\nhttp://p3:3"
    )
    attempts, start = pm.build_attempts({"mode": "direct"}, entries)
    check("D: direct", attempts == [(None, None)] and start == 0)
    attempts, start = pm.build_attempts(
        {"mode": "manual", "selected": "http://p2:2"}, entries
    )
    check(
        "D: manual",
        len(attempts) == 1 and attempts[0][0] == 1 and start == 1,
    )
    attempts, start = pm.build_attempts(
        {"mode": "manual", "selected": "http://missing:9"}, entries
    )
    check("D: manual missing", attempts == [] and start == 0)
    attempts, start = pm.build_attempts(
        {"mode": "auto", "position": 1}, entries
    )
    check(
        "D: auto order",
        [index for index, _ in attempts] == [1, 2, 0] and start == 1,
    )
    attempts, start = pm.build_attempts(
        {"mode": "auto_wrap", "position": 2}, entries
    )
    check(
        "D: auto_wrap order",
        [index for index, _ in attempts] == [2, 0, 1] and start == 2,
    )
    check(
        "D: auto advance",
        pm.advance_position({"mode": "auto"}, entries, 0) == 1
        and pm.advance_position({"mode": "auto"}, entries, 2) == 2,
    )
    check(
        "D: auto_wrap advance",
        pm.advance_position({"mode": "auto_wrap"}, entries, 2) == 0,
    )
    check(
        "D: manual advance unchanged",
        pm.advance_position({"mode": "manual"}, entries, 1) == 1,
    )


def test_switching_policy() -> None:
    check("E: proxy error switches", pm.should_switch(8, "proxy", True))
    check("E: avito 429 switches", pm.should_switch(2, "HTTP 429", True))
    check("E: no cards does not switch", not pm.should_switch(5, "no cards", True))
    check("E: direct does not switch", not pm.should_switch(8, "proxy", False))


class SilentProxyHandler(socketserver.BaseRequestHandler):
    """Accept TCP but never answer the SOCKS5 greeting."""

    def handle(self):
        try:
            self.request.settimeout(10)
            while True:
                data = self.request.recv(1024)
                if not data:
                    break
        except OSError:
            pass


def test_socks5_hard_timeout() -> None:
    server = socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), SilentProxyHandler
    )
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        entry = pm.parse_proxy_line(f"socks5://127.0.0.1:{port}")
        started = time.monotonic()
        result = pm.check_proxy(entry, timeout=1)
        elapsed = time.monotonic() - started
        check(
            "F: socks5 hard timeout",
            result["status"] == "timeout" and elapsed < 5,
            f"{result} {elapsed:.2f}s",
        )
    finally:
        server.shutdown()
        server.server_close()


def main() -> int:
    test_parser()
    test_check()
    test_sanitize()
    test_modes()
    test_switching_policy()
    test_socks5_hard_timeout()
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
