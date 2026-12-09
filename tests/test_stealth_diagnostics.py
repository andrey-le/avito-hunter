# -*- coding: utf-8 -*-
"""Tests for Super-Debug 2: Playwright Stealth diagnostics.

Standalone script (not pytest), like the rest of the project's tests.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_diagnostics  # noqa: E402
import stealth_diagnostics  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details if not condition else "")


def make_probe(enabled: bool = True) -> stealth_diagnostics.StealthProbe:
    logger = logging.getLogger("stealth_test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return stealth_diagnostics.StealthProbe(logger, enabled=enabled)


def make_session() -> browser_diagnostics.SuperDebugSession:
    logger = logging.getLogger("stealth_session_test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return browser_diagnostics.SuperDebugSession(
        logger, "run-stealth", 1, "stealth search", "manual"
    )


# ----------------------------------------------------------------------
# A — package detection
# ----------------------------------------------------------------------
def test_a_package() -> None:
    probe = make_probe()
    info = probe.detect()
    check("A: available", info["available"] is True, str(info.get("error")))
    check("A: version", bool(info["package_version"]), str(info["package_version"]))
    check("A: module path", bool(info["module_path"]), str(info["module_path"]))
    check("A: package path", bool(info["package_path"]), str(info["package_path"]))
    check("A: package hash", bool(info["package_hash"]), str(info["package_hash"]))
    check("A: package files", len(info["package_files"]) > 0, str(len(info["package_files"])))
    check("A: python version", bool(info["python_version"]))
    check("A: python executable", bool(info["python_executable"]))


# ----------------------------------------------------------------------
# B — installed but disabled
# ----------------------------------------------------------------------
def test_b_disabled() -> None:
    probe = make_probe(enabled=False)
    probe.detect()
    payload = probe.build()
    check("B: enabled false", payload["enabled"] is False)
    check(
        "B: status disabled",
        payload["initialization_status"] == "disabled",
        payload["initialization_status"],
    )
    check("B: components empty", payload["components"] == [])
    check("B: json valid", isinstance(json.dumps(payload), str))


# ----------------------------------------------------------------------
# C — not installed
# ----------------------------------------------------------------------
def test_c_not_installed() -> None:
    probe = make_probe()
    with patch.object(
        stealth_diagnostics.importlib,
        "import_module",
        side_effect=ImportError("no module"),
    ):
        info = probe.detect()
    payload = probe.build()
    check("C: available false", info["available"] is False)
    check("C: error recorded", bool(info["error"]), str(info.get("error")))
    check(
        "C: status not_installed",
        payload["initialization_status"] == "not_installed",
        payload["initialization_status"],
    )
    check("C: section present", "components" in payload and "errors" in payload)


# ----------------------------------------------------------------------
# D — components from the installed API
# ----------------------------------------------------------------------
def test_d_components() -> None:
    from playwright_stealth import Stealth

    probe = make_probe()
    probe.detect()
    probe.attach(Stealth())
    payload = probe.build()
    names = {item["name"] for item in payload["components"]}
    check("D: components found", len(names) >= 20, str(len(names)))
    check("D: webdriver flag", "navigator_webdriver" in names)
    check("D: platform override", "navigator_platform_override" in names)
    check("D: scripts listed", len(payload["scripts"]) >= 15, str(len(payload["scripts"])))
    check("D: payload hash", bool(payload["payload"]["sha256"]))
    check(
        "D: status partial",
        payload["initialization_status"] == "partially_initialized",
        payload["initialization_status"],
    )

    webdriver = next(i for i in payload["components"] if i["name"] == "navigator_webdriver")
    check("D: webdriver enabled", webdriver["enabled"] is True)
    check("D: webdriver applied", webdriver["applied"] is True)
    check("D: webdriver via init script", "init_script" in webdriver["applied_via"])

    runtime = next(i for i in payload["components"] if i["name"] == "chrome_runtime")
    check("D: chrome_runtime disabled", runtime["enabled"] is False)
    check("D: chrome_runtime status", runtime["initialization_status"] == "disabled")

    # The installed 2.0.3 accepts the flag but never yields its script.
    concurrency = next(
        i for i in payload["components"] if i["name"] == "navigator_hardware_concurrency"
    )
    check("D: concurrency enabled", concurrency["enabled"] is True)
    check(
        "D: concurrency not applied",
        concurrency["initialization_status"] == "not_applied",
        concurrency["initialization_status"],
    )


# ----------------------------------------------------------------------
# E — non-standard constructor parameters
# ----------------------------------------------------------------------
def test_e_custom_params() -> None:
    from playwright_stealth import Stealth

    kwargs = {
        "navigator_platform_override": "Linux x86_64",
        "navigator_languages_override": ("de-DE", "de"),
        "chrome_runtime": True,
    }
    probe = make_probe()
    probe.detect()
    probe.attach(Stealth(**kwargs), constructor_kwargs=kwargs)
    payload = probe.build()
    platform = next(
        i for i in payload["components"] if i["name"] == "navigator_platform_override"
    )
    check("E: custom value", platform["parameters"]["value"] == "Linux x86_64")
    check(
        "E: source constructor",
        platform["parameter_sources"]["value"] == "constructor_argument",
        platform["parameter_sources"]["value"],
    )
    languages = next(
        i for i in payload["components"] if i["name"] == "navigator_languages_override"
    )
    check("E: custom languages", languages["parameters"]["value"] == ["de-DE", "de"])
    runtime = next(i for i in payload["components"] if i["name"] == "chrome_runtime")
    check("E: runtime enabled", runtime["enabled"] is True)
    check("E: runtime applied", runtime["applied"] is True)


# ----------------------------------------------------------------------
# F — Stealth object creation failure
# ----------------------------------------------------------------------
def test_f_attach_failure() -> None:
    probe = make_probe()
    probe.detect()
    with patch.object(
        stealth_diagnostics.inspect,
        "signature",
        side_effect=RuntimeError("signature failed"),
    ):
        probe.attach(object())
    payload = probe.build()
    check("F: status failed", payload["initialization_status"] == "failed")
    check("F: error text", "signature failed" in (payload["initialization_error"] or ""))
    check("F: error recorded", any(e["stage"] == "stealth_attach" for e in payload["errors"]))


# ----------------------------------------------------------------------
# G — init script registration failure
# ----------------------------------------------------------------------
class _FailingApply:
    def __init__(self, chrome_app: bool = True) -> None:
        self.chrome_app = chrome_app

    def apply_stealth_sync(self, target):
        raise RuntimeError("add_init_script failed")


def test_g_apply_failure() -> None:
    probe = make_probe()
    probe.detect()
    fake = _FailingApply()
    probe.attach(fake)
    raised = False
    try:
        fake.apply_stealth_sync(object())
    except RuntimeError:
        raised = True
    check("G: error propagates", raised)
    check(
        "G: error recorded",
        any(e["stage"] == "apply_stealth" for e in probe.errors),
        str(probe.errors),
    )


# ----------------------------------------------------------------------
# H — init script execution failure (state collection)
# ----------------------------------------------------------------------
class _FailingPage:
    def evaluate(self, script):
        raise RuntimeError("evaluate failed")


def test_h_state_failure() -> None:
    probe = make_probe()
    probe.detect()
    record = probe.collect_state(_FailingPage(), "after_goto")
    check("H: status failed", record["status"] == "failed")
    check("H: error text", "evaluate failed" in (record.get("error") or ""))
    check("H: error recorded", any(e["stage"] == "state:after_goto" for e in probe.errors))
    verification = probe.verification()
    check("H: verification survives", isinstance(verification, dict))
    check("H: json valid", isinstance(json.dumps(verification), str))


# ----------------------------------------------------------------------
# I — no secrets in the payload
# ----------------------------------------------------------------------
def test_i_secrets() -> None:
    probe = make_probe()
    probe.detect()
    kwargs = {
        "proxy": {"server": "http://user:supersecret@proxy.local:8080"},
        "user_agent": "Mozilla/5.0 test",
        "extra_http_headers": {"sec-ch-ua": '"Chromium";v="159"'},
    }
    safe = probe._safe_context_kwargs(kwargs)
    blob = json.dumps(safe)
    check("I: proxy dropped", "proxy" not in safe)
    check("I: secret absent", "supersecret" not in blob, blob)
    check("I: user agent kept", safe.get("user_agent") == "Mozilla/5.0 test")
    check("I: sec-ch-ua kept", bool(safe.get("sec_ch_ua")))
    masked = stealth_diagnostics._sanitize_arg(
        "--proxy-server=http://user:supersecret@proxy.local:8080"
    )
    check("I: cli arg masked", "supersecret" not in masked, masked)
    check("I: cli arg keeps name", masked.startswith("--proxy-server="), masked)


# ----------------------------------------------------------------------
# J — session payload: new sections, old fields, broken probe
# ----------------------------------------------------------------------
def test_j_session_payload() -> None:
    session = make_session()
    payload = session.diagnostics_payload()
    check("J: stealth section", "stealth" in payload)
    check("J: verification section", "stealth_verification" in payload)
    check(
        "J: disabled without probe",
        payload["stealth"]["initialization_status"] == "disabled",
    )
    old_keys = {
        "run_id",
        "search_id",
        "search_name",
        "source",
        "environment",
        "browser_fingerprint",
        "summary",
        "navigation_summary",
        "navigation_history",
        "document_responses",
        "subframe_documents",
        "network_events",
        "page_state_timeline",
        "security_checks",
        "http_429_events",
        "websockets",
        "cdp",
        "collector",
        "snapshots",
        "failed_resources",
        "console_errors",
        "page_errors",
        "scripts",
    }
    missing = old_keys - set(payload)
    check("J: old fields kept", not missing, str(missing))
    check("J: json valid", isinstance(json.dumps(payload, ensure_ascii=False), str))

    class _BrokenProbe:
        def build(self):
            raise RuntimeError("build failed")

        def verification(self):
            raise RuntimeError("verification failed")

        def collect_state(self, page, stage):
            raise RuntimeError("state failed")

    session.set_stealth_probe(_BrokenProbe())
    payload = session.diagnostics_payload()
    check(
        "J: broken probe contained",
        payload["stealth"]["initialization_status"] == "failed",
        payload["stealth"]["initialization_status"],
    )
    check(
        "J: broken verification contained",
        payload["stealth_verification"]["status"] == "unknown",
    )
    check(
        "J: broken state contained",
        session.collect_stealth_state(object(), "after_goto") == {},
    )


# ----------------------------------------------------------------------
# K — platform independence
# ----------------------------------------------------------------------
def test_k_platform() -> None:
    for platform_name in ("win32", "linux"):
        with patch.object(stealth_diagnostics.sys, "platform", platform_name):
            probe = make_probe()
            info = probe.detect()
            check(f"K: detect on {platform_name}", info["available"] is True)
            check(
                f"K: python version on {platform_name}",
                bool(info["python_version"]),
            )


# ----------------------------------------------------------------------
# L — real browser: launch, apply, measure, verify
# ----------------------------------------------------------------------
def test_l_browser() -> None:
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    probe = make_probe()
    probe.detect()
    stealth = Stealth()
    probe.attach(stealth)
    with stealth.use_sync(sync_playwright()) as pw:
        browser = pw.chromium.launch(headless=True)
        probe.mark("browser_launched")
        context = browser.new_context()
        probe.mark("context_created")
        page = context.new_page()
        probe.mark("page_created")
        probe.collect_state(page, "before_navigation")
        page.goto("data:text/html,<h1>stealth</h1>")
        probe.mark("first_navigation")
        probe.collect_state(page, "after_goto")
        browser.close()

    payload = probe.build()
    verification = probe.verification()
    check("L: cli args captured", bool(payload["observed"]["cli_args"]))
    check(
        "L: automation flag",
        any("AutomationControlled" in a for a in payload["observed"]["cli_args"] or []),
        str(payload["observed"]["cli_args"]),
    )
    check(
        "L: accept-lang flag",
        any("accept-lang" in a for a in payload["observed"]["cli_args"] or []),
    )
    check("L: context user agent", bool(payload["observed"]["context_kwargs"].get("user_agent")))
    check("L: sec-ch-ua header", bool(payload["observed"]["context_kwargs"].get("sec_ch_ua")))
    check("L: registered script", len(payload["registered_scripts"]) >= 1)
    check(
        "L: registered target context",
        payload["registered_scripts"][0]["target"] == "context",
    )
    stages = [item["stage"] for item in payload["lifecycle"]]
    check("L: lifecycle stages", "browser_launched" in stages and "first_navigation" in stages)
    check(
        "L: verification status",
        verification["status"] in ("verified", "partially_verified"),
        verification["status"],
    )
    checks = {item["component"]: item for item in verification["checks"]}
    check("L: webdriver consistent", checks["navigator_webdriver"]["result"] == "consistent")
    check("L: platform matches", checks["navigator_platform"]["result"] == "matches")
    check("L: languages matches", checks["navigator_languages"]["result"] == "matches")
    check("L: webgl matches", checks["webgl_vendor"]["result"] == "matches")
    check(
        "L: concurrency not applied",
        checks["navigator_hardware_concurrency"]["result"] == "not_applied",
    )
    check("L: before state present", bool(verification["observations"]["before"]))
    check("L: after state present", bool(verification["observations"]["after"]))
    check(
        "L: json valid",
        isinstance(json.dumps({"stealth": payload, "v": verification}, ensure_ascii=False), str),
    )


def main() -> int:
    test_a_package()
    test_b_disabled()
    test_c_not_installed()
    test_d_components()
    test_e_custom_params()
    test_f_attach_failure()
    test_g_apply_failure()
    test_h_state_failure()
    test_i_secrets()
    test_j_session_payload()
    test_k_platform()
    test_l_browser()

    failed = [item for item in RESULTS if not item[1]]
    print(f"\nИТОГО: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name, _ok, details in failed:
            print(f"  - {name} {details}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
