#!/usr/bin/env python3
"""Managed browser extensions for the Playwright collector (BEXT-1/2).

The registry is deliberately small and typed.  It does not import arbitrary
Python modules from configuration: components are registered in code, and the
environment only selects which registered IDs are enabled.

No extension is enabled by default.  An empty registry is equivalent to the
previous collector behaviour.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import time
from dataclasses import dataclass
from importlib import metadata
from typing import Any, Iterable, Protocol, runtime_checkable

import proxy_manager

ENV_ENABLED = "AVITO_BROWSER_EXTENSIONS"

_SENSITIVE_KEY = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|cookie|"
    r"credential|proxy)",
    re.IGNORECASE,
)
_TELEGRAM_TOKEN = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")
_API_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|token|secret|api[_-]?key)\s*[=:]\s*\S+"
)


def _playwright_version() -> str:
    try:
        return metadata.version("playwright")
    except metadata.PackageNotFoundError:
        return "unknown"


def safe_text(value: Any, limit: int = 300) -> str:
    """Return a bounded string without obvious credentials."""
    text = str(value or "")
    text = proxy_manager.sanitize_proxy_text(text)
    text = _TELEGRAM_TOKEN.sub("***", text)
    text = _API_KEY.sub("***", text)
    text = _ASSIGNMENT.sub(r"\1=***", text)
    return text[:limit]


def sanitize(value: Any, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and values for diagnostics."""
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:100]:
            name = str(key)
            if _SENSITIVE_KEY.search(name):
                result[name] = "***"
            else:
                result[name] = sanitize(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [sanitize(item, depth + 1) for item in list(value)[:50]]
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return safe_text(value)


@dataclass(frozen=True)
class ExtensionInfo:
    extension_id: str
    version: str
    description: str = ""


@dataclass
class ExtensionRuntime:
    """Explicit lifecycle handle passed to an extension.

    The runtime exposes the already-created Browser, BrowserContext and Page.
    It deliberately does not expose launch/context kwargs, so an extension
    cannot silently change the collector's browser parameters.
    """

    browser: Any
    context: Any
    page: Any
    logger: logging.Logger


@dataclass
class CompatibilityResult:
    compatible: bool
    reason: str | None = None


@runtime_checkable
class BrowserExtension(Protocol):
    extension_id: str
    version: str

    def is_available(self) -> bool:
        ...

    def check_compatibility(self) -> CompatibilityResult | bool:
        ...

    def initialize(self, runtime: ExtensionRuntime) -> None:
        ...

    def diagnostics(self) -> dict[str, Any]:
        ...


def empty_diagnostics() -> dict[str, Any]:
    """Return the stable empty section used when no extensions are registered."""
    return {
        "status": "empty",
        "registry": [],
        "installed": {},
        "enabled": [],
        "initialization": {},
        "compatibility": {},
        "errors": [],
        "versions": {},
    }


def error_diagnostics(exc: BaseException) -> dict[str, Any]:
    payload = empty_diagnostics()
    payload["status"] = "error"
    payload["errors"] = [
        {
            "extension_id": None,
            "stage": "registry",
            "type": type(exc).__name__,
            "message": safe_text(exc),
        }
    ]
    return payload


def _normalize_compatibility(value: Any) -> CompatibilityResult:
    if isinstance(value, CompatibilityResult):
        return value
    if isinstance(value, bool):
        return CompatibilityResult(value)
    if isinstance(value, dict):
        return CompatibilityResult(
            bool(value.get("compatible")),
            safe_text(value.get("reason")) if value.get("reason") else None,
        )
    return CompatibilityResult(bool(value))


class BrowserExtensionRegistry:
    """Small typed registry with isolated per-extension failures."""

    def __init__(
        self,
        extensions: Iterable[BrowserExtension] = (),
        enabled_ids: Iterable[str] = (),
    ) -> None:
        self._extensions: dict[str, BrowserExtension] = {}
        self._enabled: set[str] = set()
        self._initialized: set[str] = set()
        self._records: dict[str, dict[str, Any]] = {}
        self._errors: list[dict[str, Any]] = []
        self._started = False
        for extension in extensions:
            self.register(extension)
        self.set_enabled(enabled_ids)

    def register(self, extension: BrowserExtension) -> None:
        extension_id = str(
            getattr(extension, "extension_id", "") or ""
        ).strip()
        if not extension_id:
            raise ValueError("extension_id must not be empty")
        if extension_id in self._extensions:
            raise ValueError(f"duplicate extension_id: {extension_id}")
        self._extensions[extension_id] = extension
        self._records[extension_id] = {
            "extension_id": extension_id,
            "version": safe_text(getattr(extension, "version", "unknown")),
            "description": safe_text(
                getattr(extension, "description", "") or ""
            ),
            "available": None,
            "enabled": False,
            "compatibility": None,
            "initialization": {
                "status": "not_started",
                "stage": "registered",
                "duration_ms": 0,
            },
            "details": {},
        }

    def set_enabled(self, enabled_ids: Iterable[str]) -> None:
        self._enabled = {
            str(item).strip()
            for item in enabled_ids
            if str(item).strip()
        }
        for unknown in sorted(self._enabled - set(self._extensions)):
            self._errors.append(
                {
                    "extension_id": unknown,
                    "stage": "configuration",
                    "type": "unknown_extension",
                    "message": "Компонент не зарегистрирован в приложении.",
                }
            )

    def initialize(self, runtime: ExtensionRuntime) -> dict[str, Any]:
        """Initialize enabled extensions once; never raises per component."""
        if self._started:
            return self.diagnostics()
        self._started = True
        for extension_id, extension in self._extensions.items():
            record = self._records[extension_id]
            record["enabled"] = extension_id in self._enabled
            started = time.monotonic()
            try:
                available = bool(extension.is_available())
            except Exception as exc:
                record["available"] = False
                self._record_error(
                    extension_id, "availability", exc, record, started
                )
                continue
            record["available"] = available
            if not record["enabled"]:
                record["initialization"] = {
                    "status": "skipped",
                    "stage": "disabled",
                    "duration_ms": int(
                        (time.monotonic() - started) * 1000
                    ),
                }
                continue
            if not available:
                record["initialization"] = {
                    "status": "skipped",
                    "stage": "unavailable",
                    "duration_ms": int(
                        (time.monotonic() - started) * 1000
                    ),
                }
                continue
            try:
                compatibility = _normalize_compatibility(
                    extension.check_compatibility()
                )
            except Exception as exc:
                record["compatibility"] = {
                    "compatible": False,
                    "reason": "compatibility check failed",
                }
                self._record_error(
                    extension_id, "compatibility", exc, record, started
                )
                continue
            record["compatibility"] = {
                "compatible": compatibility.compatible,
                "reason": compatibility.reason,
            }
            if not compatibility.compatible:
                record["initialization"] = {
                    "status": "skipped",
                    "stage": "incompatible",
                    "duration_ms": int(
                        (time.monotonic() - started) * 1000
                    ),
                }
                continue
            try:
                extension.initialize(runtime)
            except Exception as exc:
                self._record_error(
                    extension_id, "initialize", exc, record, started
                )
                continue
            record["initialization"] = {
                "status": "ok",
                "stage": "initialized",
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
            self._initialized.add(extension_id)
            try:
                record["details"] = sanitize(extension.diagnostics())
            except Exception as exc:
                record["details"] = {
                    "error": safe_text(exc),
                }
        return self.diagnostics()

    def _record_error(
        self,
        extension_id: str,
        stage: str,
        exc: BaseException,
        record: dict[str, Any],
        started: float,
    ) -> None:
        message = safe_text(exc)
        record["initialization"] = {
            "status": "error",
            "stage": stage,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error_type": type(exc).__name__,
            "error": message,
        }
        self._errors.append(
            {
                "extension_id": extension_id,
                "stage": stage,
                "type": type(exc).__name__,
                "message": message,
            }
        )

    def diagnostics(self) -> dict[str, Any]:
        if not self._extensions:
            payload = empty_diagnostics()
            payload["errors"] = list(self._errors)
            if self._errors:
                payload["status"] = "error"
            return payload
        enabled_records = [
            record
            for record in self._records.values()
            if record["enabled"]
        ]
        if not enabled_records:
            status = "disabled"
        elif self._errors:
            status = "partial" if self._initialized else "error"
        elif any(
            record["initialization"]["status"] == "skipped"
            for record in enabled_records
        ):
            status = "partial"
        else:
            status = "ok"
        versions = {
            extension_id: {
                "version": record["version"],
                "python": platform.python_version(),
                "playwright": _playwright_version(),
            }
            for extension_id, record in self._records.items()
        }
        return {
            "status": status,
            "registry": [
                {
                    "extension_id": record["extension_id"],
                    "version": record["version"],
                    "description": record["description"],
                }
                for record in self._records.values()
            ],
            "installed": {
                extension_id: record["available"]
                for extension_id, record in self._records.items()
            },
            "enabled": sorted(self._enabled),
            "initialization": {
                extension_id: record["initialization"]
                for extension_id, record in self._records.items()
            },
            "compatibility": {
                extension_id: record["compatibility"]
                for extension_id, record in self._records.items()
            },
            "errors": list(self._errors),
            "versions": versions,
            "details": {
                extension_id: record["details"]
                for extension_id, record in self._records.items()
                if record["details"]
            },
        }


def default_extensions() -> list[BrowserExtension]:
    """Return built-in components.

    BEXT-1/2 intentionally ships no third-party component.  Future components
    are added here explicitly; configuration cannot import arbitrary code.
    """
    return []


def build_registry_from_env(
    env: dict[str, str] | None = None,
    extensions: Iterable[BrowserExtension] | None = None,
    enabled_ids: Iterable[str] | None = None,
) -> BrowserExtensionRegistry:
    """Build the registry from ``AVITO_BROWSER_EXTENSIONS``.

    The variable is a comma-separated list of registered IDs.  Empty or absent
    means "all extensions disabled", which is the default.

    ``enabled_ids`` overrides the environment.  The collector passes the IDs
    of extensions enabled in SQLite, so the manager (BEXT-4) is the source of
    truth for installed components; the environment stays useful for
    code-registered components.
    """
    if enabled_ids is not None:
        enabled = [
            str(item).strip()
            for item in enabled_ids
            if str(item).strip()
        ]
    else:
        source = os.environ if env is None else env
        raw = str(source.get(ENV_ENABLED, "") or "")
        enabled = [item.strip() for item in raw.split(",") if item.strip()]
    return BrowserExtensionRegistry(
        extensions if extensions is not None else default_extensions(),
        enabled,
    )
