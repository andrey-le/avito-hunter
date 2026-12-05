#!/usr/bin/env python3
"""Proxy list parsing, selection, checking and event logging for NET-1.

The module is independent from Playwright and FastAPI.  It stores no secrets:
the raw proxy list lives in ``app_settings.proxy_list_text``; logs and events
only receive the server part (``scheme://host:port``) without credentials.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable
from urllib.parse import quote, unquote, urlsplit

import httpx

PROXY_SCHEMES = ("http", "https", "socks5")
PROXY_MODES = ("direct", "manual", "auto", "auto_wrap")
CHECK_URL = "https://example.com/"
DEFAULT_CHECK_TIMEOUT = 10

_CREDENTIALS_RE = re.compile(
    r"(?i)\b(https?|socks5)://[^/\s@]+@"
)


@dataclass(frozen=True)
class ProxyEntry:
    raw: str
    scheme: str
    host: str
    port: int
    username: str | None
    password: str | None
    valid: bool
    error: str | None = None
    duplicate: bool = False

    @property
    def server(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def display(self) -> str:
        return self.server

    def url(self) -> str:
        """Full proxy URL including credentials, for HTTP clients only."""
        if not self.username:
            return self.server
        auth = quote(self.username, safe="")
        if self.password:
            auth += ":" + quote(self.password, safe="")
        return f"{self.scheme}://{auth}@{self.host}:{self.port}"

    def playwright(self) -> dict[str, str]:
        proxy: dict[str, str] = {"server": self.server}
        if self.username:
            proxy["username"] = self.username
        if self.password:
            proxy["password"] = self.password
        return proxy


def proxy_key(raw: str) -> str:
    """Return a stable, credential-free key for one proxy entry.

    Check results are stored by this key so the database never keeps a second
    copy of proxy credentials.
    """
    return hashlib.sha256(str(raw or "").encode("utf-8")).hexdigest()[:32]


def sanitize_proxy_text(text: Any) -> str:
    """Remove ``user:password@`` from proxy URLs before logging."""
    if text is None:
        return ""
    return _CREDENTIALS_RE.sub(r"\1://", str(text))


def parse_proxy_line(raw: str) -> ProxyEntry:
    raw = (raw or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ProxyEntry(
            raw=raw,
            scheme="",
            host="",
            port=0,
            username=None,
            password=None,
            valid=False,
            error="Некорректный URL",
        )
    scheme = (parts.scheme or "").lower()
    if scheme not in PROXY_SCHEMES:
        return ProxyEntry(
            raw=raw,
            scheme=scheme,
            host="",
            port=0,
            username=None,
            password=None,
            valid=False,
            error="Поддерживаются только socks5://, http:// и https://",
        )
    if not parts.hostname:
        return ProxyEntry(
            raw=raw,
            scheme=scheme,
            host="",
            port=0,
            username=None,
            password=None,
            valid=False,
            error="Не указан host",
        )
    try:
        port = parts.port
    except ValueError:
        return ProxyEntry(
            raw=raw,
            scheme=scheme,
            host=parts.hostname or "",
            port=0,
            username=None,
            password=None,
            valid=False,
            error="Некорректный порт",
        )
    if port is None or not 1 <= port <= 65535:
        return ProxyEntry(
            raw=raw,
            scheme=scheme,
            host=parts.hostname,
            port=0,
            username=None,
            password=None,
            valid=False,
            error="Порт должен быть от 1 до 65535",
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return ProxyEntry(
            raw=raw,
            scheme=scheme,
            host=parts.hostname,
            port=port,
            username=None,
            password=None,
            valid=False,
            error="URL прокси не должен содержать path/query/fragment",
        )
    username = unquote(parts.username) if parts.username else None
    password = unquote(parts.password) if parts.password else None
    return ProxyEntry(
        raw=raw,
        scheme=scheme,
        host=parts.hostname,
        port=port,
        username=username,
        password=password,
        valid=True,
    )


def parse_proxy_list(text: str | None) -> list[ProxyEntry]:
    """Parse one proxy per line; blanks and ``#`` comments are ignored."""
    entries: list[ProxyEntry] = []
    seen: set[tuple[Any, ...]] = set()
    for line in (text or "").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        entry = parse_proxy_line(raw)
        if entry.valid:
            key = (
                entry.scheme,
                entry.host,
                entry.port,
                entry.username,
                entry.password,
            )
            if key in seen:
                entry = replace(entry, duplicate=True)
            seen.add(key)
        entries.append(entry)
    return entries


def _proxy_url(entry: ProxyEntry) -> str:
    return entry.url()


def _result_from_response(response: Any) -> dict[str, Any]:
    status_code = int(getattr(response, "status_code", 0))
    if status_code == 407:
        return {
            "ok": False,
            "status": "auth_error",
            "error": "Прокси требует авторизацию",
        }
    if status_code >= 400:
        return {
            "ok": False,
            "status": "http_error",
            "error": f"HTTP {status_code}",
        }
    return {
        "ok": True,
        "status": "ok",
        "http_status": status_code,
    }


def _check_proxy_sync(
    entry: ProxyEntry,
    timeout: int,
    client_factory: Callable[[str, int], Any],
) -> dict[str, Any]:
    proxy_url = _proxy_url(entry)
    client = client_factory(proxy_url, timeout)
    try:
        return _result_from_response(client.get(CHECK_URL))
    except httpx.TimeoutException:
        return {
            "ok": False,
            "status": "timeout",
            "error": "Таймаут соединения с прокси",
        }
    except httpx.ProxyError as exc:
        return {
            "ok": False,
            "status": "connection_error",
            "error": sanitize_proxy_text(exc),
        }
    except httpx.ConnectError as exc:
        return {
            "ok": False,
            "status": "connection_error",
            "error": sanitize_proxy_text(exc),
        }
    except httpx.InvalidURL:
        return {
            "ok": False,
            "status": "invalid",
            "error": "Некорректный URL прокси",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "error": sanitize_proxy_text(exc),
        }
    finally:
        try:
            client.close()
        except Exception:
            pass


async def _check_proxy_async(
    entry: ProxyEntry, timeout: int
) -> dict[str, Any]:
    proxy_url = _proxy_url(entry)
    async with httpx.AsyncClient(
        proxy=proxy_url,
        timeout=timeout,
        follow_redirects=True,
    ) as client:
        response = await asyncio.wait_for(
            client.get(CHECK_URL), timeout=timeout
        )
        return _result_from_response(response)


def _check_proxy_async_run(
    entry: ProxyEntry, timeout: int
) -> dict[str, Any]:
    try:
        return asyncio.run(_check_proxy_async(entry, timeout))
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "status": "timeout",
            "error": "Таймаут соединения с прокси",
        }
    except httpx.TimeoutException:
        return {
            "ok": False,
            "status": "timeout",
            "error": "Таймаут соединения с прокси",
        }
    except httpx.ProxyError as exc:
        return {
            "ok": False,
            "status": "connection_error",
            "error": sanitize_proxy_text(exc),
        }
    except httpx.ConnectError as exc:
        return {
            "ok": False,
            "status": "connection_error",
            "error": sanitize_proxy_text(exc),
        }
    except httpx.InvalidURL:
        return {
            "ok": False,
            "status": "invalid",
            "error": "Некорректный URL прокси",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "error": sanitize_proxy_text(exc),
        }


def check_proxy(
    entry: ProxyEntry,
    timeout: int = DEFAULT_CHECK_TIMEOUT,
    client_factory: Callable[[str, int], Any] | None = None,
) -> dict[str, Any]:
    """Check one proxy against a neutral HTTPS URL (never Avito).

    The async client plus ``asyncio.wait_for`` enforces a hard timeout even
    when a SOCKS5 proxy accepts TCP but never answers the SOCKS handshake.
    """
    if not entry.valid:
        return {
            "ok": False,
            "status": "invalid",
            "error": entry.error or "Некорректный адрес",
        }
    if client_factory is not None:
        return _check_proxy_sync(entry, timeout, client_factory)
    return _check_proxy_async_run(entry, timeout)


def check_proxy_list(
    entries: list[ProxyEntry],
    timeout: int = DEFAULT_CHECK_TIMEOUT,
    client_factory: Callable[[str, int], Any] | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        started = time.monotonic()
        result = check_proxy(entry, timeout, client_factory)
        result["index"] = index
        result["display"] = entry.display
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        results.append(result)
    return results


def build_attempts(
    settings: dict[str, Any], entries: list[ProxyEntry]
) -> tuple[list[tuple[int | None, ProxyEntry | None]], int]:
    """Return the proxies to try in one cycle and the starting index."""
    mode = str(settings.get("mode") or "direct")
    if mode == "direct":
        return [(None, None)], 0
    if mode == "manual":
        selected = str(settings.get("selected") or "")
        for index, entry in enumerate(entries):
            if entry.valid and entry.raw == selected:
                return [(index, entry)], index
        return [], 0
    if mode in ("auto", "auto_wrap"):
        if not entries:
            return [], 0
        start = int(settings.get("position") or 0)
        if start < 0 or start >= len(entries):
            start = 0
        ordered: list[tuple[int | None, ProxyEntry | None]] = []
        for offset in range(len(entries)):
            index = (start + offset) % len(entries)
            entry = entries[index]
            if entry.valid:
                ordered.append((index, entry))
        return ordered, start
    return [(None, None)], 0


def advance_position(
    settings: dict[str, Any], entries: list[ProxyEntry], start: int
) -> int:
    mode = str(settings.get("mode") or "direct")
    if mode == "auto":
        return min(start + 1, max(0, len(entries) - 1))
    if mode == "auto_wrap":
        return (start + 1) % len(entries) if entries else 0
    return start


def should_switch(
    returncode: int, error: str | None, proxy_configured: bool
) -> bool:
    """Decide whether a failed attempt may be retried with another proxy.

    The user explicitly chose to switch on Avito 403/429/CAPTCHA as well, so
    return code 2 (blocked) is switchable.  Return code 5 (no cards) is not:
    it is a page-structure problem, not a proxy problem.
    """
    if not proxy_configured:
        return False
    if returncode in (2, 3, 4, 8, -1, -2):
        return True
    lowered = (error or "").lower()
    return any(
        marker in lowered
        for marker in (
            "proxy",
            "err_proxy",
            "err_tunnel",
            "socks",
            "err_connection",
            "err_timed_out",
        )
    )


def record_proxy_event(
    conn: Any,
    search_id: int | None,
    search_name: str | None,
    proxy: ProxyEntry | None,
    result: str,
    error: str | None = None,
    switched: bool = False,
    next_proxy: ProxyEntry | None = None,
    final_result: str | None = None,
    created_at: str | None = None,
) -> None:
    from datetime import datetime, timezone

    created_at = created_at or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    conn.execute(
        """
        INSERT INTO proxy_events(
            created_at, search_id, search_name, proxy, result, error,
            switched, next_proxy, final_result
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            created_at,
            search_id,
            search_name,
            proxy.display if proxy is not None else "direct",
            result,
            sanitize_proxy_text(error) if error else None,
            1 if switched else 0,
            next_proxy.display if next_proxy is not None else None,
            final_result,
        ),
    )


def list_proxy_events(conn: Any, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM proxy_events ORDER BY id DESC LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    return [dict(row) for row in rows]
