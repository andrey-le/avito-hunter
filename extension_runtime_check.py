#!/usr/bin/env python3
"""Isolated runtime compatibility check for installed browser extensions.

The check launches a headless Chromium on a local HTML fixture, initializes
the component with real Browser/Context/Page objects, verifies the Playwright
API surface and the Chromium constraint, and always closes the browser.  It
never touches Avito, proxies or the collector's browser settings.
"""

from __future__ import annotations

import importlib.metadata
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import browser_extensions

FIXTURE = Path(__file__).with_name("extension_fixture.html")
FIXTURE_TITLE = "BEXT-4.1 Compatibility Fixture"


def _playwright_version() -> str:
    try:
        return importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _ensure_writable_temp() -> None:
    """Playwright needs a writable temp dir; fall back to ``.tmp``."""
    candidate = (
        os.environ.get("TEMP")
        or os.environ.get("TMP")
        or tempfile.gettempdir()
    )
    try:
        probe = Path(candidate) / f".bext-write-{os.getpid()}"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return
    except OSError:
        pass
    fallback = Path(__file__).resolve().parent / ".tmp"
    fallback.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(fallback)
    os.environ["TMP"] = str(fallback)
    os.environ["TMPDIR"] = str(fallback)


def run_runtime_check(
    extension: Any,
    manifest: dict[str, Any],
    constraint_check: Callable[[str, str | None], bool] | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Return a structured compatibility report for one installed component."""
    started = time.monotonic()
    result: dict[str, Any] = {
        "compatible": False,
        "reasons": [],
        "api": {},
        "chromium": None,
        "playwright": _playwright_version(),
        "initialized": False,
        "diagnostics": None,
        "duration_ms": 0,
    }
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - import guard
        result["reasons"].append(f"playwright import failed: {exc}")
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result
    _ensure_writable_temp()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                result["chromium"] = browser.version
                context = browser.new_context()
                try:
                    page = context.new_page()
                    page.goto(FIXTURE.as_uri())
                    api = {
                        "browser.version": bool(
                            getattr(browser, "version", None)
                        ),
                        "browser.new_context": callable(
                            getattr(browser, "new_context", None)
                        ),
                        "context.new_page": callable(
                            getattr(context, "new_page", None)
                        ),
                        "page.goto": callable(getattr(page, "goto", None)),
                        "page.evaluate": callable(
                            getattr(page, "evaluate", None)
                        ),
                        "page.locator": callable(
                            getattr(page, "locator", None)
                        ),
                        "page.title": callable(getattr(page, "title", None)),
                    }
                    result["api"] = api
                    missing = [
                        name for name, available in api.items() if not available
                    ]
                    if missing:
                        result["reasons"].append(
                            "missing API: " + ", ".join(missing)
                        )
                    runtime = browser_extensions.ExtensionRuntime(
                        browser=browser,
                        context=context,
                        page=page,
                        logger=logger
                        or logging.getLogger("avito_extensions"),
                    )
                    extension.initialize(runtime)
                    result["initialized"] = True
                    try:
                        result["diagnostics"] = browser_extensions.sanitize(
                            extension.diagnostics()
                        )
                    except Exception as exc:
                        result["reasons"].append(
                            f"diagnostics failed: {exc}"
                        )
                    if page.title() != FIXTURE_TITLE:
                        result["reasons"].append(
                            "fixture page title changed"
                        )
                    shutdown = getattr(extension, "shutdown", None)
                    if callable(shutdown):
                        try:
                            shutdown()
                        except Exception as exc:
                            result["reasons"].append(
                                f"shutdown failed: {exc}"
                            )
                    constraint = manifest.get("chromium")
                    if constraint and constraint_check is not None:
                        if not constraint_check(
                            str(browser.version), constraint
                        ):
                            result["reasons"].append(
                                f"chromium {browser.version} does not "
                                f"satisfy {constraint}"
                            )
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as exc:
        result["reasons"].append(f"runtime check failed: {exc}")
    result["compatible"] = not result["reasons"]
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    return result
