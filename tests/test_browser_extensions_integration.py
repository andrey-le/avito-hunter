#!/usr/bin/env python3
"""Integration tests for Browser Extensions with a real Playwright page."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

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
import browser_diagnostics  # noqa: E402
import browser_extensions  # noqa: E402
import public_search_probe  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

PAGE = ROOT / "tests" / "fixtures" / "browser_extension_page.html"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class LocalPageProbeExtension:
    """Test-only component: reads a local page, never changes navigation."""

    extension_id = "test.local_page_probe"
    version = "1.0.0"
    description = "BEXT-3 local page probe"

    def __init__(
        self,
        extension_id: str | None = None,
        available: bool = True,
        compatible: bool = True,
        compatibility_error: Exception | None = None,
        initialize_error: Exception | None = None,
        fail_operation: bool = False,
        fail_diagnostics: bool = False,
        include_secret: bool = False,
    ):
        if extension_id:
            self.extension_id = extension_id
        self.available = available
        self.compatible = compatible
        self.compatibility_error = compatibility_error
        self.initialize_error = initialize_error
        self.fail_operation = fail_operation
        self.fail_diagnostics = fail_diagnostics
        self.include_secret = include_secret
        self.calls = 0
        self.result: dict | None = None

    def is_available(self) -> bool:
        return self.available

    def check_compatibility(self):
        if self.compatibility_error:
            raise self.compatibility_error
        return browser_extensions.CompatibilityResult(
            self.compatible,
            None if self.compatible else "test platform mismatch",
        )

    def initialize(self, runtime) -> None:
        self.calls += 1
        if self.initialize_error:
            raise self.initialize_error
        if runtime.browser is None or runtime.context is None or runtime.page is None:
            raise RuntimeError("runtime objects are missing")
        title = runtime.page.title()
        data = runtime.page.evaluate(
            """() => ({
              heading: document.querySelector('#heading')?.textContent || '',
              marker: window.__BEXT_MARKER__ || '',
            })"""
        )
        items = runtime.page.locator("#item").count()
        self.result = {
            "title": title,
            "heading": data.get("heading"),
            "marker": data.get("marker"),
            "items": items,
        }
        if self.fail_operation:
            raise RuntimeError("safe operation failed")

    def diagnostics(self) -> dict:
        if self.fail_diagnostics:
            raise RuntimeError("diagnostics failed")
        payload = {"operation": self.result, "calls": self.calls}
        if self.include_secret:
            payload["token"] = "123456:abcdefghijklmnopqrstuvwxyz"
            payload["password"] = "super-secret"
        return payload


def runtime(browser, context, page):
    return browser_extensions.ExtensionRuntime(
        browser=browser,
        context=context,
        page=page,
        logger=logging.getLogger("test_browser_extensions_integration"),
    )


def main() -> int:
    # Playwright creates its artifact directory in %TEMP%; on some Windows
    # setups that directory is not writable for the Python process.
    public_search_probe.ensure_writable_temp_dir()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()
        page.goto(PAGE.as_uri())
        rt = runtime(browser, context, page)
        try:
            # A — no component.
            registry = browser_extensions.BrowserExtensionRegistry([], [])
            diagnostics = registry.initialize(rt)
            check(
                "A: empty registry",
                diagnostics["status"] == "empty",
                str(diagnostics),
            )
            check("A: page still works", page.title() == "BEXT-3 Local Page")

            # B — installed but disabled.
            disabled = LocalPageProbeExtension()
            registry = browser_extensions.BrowserExtensionRegistry(
                [disabled], []
            )
            diagnostics = registry.initialize(rt)
            check(
                "B: disabled status",
                diagnostics["status"] == "disabled",
                str(diagnostics),
            )
            check("B: disabled not called", disabled.calls == 0)
            check("B: page still works", page.title() == "BEXT-3 Local Page")

            # C — enabled component performs a safe local operation.
            enabled = LocalPageProbeExtension(include_secret=True)
            registry = browser_extensions.BrowserExtensionRegistry(
                [enabled], [enabled.extension_id]
            )
            diagnostics = registry.initialize(rt)
            enabled_diag = diagnostics
            check(
                "C: enabled status",
                diagnostics["status"] == "ok",
                str(diagnostics),
            )
            check("C: one call", enabled.calls == 1, str(enabled.calls))
            operation = diagnostics["details"][enabled.extension_id][
                "operation"
            ]
            check(
                "C: title read",
                operation["title"] == "BEXT-3 Local Page",
                str(operation),
            )
            check(
                "C: heading read",
                operation["heading"] == "Browser Extensions",
                str(operation),
            )
            check(
                "C: JS marker read",
                operation["marker"] == "local-page-ok",
                str(operation),
            )
            check("C: DOM count", operation["items"] == 2, str(operation))
            check("C: page still works", page.title() == "BEXT-3 Local Page")

            # D — incompatible component.
            incompatible = LocalPageProbeExtension(compatible=False)
            registry = browser_extensions.BrowserExtensionRegistry(
                [incompatible], [incompatible.extension_id]
            )
            diagnostics = registry.initialize(rt)
            check(
                "D: incompatible status",
                diagnostics["status"] == "partial",
                str(diagnostics),
            )
            check(
                "D: incompatible stage",
                diagnostics["initialization"][incompatible.extension_id][
                    "stage"
                ]
                == "incompatible",
                str(diagnostics["initialization"]),
            )
            check("D: incompatible not called", incompatible.calls == 0)

            # E — initialization error.
            broken = LocalPageProbeExtension(
                initialize_error=RuntimeError("init boom")
            )
            registry = browser_extensions.BrowserExtensionRegistry(
                [broken], [broken.extension_id]
            )
            diagnostics = registry.initialize(rt)
            check(
                "E: init error status",
                diagnostics["status"] == "error",
                str(diagnostics),
            )
            check(
                "E: init error stage",
                diagnostics["errors"][0]["stage"] == "initialize",
                str(diagnostics["errors"]),
            )
            check("E: page still works", page.title() == "BEXT-3 Local Page")

            # F — safe operation error.
            operation_error = LocalPageProbeExtension(fail_operation=True)
            registry = browser_extensions.BrowserExtensionRegistry(
                [operation_error], [operation_error.extension_id]
            )
            diagnostics = registry.initialize(rt)
            check(
                "F: operation error status",
                diagnostics["status"] == "error",
                str(diagnostics),
            )
            check(
                "F: operation error stage",
                diagnostics["errors"][0]["stage"] == "initialize",
                str(diagnostics["errors"]),
            )
            check("F: page still works", page.title() == "BEXT-3 Local Page")

            # G — repeated initialization.
            repeat = LocalPageProbeExtension()
            registry = browser_extensions.BrowserExtensionRegistry(
                [repeat], [repeat.extension_id]
            )
            first = registry.initialize(rt)
            second = registry.initialize(rt)
            check("G: one call", repeat.calls == 1, str(repeat.calls))
            check("G: same diagnostics", first == second, str(second))

            # H — one component fails, another succeeds.
            good = LocalPageProbeExtension("good")
            bad = LocalPageProbeExtension(
                "bad", initialize_error=RuntimeError("bad init")
            )
            registry = browser_extensions.BrowserExtensionRegistry(
                [good, bad], ["good", "bad"]
            )
            diagnostics = registry.initialize(rt)
            check(
                "H: partial status",
                diagnostics["status"] == "partial",
                str(diagnostics),
            )
            check(
                "H: good initialized",
                diagnostics["initialization"]["good"]["status"] == "ok",
                str(diagnostics["initialization"]),
            )
            check(
                "H: bad failed",
                diagnostics["initialization"]["bad"]["status"] == "error",
                str(diagnostics["initialization"]),
            )
            check(
                "H: good operation",
                diagnostics["details"]["good"]["operation"]["items"] == 2,
                str(diagnostics["details"]),
            )

            # I — diagnostics method error.
            diagnostics_error = LocalPageProbeExtension(
                fail_diagnostics=True
            )
            registry = browser_extensions.BrowserExtensionRegistry(
                [diagnostics_error], [diagnostics_error.extension_id]
            )
            diagnostics = registry.initialize(rt)
            check(
                "I: diagnostics error status",
                diagnostics["status"] == "ok",
                str(diagnostics),
            )
            check(
                "I: diagnostics error recorded",
                "error"
                in diagnostics["details"][diagnostics_error.extension_id],
                str(diagnostics["details"]),
            )

            # J — Super-Debug JSON with a real component.
            session = browser_diagnostics.SuperDebugSession(
                logging.getLogger("test_browser_extensions_integration"),
                "bext-integration",
                enabled=True,
            )
            session.set_browser_extensions(enabled_diag)
            payload = session.diagnostics_payload()
            serialized = json.dumps(payload, ensure_ascii=False)
            section = payload["browser_extensions"]
            check(
                "J: JSON serializable",
                isinstance(serialized, str) and len(serialized) > 0,
            )
            check(
                "J: component id",
                section["registry"][0]["extension_id"]
                == enabled.extension_id,
                str(section["registry"]),
            )
            check(
                "J: component version",
                section["registry"][0]["version"] == "1.0.0",
                str(section["registry"]),
            )
            check(
                "J: compatibility",
                section["compatibility"][enabled.extension_id][
                    "compatible"
                ]
                is True,
                str(section["compatibility"]),
            )
            check(
                "J: initialization",
                section["initialization"][enabled.extension_id]["status"]
                == "ok",
                str(section["initialization"]),
            )
            check(
                "J: operation result",
                section["details"][enabled.extension_id]["operation"][
                    "items"
                ]
                == 2,
                str(section["details"]),
            )
            check(
                "J: no secrets",
                "123456:abcdefghijklmnopqrstuvwxyz" not in serialized
                and "super-secret" not in serialized,
                serialized,
            )

            # K — disabled component and collector without extensions.
            disabled = LocalPageProbeExtension()
            registry = browser_extensions.BrowserExtensionRegistry(
                [disabled], []
            )
            diagnostics = registry.initialize(rt)
            check(
                "K: disabled status",
                diagnostics["status"] == "disabled",
                str(diagnostics),
            )
            check("K: disabled not called", disabled.calls == 0)
            launch = public_search_probe.browser_launch_kwargs(
                True, None, extra_args=[]
            )
            context_kwargs = public_search_probe.browser_context_kwargs()
            check(
                "K: launch unchanged",
                launch == {"headless": True},
                str(launch),
            )
            check(
                "K: context unchanged",
                context_kwargs
                == {"viewport": {"width": 1440, "height": 900}},
                str(context_kwargs),
            )

            tmp = temp_dir("bext_collector_")
            db_path = tmp / "collector.db"
            results_dir = tmp / "results"
            diagnostics_dir = tmp / "diagnostics"
            env = os.environ.copy()
            env.pop("AVITO_BROWSER_EXTENSIONS", None)
            env["TEMP"] = str(tmp)
            env["TMP"] = str(tmp)
            command = [
                sys.executable,
                str(ROOT / "public_search_probe.py"),
                PAGE.as_uri(),
                "--db-path",
                str(db_path),
                "--results-dir",
                str(results_dir),
                "--diagnostics-dir",
                str(diagnostics_dir),
                "--max-pages",
                "1",
                "--timeout-ms",
                "5000",
                "--wait-ms",
                "100",
                "--super-debug",
            ]
            completed = subprocess.run(
                command,
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            check(
                "K: collector exit code",
                completed.returncode == 5,
                f"{completed.returncode}: {completed.stderr[-300:]}",
            )
            files = list(diagnostics_dir.glob("super_debug_*.json"))
            check("K: collector diagnostics file", len(files) == 1, str(files))
            if files:
                data = json.loads(files[0].read_text(encoding="utf-8"))
                section = data.get("browser_extensions") or {}
                check(
                    "K: collector empty extensions",
                    section.get("status") == "empty"
                    and section.get("registry") == [],
                    str(section),
                )

            # L — a corrupted installed extension must not stop the collector.
            tmp = temp_dir("bext_collector_bad_")
            db_path = tmp / "collector.db"
            results_dir = tmp / "results"
            diagnostics_dir = tmp / "diagnostics"
            conn = avito_db.connect(db_path)
            try:
                avito_db.init_db(conn)
                ext_dir = (
                    tmp
                    / "extensions"
                    / "installed"
                    / "broken.extension"
                    / "1.0.0"
                )
                ext_dir.mkdir(parents=True)
                (ext_dir / "extension.py").write_text(
                    "EXTENSION = None\n", encoding="utf-8"
                )
                manifest = {
                    "extension_id": "broken.extension",
                    "version": "1.0.0",
                    "entrypoint": "extension.py",
                    "signature": "AAAA",
                }
                avito_db.upsert_browser_extension_installation(
                    conn,
                    "broken.extension",
                    "1.0.0",
                    str(ext_dir),
                    json.dumps(manifest),
                    signature_status="verified",
                    active=True,
                    enabled=True,
                    files_json=json.dumps({"extension.py": "0" * 64}),
                )
            finally:
                conn.close()
            env = os.environ.copy()
            env.pop("AVITO_BROWSER_EXTENSIONS", None)
            env["TEMP"] = str(tmp)
            env["TMP"] = str(tmp)
            command = [
                sys.executable,
                str(ROOT / "public_search_probe.py"),
                PAGE.as_uri(),
                "--db-path",
                str(db_path),
                "--results-dir",
                str(results_dir),
                "--diagnostics-dir",
                str(diagnostics_dir),
                "--max-pages",
                "1",
                "--timeout-ms",
                "5000",
                "--wait-ms",
                "100",
                "--super-debug",
            ]
            completed = subprocess.run(
                command,
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            check(
                "L: collector exit code",
                completed.returncode == 5,
                f"{completed.returncode}: {completed.stderr[-300:]}",
            )
            files = list(diagnostics_dir.glob("super_debug_*.json"))
            check("L: diagnostics file", len(files) == 1, str(files))
            if files:
                data = json.loads(files[0].read_text(encoding="utf-8"))
                section = data.get("browser_extensions") or {}
                check(
                    "L: load error recorded",
                    bool(section.get("load_errors")),
                    str(section),
                )
                check(
                    "L: status partial",
                    section.get("status") in ("partial", "error"),
                    str(section),
                )
        finally:
            context.close()
            browser.close()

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
