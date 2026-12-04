#!/usr/bin/env python3
"""Tests for NET-1 collector command and Playwright proxy mapping."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import proxy_manager as pm  # noqa: E402
import public_search_probe  # noqa: E402
from scheduler import collector_command  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def test_playwright_mapping() -> None:
    entry = pm.parse_proxy_line("socks5://user:pass@host:1080")
    check(
        "A: socks5 mapping",
        entry.playwright()
        == {
            "server": "socks5://host:1080",
            "username": "user",
            "password": "pass",
        },
        str(entry.playwright()),
    )
    entry = pm.parse_proxy_line("http://host:8080")
    check(
        "A: http mapping",
        entry.playwright() == {"server": "http://host:8080"},
        str(entry.playwright()),
    )
    entry = pm.parse_proxy_line("https://host:8443")
    check(
        "A: https mapping",
        entry.playwright() == {"server": "https://host:8443"},
        str(entry.playwright()),
    )


def test_collector_command() -> None:
    command = collector_command(7, Path("db.sqlite"), proxy_index=2)
    check(
        "B: proxy index in command",
        "--proxy-index" in command
        and command[command.index("--proxy-index") + 1] == "2",
        str(command),
    )
    command = collector_command(7, Path("db.sqlite"))
    check(
        "B: no proxy index by default",
        "--proxy-index" not in command,
        str(command),
    )


def test_cli_help() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "public_search_probe.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check(
        "C: --proxy-index in help",
        result.returncode == 0 and "--proxy-index" in result.stdout,
        result.stdout[-300:],
    )


def test_error_classification() -> None:
    for text in (
        "net::ERR_PROXY_CONNECTION_FAILED",
        "net::ERR_TUNNEL_CONNECTION_FAILED",
        "net::ERR_SOCKS_CONNECTION_FAILED",
        "net::ERR_CONNECTION_RESET",
        "proxy authentication required",
    ):
        check(f"D: proxy error {text}", public_search_probe.is_proxy_error(text))
    check(
        "D: cards error is not proxy",
        not public_search_probe.is_proxy_error("cards did not appear"),
    )


def test_context_kwargs() -> None:
    entry = pm.parse_proxy_line("http://user:pass@host:8080")
    kwargs = public_search_probe.browser_context_kwargs("UA", entry)
    check(
        "E: context proxy",
        kwargs["proxy"] == entry.playwright(),
        str(kwargs),
    )
    check("E: context UA", kwargs["user_agent"] == "UA", str(kwargs))
    direct = public_search_probe.browser_context_kwargs()
    check("E: direct no proxy", "proxy" not in direct, str(direct))


def main() -> int:
    test_playwright_mapping()
    test_collector_command()
    test_cli_help()
    test_error_classification()
    test_context_kwargs()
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
