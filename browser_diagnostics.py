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

# Hard limits keep one run from flooding the log or the diagnostics file.
MAX_RESOURCE_LOGS = 400
MAX_CONSOLE_LOGS = 200
MAX_TEXT_LENGTH = 500
MAX_URL_LENGTH = 300
MAX_SNAPSHOT_ITEMS = 50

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

    # -- environment ---------------------------------------------------
    def log_environment(
        self,
        playwright: Any,
        browser: Any,
        context_kwargs: dict[str, Any],
        headless: bool,
        user_agent: str | None,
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
        }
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
        context.on("request", self._on_request)
        context.on("response", self._on_response)
        context.on("requestfailed", self._on_request_failed)
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)
        page.on("framenavigated", self._on_frame_navigated)
        page.on("domcontentloaded", self._on_dom_content_loaded)
        page.on("load", self._on_load)
        page.on("crash", self._on_crash)
        self._lifecycle("page_created", url=sanitize_url(page.url))

    # -- event handlers ------------------------------------------------
    def _on_request(self, request: Any) -> None:
        try:
            self._request_started[id(request)] = time.monotonic()
            self.counts["requests"] += 1
            self.counts[f"request:{request.resource_type}"] += 1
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
            record = {
                "url": sanitize_url(response.url),
                "type": request.resource_type,
                "method": request.method,
                "status": int(response.status),
                "duration_ms": duration_ms,
                "size": int(size) if str(size or "").isdigit() else None,
                "result": "ok" if response.status < 400 else "http_error",
            }
            self._record_resource(record)
        except Exception:
            pass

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
        except Exception:
            pass

    def _record_resource(self, record: dict[str, Any]) -> None:
        self.counts["resources"] += 1
        self.counts[f"resource:{record['type']}"] += 1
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
            if frame == frame.page.main_frame:
                self._lifecycle("framenavigated", url=sanitize_url(frame.url))
        except Exception:
            pass

    def _on_dom_content_loaded(self, page: Any) -> None:
        self._lifecycle("domcontentloaded", url=sanitize_url(page.url))

    def _on_load(self, page: Any) -> None:
        self._lifecycle("load", url=sanitize_url(page.url))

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
    def snapshot(self, page: Any, stage: str) -> dict[str, Any]:
        """Record a safe page snapshot at a key stage."""
        if not self.enabled:
            return {}
        try:
            state = page.evaluate(
                """() => ({
                    url: location.href,
                    title: document.title,
                    ready: document.readyState,
                    cards: document.querySelectorAll('[data-marker="item"]').length,
                    scripts: document.scripts.length,
                })"""
            )
        except Exception as exc:
            state = {"error": sanitize_text(exc)}
        record = {
            "stage": stage,
            "elapsed_ms": self._elapsed_ms(),
            "url": sanitize_url(state.get("url") or ""),
            "title": sanitize_text(state.get("title") or "", 200),
            "ready": state.get("ready"),
            "cards": state.get("cards"),
            "scripts": state.get("scripts"),
            "requests": self.counts["requests"],
            "resources": self.counts["resources"],
            "errors": len(self.failed_resources) + len(self.page_errors),
        }
        self.snapshots.append(record)
        self.logger.info(
            "super_debug snapshot stage=%s url=%s title=%s ready=%s cards=%s "
            "scripts=%s requests=%s errors=%s",
            record["stage"],
            record["url"],
            record["title"],
            record["ready"],
            record["cards"],
            record["scripts"],
            record["requests"],
            record["errors"],
        )
        return record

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
            "resources": self.counts["resources"],
            "by_type": by_type,
            "scripts": len(self.scripts),
            "failed_resources": len(self.failed_resources),
            "console_errors": len(self.console_errors),
            "page_errors": len(self.page_errors),
            "suppressed_resources": self._suppressed_resources,
            "suppressed_console": self._suppressed_console,
            "snapshots": len(self.snapshots),
        }
        self.logger.info(
            "super_debug summary run_id=%s duration_ms=%s requests=%s "
            "resources=%s scripts=%s failed=%s console_errors=%s "
            "page_errors=%s suppressed_resources=%s suppressed_console=%s",
            summary["run_id"],
            summary["duration_ms"],
            summary["requests"],
            summary["resources"],
            summary["scripts"],
            summary["failed_resources"],
            summary["console_errors"],
            summary["page_errors"],
            summary["suppressed_resources"],
            summary["suppressed_console"],
        )
        return summary

    def diagnostics_payload(self) -> dict[str, Any]:
        """Return a bounded JSON-serializable payload for the diagnostics dir."""
        return {
            "run_id": self.run_id,
            "search_id": self.search_id,
            "search_name": self.search_name,
            "source": self.source,
            "summary": self.summary(),
            "snapshots": self.snapshots[-MAX_SNAPSHOT_ITEMS:],
            "failed_resources": self.failed_resources[:MAX_SNAPSHOT_ITEMS],
            "console_errors": self.console_errors[:MAX_SNAPSHOT_ITEMS],
            "page_errors": self.page_errors[:MAX_SNAPSHOT_ITEMS],
            "scripts": self.scripts[:MAX_SNAPSHOT_ITEMS],
        }

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)
