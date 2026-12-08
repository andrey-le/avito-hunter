#!/usr/bin/env python3
"""Tests for the managed browser extension registry (BEXT-1/2)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import browser_diagnostics  # noqa: E402
import browser_extensions  # noqa: E402
import public_search_probe  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class MockExtension:
    def __init__(
        self,
        extension_id: str = "mock",
        version: str = "1.0",
        available: bool = True,
        compatible: bool = True,
        compatibility_error: Exception | None = None,
        initialize_error: Exception | None = None,
        diagnostics: dict | None = None,
    ):
        self.extension_id = extension_id
        self.version = version
        self.description = f"Mock {extension_id}"
        self.available = available
        self.compatible = compatible
        self.compatibility_error = compatibility_error
        self.initialize_error = initialize_error
        self._diagnostics = diagnostics or {}
        self.calls: list[str] = []

    def is_available(self) -> bool:
        return self.available

    def check_compatibility(self):
        if self.compatibility_error:
            raise self.compatibility_error
        return browser_extensions.CompatibilityResult(
            self.compatible,
            None if self.compatible else "platform mismatch",
        )

    def initialize(self, runtime) -> None:
        self.calls.append("initialize")
        if self.initialize_error:
            raise self.initialize_error

    def diagnostics(self) -> dict:
        return self._diagnostics


def runtime() -> browser_extensions.ExtensionRuntime:
    return browser_extensions.ExtensionRuntime(
        browser=None,
        context=None,
        page=None,
        logger=logging.getLogger("test_browser_extensions"),
    )


def main() -> int:
    # A — empty registry.
    registry = browser_extensions.build_registry_from_env({})
    diagnostics = registry.initialize(runtime())
    check("A: empty status", diagnostics["status"] == "empty", str(diagnostics))
    check("A: empty registry", diagnostics["registry"] == [], str(diagnostics))
    check("A: empty errors", diagnostics["errors"] == [], str(diagnostics))

    # B — one registered component.
    mock = MockExtension()
    registry = browser_extensions.BrowserExtensionRegistry(
        [mock], ["mock"]
    )
    diagnostics = registry.initialize(runtime())
    check("B: one status", diagnostics["status"] == "ok", str(diagnostics))
    check("B: one installed", diagnostics["installed"]["mock"] is True)
    check(
        "B: one initialized",
        diagnostics["initialization"]["mock"]["status"] == "ok",
        str(diagnostics["initialization"]),
    )
    check("B: one called", mock.calls == ["initialize"], str(mock.calls))

    # C — several components.
    first = MockExtension("first")
    second = MockExtension("second")
    registry = browser_extensions.BrowserExtensionRegistry(
        [first, second], ["first", "second"]
    )
    diagnostics = registry.initialize(runtime())
    check("C: several status", diagnostics["status"] == "ok", str(diagnostics))
    check(
        "C: several initialized",
        diagnostics["initialization"]["first"]["status"] == "ok"
        and diagnostics["initialization"]["second"]["status"] == "ok",
        str(diagnostics["initialization"]),
    )

    # D — component not installed.
    missing = MockExtension("missing", available=False)
    registry = browser_extensions.BrowserExtensionRegistry(
        [missing], ["missing"]
    )
    diagnostics = registry.initialize(runtime())
    check(
        "D: unavailable status",
        diagnostics["status"] == "partial",
        str(diagnostics),
    )
    check(
        "D: unavailable skipped",
        diagnostics["initialization"]["missing"]["stage"] == "unavailable",
        str(diagnostics["initialization"]),
    )
    check("D: unavailable not called", missing.calls == [], str(missing.calls))

    # E — incompatible component.
    incompatible = MockExtension("incompatible", compatible=False)
    registry = browser_extensions.BrowserExtensionRegistry(
        [incompatible], ["incompatible"]
    )
    diagnostics = registry.initialize(runtime())
    check(
        "E: incompatible status",
        diagnostics["status"] == "partial",
        str(diagnostics),
    )
    check(
        "E: incompatible skipped",
        diagnostics["initialization"]["incompatible"]["stage"]
        == "incompatible",
        str(diagnostics["initialization"]),
    )
    check(
        "E: compatibility recorded",
        diagnostics["compatibility"]["incompatible"]["compatible"] is False,
        str(diagnostics["compatibility"]),
    )

    # F — compatibility check error.
    broken_compat = MockExtension(
        "broken_compat",
        compatibility_error=RuntimeError("compatibility boom"),
    )
    registry = browser_extensions.BrowserExtensionRegistry(
        [broken_compat], ["broken_compat"]
    )
    diagnostics = registry.initialize(runtime())
    check(
        "F: compatibility error status",
        diagnostics["status"] == "error",
        str(diagnostics),
    )
    check(
        "F: compatibility error stage",
        diagnostics["errors"][0]["stage"] == "compatibility",
        str(diagnostics["errors"]),
    )

    # G — one initialization error does not block another.
    good = MockExtension("good")
    bad = MockExtension(
        "bad", initialize_error=RuntimeError("init boom")
    )
    registry = browser_extensions.BrowserExtensionRegistry(
        [good, bad], ["good", "bad"]
    )
    diagnostics = registry.initialize(runtime())
    good_bad_diag = diagnostics
    check(
        "G: partial status",
        diagnostics["status"] == "partial",
        str(diagnostics),
    )
    check(
        "G: good initialized",
        diagnostics["initialization"]["good"]["status"] == "ok",
        str(diagnostics["initialization"]),
    )
    check(
        "G: bad error",
        diagnostics["initialization"]["bad"]["status"] == "error"
        and diagnostics["initialization"]["bad"]["error_type"]
        == "RuntimeError",
        str(diagnostics["initialization"]),
    )
    check(
        "G: one error recorded",
        len(diagnostics["errors"]) == 1,
        str(diagnostics["errors"]),
    )

    # H — disabled component is not initialized.
    disabled = MockExtension("disabled")
    registry = browser_extensions.BrowserExtensionRegistry(
        [disabled], []
    )
    diagnostics = registry.initialize(runtime())
    check(
        "H: disabled status",
        diagnostics["status"] == "disabled",
        str(diagnostics),
    )
    check(
        "H: disabled skipped",
        diagnostics["initialization"]["disabled"]["stage"] == "disabled",
        str(diagnostics["initialization"]),
    )
    check("H: disabled not called", disabled.calls == [], str(disabled.calls))

    # I — repeated initialization is idempotent.
    repeat = MockExtension("repeat")
    registry = browser_extensions.BrowserExtensionRegistry(
        [repeat], ["repeat"]
    )
    first_diag = registry.initialize(runtime())
    second_diag = registry.initialize(runtime())
    check("I: one call", repeat.calls == ["initialize"], str(repeat.calls))
    check(
        "I: same diagnostics",
        first_diag == second_diag,
        str(second_diag),
    )

    # J — unknown configured component is recorded, not fatal.
    unknown = browser_extensions.build_registry_from_env(
        {"AVITO_BROWSER_EXTENSIONS": "unknown"}
    )
    unknown_diag = unknown.initialize(runtime())
    check(
        "J: unknown status",
        unknown_diag["status"] == "error",
        str(unknown_diag),
    )
    check(
        "J: unknown error",
        unknown_diag["errors"][0]["type"] == "unknown_extension",
        str(unknown_diag["errors"]),
    )

    # K — Super-Debug empty section.
    session = browser_diagnostics.SuperDebugSession(
        logging.getLogger("test_browser_extensions"),
        "run-empty",
        enabled=True,
    )
    payload = session.diagnostics_payload()
    check(
        "K: super-debug empty section",
        payload["browser_extensions"]["status"] == "empty",
        str(payload["browser_extensions"]),
    )

    # L — Super-Debug success and failure sections.
    session = browser_diagnostics.SuperDebugSession(
        logging.getLogger("test_browser_extensions"),
        "run-ext",
        enabled=True,
    )
    session.set_browser_extensions(good_bad_diag)
    payload = session.diagnostics_payload()
    check(
        "L: super-debug extension section",
        payload["browser_extensions"]["status"] == "partial"
        and payload["browser_extensions"]["initialization"]["good"]["status"]
        == "ok",
        str(payload["browser_extensions"]),
    )

    # M — secrets are redacted from diagnostics.
    secret_mock = MockExtension(
        "secret",
        diagnostics={
            "token": "123456:abcdefghijklmnopqrstuvwxyz",
            "password": "super-secret",
            "proxy": "http://user:pass@proxy.example.com:8080",
            "nested": {"api_key": "sk-abcdefghijklmnop"},
            "safe": "ok",
        },
    )
    secret_error = MockExtension(
        "secret_error",
        initialize_error=RuntimeError(
            "token=123456:abcdefghijklmnopqrstuvwxyz"
        ),
    )
    registry = browser_extensions.BrowserExtensionRegistry(
        [secret_mock, secret_error], ["secret", "secret_error"]
    )
    secret_diag = registry.initialize(runtime())
    serialized = str(secret_diag)
    check(
        "M: token redacted",
        "123456:abcdefghijklmnopqrstuvwxyz" not in serialized,
        serialized,
    )
    check(
        "M: password redacted",
        "super-secret" not in serialized,
        serialized,
    )
    check(
        "M: proxy credentials redacted",
        "user:pass@" not in serialized,
        serialized,
    )
    check(
        "M: api key redacted",
        "sk-abcdefghijklmnop" not in serialized,
        serialized,
    )
    check(
        "M: safe value kept",
        secret_diag["details"]["secret"]["safe"] == "ok",
        str(secret_diag["details"]),
    )

    # N — collector defaults are unchanged without extensions.
    launch = public_search_probe.browser_launch_kwargs(
        True, None, extra_args=[]
    )
    context = public_search_probe.browser_context_kwargs()
    check(
        "N: launch defaults",
        launch == {"headless": True},
        str(launch),
    )
    check(
        "N: context defaults",
        context == {"viewport": {"width": 1440, "height": 900}},
        str(context),
    )
    check(
        "N: empty env registry",
        browser_extensions.build_registry_from_env({}).diagnostics()["status"]
        == "empty",
    )

    # O — manager-enabled IDs override the environment.
    managed = MockExtension("managed")
    registry = browser_extensions.build_registry_from_env(
        {},
        extensions=[managed],
        enabled_ids=["managed"],
    )
    diagnostics = registry.initialize(runtime())
    check(
        "O: enabled_ids override",
        diagnostics["status"] == "ok"
        and diagnostics["enabled"] == ["managed"]
        and managed.calls == ["initialize"],
        str(diagnostics),
    )
    registry = browser_extensions.build_registry_from_env(
        {"AVITO_BROWSER_EXTENSIONS": "managed"},
        extensions=[managed],
        enabled_ids=[],
    )
    check(
        "O: empty enabled_ids disables",
        registry.diagnostics()["enabled"] == [],
        str(registry.diagnostics()),
    )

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
