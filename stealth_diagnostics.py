# -*- coding: utf-8 -*-
"""Super-Debug 2: diagnostics for the Playwright Stealth integration.

The module is diagnostic only.  Every hook calls the original implementation
and records what it observed; nothing here changes how Stealth behaves, which
components are enabled or which parameters are passed.

Sources of truth:

* the installed ``playwright_stealth`` package (its ``Stealth`` signature,
  ``SCRIPTS`` table and the instance state);
* the calls the library actually makes (patched CLI args, context kwargs,
  ``add_init_script``);
* the browser state measured after the init script ran.

Anything that cannot be observed is reported as ``unknown``/``not_verifiable``
instead of being guessed.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata as metadata
import inspect
import json
import platform
import sys
import time
import traceback
from pathlib import Path
from typing import Any

MAX_COMPONENTS = 64
MAX_SCRIPTS = 64
MAX_LIFECYCLE = 32
MAX_ERRORS = 20
MAX_REGISTERED = 16
MAX_PACKAGE_FILES = 40
MAX_TEXT = 400
MAX_TRACEBACK = 1200
MAX_EXTENSIONS = 64

STATUS_NOT_INSTALLED = "not_installed"
STATUS_DISABLED = "disabled"
STATUS_INITIALIZED = "initialized"
STATUS_PARTIAL = "partially_initialized"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"

#: Collected on the page.  Every value is read through ``safe`` so one broken
#: API cannot abort the whole snapshot.
STEALTH_STATE_JS = r"""
() => {
  const values = {navigator: {}, screen: {}, locale: {}, webgl: {}, apis: {}};
  const errors = [];
  const safe = (field, fn, fallback = null) => {
    try { return fn(); } catch (e) { errors.push({field, error: String(e)}); return fallback; }
  };
  const nav = navigator;

  values.navigator = {
    userAgent: safe("navigator.userAgent", () => nav.userAgent),
    platform: safe("navigator.platform", () => nav.platform),
    vendor: safe("navigator.vendor", () => nav.vendor),
    webdriver: safe("navigator.webdriver", () => nav.webdriver),
    language: safe("navigator.language", () => nav.language),
    languages: safe("navigator.languages", () => Array.from(nav.languages || [])),
    hardwareConcurrency: safe("navigator.hardwareConcurrency", () => nav.hardwareConcurrency),
    deviceMemory: safe("navigator.deviceMemory", () => nav.deviceMemory),
    maxTouchPoints: safe("navigator.maxTouchPoints", () => nav.maxTouchPoints),
    product: safe("navigator.product", () => nav.product),
    productSub: safe("navigator.productSub", () => nav.productSub),
    userAgentData: safe("navigator.userAgentData", () => nav.userAgentData ? {
      brands: nav.userAgentData.brands,
      mobile: nav.userAgentData.mobile,
      platform: nav.userAgentData.platform,
    } : null),
  };

  values.screen = {
    width: safe("screen.width", () => screen.width),
    height: safe("screen.height", () => screen.height),
    availWidth: safe("screen.availWidth", () => screen.availWidth),
    availHeight: safe("screen.availHeight", () => screen.availHeight),
    colorDepth: safe("screen.colorDepth", () => screen.colorDepth),
    pixelDepth: safe("screen.pixelDepth", () => screen.pixelDepth),
    devicePixelRatio: safe("window.devicePixelRatio", () => window.devicePixelRatio),
  };

  const dtf = safe("Intl.DateTimeFormat", () => Intl.DateTimeFormat().resolvedOptions(), {});
  values.locale = {
    timezone: dtf.timeZone ?? null,
    locale: dtf.locale ?? null,
    calendar: dtf.calendar ?? null,
    numberingSystem: dtf.numberingSystem ?? null,
  };

  const canvas = document.createElement("canvas");
  const gl = safe("webgl", () => canvas.getContext("webgl"), null);
  const gl2 = safe("webgl2", () => canvas.getContext("webgl2"), null);
  const ctx = gl || gl2;
  values.webgl = {
    available: Boolean(gl),
    webgl2: Boolean(gl2),
    vendor: ctx ? safe("webgl.vendor", () => ctx.getParameter(ctx.VENDOR)) : null,
    renderer: ctx ? safe("webgl.renderer", () => ctx.getParameter(ctx.RENDERER)) : null,
    version: ctx ? safe("webgl.version", () => ctx.getParameter(ctx.VERSION)) : null,
    glslVersion: ctx ? safe("webgl.glslVersion", () => ctx.getParameter(ctx.SHADING_LANGUAGE_VERSION)) : null,
    extensions: ctx ? safe("webgl.extensions", () => (ctx.getSupportedExtensions() || []).slice(0, 64)) : null,
    debugVendor: null,
    debugRenderer: null,
  };
  if (ctx) {
    const ext = safe("webgl.debugExtension", () => ctx.getExtension("WEBGL_debug_renderer_info"), null);
    if (ext) {
      values.webgl.debugVendor = safe("webgl.debugVendor", () => ctx.getParameter(ext.UNMASKED_VENDOR_WEBGL));
      values.webgl.debugRenderer = safe("webgl.debugRenderer", () => ctx.getParameter(ext.UNMASKED_RENDERER_WEBGL));
    }
  }

  values.apis = {
    chromeApp: safe("window.chrome.app", () => Boolean(window.chrome && window.chrome.app)),
    chromeCsi: safe("window.chrome.csi", () => Boolean(window.chrome && window.chrome.csi)),
    chromeLoadTimes: safe("window.chrome.loadTimes", () => Boolean(window.chrome && window.chrome.loadTimes)),
    chromeRuntime: safe("window.chrome.runtime", () => Boolean(window.chrome && window.chrome.runtime)),
    plugins: safe("navigator.plugins", () => nav.plugins ? nav.plugins.length : null),
    mimeTypes: safe("navigator.mimeTypes", () => nav.mimeTypes ? nav.mimeTypes.length : null),
    permissionsApi: safe("navigator.permissions", () => Boolean(nav.permissions)),
    mediaSourceH264: safe("MediaSource.isTypeSupported", () =>
      typeof MediaSource !== "undefined"
        ? MediaSource.isTypeSupported('video/mp4; codecs="avc1.42E01E"')
        : null),
    errorPrototypeName: safe("Error.prototype.name", () =>
      Object.getOwnPropertyDescriptor(Error.prototype, "name") ? "defined" : "absent"),
  };

  return {values, errors};
}
"""


def _utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sanitize(value: Any, limit: int = MAX_TEXT) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return text[: limit - 1] + "…" if len(text) > limit else text


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _jsonable(value: Any) -> Any:
    """Convert tuples/paths to JSON-friendly values without losing meaning."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, Path):
        return str(value)
    return _sanitize(value)


def _sanitize_arg(arg: str) -> str:
    """Mask proxy credentials and other values that must not reach the JSON."""
    text = str(arg)
    lowered = text.lower()
    if "proxy" in lowered and "=" in text:
        name, _, _value = text.partition("=")
        return f"{name}=<masked>"
    return _sanitize(text, 200)


class StealthProbe:
    """Collect Stealth diagnostics for one collector run."""

    def __init__(self, logger: Any, enabled: bool = True) -> None:
        self.logger = logger
        self.enabled = bool(enabled)
        self.started = time.monotonic()
        self.package: dict[str, Any] = {}
        self.instance: Any | None = None
        self.components: list[dict[str, Any]] = []
        self.scripts: list[dict[str, Any]] = []
        self.lifecycle: list[dict[str, Any]] = []
        self.registered: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []
        self.states: dict[str, dict[str, Any]] = {}
        self.cli_args: list[str] | None = None
        self.context_kwargs: dict[str, Any] | None = None
        self.payload: dict[str, Any] = {}
        self.constructor_kwargs: dict[str, Any] = {}
        self.profile: dict[str, Any] = {}
        self.status = STATUS_UNKNOWN
        self.initialization_error: str | None = None
        self._hooks_installed = False

    # -- package -------------------------------------------------------
    def detect(self) -> dict[str, Any]:
        """Locate the installed package and hash its files."""
        info: dict[str, Any] = {
            "available": False,
            "package_name": "playwright-stealth",
            "package_version": None,
            "package_path": None,
            "module_path": None,
            "distribution_name": None,
            "distribution_version": None,
            "python_version": platform.python_version(),
            "python_executable": sys.executable,
            "package_hash": None,
            "package_files": [],
            "error": None,
        }
        try:
            module = importlib.import_module("playwright_stealth")
            info["available"] = True
            module_path = getattr(module, "__file__", None)
            info["module_path"] = module_path
            package_path = Path(module_path).parent if module_path else None
            info["package_path"] = str(package_path) if package_path else None
            try:
                dist = metadata.distribution("playwright-stealth")
                info["distribution_name"] = dist.metadata["Name"]
                info["distribution_version"] = dist.version
            except Exception as exc:  # pragma: no cover - metadata is optional
                info["distribution_error"] = _sanitize(exc)
            info["package_version"] = (
                getattr(module, "__version__", None)
                or info["distribution_version"]
            )
            if package_path is not None:
                files, combined = self._hash_package(package_path)
                info["package_files"] = files
                info["package_hash"] = combined
        except Exception as exc:
            info["error"] = _sanitize(exc)
            self.record_error("package_detect", exc)
        self.package = info
        return info

    def _hash_package(self, package_path: Path) -> tuple[list[dict[str, Any]], str]:
        files: list[dict[str, Any]] = []
        try:
            candidates = sorted(
                list(package_path.rglob("*.py")) + list(package_path.rglob("*.js")),
                key=lambda item: item.as_posix(),
            )
        except OSError:
            return files, ""
        combined = hashlib.sha256()
        for path in candidates[:MAX_PACKAGE_FILES]:
            try:
                digest = _sha256_file(path)
                size = path.stat().st_size
            except OSError:
                continue
            relative = path.relative_to(package_path).as_posix()
            files.append({"path": relative, "sha256": digest, "bytes": size})
            combined.update(f"{relative}:{digest}\n".encode("utf-8"))
        return files, combined.hexdigest()

    # -- instance ------------------------------------------------------
    def attach(
        self,
        stealth: Any,
        constructor_kwargs: dict[str, Any] | None = None,
        profile: dict[str, Any] | None = None,
    ) -> None:
        """Introspect the live Stealth instance and install observation hooks."""
        self.instance = stealth
        self.constructor_kwargs = dict(constructor_kwargs or {})
        self.profile = dict(profile or {})
        try:
            self.scripts = self._scripts(stealth)
            self.components = self._components(stealth)
            self.payload = self._payload(stealth)
            self._install_hooks(stealth)
            self.status = STATUS_INITIALIZED
            self.mark("stealth_instance_created", components=len(self.components))
        except Exception as exc:
            self.status = STATUS_FAILED
            self.initialization_error = _sanitize(exc)
            self.record_error("stealth_attach", exc)

    def _components(self, stealth: Any) -> list[dict[str, Any]]:
        signature = inspect.signature(type(stealth).__init__)
        included = {
            item["name"]: item["included"] for item in self.scripts
        }
        evasion_names = self._evasion_names()
        components: list[dict[str, Any]] = []
        for name, param in signature.parameters.items():
            if name == "self" or param.kind in (
                param.VAR_KEYWORD,
                param.VAR_POSITIONAL,
            ):
                continue
            if len(components) >= MAX_COMPONENTS:
                break
            value = getattr(stealth, name, None)
            default = param.default
            source = self._source(name, value, default)
            is_flag = name in evasion_names
            enabled = bool(value) if is_flag else None
            script_key = self._script_key(name, included)
            applied = included.get(script_key) if script_key else None
            if is_flag:
                if not enabled:
                    status = "disabled"
                elif applied is True:
                    status = "applied"
                elif applied is False:
                    status = "not_applied"
                else:
                    status = "unknown"
            else:
                status = "not_applicable"
            components.append(
                {
                    "name": name,
                    "kind": "flag" if is_flag else "parameter",
                    "available": True,
                    "enabled": enabled,
                    "default_enabled": default if is_flag else None,
                    "parameters": {"value": _jsonable(value)},
                    "parameter_sources": {"value": source},
                    "script": script_key,
                    "applied": applied,
                    "initialization_status": status,
                    "initialization_error": None,
                    "applied_via": self._applied_via(name, applied),
                }
            )
        return components

    @staticmethod
    def _evasion_names() -> set[str]:
        """The library's own list of evasion flags (not global options)."""
        try:
            from playwright_stealth.stealth import ALL_EVASIONS_DISABLED_KWARGS

            return set(ALL_EVASIONS_DISABLED_KWARGS)
        except Exception:
            return set()

    @staticmethod
    def _script_key(name: str, included: dict[str, bool]) -> str | None:
        """Map a constructor flag to the JS script it controls.

        The installed package names most scripts after their flag; the only
        alias in 2.0.3 is ``hairline`` -> ``chrome_hairline``.  The mapping is
        verified against the real ``SCRIPTS`` table, never assumed.
        """
        if name in included:
            return name
        alias = f"chrome_{name}"
        if alias in included:
            return alias
        return None

    def _applied_via(self, name: str, applied: bool | None) -> list[str]:
        via: list[str] = []
        if applied:
            via.append("init_script")
        args = self.cli_args or []
        if name == "navigator_webdriver" and any(
            "AutomationControlled" in arg for arg in args
        ):
            via.append("cli_arg")
        if name == "navigator_languages" and any(
            "accept-lang" in arg for arg in args
        ):
            via.append("cli_arg")
        if name == "navigator_user_agent" and (self.context_kwargs or {}).get(
            "user_agent"
        ):
            via.append("context_kwarg")
        if name == "sec_ch_ua" and (self.context_kwargs or {}).get("sec_ch_ua"):
            via.append("http_header")
        return via

    def _source(self, name: str, value: Any, default: Any) -> str:
        if name in self.constructor_kwargs:
            return "constructor_argument"
        if value == default:
            return "default"
        return "library_derived"

    def _scripts(self, stealth: Any) -> list[dict[str, Any]]:
        try:
            from playwright_stealth.stealth import SCRIPTS
        except Exception as exc:
            self.record_error("scripts_import", exc)
            return []
        payload = ""
        try:
            payload = stealth.script_payload
        except Exception as exc:
            self.record_error("script_payload", exc)
        scripts: list[dict[str, Any]] = []
        for key, content in list(SCRIPTS.items())[:MAX_SCRIPTS]:
            scripts.append(
                {
                    "name": key,
                    "bytes": len(content),
                    "sha256": _sha256_text(content),
                    "included": bool(payload) and content in payload,
                }
            )
        return scripts

    def _payload(self, stealth: Any) -> dict[str, Any]:
        try:
            payload = stealth.script_payload
        except Exception as exc:
            self.record_error("script_payload", exc)
            return {"available": False, "error": _sanitize(exc)}
        try:
            options = stealth.options_payload
        except Exception:
            options = ""
        return {
            "available": bool(payload),
            "bytes": len(payload),
            "sha256": _sha256_text(payload) if payload else None,
            "options_sha256": _sha256_text(options) if options else None,
            "options": _options_dict(options),
        }

    # -- hooks ---------------------------------------------------------
    def _install_hooks(self, stealth: Any) -> None:
        """Wrap library methods to observe their output; always call through."""
        if self._hooks_installed:
            return
        self._hooks_installed = True

        original_cli = getattr(stealth, "_kwargs_with_patched_cli_arg", None)
        if callable(original_cli):
            def cli_hook(method, packed_kwargs, chromium_mode):
                result = original_cli(method, packed_kwargs, chromium_mode)
                try:
                    args = result.get("args") if isinstance(result, dict) else None
                    if args is not None:
                        self.cli_args = [_sanitize_arg(arg) for arg in args]
                except Exception as exc:
                    self.record_error("cli_args_hook", exc)
                return result

            stealth._kwargs_with_patched_cli_arg = cli_hook

        original_ctx = getattr(
            stealth, "_kwargs_new_page_context_with_patches_sync", None
        )
        if callable(original_ctx):
            def ctx_hook(unpatched_new_page, packed_kwargs):
                result = original_ctx(unpatched_new_page, packed_kwargs)
                try:
                    self.context_kwargs = self._safe_context_kwargs(result)
                except Exception as exc:
                    self.record_error("context_kwargs_hook", exc)
                return result

            stealth._kwargs_new_page_context_with_patches_sync = ctx_hook

        original_apply = getattr(stealth, "apply_stealth_sync", None)
        if callable(original_apply):
            def apply_hook(page_or_context):
                try:
                    result = original_apply(page_or_context)
                except Exception as exc:
                    # Record and re-raise: diagnostics must not swallow a real
                    # registration failure, only report it.
                    self.record_error("apply_stealth", exc)
                    raise
                try:
                    self._record_apply(page_or_context)
                except Exception as exc:
                    self.record_error("apply_hook", exc)
                return result

            stealth.apply_stealth_sync = apply_hook

    @staticmethod
    def _safe_context_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
        """Keep only non-secret context parameters."""
        safe: dict[str, Any] = {"keys": sorted(str(key) for key in kwargs)}
        if kwargs.get("user_agent"):
            safe["user_agent"] = _sanitize(kwargs["user_agent"], 300)
        headers = kwargs.get("extra_http_headers") or {}
        for key, value in headers.items():
            if str(key).lower() == "sec-ch-ua":
                safe["sec_ch_ua"] = _sanitize(value, 300)
        return safe

    def _record_apply(self, target: Any) -> None:
        if len(self.registered) >= MAX_REGISTERED:
            return
        kind = "page" if hasattr(target, "goto") else "context"
        self.registered.append(
            {
                "source": "playwright_stealth",
                "target": kind,
                "sha256": self.payload.get("sha256"),
                "bytes": self.payload.get("bytes"),
                "at": _utcnow(),
                "elapsed_ms": self._elapsed_ms(),
            }
        )
        self.mark("stealth_applied", target=kind)

    # -- lifecycle -----------------------------------------------------
    def mark(self, stage: str, status: str = "ok", **fields: Any) -> None:
        if not self.enabled:
            return
        if len(self.lifecycle) >= MAX_LIFECYCLE:
            return
        record = {
            "stage": stage,
            "at": _utcnow(),
            "elapsed_ms": self._elapsed_ms(),
            "status": status,
        }
        record.update({key: _jsonable(value) for key, value in fields.items()})
        self.lifecycle.append(record)

    def record_error(self, stage: str, exc: BaseException) -> None:
        if len(self.errors) >= MAX_ERRORS:
            return
        self.errors.append(
            {
                "stage": stage,
                "type": type(exc).__name__,
                "message": _sanitize(exc),
                "traceback": _sanitize(traceback.format_exc(), MAX_TRACEBACK),
            }
        )

    # -- browser state -------------------------------------------------
    def collect_state(self, page: Any, stage: str) -> dict[str, Any]:
        """Measure the browser state at *stage*; never raises."""
        if not self.enabled:
            return {}
        if stage in self.states:
            return self.states[stage]
        record: dict[str, Any] = {
            "stage": stage,
            "at": _utcnow(),
            "elapsed_ms": self._elapsed_ms(),
            "status": "ok",
            "values": {},
            "errors": [],
        }
        if stage == "before_navigation":
            record["note"] = (
                "the init script is already active on about:blank, so this is "
                "not a pre-stealth baseline"
            )
        try:
            raw = page.evaluate(STEALTH_STATE_JS)
            record["values"] = raw.get("values") or {}
            record["errors"] = raw.get("errors") or []
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = _sanitize(exc)
            self.record_error(f"state:{stage}", exc)
        self.states[stage] = record
        return record

    # -- output --------------------------------------------------------
    def build(self) -> dict[str, Any]:
        """Return the ``stealth`` section of the Super-Debug JSON."""
        if not self.enabled:
            return {
                "available": bool(self.package.get("available")),
                "enabled": False,
                "initialization_status": STATUS_DISABLED,
                "initialization_error": None,
                "components": [],
                "scripts": [],
                "lifecycle": [],
                "registered_scripts": [],
                "errors": [],
            }
        status = self.status
        if not self.package.get("available"):
            status = STATUS_NOT_INSTALLED
        elif status == STATUS_INITIALIZED and any(
            item["initialization_status"] in ("failed", "not_applied")
            for item in self.components
        ):
            status = STATUS_PARTIAL
        # Recompute the mechanisms now that CLI args and context kwargs are known.
        for component in self.components:
            component["applied_via"] = self._applied_via(
                component["name"], component.get("applied")
            )
        # Four distinct states: enabled, applied, registered, verified.
        verification = self.verification()
        verified_map = {
            item["component"]: item["result"]
            for item in verification.get("checks") or []
        }
        for component in self.components:
            applied = component.get("applied")
            component["script_in_payload"] = applied
            if applied is True:
                component["registered"] = bool(self.registered)
            elif applied is False:
                component["registered"] = False
            else:
                component["registered"] = None
            result = verified_map.get(component["name"])
            if result in ("matches", "consistent"):
                component["verified"] = True
            elif result in ("inconsistent", "not_applied"):
                component["verified"] = False
            else:
                component["verified"] = None
        integration_mode = "context_manager:Stealth().use_sync(sync_playwright())"
        if self.profile.get("id"):
            integration_mode = (
                f"static_profile:{self.profile['id']}/{self.profile.get('version')}"
            )
        return {
            "available": bool(self.package.get("available")),
            "enabled": True,
            "profile": self.profile,
            "package_name": self.package.get("package_name"),
            "package_version": self.package.get("package_version"),
            "package_path": self.package.get("package_path"),
            "module_path": self.package.get("module_path"),
            "distribution_name": self.package.get("distribution_name"),
            "distribution_version": self.package.get("distribution_version"),
            "python_version": self.package.get("python_version"),
            "python_executable": self.package.get("python_executable"),
            "package_hash": self.package.get("package_hash"),
            "package_files": self.package.get("package_files") or [],
            "integration_mode": integration_mode,
            "initialization_status": status,
            "initialization_error": self.initialization_error,
            "payload": self.payload,
            "components": self.components,
            "scripts": self.scripts,
            "observed": {
                "cli_args": self.cli_args,
                "context_kwargs": self.context_kwargs,
            },
            "lifecycle": self.lifecycle,
            "registered_scripts": self.registered,
            "errors": self.errors,
        }

    def verification(self) -> dict[str, Any]:
        """Compare enabled components with the measured browser state."""
        if not self.enabled:
            return {"status": STATUS_DISABLED, "checks": [], "observations": {}}
        after = self.states.get("after_goto") or self.states.get("after_page_create")
        if after is None:
            return {
                "status": "not_verifiable",
                "checks": [],
                "observations": {
                    "before": self.states.get("before_navigation"),
                    "after": None,
                },
                "note": "browser state was not collected for this run",
            }
        values = after.get("values") or {}
        checks: list[dict[str, Any]] = []
        for component in self.components:
            if component["kind"] != "flag" or not component["enabled"]:
                continue
            check = self._check_component(component, values)
            if check is not None:
                checks.append(check)
        results = {item["result"] for item in checks}
        if not checks:
            status = "not_verifiable"
        elif "inconsistent" in results:
            status = "partially_verified"
        elif results == {"matches"}:
            status = "verified"
        else:
            status = "partially_verified"
        return {
            "status": status,
            "checks": checks,
            "observations": {
                "before": self.states.get("before_navigation"),
                "after": after,
            },
        }

    def _check_component(
        self, component: dict[str, Any], values: dict[str, Any]
    ) -> dict[str, Any] | None:
        name = component["name"]
        nav = values.get("navigator") or {}
        webgl = values.get("webgl") or {}
        apis = values.get("apis") or {}
        observed: Any = None
        expected: Any = None
        prop = ""
        result = "not_verifiable"
        note = ""

        if component.get("applied") is False:
            return {
                "component": name,
                "property": component.get("script") or "init_script",
                "expected": "script in payload",
                "observed": "script absent",
                "result": "not_applied",
                "note": (
                    "component is enabled but its script is not part of the "
                    "payload in the installed version"
                ),
            }

        if name == "navigator_webdriver":
            prop, expected, observed = "navigator.webdriver", False, nav.get("webdriver")
            result = "consistent" if observed is False else "inconsistent"
        elif name == "navigator_platform":
            prop = "navigator.platform"
            expected = self._param("navigator_platform_override")
            observed = nav.get("platform")
            result = "matches" if observed == expected else "inconsistent"
        elif name == "navigator_languages":
            prop = "navigator.languages"
            expected = self._param("navigator_languages_override")
            observed = nav.get("languages")
            result = "matches" if observed == expected else "inconsistent"
        elif name == "navigator_vendor":
            prop = "navigator.vendor"
            expected = self._param("navigator_vendor_override") or "Google Inc."
            observed = nav.get("vendor")
            result = "matches" if observed == expected else "inconsistent"
        elif name == "navigator_user_agent":
            prop = "navigator.userAgent"
            observed = nav.get("userAgent") or ""
            expected = "no HeadlessChrome"
            result = "consistent" if "HeadlessChrome" not in observed else "inconsistent"
        elif name == "navigator_user_agent_data":
            prop = "navigator.userAgentData.brands"
            brands = (nav.get("userAgentData") or {}).get("brands") or []
            observed = [item.get("brand") for item in brands if isinstance(item, dict)]
            expected = "no HeadlessChrome"
            if not observed:
                result = "not_verifiable"
                note = "userAgentData is unavailable outside a secure context"
            else:
                result = (
                    "consistent"
                    if "HeadlessChrome" not in observed
                    else "inconsistent"
                )
        elif name == "webgl_vendor":
            prop = "webgl.debugVendor/debugRenderer"
            expected = {
                "vendor": self._param("webgl_vendor_override") or "Intel Inc.",
                "renderer": self._param("webgl_renderer_override")
                or "Intel Iris OpenGL Engine",
            }
            observed = {
                "vendor": webgl.get("debugVendor"),
                "renderer": webgl.get("debugRenderer"),
            }
            result = "matches" if observed == expected else "inconsistent"
        elif name == "navigator_hardware_concurrency":
            prop = "navigator.hardwareConcurrency"
            expected = 4
            observed = nav.get("hardwareConcurrency")
            result = "matches" if observed == expected else "inconsistent"
            note = (
                "installed script hardcodes 4 and ignores the constructor value"
            )
        elif name == "navigator_plugins":
            prop = "navigator.plugins.length"
            observed = apis.get("plugins")
            expected = "> 0"
            result = "consistent" if isinstance(observed, int) and observed > 0 else "inconsistent"
        elif name == "chrome_app":
            prop, expected, observed = "window.chrome.app", True, apis.get("chromeApp")
            result = "consistent" if observed is True else "inconsistent"
        elif name == "chrome_csi":
            prop, expected, observed = "window.chrome.csi", True, apis.get("chromeCsi")
            result = "consistent" if observed is True else "inconsistent"
        elif name == "chrome_load_times":
            prop, expected, observed = "window.chrome.loadTimes", True, apis.get("chromeLoadTimes")
            result = "consistent" if observed is True else "inconsistent"
        elif name == "chrome_runtime":
            prop, expected, observed = "window.chrome.runtime", True, apis.get("chromeRuntime")
            result = "consistent" if observed is True else "inconsistent"
        elif name == "media_codecs":
            prop, expected, observed = "MediaSource.isTypeSupported(h264)", True, apis.get("mediaSourceH264")
            result = "consistent" if observed is True else "inconsistent"
        elif name == "sec_ch_ua":
            prop = "sec-ch-ua header"
            expected = "present"
            observed = (self.context_kwargs or {}).get("sec_ch_ua")
            result = "matches" if observed else "not_verifiable"
        else:
            prop = "not_verifiable"
            note = "no observable property for this component"

        return {
            "component": name,
            "property": prop,
            "expected": _jsonable(expected),
            "observed": _jsonable(observed),
            "result": result,
            "note": note,
        }

    def _param(self, name: str) -> Any:
        for component in self.components:
            if component["name"] == name:
                return component["parameters"]["value"]
        return None

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


def _options_dict(options_payload: str) -> dict[str, Any]:
    """Extract the ``const opts = {...};`` object from the payload."""
    marker = "const opts = "
    if not options_payload.startswith(marker):
        return {}
    raw = options_payload[len(marker):].rstrip(";")
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}
