# -*- coding: utf-8 -*-
"""Tests for the static Stealth profile (Windows + Linux).

Standalone script (not pytest), like the rest of the project's tests.
"""
from __future__ import annotations

import inspect
import json
import logging
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import stealth_diagnostics  # noqa: E402
import stealth_profile  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details if not condition else "")


def make_probe() -> stealth_diagnostics.StealthProbe:
    logger = logging.getLogger("stealth_profile_test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return stealth_diagnostics.StealthProbe(logger, enabled=True)


# ----------------------------------------------------------------------
# A — the profile is fully explicit and does not rely on library defaults
# ----------------------------------------------------------------------
def test_a_explicit() -> None:
    from playwright_stealth import Stealth

    signature = inspect.signature(Stealth.__init__)
    names = {
        name
        for name, param in signature.parameters.items()
        if name != "self"
        and param.kind not in (param.VAR_KEYWORD, param.VAR_POSITIONAL)
    }
    for platform in ("windows", "linux"):
        kwargs = stealth_profile.constructor_kwargs(platform)
        check(f"A: {platform} pins every parameter", set(kwargs) == names,
              str(sorted(names - set(kwargs)) + sorted(set(kwargs) - names)))
        check(f"A: {platform} has no empty kwargs", len(kwargs) == len(names))
    check("A: profile id", stealth_profile.PROFILE_ID == "avito-hunter-static")
    check("A: profile version", bool(stealth_profile.PROFILE_VERSION))
    check("A: supported version", stealth_profile.SUPPORTED_VERSION == "2.0.3")


# ----------------------------------------------------------------------
# B — chrome_runtime stays off
# ----------------------------------------------------------------------
def test_b_chrome_runtime() -> None:
    for platform in ("windows", "linux"):
        check(
            f"B: {platform} chrome_runtime off",
            stealth_profile.components_for(platform)["chrome_runtime"] is False,
        )
        stealth, _info = stealth_profile.create_stealth(platform)
        from playwright_stealth.stealth import SCRIPTS

        check(
            f"B: {platform} runtime script absent",
            SCRIPTS["chrome_runtime"] not in stealth.script_payload,
        )


# ----------------------------------------------------------------------
# C — languages are explicit
# ----------------------------------------------------------------------
def test_c_languages() -> None:
    for platform in ("windows", "linux"):
        params = stealth_profile.parameters_for(platform)
        check(
            f"C: {platform} languages",
            params["navigator_languages_override"] == ("ru-RU", "ru"),
            str(params["navigator_languages_override"]),
        )
        stealth, _info = stealth_profile.create_stealth(platform)
        check(
            f"C: {platform} languages in payload",
            '"navigator_languages_override": ["ru-RU", "ru"]' in stealth.script_payload,
        )


# ----------------------------------------------------------------------
# D — Linux reports its own platform; WebGL is pinned on both platforms
# ----------------------------------------------------------------------
def test_d_no_windows_on_linux() -> None:
    params = stealth_profile.parameters_for("linux")
    components = stealth_profile.components_for("linux")
    check("D: linux platform override none", params["navigator_platform_override"] is None)
    check("D: linux platform component off", components["navigator_platform"] is False)
    check("D: linux ua override none", params["navigator_user_agent_override"] is None)
    stealth, _info = stealth_profile.create_stealth("linux")
    check("D: no Win32 in linux payload", "Win32" not in stealth.script_payload)
    from playwright_stealth.stealth import SCRIPTS

    check(
        "D: no platform script in linux payload",
        SCRIPTS["navigator_platform"] not in stealth.script_payload,
    )
    # WebGL is deliberately pinned on Linux too (OpenWrt CAPTCHA).
    check(
        "D: linux webgl vendor pinned",
        params["webgl_vendor_override"] == "Intel Inc.",
        str(params["webgl_vendor_override"]),
    )
    check("D: linux webgl component on", components["webgl_vendor"] is True)
    check(
        "D: webgl script in linux payload",
        SCRIPTS["webgl_vendor"] in stealth.script_payload,
    )
    stealth_win, _info = stealth_profile.create_stealth("windows")
    check("D: Win32 in windows payload", "Win32" in stealth_win.script_payload)
    check(
        "D: windows platform override",
        stealth_profile.parameters_for("windows")["navigator_platform_override"] == "Win32",
    )

    forced = stealth_profile.constructor_kwargs("linux")
    forced["navigator_platform_override"] = "Win32"
    result = stealth_profile.validate("linux", forced)
    check("D: validation rejects Win32 on linux", result["status"] == "error", str(result))


# ----------------------------------------------------------------------
# E — no architecture spoofing
# ----------------------------------------------------------------------
def test_e_no_arch_spoof() -> None:
    for platform in ("windows", "linux"):
        kwargs = stealth_profile.constructor_kwargs(platform)
        check(
            f"E: {platform} no arch parameter",
            not any("arch" in key.lower() for key in kwargs),
        )
        check(
            f"E: {platform} no ua override",
            kwargs["navigator_user_agent_override"] is None,
        )
    arch = stealth_profile.detect_arch()
    check("E: arch detected", arch in ("x86_64", "arm64", "unknown") or bool(arch), arch)
    check("E: platform detected", stealth_profile.detect_platform() in ("windows", "linux", "other"))


# ----------------------------------------------------------------------
# F — no false "applied" for a missing script
# ----------------------------------------------------------------------
def test_f_no_false_applied() -> None:
    for platform in ("windows", "linux"):
        check(
            f"F: {platform} concurrency off",
            stealth_profile.components_for(platform)["navigator_hardware_concurrency"] is False,
        )
    enabled = stealth_profile.constructor_kwargs("windows")
    enabled["navigator_hardware_concurrency"] = True
    result = stealth_profile.validate("windows", enabled)
    check(
        "F: validation warns when enabled",
        any("never adds its script" in item for item in result["warnings"]),
        str(result),
    )
    stealth, info = stealth_profile.create_stealth("windows")
    probe = make_probe()
    probe.detect()
    probe.attach(stealth, constructor_kwargs=info["constructor_kwargs"], profile=info)
    payload = probe.build()
    component = next(
        item for item in payload["components"]
        if item["name"] == "navigator_hardware_concurrency"
    )
    check("F: enabled false", component["enabled"] is False)
    check("F: applied false", component["applied"] is False)
    check("F: script_in_payload false", component["script_in_payload"] is False)
    check("F: status disabled", component["initialization_status"] == "disabled")


# ----------------------------------------------------------------------
# G — manual and scheduler share one profile
# ----------------------------------------------------------------------
def test_g_single_path() -> None:
    source = (ROOT / "public_search_probe.py").read_text(encoding="utf-8")
    check("G: collector uses the profile", "stealth_profile.create_stealth()" in source)
    check("G: no bare Stealth()", "Stealth()" not in source)
    check("G: profile imported", "import stealth_profile" in source)
    scheduler = (ROOT / "scheduler.py").read_text(encoding="utf-8")
    check(
        "G: scheduler does not build its own Stealth",
        "playwright_stealth" not in scheduler,
    )


# ----------------------------------------------------------------------
# H — Super-Debug reflects the profile and its application
# ----------------------------------------------------------------------
def test_h_diagnostics() -> None:
    stealth, info = stealth_profile.create_stealth("windows")
    probe = make_probe()
    probe.detect()
    probe.attach(stealth, constructor_kwargs=info["constructor_kwargs"], profile=info)
    payload = probe.build()
    check("H: profile section", payload["profile"]["id"] == "avito-hunter-static")
    check("H: profile version", payload["profile"]["version"] == info["version"])
    check("H: platform", payload["profile"]["platform"] == "windows")
    check(
        "H: integration mode",
        payload["integration_mode"].startswith("static_profile:"),
        payload["integration_mode"],
    )
    components = {item["name"]: item for item in payload["components"]}
    platform_component = components["navigator_platform"]
    check("H: enabled", platform_component["enabled"] is True)
    check("H: applied", platform_component["applied"] is True)
    check("H: script_in_payload", platform_component["script_in_payload"] is True)
    check("H: registered before browser", platform_component["registered"] is False)
    check("H: verified without state", platform_component["verified"] is None)
    check("H: json valid", isinstance(json.dumps(payload, ensure_ascii=False), str))

    linux_stealth, linux_info = stealth_profile.create_stealth("linux")
    linux_probe = make_probe()
    linux_probe.detect()
    linux_probe.attach(
        linux_stealth,
        constructor_kwargs=linux_info["constructor_kwargs"],
        profile=linux_info,
    )
    linux_payload = linux_probe.build()
    linux_components = {item["name"]: item for item in linux_payload["components"]}
    check("H: linux platform off", linux_components["navigator_platform"]["enabled"] is False)
    check("H: linux webgl on", linux_components["webgl_vendor"]["enabled"] is True)


# ----------------------------------------------------------------------
# I — validation
# ----------------------------------------------------------------------
def test_i_validation() -> None:
    kwargs = stealth_profile.constructor_kwargs("windows")
    check("I: clean profile ok", stealth_profile.validate("windows", kwargs)["status"] == "ok")
    unknown = dict(kwargs)
    unknown["not_a_real_option"] = True
    result = stealth_profile.validate("windows", unknown)
    check("I: unknown parameter", result["status"] == "error", str(result))
    missing = dict(kwargs)
    missing.pop("chrome_app")
    result = stealth_profile.validate("windows", missing)
    check("I: missing parameter", result["status"] == "error", str(result))
    with patch.object(stealth_profile, "installed_version", return_value="9.9.9"):
        result = stealth_profile.validate("windows", kwargs)
    check(
        "I: version mismatch warns",
        any("differs from the profile target" in item for item in result["warnings"]),
        str(result),
    )


# ----------------------------------------------------------------------
# J — real browser with the profile
# ----------------------------------------------------------------------
def test_j_browser() -> None:
    from playwright.sync_api import sync_playwright

    platform = stealth_profile.detect_platform()
    stealth, info = stealth_profile.create_stealth()
    probe = make_probe()
    probe.detect()
    probe.attach(stealth, constructor_kwargs=info["constructor_kwargs"], profile=info)
    with stealth.use_sync(sync_playwright()) as pw:
        browser = pw.chromium.launch(headless=True)
        probe.mark("browser_launched")
        context = browser.new_context()
        probe.mark("context_created")
        page = context.new_page()
        probe.mark("page_created")
        probe.collect_state(page, "before_navigation")
        page.goto("data:text/html,<h1>profile</h1>")
        probe.mark("first_navigation")
        probe.collect_state(page, "after_goto")
        browser.close()

    payload = probe.build()
    verification = probe.verification()
    components = {item["name"]: item for item in payload["components"]}
    check("J: profile platform", payload["profile"]["platform"] == platform)
    check("J: registered", components["navigator_webdriver"]["registered"] is True)
    check(
        "J: verified webdriver",
        components["navigator_webdriver"]["verified"] is True,
        str(components["navigator_webdriver"]),
    )
    check(
        "J: verification status",
        verification["status"] in ("verified", "partially_verified"),
        verification["status"],
    )
    checks = {item["component"]: item for item in verification["checks"]}
    if platform == "windows":
        check("J: windows platform matches", checks["navigator_platform"]["result"] == "matches")
        check("J: windows webgl matches", checks["webgl_vendor"]["result"] == "matches")
    else:
        check(
            "J: linux platform not overridden",
            "navigator_platform" not in checks,
            str(sorted(checks)),
        )
        check(
            "J: linux webgl matches",
            checks["webgl_vendor"]["result"] == "matches",
            str(checks.get("webgl_vendor")),
        )
    check("J: json valid", isinstance(json.dumps(payload, ensure_ascii=False), str))


def main() -> int:
    test_a_explicit()
    test_b_chrome_runtime()
    test_c_languages()
    test_d_no_windows_on_linux()
    test_e_no_arch_spoof()
    test_f_no_false_applied()
    test_g_single_path()
    test_h_diagnostics()
    test_i_validation()
    test_j_browser()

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
