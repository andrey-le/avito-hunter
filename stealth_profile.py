# -*- coding: utf-8 -*-
"""Static Playwright Stealth profile shared by Windows and Linux.

The profile fixes every component and parameter explicitly so that a library
update cannot silently change what the collector does.  Platform differences
are limited to values that describe the real platform; nothing Windows-specific
is carried over to Linux.

Diagnostic only in spirit: the profile does not add new evasion techniques, it
only pins the configuration that the Windows Super-Debug run
``super_debug_1ec83bcc.json`` actually used.
"""
from __future__ import annotations

import platform as platform_module
import sys
from typing import Any

PROFILE_ID = "avito-hunter-static"
PROFILE_VERSION = "1.0.0"
SUPPORTED_PACKAGE = "playwright-stealth"
SUPPORTED_VERSION = "2.0.3"

#: Every evasion flag, explicitly.  ``chrome_runtime`` stays off: it was off in
#: the reference run and it is the library default, but the value is pinned
#: here so a future default change cannot turn it on.
COMMON_COMPONENTS: dict[str, bool] = {
    "chrome_app": True,
    "chrome_csi": True,
    "chrome_load_times": True,
    "chrome_runtime": False,
    "hairline": True,
    "iframe_content_window": True,
    "media_codecs": True,
    # 2.0.3 accepts the flag but never yields its script (see validate()).
    "navigator_hardware_concurrency": False,
    "navigator_languages": True,
    "navigator_permissions": True,
    "navigator_platform": True,
    "navigator_plugins": True,
    "navigator_user_agent": True,
    "navigator_user_agent_data": True,
    "navigator_vendor": True,
    "navigator_webdriver": True,
    "error_prototype": True,
    "sec_ch_ua": True,
    "webgl_vendor": True,
}

#: Parameters that are the same on every platform.
COMMON_PARAMETERS: dict[str, Any] = {
    "navigator_languages_override": ("ru-RU", "ru"),
    # The User-Agent comes from the project setting (--user-agent); the profile
    # must not override it, otherwise a Linux host would advertise Windows.
    "navigator_user_agent_override": None,
    "navigator_vendor_override": None,
    "sec_ch_ua_override": None,
    "init_scripts_only": False,
    "script_logging": False,
}

#: Platform-specific values.  ``None`` means "leave the native value alone".
PLATFORM_OVERRIDES: dict[str, dict[str, Any]] = {
    "windows": {
        "navigator_platform_override": "Win32",
        "webgl_vendor_override": "Intel Inc.",
        "webgl_renderer_override": "Intel Iris OpenGL Engine",
    },
    "linux": {
        # The platform is reported honestly: no Win32 on Linux.
        "navigator_platform_override": None,
        # WebGL keeps the Intel pair on purpose.  With native headless WebGL
        # (SwiftShader) OpenWrt gets a CAPTCHA even when polling once per two
        # hours; the override is a deliberate, measured choice, not a copy of
        # the Windows host.
        "webgl_vendor_override": "Intel Inc.",
        "webgl_renderer_override": "Intel Iris OpenGL Engine",
    },
}

#: Components that only make sense when the platform override is set.
PLATFORM_COMPONENTS: dict[str, dict[str, bool]] = {
    "windows": {"navigator_platform": True, "webgl_vendor": True},
    "linux": {"navigator_platform": False, "webgl_vendor": True},
}

#: What the Windows reference run actually measured.  Reference data, not
#: profile values: none of it is applied on Linux.
REFERENCE_OBSERVATIONS: dict[str, Any] = {
    "source": "super_debug_1ec83bcc.json",
    "platform": "windows",
    "user_agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; Chromium GOST) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
    ),
    "navigator_platform": "Win32",
    "user_agent_data_platform": "Windows",
    "hardware_concurrency": 16,
    "device_memory": 8,
    "timezone": "Asia/Yekaterinburg",
    "webgl_vendor": "Intel Inc.",
    "webgl_renderer": "Intel Iris OpenGL Engine",
}


def detect_platform() -> str:
    """Return ``windows``, ``linux`` or ``other``."""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def detect_arch() -> str:
    """Normalise the machine architecture; never used to spoof anything."""
    machine = (platform_module.machine() or "").lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return machine or "unknown"


def components_for(platform: str) -> dict[str, bool]:
    """Return the explicit component set for *platform*."""
    components = dict(COMMON_COMPONENTS)
    components.update(PLATFORM_COMPONENTS.get(platform, PLATFORM_COMPONENTS["linux"]))
    return components


def parameters_for(platform: str) -> dict[str, Any]:
    """Return the explicit parameter set for *platform*."""
    parameters = dict(COMMON_PARAMETERS)
    parameters.update(PLATFORM_OVERRIDES.get(platform, PLATFORM_OVERRIDES["linux"]))
    return parameters


def constructor_kwargs(platform: str) -> dict[str, Any]:
    """Full kwargs for ``Stealth(**kwargs)`` — every value explicit."""
    kwargs: dict[str, Any] = {}
    kwargs.update(components_for(platform))
    kwargs.update(parameters_for(platform))
    return kwargs


def installed_version() -> str | None:
    try:
        import importlib.metadata as metadata

        return metadata.version(SUPPORTED_PACKAGE)
    except Exception:
        return None


def validate(
    platform: str,
    kwargs: dict[str, Any],
    stealth: Any | None = None,
) -> dict[str, Any]:
    """Check the profile against the installed library.

    Returns ``{"status": "ok"|"warning"|"error", "errors": [], "warnings": []}``.
    Never raises: a validation problem must not stop collection.
    """
    errors: list[str] = []
    warnings: list[str] = []
    version = installed_version()
    if version is None:
        errors.append(f"{SUPPORTED_PACKAGE} is not installed")
    elif version != SUPPORTED_VERSION:
        warnings.append(
            f"installed {SUPPORTED_PACKAGE} {version} differs from the "
            f"profile target {SUPPORTED_VERSION}"
        )

    signature_names: set[str] = set()
    try:
        import inspect

        from playwright_stealth import Stealth

        signature = inspect.signature(Stealth.__init__)
        signature_names = {
            name
            for name, param in signature.parameters.items()
            if name != "self"
            and param.kind not in (param.VAR_KEYWORD, param.VAR_POSITIONAL)
        }
    except Exception as exc:
        errors.append(f"cannot inspect Stealth signature: {exc}")

    if signature_names:
        unknown = sorted(set(kwargs) - signature_names)
        if unknown:
            errors.append(f"unknown constructor parameters: {', '.join(unknown)}")
        missing = sorted(signature_names - set(kwargs))
        if missing:
            errors.append(f"parameters not pinned by the profile: {', '.join(missing)}")

    if platform == "linux":
        if kwargs.get("navigator_platform_override") is not None:
            errors.append("linux profile must not override navigator.platform")
        if kwargs.get("navigator_user_agent_override"):
            errors.append("linux profile must not pin a User-Agent")
        # The Intel WebGL pair is intentional on Linux: native headless WebGL
        # (SwiftShader) triggers a CAPTCHA on OpenWrt even at a two-hour poll.
        if not kwargs.get("webgl_vendor_override"):
            warnings.append(
                "linux profile has no WebGL vendor override; native headless "
                "WebGL is a known CAPTCHA trigger on OpenWrt"
            )

    if kwargs.get("navigator_hardware_concurrency"):
        warnings.append(
            "navigator_hardware_concurrency is enabled but playwright-stealth "
            f"{SUPPORTED_VERSION} never adds its script to the payload"
        )

    if stealth is not None:
        try:
            payload = stealth.script_payload
            from playwright_stealth.stealth import SCRIPTS

            for name, enabled in components_for(platform).items():
                if not enabled:
                    continue
                key = name if name in SCRIPTS else f"chrome_{name}"
                if key not in SCRIPTS:
                    continue
                if SCRIPTS[key] not in payload:
                    warnings.append(
                        f"component {name} is enabled but its script is not "
                        "in the payload"
                    )
        except Exception as exc:
            warnings.append(f"cannot verify the payload: {exc}")

    status = "error" if errors else ("warning" if warnings else "ok")
    return {"status": status, "errors": errors, "warnings": warnings}


def describe(
    platform: str,
    kwargs: dict[str, Any],
    stealth: Any | None = None,
) -> dict[str, Any]:
    """Return the profile description stored in the Super-Debug JSON."""
    version = installed_version()
    return {
        "id": PROFILE_ID,
        "version": PROFILE_VERSION,
        "platform": platform,
        "arch": detect_arch(),
        "supported_package": SUPPORTED_PACKAGE,
        "supported_version": SUPPORTED_VERSION,
        "installed_version": version,
        "version_match": version == SUPPORTED_VERSION,
        "components": components_for(platform),
        "parameters": parameters_for(platform),
        "constructor_kwargs": {
            key: (list(value) if isinstance(value, tuple) else value)
            for key, value in kwargs.items()
        },
        "platform_overrides": PLATFORM_OVERRIDES.get(
            platform, PLATFORM_OVERRIDES["linux"]
        ),
        "notes": _notes(platform),
        "reference_observations": REFERENCE_OBSERVATIONS,
        "validation": validate(platform, kwargs, stealth),
    }


def _notes(platform: str) -> list[str]:
    notes = [
        "every constructor parameter is pinned; library defaults are never used",
        "navigator_hardware_concurrency is disabled: 2.0.3 never adds its script",
        "navigator_languages_override is ru-RU/ru on both platforms",
    ]
    if platform == "linux":
        notes.append(
            "navigator.platform is native on Linux: the platform is reported "
            "honestly, no Win32 override"
        )
        notes.append(
            "WebGL keeps the Intel pair on Linux on purpose: native headless "
            "WebGL (SwiftShader) triggers a CAPTCHA on OpenWrt even at a "
            "two-hour poll"
        )
    return notes


def create_stealth(platform: str | None = None) -> tuple[Any, dict[str, Any]]:
    """Build the Stealth instance and its description.

    Raises only when the library cannot be imported; validation problems are
    reported in the description instead of stopping the collector.
    """
    from playwright_stealth import Stealth

    resolved = platform or detect_platform()
    kwargs = constructor_kwargs(resolved)
    stealth = Stealth(**kwargs)
    return stealth, describe(resolved, kwargs, stealth)
