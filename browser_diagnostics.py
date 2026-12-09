#!/usr/bin/env python3
"""Super-Debug diagnostics for the browser collector (DBG-1).

The module attaches Playwright event handlers and writes structured diagnostic
records through the collector's existing logger, so every line carries the same
``run_id`` as the rest of the run.  It never changes navigation, the User-Agent,
the proxy or the extraction algorithm: it only observes.

Sensitive data is never written: URLs are sanitized (userinfo removed, secret
query parameters masked), headers/cookies/bodies are not logged, and long texts
are truncated.
"""

from __future__ import annotations

import platform
import re
import time
from collections import Counter
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import browser_fingerprint

# Hard limits keep one run from flooding the log or the diagnostics file.
MAX_RESOURCE_LOGS = 400
MAX_CONSOLE_LOGS = 200
MAX_TEXT_LENGTH = 500
MAX_URL_LENGTH = 300
MAX_SNAPSHOT_ITEMS = 50
# DBG-2 limits: the navigation timeline is bounded like the rest of the JSON.
MAX_NAVIGATION_ITEMS = 50
MAX_DOCUMENT_ITEMS = 50
MAX_TIMELINE_ITEMS = 100
MAX_SECURITY_ITEMS = 20
MAX_429_ITEMS = 50
MAX_POLL_SNAPSHOTS = 40
POLL_INTERVAL_MS = 500
# DBG-2 network history: keep the first and the last events, count the rest.
MAX_NETWORK_EVENTS = 1000
MAX_NETWORK_EVENTS_HARD = 5000
MAX_WEBSOCKETS = 20
MAX_CDP_EVENTS = 500

# Markers used only to recognise a security-check page in diagnostics.
SECURITY_TITLE_MARKERS = (
    "доступ ограничен",
    "проверка безопасности",
    "проблема с ip",
    "подтвердите",
    "captcha",
    "firewall",
)
SECURITY_URL_MARKERS = ("captcha", "blocked", "firewall", "/login")
SECURITY_SCRIPT_MARKERS = ("captcha", "firewall", "challenge", "bot")
SECURITY_ELEMENTS_JS = (
    "iframe[src*='captcha'], [id*='captcha'], [class*='captcha'], "
    "[data-marker*='captcha'], [class*='firewall'], [id*='firewall']"
)
LISTING_CONTAINER_JS = (
    "[data-marker='items-list'], [data-marker='page-title'], .items-list, "
    "[data-marker='catalog'], [data-marker='items']"
)

SNAPSHOT_JS = """() => {
  const cards = Array.from(document.querySelectorAll('[data-marker="item"]'));
  const visible = cards.filter((el) => {
    const rect = el.getBoundingClientRect();
    return el.offsetParent !== null && rect.height > 0;
  }).length;
  const container = document.querySelector("__CONTAINER__");
  const security = document.querySelectorAll("__SECURITY__").length;
  return {
    url: location.href,
    title: document.title,
    ready: document.readyState,
    cards: cards.length,
    visible: visible,
    container: Boolean(container),
    security: security,
    scripts: document.scripts.length,
  };
}""".replace("__CONTAINER__", LISTING_CONTAINER_JS).replace(
    "__SECURITY__", SECURITY_ELEMENTS_JS
)

SENSITIVE_PARAMS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "apikey",
        "key",
        "password",
        "passwd",
        "pwd",
        "secret",
        "client_secret",
        "auth",
        "authorization",
        "session",
        "sessionid",
        "sid",
        "cookie",
        "signature",
        "sig",
        "code",
    }
)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(value: Any, limit: int = MAX_TEXT_LENGTH) -> str:
    """Collapse control characters and truncate a diagnostic text."""
    text = _CONTROL_RE.sub(" ", str(value if value is not None else ""))
    text = " ".join(text.split())
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def sanitize_url(url: Any, limit: int = MAX_URL_LENGTH) -> str:
    """Remove credentials and mask secret query parameters in a URL."""
    raw = str(url or "")
    try:
        parts = urlsplit(raw)
    except ValueError:
        return sanitize_text(raw, limit)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in SENSITIVE_PARAMS:
            query.append((key, "REDACTED"))
        else:
            query.append((key, value))
    sanitized = urlunsplit(
        (parts.scheme, netloc, parts.path, urlencode(query), "")
    )
    return sanitize_text(sanitized, limit)


def classify_diagnostic_block(
    http_status: int | None,
    errors: list[str] | None = None,
    page_errors: list[str] | None = None,
    cards: int = 0,
) -> str:
    """Return a fine-grained ``block_kind`` for diagnostics.

    CAPTCHA is never inferred from a single HTTP status: the text markers are
    required.  When nothing matches, ``unknown`` is returned instead of a
    guess.
    """
    if http_status == 403:
        return "http_403"
    if http_status == 429:
        return "http_429"
    text = " ".join(list(errors or []) + list(page_errors or [])).lower()
    if "captcha" in text or "challenge" in text:
        return "captcha"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "name_not_resolved" in text or "dns" in text:
        return "dns_error"
    if "net::" in text or "connection" in text or "network" in text:
        return "network_error"
    if "javascript" in text or "pageerror" in text:
        return "js_error"
    if cards == 0:
        return "no_cards"
    return "unknown"


def _playwright_version() -> str:
    try:
        from importlib.metadata import version

        return version("playwright")
    except Exception:
        return "unknown"


class SuperDebugSession:
    """Collect browser diagnostics for one collector run."""

    def __init__(
        self,
        logger: Any,
        run_id: str,
        search_id: int | None = None,
        search_name: str | None = None,
        source: str = "scheduler",
        enabled: bool = True,
    ) -> None:
        self.logger = logger
        self.run_id = run_id
        self.search_id = search_id
        self.search_name = search_name
        self.source = source
        self.enabled = bool(enabled)
        self.started = time.monotonic()
        self._request_started: dict[int, float] = {}
        self._resource_logs = 0
        self._console_logs = 0
        self._suppressed_resources = 0
        self._suppressed_console = 0
        self.resources: list[dict[str, Any]] = []
        self.failed_resources: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.page_errors: list[dict[str, Any]] = []
        self.lifecycle: list[dict[str, Any]] = []
        self.snapshots: list[dict[str, Any]] = []
        self.counts: Counter[str] = Counter()
        self.scripts: list[dict[str, Any]] = []
        # DBG-2: navigation and page-state history.
        self.page: Any | None = None
        self.document_responses: list[dict[str, Any]] = []
        self.navigation_history: list[dict[str, Any]] = []
        self.page_state_timeline: list[dict[str, Any]] = []
        self.security_checks: list[dict[str, Any]] = []
        self.http_429_events: list[dict[str, Any]] = []
        self._document_seq = 0
        self._navigation_seq = 0
        self._pending_document_seq: int | None = None
        self._last_document_status: int | None = None
        self._last_document_url: str | None = None
        self._redirect_count = 0
        self._same_document_navigations = 0
        self._main_navigation_count = 0
        self._last_title: str | None = None
        self._security_seen = False
        self._title_change_seen = False
        self._container_seen = False
        self._first_card_seen = False
        self._cards_seen = False
        self._cards_after_security = False
        self._collector_result: dict[str, Any] = {}
        # DBG-2: environment, full network history, subframes, websockets, CDP.
        self.environment: dict[str, Any] = {}
        self.network_events: list[dict[str, Any]] = []
        self._network_by_request: dict[int, dict[str, Any]] = {}
        self._network_seq = 0
        self._network_dropped = 0
        self._request_state: dict[int, str] = {}
        self._completed = 0
        self.subframe_documents: list[dict[str, Any]] = []
        self.websockets: list[dict[str, Any]] = []
        self.cdp_available = False
        self.cdp_error: str | None = None
        self.cdp_events: list[dict[str, Any]] = []
        self._cdp_session: Any | None = None
        self._cdp_initiators: list[dict[str, Any]] = []
        self._cdp_navigations: list[dict[str, Any]] = []
        self._cdp_responses: list[dict[str, Any]] = []
        # DBG-2A: browser fingerprint.
        self.browser_fingerprint: dict[str, Any] = {}
        self._fingerprint_collected = False
        self._main_request_headers: dict[str, str] = {}
        self._launch_args: list[str] = []
        # Super-Debug 2: Stealth diagnostics (optional, never required).
        self.stealth_probe: Any | None = None

    # -- environment ---------------------------------------------------
    def log_environment(
        self,
        playwright: Any,
        browser: Any,
        context_kwargs: dict[str, Any],
        headless: bool,
        user_agent: str | None,
        proxy_index: int | None = None,
        launch_args: list[str] | None = None,
    ) -> dict[str, Any]:
        """Log OS, Python, Playwright, Chromium and context parameters."""
        if not self.enabled:
            return {}
        try:
            executable = playwright.chromium.executable_path
        except Exception:
            executable = "unknown"
        try:
            browser_version = browser.version
        except Exception:
            browser_version = "unknown"
        viewport = context_kwargs.get("viewport") or {}
        proxy = context_kwargs.get("proxy") or {}
        environment = {
            "os": platform.system(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "playwright": _playwright_version(),
            "chromium": browser_version,
            "executable": executable,
            "headless": bool(headless),
            "user_agent": sanitize_text(user_agent or "", 300),
            "viewport": f"{viewport.get('width')}x{viewport.get('height')}",
            "locale": context_kwargs.get("locale") or "default",
            "timezone": context_kwargs.get("timezone_id") or "default",
            "proxy": proxy.get("server") or "direct",
            "proxy_index": proxy_index,
        }
        self._launch_args = list(launch_args or [])
        self.environment = environment
        self.logger.info(
            "super_debug environment os=%s arch=%s python=%s playwright=%s "
            "chromium=%s headless=%s viewport=%s locale=%s timezone=%s "
            "proxy=%s executable=%s",
            environment["os"],
            environment["arch"],
            environment["python"],
            environment["playwright"],
            environment["chromium"],
            environment["headless"],
            environment["viewport"],
            environment["locale"],
            environment["timezone"],
            environment["proxy"],
            sanitize_text(executable, 200),
        )
        self.logger.info(
            "super_debug user_agent value=%s", environment["user_agent"]
        )
        self._warn_inconsistencies(environment)
        return environment

    def _warn_inconsistencies(self, environment: dict[str, Any]) -> None:
        ua = environment["user_agent"].lower()
        if "headlesschrome" in ua and not environment["headless"]:
            self.logger.warning(
                "super_debug inconsistency: HeadlessChrome UA in headed mode"
            )
        if not ua:
            self.logger.warning("super_debug inconsistency: empty User-Agent")
        if environment["viewport"] in ("NonexNone", "0x0"):
            self.logger.warning(
                "super_debug inconsistency: viewport is not set"
            )

    # -- attachment ----------------------------------------------------
    def attach(self, context: Any, page: Any) -> None:
        """Attach handlers to the browser context and the page."""
        if not self.enabled:
            return
        self.page = page
        context.on("request", self._on_request)
        context.on("response", self._on_response)
        context.on("requestfailed", self._on_request_failed)
        context.on("requestfinished", self._on_request_finished)
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)
        page.on("framenavigated", self._on_frame_navigated)
        page.on("domcontentloaded", self._on_dom_content_loaded)
        page.on("load", self._on_load)
        page.on("crash", self._on_crash)
        page.on("websocket", self._on_websocket)
        self._setup_cdp(context, page)
        self._lifecycle("page_created", url=sanitize_url(page.url))

    # -- event handlers ------------------------------------------------
    def _is_main_document(self, request: Any) -> bool:
        try:
            if request.resource_type != "document":
                return False
            if self.page is None:
                return True
            return request.frame == self.page.main_frame
        except Exception:
            return False

    def _frame_label(self, request: Any) -> str:
        try:
            frame = request.frame
            if self.page is not None and frame == self.page.main_frame:
                return "main"
            return sanitize_url(frame.url) or "iframe"
        except Exception:
            return "unknown"

    def _in_flight(self) -> int:
        return max(
            0,
            self.counts["requests"]
            - self.counts["responses"]
            - self.counts["request_failed"]
            - self.counts["request_finished"],
        )

    # -- CDP (optional) ------------------------------------------------
    def _setup_cdp(self, context: Any, page: Any) -> None:
        """Subscribe to CDP events when the browser exposes them.

        CDP is optional: on a browser without it (or when the session cannot
        be created) the collector keeps working and the JSON records why.
        """
        try:
            session = context.new_cdp_session(page)
            session.send("Network.enable")
            session.send("Page.enable")
            session.on("Network.requestWillBeSent", self._on_cdp_request)
            session.on("Network.responseReceived", self._on_cdp_response)
            session.on("Page.frameNavigated", self._on_cdp_frame_navigated)
            session.on(
                "Page.navigatedWithinDocument",
                self._on_cdp_navigated_within_document,
            )
            self._cdp_session = session
            self.cdp_available = True
            self.logger.info("super_debug cdp enabled")
        except Exception as exc:
            self.cdp_available = False
            self.cdp_error = sanitize_text(exc)
            self.logger.warning(
                "super_debug cdp unavailable: %s", self.cdp_error
            )

    def _on_cdp_request(self, params: dict[str, Any]) -> None:
        try:
            request = params.get("request") or {}
            initiator = params.get("initiator") or {}
            if params.get("type") == "Document":
                cdp_headers = browser_fingerprint.filter_headers(
                    request.get("headers") or {}
                )
                if len(cdp_headers) > len(self._main_request_headers):
                    self._main_request_headers = cdp_headers
            record = {
                "kind": "requestWillBeSent",
                "request_id": params.get("requestId"),
                "url": sanitize_url(request.get("url")),
                "method": request.get("method"),
                "type": params.get("type"),
                "initiator_type": initiator.get("type"),
                "initiator_url": sanitize_url(initiator.get("url") or ""),
                "elapsed_ms": self._elapsed_ms(),
            }
            self._cdp_initiators.append(record)
            self._append_cdp_event(record)
        except Exception:
            pass

    def _on_cdp_response(self, params: dict[str, Any]) -> None:
        try:
            response = params.get("response") or {}
            security = response.get("securityDetails") or {}
            record = {
                "kind": "responseReceived",
                "request_id": params.get("requestId"),
                "type": params.get("type"),
                "url": sanitize_url(response.get("url")),
                "status": response.get("status"),
                "protocol": response.get("protocol"),
                "remote_ip": response.get("remoteIPAddress"),
                "remote_port": response.get("remotePort"),
                "from_disk_cache": response.get("fromDiskCache"),
                "from_service_worker": response.get("fromServiceWorker"),
                "security": (
                    {
                        "protocol": security.get("protocol"),
                        "cipher": security.get("cipher"),
                        "key_exchange": security.get("keyExchange"),
                        "issuer": security.get("issuer"),
                        "valid_from": security.get("validFrom"),
                        "valid_to": security.get("validTo"),
                    }
                    if security
                    else None
                ),
            }
            self._cdp_responses.append(record)
            self._append_cdp_event(
                {
                    "kind": "responseReceived",
                    "request_id": record["request_id"],
                    "url": record["url"],
                    "status": record["status"],
                    "protocol": record["protocol"],
                    "elapsed_ms": self._elapsed_ms(),
                }
            )
        except Exception:
            pass

    def _on_cdp_frame_navigated(self, params: dict[str, Any]) -> None:
        try:
            frame = params.get("frame") or {}
            record = {
                "kind": "frameNavigated",
                "frame_id": frame.get("id"),
                "url": sanitize_url(frame.get("url")),
                "type": params.get("type"),
                "elapsed_ms": self._elapsed_ms(),
            }
            self._cdp_navigations.append(record)
            self._append_cdp_event(record)
        except Exception:
            pass

    def _on_cdp_navigated_within_document(
        self, params: dict[str, Any]
    ) -> None:
        try:
            record = {
                "kind": "navigatedWithinDocument",
                "frame_id": params.get("frameId"),
                "url": sanitize_url(params.get("url")),
                "elapsed_ms": self._elapsed_ms(),
            }
            self._cdp_navigations.append(record)
            self._append_cdp_event(record)
        except Exception:
            pass

    def _append_cdp_event(self, record: dict[str, Any]) -> None:
        if len(self.cdp_events) < MAX_CDP_EVENTS:
            self.cdp_events.append(record)

    def _match_initiator(
        self, event: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Match a CDP initiator to a network event by URL and time."""
        if not self._cdp_initiators:
            return None
        best: dict[str, Any] | None = None
        best_delta = 250
        for item in reversed(self._cdp_initiators[-50:]):
            if item.get("url") != event.get("url"):
                continue
            delta = abs(
                int(item.get("elapsed_ms") or 0)
                - int(event.get("started_ms") or 0)
            )
            if delta <= best_delta:
                best = item
                best_delta = delta
        if best is None:
            return None
        return {
            "type": best.get("initiator_type"),
            "url": best.get("initiator_url"),
        }

    # -- network history -----------------------------------------------
    def _append_network_event(self, event: dict[str, Any]) -> None:
        if len(self.network_events) < MAX_NETWORK_EVENTS_HARD:
            self.network_events.append(event)
        else:
            self._network_dropped += 1

    def _bounded_network_events(self) -> dict[str, Any]:
        events = self.network_events
        if len(events) <= MAX_NETWORK_EVENTS:
            return {"items": events, "dropped": self._network_dropped}
        half = MAX_NETWORK_EVENTS // 2
        items = events[:half] + events[-half:]
        dropped = self._network_dropped + (len(events) - len(items))
        return {"items": items, "dropped": dropped}

    def _on_websocket(self, websocket: Any) -> None:
        try:
            record = {
                "url": sanitize_url(websocket.url),
                "opened_ms": self._elapsed_ms(),
                "closed_ms": None,
                "frames_sent": 0,
                "frames_received": 0,
                "error": None,
            }
            self.websockets.append(record)

            def on_sent(_payload: Any) -> None:
                record["frames_sent"] += 1

            def on_received(_payload: Any) -> None:
                record["frames_received"] += 1

            def on_close(_ws: Any) -> None:
                record["closed_ms"] = self._elapsed_ms()

            def on_error(_ws: Any) -> None:
                record["error"] = "socket_error"

            websocket.on("framesent", on_sent)
            websocket.on("framereceived", on_received)
            websocket.on("close", on_close)
            websocket.on("socketerror", on_error)
            self.logger.info(
                "super_debug websocket url=%s", record["url"]
            )
        except Exception:
            pass

    def _on_request(self, request: Any) -> None:
        try:
            self._request_started[id(request)] = time.monotonic()
            self._request_state[id(request)] = "pending"
            self.counts["requests"] += 1
            self.counts[f"request:{request.resource_type}"] += 1
            is_main = self._is_main_document(request)
            if is_main and not self._main_request_headers:
                try:
                    self._main_request_headers = (
                        browser_fingerprint.filter_headers(request.headers)
                    )
                except Exception:
                    pass
            redirected_from = None
            try:
                previous = request.redirected_from
                redirected_from = (
                    sanitize_url(previous.url) if previous else None
                )
            except Exception:
                pass
            self._network_seq += 1
            event = {
                "seq": self._network_seq,
                "url": sanitize_url(request.url),
                "method": request.method,
                "type": request.resource_type,
                "frame": self._frame_label(request),
                "is_main_document": is_main,
                "started_ms": self._elapsed_ms(),
                "finished_ms": None,
                "duration_ms": None,
                "status": None,
                "size": None,
                "result": "pending",
                "redirected_from": redirected_from,
                "initiator": None,
                "navigation_id": self._document_seq if is_main else None,
            }
            self._network_by_request[id(request)] = event
            self._append_network_event(event)
            if is_main:
                # A redirect hop is a new Request object but the same
                # navigation: only the first request of the chain counts.
                if redirected_from is None:
                    self._document_seq += 1
                    self._pending_document_seq = self._document_seq
                    self._main_navigation_count += 1
                self.logger.info(
                    "super_debug document_request seq=%s method=%s "
                    "redirected=%s url=%s",
                    self._document_seq,
                    request.method,
                    bool(redirected_from),
                    sanitize_url(request.url),
                )
        except Exception:
            pass

    def _on_response(self, response: Any) -> None:
        try:
            request = response.request
            started = self._request_started.pop(id(request), None)
            duration_ms = (
                int((time.monotonic() - started) * 1000)
                if started is not None
                else None
            )
            headers = response.headers or {}
            size = headers.get("content-length")
            status = int(response.status)
            state = self._request_state.get(id(request))
            if state in (None, "pending"):
                self.counts["responses"] += 1
                self._completed += 1
                self.counts[f"resource:{request.resource_type}"] += 1
                self._request_state[id(request)] = "response"
            else:
                # A response after a failure is recorded separately and does
                # not complete the request twice.
                self.counts["response_after_failure"] += 1
            record = {
                "url": sanitize_url(response.url),
                "type": request.resource_type,
                "method": request.method,
                "status": status,
                "duration_ms": duration_ms,
                "size": int(size) if str(size or "").isdigit() else None,
                "result": "ok" if status < 400 else "http_error",
            }
            self._record_resource(record)
            event = self._network_by_request.pop(id(request), None)
            if event is not None:
                event["status"] = status
                event["finished_ms"] = self._elapsed_ms()
                event["duration_ms"] = duration_ms
                event["size"] = record["size"]
                event["result"] = record["result"]
                event["initiator"] = self._match_initiator(event)
            if self._is_main_document(request):
                self._record_document_response(
                    request, response, started, duration_ms
                )
            elif request.resource_type == "document":
                self.subframe_documents.append(
                    {
                        "url": sanitize_url(response.url),
                        "frame": self._frame_label(request),
                        "status": status,
                        "elapsed_ms": self._elapsed_ms(),
                        "duration_ms": duration_ms,
                    }
                )
            if status == 429:
                self._record_429(request, response)
        except Exception:
            pass

    def _record_document_response(
        self,
        request: Any,
        response: Any,
        started: float | None,
        duration_ms: int | None,
    ) -> None:
        redirected_from = None
        try:
            previous = request.redirected_from
            redirected_from = sanitize_url(previous.url) if previous else None
        except Exception:
            pass
        if redirected_from:
            self._redirect_count += 1
        status = int(response.status)
        record = {
            "seq": self._document_seq,
            "url": sanitize_url(response.url),
            "method": request.method,
            "status": status,
            "resource_type": "document",
            "started_ms": (
                int((started - self.started) * 1000) if started else None
            ),
            "finished_ms": self._elapsed_ms(),
            "duration_ms": duration_ms,
            "redirected_from": redirected_from,
            "is_main_navigation": True,
            "navigation_seq": self._navigation_seq + 1,
        }
        self.document_responses.append(record)
        self._last_document_status = status
        self._last_document_url = record["url"]
        self.logger.info(
            "super_debug document_response seq=%s status=%s duration_ms=%s "
            "redirected_from=%s url=%s",
            record["seq"],
            status,
            duration_ms,
            redirected_from or "-",
            record["url"],
        )

    def _record_429(self, request: Any, response: Any) -> None:
        resource_type = request.resource_type
        is_main = self._is_main_document(request)
        if resource_type == "document":
            kind = "document" if is_main else "iframe"
        elif resource_type in ("xhr", "fetch"):
            kind = resource_type
        else:
            kind = "other"
        event = self._network_by_request.get(id(request))
        record = {
            "seq": event["seq"] if event else None,
            "elapsed_ms": self._elapsed_ms(),
            "url": sanitize_url(response.url),
            "type": kind,
            "resource_type": resource_type,
            "frame": self._frame_label(request),
            "is_main_document": is_main,
            "status": 429,
            "retry_after": (response.headers or {}).get("retry-after"),
        }
        self.http_429_events.append(record)
        self.logger.warning(
            "super_debug http_429 type=%s url=%s elapsed_ms=%s",
            kind,
            record["url"],
            record["elapsed_ms"],
        )

    def _on_request_failed(self, request: Any) -> None:
        try:
            started = self._request_started.pop(id(request), None)
            duration_ms = (
                int((time.monotonic() - started) * 1000)
                if started is not None
                else None
            )
            failure = request.failure or "unknown"
            record = {
                "url": sanitize_url(request.url),
                "type": request.resource_type,
                "method": request.method,
                "status": None,
                "duration_ms": duration_ms,
                "size": None,
                "result": "failed",
                "error": sanitize_text(failure),
            }
            self._record_resource(record)
            state = self._request_state.get(id(request))
            if state in (None, "pending"):
                self.counts["request_failed"] += 1
                self._completed += 1
                self.counts[f"resource:{request.resource_type}"] += 1
                self._request_state[id(request)] = "failed"
            elif state == "response":
                # The request already completed with a response; a later
                # failure is diagnostic, not a second completion.
                self.counts["request_failed_after_response"] += 1
            else:
                self.counts["duplicate_failure"] += 1
            event = self._network_by_request.pop(id(request), None)
            if event is not None:
                event["finished_ms"] = self._elapsed_ms()
                event["duration_ms"] = duration_ms
                event["result"] = "failed"
                event["error"] = sanitize_text(failure)
                event["initiator"] = self._match_initiator(event)
            if self._is_main_document(request):
                self.document_responses.append(
                    {
                        "seq": self._document_seq,
                        "url": sanitize_url(request.url),
                        "method": request.method,
                        "status": None,
                        "resource_type": "document",
                        "started_ms": (
                            int((started - self.started) * 1000)
                            if started
                            else None
                        ),
                        "finished_ms": self._elapsed_ms(),
                        "duration_ms": duration_ms,
                        "redirected_from": None,
                        "is_main_navigation": True,
                        "navigation_seq": self._navigation_seq + 1,
                        "error": sanitize_text(failure),
                    }
                )
        except Exception:
            pass

    def _on_request_finished(self, request: Any) -> None:
        """Fallback completion for requests without a response event."""
        try:
            state = self._request_state.get(id(request))
            if state in (None, "pending"):
                self.counts["request_finished"] += 1
                self._completed += 1
                self.counts[f"resource:{request.resource_type}"] += 1
                self._request_state[id(request)] = "finished"
            event = self._network_by_request.pop(id(request), None)
            if event is None:
                return
            event["finished_ms"] = self._elapsed_ms()
            if event["duration_ms"] is None:
                started = self._request_started.get(id(request))
                if started is not None:
                    event["duration_ms"] = int(
                        (time.monotonic() - started) * 1000
                    )
            if event["result"] == "pending":
                event["result"] = "finished"
        except Exception:
            pass

    def _record_resource(self, record: dict[str, Any]) -> None:
        if record["type"] == "script":
            self.scripts.append(record)
        if record["result"] != "ok":
            self.failed_resources.append(record)
            self.logger.warning(
                "super_debug resource_failed type=%s status=%s url=%s "
                "error=%s duration_ms=%s",
                record["type"],
                record["status"],
                record["url"],
                record.get("error") or record["result"],
                record["duration_ms"],
            )
            return
        if self._resource_logs >= MAX_RESOURCE_LOGS:
            self._suppressed_resources += 1
            return
        self._resource_logs += 1
        self.resources.append(record)
        self.logger.debug(
            "super_debug resource type=%s status=%s size=%s duration_ms=%s "
            "url=%s",
            record["type"],
            record["status"],
            record["size"],
            record["duration_ms"],
            record["url"],
        )

    def _on_console(self, message: Any) -> None:
        try:
            kind = message.type
            if kind not in ("error", "warning", "log", "info", "debug"):
                return
            location = message.location or {}
            record = {
                "type": kind,
                "text": sanitize_text(message.text),
                "url": sanitize_url(location.get("url") or ""),
                "line": location.get("lineNumber"),
                "column": location.get("columnNumber"),
            }
            if kind in ("error", "warning"):
                self.console_errors.append(record)
                self.logger.warning(
                    "super_debug console type=%s text=%s url=%s line=%s",
                    kind,
                    record["text"],
                    record["url"],
                    record["line"],
                )
                return
            if self._console_logs >= MAX_CONSOLE_LOGS:
                self._suppressed_console += 1
                return
            self._console_logs += 1
            self.logger.debug(
                "super_debug console type=%s text=%s url=%s line=%s",
                kind,
                record["text"],
                record["url"],
                record["line"],
            )
        except Exception:
            pass

    def _on_page_error(self, error: Any) -> None:
        try:
            record = {
                "message": sanitize_text(getattr(error, "message", error)),
                "stack": sanitize_text(getattr(error, "stack", ""), 1000),
            }
            self.page_errors.append(record)
            self.counts["page_errors"] += 1
            self.logger.error(
                "super_debug pageerror message=%s stack=%s",
                record["message"],
                record["stack"],
            )
        except Exception:
            pass

    def _on_frame_navigated(self, frame: Any) -> None:
        try:
            if frame != frame.page.main_frame:
                return
            url = sanitize_url(frame.url)
            if url.startswith("about:"):
                return
            document_seq = self._pending_document_seq
            if document_seq is not None:
                kind = "document"
                self._pending_document_seq = None
            else:
                kind = "same_document"
                self._same_document_navigations += 1
            self._navigation_seq += 1
            record = {
                "seq": self._navigation_seq,
                "url": url,
                "elapsed_ms": self._elapsed_ms(),
                "kind": kind,
                "document_seq": document_seq,
                "status": self._last_document_status,
            }
            self.navigation_history.append(record)
            self._lifecycle("framenavigated", url=url)
            self.logger.info(
                "super_debug navigation seq=%s kind=%s document_seq=%s url=%s",
                record["seq"],
                kind,
                document_seq,
                url,
            )
        except Exception:
            pass

    def _on_dom_content_loaded(self, page: Any) -> None:
        self._lifecycle("domcontentloaded", url=sanitize_url(page.url))
        self.snapshot(page, "after_domcontentloaded")

    def _on_load(self, page: Any) -> None:
        self._lifecycle("load", url=sanitize_url(page.url))
        self.snapshot(page, "after_load")

    def _on_crash(self, page: Any) -> None:
        self.counts["crashes"] += 1
        self.logger.error("super_debug page_crash url=%s", sanitize_url(page.url))

    def _lifecycle(self, event: str, **fields: Any) -> None:
        record = {"event": event, "elapsed_ms": self._elapsed_ms(), **fields}
        self.lifecycle.append(record)
        self.logger.info(
            "super_debug lifecycle event=%s elapsed_ms=%s url=%s",
            event,
            record["elapsed_ms"],
            fields.get("url", ""),
        )

    # -- snapshots -----------------------------------------------------
    def set_stealth_probe(self, probe: Any) -> None:
        """Attach the Super-Debug 2 Stealth probe (diagnostic only)."""
        self.stealth_probe = probe

    def collect_stealth_state(self, page: Any, stage: str) -> dict[str, Any]:
        """Measure the browser state for the Stealth section; never raises."""
        if self.stealth_probe is None:
            return {}
        try:
            result = self.stealth_probe.collect_state(page, stage)
            if stage == "after_goto":
                self.stealth_probe.mark("first_navigation")
            return result
        except Exception as exc:  # diagnostics must not break collection
            self.logger.warning("super_debug stealth state failed: %s", exc)
            return {}

    def collect_fingerprint(
        self, page: Any, stage: str = "after_goto"
    ) -> dict[str, Any]:
        """Collect the browser fingerprint once per run."""
        if not self.enabled or self._fingerprint_collected:
            return self.browser_fingerprint
        self._fingerprint_collected = True
        fingerprint = browser_fingerprint.collect(page, stage)
        fingerprint["http_headers"] = dict(self._main_request_headers)
        network, tls = browser_fingerprint.network_from_cdp(
            self._cdp_responses
        )
        fingerprint["network"] = network
        fingerprint["tls"] = tls
        fingerprint["tls_fingerprint"] = (
            browser_fingerprint.tls_fingerprint()
        )
        fingerprint["tcp"] = browser_fingerprint.tcp_info()
        self.browser_fingerprint = fingerprint
        self.environment = browser_fingerprint.merge_environment(
            self.environment, fingerprint, self._launch_args
        )
        if self.stealth_probe is not None:
            try:
                self.stealth_probe.mark("fingerprint_collected")
            except Exception as exc:
                self.logger.warning(
                    "super_debug stealth fingerprint mark failed: %s", exc
                )
        self.logger.info(
            "super_debug fingerprint collected stage=%s errors=%s",
            stage,
            len(fingerprint.get("collection_errors") or []),
        )
        return fingerprint

    def snapshot(self, page: Any, stage: str) -> dict[str, Any]:
        """Record a safe page snapshot at a key stage."""
        if not self.enabled:
            return {}
        if stage == "after_goto" and not self._fingerprint_collected:
            self.collect_fingerprint(page, stage)
        try:
            state = page.evaluate(SNAPSHOT_JS)
        except Exception as exc:
            state = {"error": sanitize_text(exc)}
        record = {
            "stage": stage,
            "elapsed_ms": self._elapsed_ms(),
            "url": sanitize_url(state.get("url") or ""),
            "title": sanitize_text(state.get("title") or "", 200),
            "ready": state.get("ready"),
            "cards": state.get("cards"),
            "visible_cards": state.get("visible"),
            "listing_container": bool(state.get("container")),
            "security_elements": state.get("security"),
            "scripts": state.get("scripts"),
            "main_status": self._last_document_status,
            "requests": self.counts["requests"],
            "responses": self.counts["responses"],
            "in_flight": self._in_flight(),
            "resources": self._completed,
            "errors": len(self.failed_resources) + len(self.page_errors),
        }
        self.snapshots.append(record)
        self.page_state_timeline.append(record)
        self.logger.info(
            "super_debug snapshot stage=%s url=%s title=%s ready=%s cards=%s "
            "visible=%s container=%s security=%s status=%s requests=%s "
            "errors=%s",
            record["stage"],
            record["url"],
            record["title"],
            record["ready"],
            record["cards"],
            record["visible_cards"],
            record["listing_container"],
            record["security_elements"],
            record["main_status"],
            record["requests"],
            record["errors"],
        )
        self._detect_transitions(record)
        return record

    def poll(
        self,
        page: Any,
        duration_ms: int,
        interval_ms: int = POLL_INTERVAL_MS,
    ) -> None:
        """Wait while taking passive snapshots (no scripts are injected)."""
        if not self.enabled:
            page.wait_for_timeout(duration_ms)
            return
        deadline = time.monotonic() + max(0, int(duration_ms)) / 1000
        index = 0
        while index < MAX_POLL_SNAPSHOTS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            page.wait_for_timeout(
                min(interval_ms, max(1, int(remaining * 1000)))
            )
            self.snapshot(page, f"poll_{index}")
            index += 1

    def _detect_transitions(self, record: dict[str, Any]) -> None:
        title = (record.get("title") or "").lower()
        cards = int(record.get("cards") or 0)
        security = int(record.get("security_elements") or 0)
        security_title = any(
            marker in title for marker in SECURITY_TITLE_MARKERS
        )
        if (security or security_title) and not self._security_seen:
            self._security_seen = True
            security_scripts = [
                item
                for item in self.scripts
                if any(
                    marker in item["url"].lower()
                    for marker in SECURITY_SCRIPT_MARKERS
                )
            ]
            self.security_checks.append(
                {
                    "elapsed_ms": record["elapsed_ms"],
                    "url": record["url"],
                    "title": record["title"],
                    "elements": security,
                    "scripts": [item["url"] for item in security_scripts],
                    "statuses": [item["status"] for item in security_scripts],
                }
            )
            self.logger.warning(
                "super_debug security_check title=%s elements=%s url=%s",
                record["title"],
                security,
                record["url"],
            )
            self._append_stage(record, "after_security_check")
        if (
            self._last_title is not None
            and record.get("title")
            and record["title"] != self._last_title
            and not self._title_change_seen
        ):
            self._title_change_seen = True
            self._append_stage(record, "after_title_change")
        if record.get("listing_container") and not self._container_seen:
            self._container_seen = True
            self._append_stage(record, "after_listing_container")
        if cards > 0 and not self._first_card_seen:
            self._first_card_seen = True
            self._cards_seen = True
            if self._security_seen:
                self._cards_after_security = True
            self._append_stage(record, "after_first_card")
        if record.get("title"):
            self._last_title = record["title"]

    def _append_stage(self, record: dict[str, Any], stage: str) -> None:
        copy = dict(record)
        copy["stage"] = stage
        self.page_state_timeline.append(copy)
        self.logger.info(
            "super_debug snapshot stage=%s elapsed_ms=%s cards=%s title=%s",
            stage,
            copy["elapsed_ms"],
            copy.get("cards"),
            copy.get("title"),
        )

    def merge_page_result(self, result: dict[str, Any]) -> None:
        """Merge the collector's per-page document data into the session."""
        if not self.enabled:
            return
        self._collector_result = {
            "initial_http_status": result.get("initial_http_status"),
            "final_http_status": result.get("http_status"),
            "document_statuses": result.get("document_statuses") or [],
            "http_439_observed": result.get("http_439_observed"),
            "http_439_interpretation": result.get("http_439_interpretation"),
            "http_429_observed": result.get("http_429_observed"),
            "blocked": result.get("blocked"),
            "block_reason": result.get("block_reason"),
            "block_kind": result.get("block_kind"),
            "cards_in_dom": result.get("cards_in_dom"),
            "final_url": result.get("final_url"),
        }
        known = {
            (item.get("url"), item.get("status"))
            for item in self.document_responses
        }
        for item in result.get("document_responses") or []:
            key = (sanitize_url(item.get("url")), item.get("status"))
            if key in known:
                continue
            self.document_responses.append(
                {
                    "seq": None,
                    "url": key[0],
                    "method": "GET",
                    "status": item.get("status"),
                    "resource_type": "document",
                    "started_ms": None,
                    "finished_ms": None,
                    "duration_ms": None,
                    "redirected_from": (
                        sanitize_url(item.get("redirected_from"))
                        if item.get("redirected_from")
                        else None
                    ),
                    "is_main_navigation": True,
                    "navigation_seq": None,
                    "source": "collector",
                }
            )

    def _redirect_chains(self) -> list[dict[str, Any]]:
        chains: dict[int, list[str]] = {}
        for item in self.document_responses:
            navigation = item.get("navigation_seq")
            if navigation is None:
                continue
            chains.setdefault(int(navigation), []).append(item.get("url"))
        return [
            {"navigation_seq": navigation, "chain": urls}
            for navigation, urls in sorted(chains.items())
        ]

    def navigation_summary(self) -> dict[str, Any]:
        """Return the navigation summary for the diagnostics JSON."""
        if not self.enabled:
            return {}
        initial = (
            self.document_responses[0].get("status")
            if self.document_responses
            else None
        )
        final = (
            self.document_responses[-1].get("status")
            if self.document_responses
            else None
        )
        collector = self._collector_result
        if collector.get("initial_http_status") is not None:
            initial = collector["initial_http_status"]
        if collector.get("final_http_status") is not None:
            final = collector["final_http_status"]
        return {
            "initial_http_status": initial,
            "final_http_status": final,
            "main_navigation_count": self._main_navigation_count,
            "redirect_count": self._redirect_count,
            "final_url": self._last_document_url
            or collector.get("final_url"),
            "transition_kind": self._transition_kind(),
            "document_statuses": [
                item.get("status") for item in self.document_responses
            ],
            "same_document_navigations": self._same_document_navigations,
            "cards_after_security": self._cards_after_security,
            "redirect_chain": self._redirect_chains(),
            "subframe_document_count": len(self.subframe_documents),
            "cdp_available": self.cdp_available,
        }

    def _transition_kind(self) -> str:
        # A full document load always wins over a same-document navigation:
        # history_api is only reported when no new document was requested.
        if self._redirect_count > 0:
            return "http_redirect"
        if self._main_navigation_count > 1:
            return "document_navigation"
        if self._same_document_navigations > 0:
            return "history_api"
        if self._cards_after_security:
            return "js_rendered"
        if self._cards_seen:
            return "dom_update"
        return "unknown"

    # -- summary -------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        """Log and return the aggregated diagnostics of the run."""
        if not self.enabled:
            return {}
        by_type = {
            key.split(":", 1)[1]: value
            for key, value in self.counts.items()
            if key.startswith("resource:")
        }
        summary = {
            "run_id": self.run_id,
            "search_id": self.search_id,
            "search_name": self.search_name,
            "source": self.source,
            "duration_ms": self._elapsed_ms(),
            "requests": self.counts["requests"],
            "responses": self.counts["responses"],
            "request_failed": self.counts["request_failed"],
            "request_finished": self.counts["request_finished"],
            "request_failed_after_response": self.counts[
                "request_failed_after_response"
            ],
            "response_after_failure": self.counts["response_after_failure"],
            "duplicate_failure": self.counts["duplicate_failure"],
            "in_flight": self._in_flight(),
            "resources": self._completed,
            "by_type": by_type,
            "scripts": len(self.scripts),
            "failed_resources": len(self.failed_resources),
            "console_errors": len(self.console_errors),
            "page_errors": len(self.page_errors),
            "suppressed_resources": self._suppressed_resources,
            "suppressed_console": self._suppressed_console,
            "snapshots": len(self.snapshots),
            "main_navigation_count": self._main_navigation_count,
            "redirect_count": self._redirect_count,
            "http_429_events": len(self.http_429_events),
            "security_checks": len(self.security_checks),
            "subframe_documents": len(self.subframe_documents),
            "websockets": len(self.websockets),
            "network_events": len(self.network_events),
            "network_events_dropped": self._network_dropped,
            "cdp_available": self.cdp_available,
            "fingerprint_collected": self._fingerprint_collected,
        }
        self.logger.info(
            "super_debug summary run_id=%s duration_ms=%s requests=%s "
            "responses=%s request_failed=%s in_flight=%s resources=%s "
            "scripts=%s failed=%s console_errors=%s page_errors=%s "
            "suppressed_resources=%s suppressed_console=%s navigations=%s "
            "redirects=%s http_429=%s security_checks=%s subframes=%s "
            "websockets=%s cdp=%s",
            summary["run_id"],
            summary["duration_ms"],
            summary["requests"],
            summary["responses"],
            summary["request_failed"],
            summary["in_flight"],
            summary["resources"],
            summary["scripts"],
            summary["failed_resources"],
            summary["console_errors"],
            summary["page_errors"],
            summary["suppressed_resources"],
            summary["suppressed_console"],
            summary["main_navigation_count"],
            summary["redirect_count"],
            summary["http_429_events"],
            summary["security_checks"],
            summary["subframe_documents"],
            summary["websockets"],
            summary["cdp_available"],
        )
        return summary

    def _stealth_payload(self) -> dict[str, Any]:
        """Return the ``stealth`` section; a probe failure is contained here."""
        if self.stealth_probe is None:
            return {
                "available": False,
                "enabled": False,
                "initialization_status": "disabled",
                "initialization_error": None,
                "components": [],
                "scripts": [],
                "lifecycle": [],
                "registered_scripts": [],
                "errors": [],
            }
        try:
            return self.stealth_probe.build()
        except Exception as exc:
            self.logger.warning("super_debug stealth payload failed: %s", exc)
            return {
                "available": False,
                "enabled": False,
                "initialization_status": "failed",
                "initialization_error": str(exc),
                "components": [],
                "scripts": [],
                "lifecycle": [],
                "registered_scripts": [],
                "errors": [],
            }

    def _stealth_verification(self) -> dict[str, Any]:
        """Return the ``stealth_verification`` section; never raises."""
        if self.stealth_probe is None:
            return {"status": "disabled", "checks": [], "observations": {}}
        try:
            return self.stealth_probe.verification()
        except Exception as exc:
            self.logger.warning(
                "super_debug stealth verification failed: %s", exc
            )
            return {
                "status": "unknown",
                "checks": [],
                "observations": {},
                "error": str(exc),
            }

    def diagnostics_payload(self) -> dict[str, Any]:
        """Return a bounded JSON-serializable payload for the diagnostics dir."""
        return {
            "run_id": self.run_id,
            "search_id": self.search_id,
            "search_name": self.search_name,
            "source": self.source,
            "environment": self.environment,
            "stealth": self._stealth_payload(),
            "stealth_verification": self._stealth_verification(),
            "browser_fingerprint": self.browser_fingerprint,
            "summary": self.summary(),
            "navigation_summary": self.navigation_summary(),
            "navigation_history": self.navigation_history[
                -MAX_NAVIGATION_ITEMS:
            ],
            "document_responses": self.document_responses[
                -MAX_DOCUMENT_ITEMS:
            ],
            "subframe_documents": self.subframe_documents[
                -MAX_DOCUMENT_ITEMS:
            ],
            "network_events": self._bounded_network_events(),
            "page_state_timeline": self.page_state_timeline[
                -MAX_TIMELINE_ITEMS:
            ],
            "security_checks": self.security_checks[-MAX_SECURITY_ITEMS:],
            "http_429_events": self.http_429_events[-MAX_429_ITEMS:],
            "websockets": self.websockets[-MAX_WEBSOCKETS:],
            "cdp": {
                "available": self.cdp_available,
                "error": self.cdp_error,
                "events": self.cdp_events[-MAX_CDP_EVENTS:],
            },
            "collector": self._collector_result,
            "snapshots": self.snapshots[-MAX_SNAPSHOT_ITEMS:],
            "failed_resources": self.failed_resources[:MAX_SNAPSHOT_ITEMS],
            "console_errors": self.console_errors[:MAX_SNAPSHOT_ITEMS],
            "page_errors": self.page_errors[:MAX_SNAPSHOT_ITEMS],
            "scripts": self.scripts[:MAX_SNAPSHOT_ITEMS],
        }

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)
