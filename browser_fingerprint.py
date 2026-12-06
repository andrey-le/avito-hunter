#!/usr/bin/env python3
"""Browser fingerprint collection for Super-Debug (DBG-2A).

The module only reads values the browser already exposes.  It never changes
the User-Agent, Client Hints, platform, Canvas/WebGL/Audio output or any other
browser signal, and it never sends extra requests to Avito.

Measurements that need rendering (Canvas, WebGL, OfflineAudioContext) run on
detached objects inside the page and return only a hash/checksum, never the
image or the audio samples.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

# Only these request headers are copied into the report.
SAFE_HEADERS = (
    "accept",
    "accept-language",
    "accept-encoding",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
)

FINGERPRINT_JS = r"""
async () => {
  const result = {
    navigator: {},
    screen: {},
    locale: {},
    hardware: {},
    webgl: {},
    canvas: {},
    audio: {},
    fonts: {},
    api_capabilities: {},
  };
  const errors = [];
  const safe = (fn, fallback = null) => {
    try { return fn(); } catch (e) { errors.push(String(e)); return fallback; }
  };
  const nav = navigator;

  result.navigator = {
    userAgent: safe(() => nav.userAgent),
    platform: safe(() => nav.platform),
    userAgentData: safe(() => nav.userAgentData ? {
      platform: nav.userAgentData.platform,
      platformVersion: nav.userAgentData.platformVersion,
      architecture: nav.userAgentData.architecture,
      bitness: nav.userAgentData.bitness,
      model: nav.userAgentData.model,
      mobile: nav.userAgentData.mobile,
      brands: nav.userAgentData.brands,
      fullVersionList: nav.userAgentData.fullVersionList,
    } : null),
    language: safe(() => nav.language),
    languages: safe(() => nav.languages),
    webdriver: safe(() => nav.webdriver),
    hardwareConcurrency: safe(() => nav.hardwareConcurrency),
    deviceMemory: safe(() => nav.deviceMemory),
    maxTouchPoints: safe(() => nav.maxTouchPoints),
    cookieEnabled: safe(() => nav.cookieEnabled),
    onLine: safe(() => nav.onLine),
    vendor: safe(() => nav.vendor),
    product: safe(() => nav.product),
    productSub: safe(() => nav.productSub),
    doNotTrack: safe(() => nav.doNotTrack),
  };

  result.screen = {
    width: safe(() => screen.width),
    height: safe(() => screen.height),
    availWidth: safe(() => screen.availWidth),
    availHeight: safe(() => screen.availHeight),
    colorDepth: safe(() => screen.colorDepth),
    pixelDepth: safe(() => screen.pixelDepth),
    innerWidth: safe(() => window.innerWidth),
    innerHeight: safe(() => window.innerHeight),
    outerWidth: safe(() => window.outerWidth),
    outerHeight: safe(() => window.outerHeight),
    devicePixelRatio: safe(() => window.devicePixelRatio),
    orientation: safe(() => screen.orientation ? screen.orientation.type : null),
    visibilityState: safe(() => document.visibilityState),
  };

  const dtf = safe(() => Intl.DateTimeFormat().resolvedOptions(), {});
  result.locale = {
    locale: dtf.locale ?? null,
    timeZone: dtf.timeZone ?? null,
    calendar: dtf.calendar ?? null,
    numberingSystem: dtf.numberingSystem ?? null,
    language: safe(() => nav.language),
    languages: safe(() => nav.languages),
  };

  result.hardware = {
    hardwareConcurrency: safe(() => nav.hardwareConcurrency),
    deviceMemory: safe(() => nav.deviceMemory),
    connection: safe(() => nav.connection ? {
      effectiveType: nav.connection.effectiveType,
      downlink: nav.connection.downlink,
      rtt: nav.connection.rtt,
      saveData: nav.connection.saveData,
    } : null),
  };

  // WebGL on a detached canvas: the page's own context is not touched.
  const glCanvas = document.createElement("canvas");
  const gl = safe(() => glCanvas.getContext("webgl"), null);
  const gl2 = safe(() => glCanvas.getContext("webgl2"), null);
  const ctx = gl || gl2;
  result.webgl = {
    available: Boolean(gl),
    webgl2: Boolean(gl2),
    vendor: ctx ? safe(() => ctx.getParameter(ctx.VENDOR)) : null,
    renderer: ctx ? safe(() => ctx.getParameter(ctx.RENDERER)) : null,
    version: ctx ? safe(() => ctx.getParameter(ctx.VERSION)) : null,
    glslVersion: ctx ? safe(() => ctx.getParameter(ctx.SHADING_LANGUAGE_VERSION)) : null,
    extensions: ctx ? safe(() => ctx.getSupportedExtensions()) : null,
    maxTextureSize: ctx ? safe(() => ctx.getParameter(ctx.MAX_TEXTURE_SIZE)) : null,
    maxRenderbufferSize: ctx ? safe(() => ctx.getParameter(ctx.MAX_RENDERBUFFER_SIZE)) : null,
    debugVendor: null,
    debugRenderer: null,
  };
  if (ctx) {
    const ext = safe(() => ctx.getExtension("WEBGL_debug_renderer_info"), null);
    if (ext) {
      result.webgl.debugVendor = safe(() => ctx.getParameter(ext.UNMASKED_VENDOR_WEBGL));
      result.webgl.debugRenderer = safe(() => ctx.getParameter(ext.UNMASKED_RENDERER_WEBGL));
    }
  }

  const hash = (text) => {
    let value = 2166136261;
    for (let i = 0; i < text.length; i++) {
      value ^= text.charCodeAt(i);
      value = Math.imul(value, 16777619);
    }
    return (value >>> 0).toString(16);
  };

  // Canvas: draw on a detached canvas and keep only a hash.
  result.canvas = {
    available: safe(() => typeof HTMLCanvasElement !== "undefined"),
    toDataURL: safe(() => typeof glCanvas.toDataURL === "function"),
    toBlob: safe(() => typeof glCanvas.toBlob === "function"),
    measurement: null,
  };
  try {
    const canvas = document.createElement("canvas");
    canvas.width = 200;
    canvas.height = 50;
    const c2d = canvas.getContext("2d");
    c2d.textBaseline = "top";
    c2d.font = "16px Arial";
    c2d.fillStyle = "#f60";
    c2d.fillRect(0, 0, 100, 25);
    c2d.fillStyle = "#069";
    c2d.fillText("Avito Hunter fingerprint", 2, 15);
    const data = canvas.toDataURL();
    result.canvas.measurement = {
      status: "ok",
      method: "detached_canvas_toDataURL",
      hash: hash(data),
      length: data.length,
    };
  } catch (e) {
    result.canvas.measurement = { status: "error", error: String(e) };
    errors.push(String(e));
  }

  // Audio: render a short offline buffer and keep only a checksum.
  result.audio = {
    audioContext: safe(() => typeof AudioContext !== "undefined" || typeof webkitAudioContext !== "undefined"),
    offlineAudioContext: safe(() => typeof OfflineAudioContext !== "undefined" || typeof webkitOfflineAudioContext !== "undefined"),
    measurement: null,
  };
  try {
    const Offline = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Offline) {
      result.audio.measurement = { status: "unsupported" };
    } else {
      const audioCtx = new Offline(1, 4410, 44100);
      const osc = audioCtx.createOscillator();
      osc.type = "triangle";
      osc.frequency.value = 1000;
      const gain = audioCtx.createGain();
      gain.gain.value = 0.1;
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start(0);
      const buffer = await audioCtx.startRendering();
      const data = buffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += Math.abs(data[i]);
      result.audio.measurement = {
        status: "ok",
        method: "offline_audio_context",
        checksum: Math.round(sum * 1e6) / 1e6,
        length: data.length,
      };
    }
  } catch (e) {
    result.audio.measurement = { status: "error", error: String(e) };
    errors.push(String(e));
  }

  // Fonts: a small fixed set, no system-wide scanning.
  result.fonts = {
    fontLoadingApi: safe(() => typeof FontFace !== "undefined"),
    documentFonts: safe(() => Boolean(document.fonts)),
    detected: [],
  };
  try {
    const fontCanvas = document.createElement("canvas");
    const fontCtx = fontCanvas.getContext("2d");
    const bases = ["monospace", "sans-serif", "serif"];
    const probe = "mmmmmmmmmmlli";
    const baseWidths = {};
    for (const base of bases) {
      fontCtx.font = "72px " + base;
      baseWidths[base] = fontCtx.measureText(probe).width;
    }
    const candidates = [
      "Arial", "Times New Roman", "Courier New", "Segoe UI", "Calibri",
      "DejaVu Sans", "Liberation Sans", "Noto Sans",
    ];
    for (const font of candidates) {
      let found = false;
      for (const base of bases) {
        fontCtx.font = '72px "' + font + '", ' + base;
        if (fontCtx.measureText(probe).width !== baseWidths[base]) {
          found = true;
          break;
        }
      }
      if (found) result.fonts.detected.push(font);
    }
  } catch (e) {
    errors.push(String(e));
  }

  const caps = {};
  const check = (name, fn) => {
    try { caps[name] = fn() ? "available" : "unavailable"; }
    catch (e) { caps[name] = "error"; }
  };
  check("webassembly", () => typeof WebAssembly !== "undefined");
  check("web_workers", () => typeof Worker !== "undefined");
  check("service_workers", () => "serviceWorker" in navigator);
  check("indexeddb", () => typeof indexedDB !== "undefined");
  check("localstorage", () => Boolean(window.localStorage));
  check("sessionstorage", () => Boolean(window.sessionStorage));
  check("websocket", () => typeof WebSocket !== "undefined");
  check("webrtc", () => typeof RTCPeerConnection !== "undefined");
  result.api_capabilities = caps;

  return { result, errors };
}
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def filter_headers(headers: dict[str, Any] | None) -> dict[str, str]:
    """Return only the safe diagnostic headers (never cookies/auth)."""
    if not headers:
        return {}
    lowered = {str(key).lower(): value for key, value in headers.items()}
    return {
        name: str(lowered[name])
        for name in SAFE_HEADERS
        if name in lowered
    }


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def collect(
    page: Any,
    stage: str = "after_navigation",
    timeout_ms: int = 10000,
) -> dict[str, Any]:
    """Collect the browser fingerprint from the current page.

    Never raises: a failed measurement is recorded in ``collection_errors``.
    """
    payload: dict[str, Any] = {
        "collected_at": _utcnow(),
        "collection_stage": stage,
        "measurement_method": (
            "page.evaluate: navigator/screen/locale/hardware; detached canvas "
            "for WebGL/Canvas; OfflineAudioContext for audio; fixed font probe"
        ),
        "collection_errors": [],
    }
    try:
        raw = page.evaluate(FINGERPRINT_JS)
    except Exception as exc:
        payload["collection_errors"].append(f"evaluate: {exc}")
        return payload
    if not isinstance(raw, dict):
        payload["collection_errors"].append("evaluate: unexpected result")
        return payload
    result = raw.get("result") or {}
    errors = raw.get("errors") or []
    payload["collection_errors"].extend(str(item) for item in errors)
    for group in (
        "navigator",
        "screen",
        "locale",
        "hardware",
        "webgl",
        "canvas",
        "audio",
        "fonts",
        "api_capabilities",
    ):
        payload[group] = result.get(group) or {}
    return payload


def network_from_cdp(
    responses: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the ``network`` and ``tls`` groups from CDP responses."""
    document = next(
        (
            item
            for item in responses
            if item.get("type") == "Document"
            or str(item.get("url", "")).startswith("http")
        ),
        None,
    )
    if document is None:
        return (
            {"status": "unsupported", "reason": "no CDP response recorded"},
            {"status": "unsupported", "reason": "no CDP response recorded"},
        )
    network = {
        "protocol": document.get("protocol"),
        "remote_ip": document.get("remote_ip"),
        "remote_port": document.get("remote_port"),
        "from_disk_cache": document.get("from_disk_cache"),
        "from_service_worker": document.get("from_service_worker"),
        "status": "ok",
    }
    security = document.get("security")
    if security:
        tls = {
            "status": "ok",
            "protocol": security.get("protocol"),
            "cipher": security.get("cipher"),
            "key_exchange": security.get("key_exchange"),
            "issuer": security.get("issuer"),
            "valid_from": security.get("valid_from"),
            "valid_to": security.get("valid_to"),
        }
    else:
        tls = {
            "status": "unsupported",
            "reason": "CDP securityDetails is absent (plain HTTP or unavailable)",
        }
    return network, tls


def tls_fingerprint() -> dict[str, Any]:
    """JA3/JA4 cannot be computed from Playwright/CDP data."""
    return {
        "status": "unsupported",
        "reason": (
            "Playwright/CDP does not expose the TLS ClientHello; a JA3/JA4 "
            "value would be a guess and is not reported"
        ),
    }


def tcp_info() -> dict[str, Any]:
    """TCP MSS/window scale/options are not exposed by Playwright/CDP."""
    return {
        "status": "unsupported",
        "reason": (
            "Playwright/CDP does not expose TCP MSS, window scale or options; "
            "packet capture is out of scope"
        ),
    }


def merge_environment(
    environment: dict[str, Any],
    fingerprint: dict[str, Any],
    launch_args: list[str] | None = None,
) -> dict[str, Any]:
    """Add launch args, GPU and process architecture to ``environment``."""
    merged = dict(environment)
    merged["launch_args"] = list(launch_args or [])
    webgl = fingerprint.get("webgl") or {}
    merged["gpu"] = {
        "vendor": webgl.get("debugVendor") or webgl.get("vendor"),
        "renderer": webgl.get("debugRenderer") or webgl.get("renderer"),
        "webgl": bool(webgl.get("available")),
        "webgl2": bool(webgl.get("webgl2")),
    }
    merged["process_arch"] = environment.get("arch")
    merged["system_libraries"] = {
        "status": "unsupported",
        "reason": "system library versions are not exposed to the page",
    }
    return merged


def dumps(payload: dict[str, Any]) -> str:
    """Serialize a fingerprint payload for logs (bounded)."""
    return json.dumps(payload, ensure_ascii=False)[:4000]
