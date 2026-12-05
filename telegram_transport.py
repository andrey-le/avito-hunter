#!/usr/bin/env python3
"""Telegram Bot API transport with proxy support (stage TG-1).

Telegram reuses the proxy list that already exists for the collector: this
module only turns the stored settings into an ordered list of routes (direct
and/or proxies from ``proxy_manager``) and performs HTTP requests with a
bounded failover.  It stores nothing, never creates a second proxy list and
never logs the bot token or proxy credentials.

The transport is deliberately independent from the database and from
``telegram_notifier``: callers pass plain settings dictionaries, which keeps
the failover logic testable with fake HTTP clients.
"""

from __future__ import annotations

import logging
import re
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

import proxy_manager

DEFAULT_TIMEOUT = 10.0
# One direct attempt plus at most two proxies: enough to survive a dead proxy
# without turning one notification into an endless loop.
MAX_ATTEMPTS = 3
LOGGER_NAME = "avito_telegram"

# Telegram connection modes (stored in ``telegram_proxy_mode``).
MODE_AUTO = "auto"
MODE_DIRECT = "direct"
MODE_PROXY = "proxy"
PROXY_MODES = (MODE_AUTO, MODE_DIRECT, MODE_PROXY)

# How a proxy is picked from the existing list (``telegram_proxy_selection``).
SELECTION_AUTO = "auto"
SELECTION_MANUAL = "manual"
PROXY_SELECTIONS = (SELECTION_AUTO, SELECTION_MANUAL)

# Error classes reported to the UI and the log.  Proxy problems and Telegram
# API problems are kept apart on purpose: a Telegram outage must never look
# like a broken proxy.
ERROR_PROXY_UNAVAILABLE = "proxy_unavailable"
ERROR_PROXY_AUTH = "proxy_auth"
ERROR_TIMEOUT = "timeout"
ERROR_TLS = "tls"
ERROR_NETWORK = "network"
ERROR_CONFIG = "config"
ERROR_TOKEN = "token"
ERROR_API = "api"
ERROR_RATE_LIMIT = "rate_limit"

_BOT_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_TLS_MARKERS = ("ssl", "tls", "certificate", "handshake")


@dataclass(frozen=True)
class Route:
    """One way to reach the Telegram API: direct or through a proxy."""

    kind: str
    entry: proxy_manager.ProxyEntry | None = None
    index: int | None = None

    @property
    def key(self) -> str:
        return "direct" if self.kind == "direct" else f"proxy:{self.index}"

    @property
    def label(self) -> str:
        return "direct" if self.entry is None else self.entry.display

    @property
    def proxy_url(self) -> str | None:
        return None if self.entry is None else self.entry.url()


@dataclass
class TransportResult:
    """Outcome of one logical request after the failover loop."""

    response: Any | None
    route: Route | None
    error_type: str | None
    error: str | None
    attempts: int
    elapsed_ms: int
    switched: bool
    tried: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.response is not None


def sanitize_telegram_text(text: Any, token: str | None = None) -> str:
    """Remove proxy credentials and the bot token from any log/UI text."""
    value = proxy_manager.sanitize_proxy_text(text)
    if token:
        value = value.replace(token, "***")
    return _BOT_TOKEN_RE.sub("bot***", value)


def classify_exception(exc: BaseException, route_kind: str) -> str:
    """Map an httpx exception to a stable error class."""
    if isinstance(exc, httpx.TimeoutException):
        return ERROR_TIMEOUT
    if isinstance(exc, httpx.ProxyError):
        text = str(exc).lower()
        if "407" in text or "auth" in text:
            return ERROR_PROXY_AUTH
        return ERROR_PROXY_UNAVAILABLE
    if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        return ERROR_CONFIG
    cause = exc.__cause__
    if isinstance(cause, ssl.SSLError):
        return ERROR_TLS
    text = str(exc).lower()
    if any(marker in text for marker in _TLS_MARKERS):
        return ERROR_TLS
    if isinstance(exc, httpx.ConnectError):
        return ERROR_PROXY_UNAVAILABLE if route_kind == "proxy" else ERROR_NETWORK
    if isinstance(exc, httpx.TransportError):
        return ERROR_PROXY_UNAVAILABLE if route_kind == "proxy" else ERROR_NETWORK
    return ERROR_NETWORK


def _default_client_factory(proxy_url: str | None, timeout: float) -> Any:
    if proxy_url:
        return httpx.Client(proxy=proxy_url, timeout=timeout)
    return httpx.Client(timeout=timeout)


def _ordered_entries(
    proxy_settings: dict[str, Any],
    entries: list[proxy_manager.ProxyEntry],
) -> list[tuple[int, proxy_manager.ProxyEntry]]:
    """Order proxies the way the existing NET-1 selection would try them."""
    indexed = [
        (index, entry)
        for index, entry in enumerate(entries)
        if entry.valid and not entry.duplicate
    ]
    mode = str(proxy_settings.get("mode") or "direct")
    if mode in ("auto", "auto_wrap"):
        ordered, _ = proxy_manager.build_attempts(proxy_settings, entries)
        return [
            (index, entry)
            for index, entry in ordered
            if entry is not None and entry.valid and not entry.duplicate
        ]
    if mode == "manual":
        selected = str(proxy_settings.get("selected") or "")
        first = [(i, e) for i, e in indexed if e.raw == selected]
        rest = [(i, e) for i, e in indexed if e.raw != selected]
        return first + rest
    return indexed


def build_routes(
    telegram_settings: dict[str, Any],
    proxy_settings: dict[str, Any],
    entries: list[proxy_manager.ProxyEntry],
    check_results: dict[str, dict[str, Any]] | None = None,
) -> list[Route]:
    """Build the ordered route list for the configured Telegram mode.

    ``auto``   — direct first, then proxies from the existing list.
    ``direct`` — direct only.
    ``proxy``  — proxies only.

    With ``selection=manual`` exactly one proxy is used (the one referenced by
    ``telegram_proxy_selected``), so a failure never silently switches to a
    different proxy.  With ``selection=auto`` the existing NET-1 order is used
    and the transport may fail over to the next proxy.
    """
    mode = str(telegram_settings.get("proxy_mode") or MODE_AUTO)
    selection = str(telegram_settings.get("proxy_selection") or SELECTION_AUTO)
    selected_raw = str(telegram_settings.get("proxy_selected") or "")
    require_check = bool(telegram_settings.get("proxy_require_check"))
    check_results = check_results or {}

    def allowed(entry: proxy_manager.ProxyEntry) -> bool:
        if not entry.valid or entry.duplicate:
            return False
        if require_check:
            info = check_results.get(proxy_manager.proxy_key(entry.raw)) or {}
            if not info.get("ok"):
                return False
        return True

    if selection == SELECTION_MANUAL:
        candidates = [
            (index, entry)
            for index, entry in enumerate(entries)
            if entry.valid and entry.raw == selected_raw
        ]
    else:
        candidates = _ordered_entries(proxy_settings, entries)
    candidates = [(index, entry) for index, entry in candidates if allowed(entry)]

    routes: list[Route] = []
    if mode in (MODE_AUTO, MODE_DIRECT):
        routes.append(Route("direct"))
    if mode in (MODE_AUTO, MODE_PROXY):
        routes.extend(
            Route("proxy", entry, index) for index, entry in candidates
        )
    return routes


def describe_routes(routes: list[Route]) -> str:
    """Human-readable route chain for logs and the UI (no credentials)."""
    return " -> ".join(route.label for route in routes) or "нет маршрутов"


class TelegramTransport:
    """HTTP transport for the Bot API with bounded proxy failover.

    One instance keeps one HTTP client per route, so a batch of notifications
    reuses connections instead of opening a new one per message.  A route that
    failed with a network error is skipped for the rest of the instance's
    lifetime; when every route has failed the set is reset so a later request
    can retry after the network recovers.
    """

    def __init__(
        self,
        routes: list[Route],
        timeout: float = DEFAULT_TIMEOUT,
        client_factory: Callable[[str | None, float], Any] | None = None,
        logger: logging.Logger | None = None,
        token: str | None = None,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self.routes = list(routes)
        self.timeout = float(timeout)
        self.max_attempts = max(1, int(max_attempts))
        self.token = token
        self.logger = logger or logging.getLogger(LOGGER_NAME)
        self._factory = client_factory or _default_client_factory
        self._clients: dict[str, Any] = {}
        self._failed: set[str] = set()

    # -- lifecycle -----------------------------------------------------
    def close(self) -> None:
        for client in self._clients.values():
            try:
                client.close()
            except Exception:
                pass
        self._clients.clear()

    def __enter__(self) -> "TelegramTransport":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    # -- requests ------------------------------------------------------
    def request(self, method: str, url: str, **kwargs: Any) -> TransportResult:
        started = time.monotonic()
        routes = [route for route in self.routes if route.key not in self._failed]
        if not routes:
            self._failed.clear()
            routes = list(self.routes)
        if not routes:
            return TransportResult(
                None,
                None,
                ERROR_CONFIG,
                "нет доступного маршрута: проверьте режим и список прокси",
                0,
                0,
                False,
                [],
            )

        attempts = 0
        switched = False
        tried: list[str] = []
        last_type: str | None = None
        last_error: str | None = None

        for position, route in enumerate(routes):
            if attempts >= self.max_attempts:
                break
            attempts += 1
            tried.append(route.label)
            client = self._client(route)
            try:
                response = client.request(method, url, **kwargs)
            except Exception as exc:  # noqa: BLE001 - classified below
                error_type = classify_exception(exc, route.kind)
                message = sanitize_telegram_text(str(exc), self.token)
                self._drop(route)
                last_type, last_error = error_type, message
                self.logger.warning(
                    "telegram request failed route=%s proxy_index=%s "
                    "error_type=%s error=%s elapsed_ms=%s",
                    route.label,
                    route.index,
                    error_type,
                    message,
                    _elapsed_ms(started),
                )
                if position + 1 < len(routes) and attempts < self.max_attempts:
                    switched = True
                    self.logger.warning(
                        "telegram proxy switch from=%s to=%s reason=%s",
                        route.label,
                        routes[position + 1].label,
                        error_type,
                    )
                continue

            status = int(getattr(response, "status_code", 0) or 0)
            if status == 407:
                # A plain-HTTP proxy answers 407 itself instead of raising.
                message = "Прокси требует авторизацию (HTTP 407)"
                self._drop(route)
                last_type, last_error = ERROR_PROXY_AUTH, message
                self.logger.warning(
                    "telegram request failed route=%s proxy_index=%s "
                    "error_type=%s error=%s elapsed_ms=%s",
                    route.label,
                    route.index,
                    ERROR_PROXY_AUTH,
                    message,
                    _elapsed_ms(started),
                )
                if position + 1 < len(routes) and attempts < self.max_attempts:
                    switched = True
                continue

            self.logger.info(
                "telegram request route=%s proxy_index=%s status=%s "
                "elapsed_ms=%s",
                route.label,
                route.index,
                status,
                _elapsed_ms(started),
            )
            return TransportResult(
                response,
                route,
                None,
                None,
                attempts,
                _elapsed_ms(started),
                switched,
                tried,
            )

        return TransportResult(
            None,
            None,
            last_type or ERROR_NETWORK,
            last_error or "нет доступного маршрута",
            attempts,
            _elapsed_ms(started),
            switched,
            tried,
        )

    # -- internals -----------------------------------------------------
    def _client(self, route: Route) -> Any:
        client = self._clients.get(route.key)
        if client is None:
            client = self._factory(route.proxy_url, self.timeout)
            self._clients[route.key] = client
        return client

    def _drop(self, route: Route) -> None:
        self._failed.add(route.key)
        client = self._clients.pop(route.key, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
