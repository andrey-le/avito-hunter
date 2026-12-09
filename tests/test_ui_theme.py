#!/usr/bin/env python3
"""Tests A–J for the UI-1 design system and light/dark theme switching.

The tests use a temporary database, a local uvicorn server and headless
Chromium.  They never call Avito, Telegram or an AI provider.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import uvicorn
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
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_ui_theme.db"
PORT = 8766
BASE_URL = f"http://127.0.0.1:{PORT}"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def remove_db(path: Path) -> None:
    for item in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    ):
        item.unlink(missing_ok=True)


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "Theme test", "https://example.test/theme", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "theme-1",
                    "title": "Роутер для темы",
                    "price": 1000,
                    "link": "https://www.avito.ru/item/theme-1",
                    "location": "Москва",
                    "reserved": False,
                    "shipping_available": True,
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=1,
            errors=[],
        )
    finally:
        conn.close()


def theme_of(page) -> str:
    return page.evaluate(
        "() => document.documentElement.getAttribute('data-theme')"
    )


def stored_theme(page) -> str | None:
    return page.evaluate("() => localStorage.getItem('avito-theme')")


def computed_styles(page) -> dict:
    return page.evaluate(
        """() => {
          const style = (selector) => {
            const element = document.querySelector(selector);
            return element ? getComputedStyle(element) : null;
          };
          const body = getComputedStyle(document.body);
          const panel = style('.panel');
          const button = style('.btn');
          const th = style('th');
          const toggle = document.querySelector('#theme-toggle');
          const sun = style('.icon-sun');
          const moon = style('.icon-moon');
          return {
            bodyBg: body.backgroundColor,
            bodyColor: body.color,
            panelBg: panel ? panel.backgroundColor : null,
            panelBorder: panel ? panel.borderColor : null,
            buttonBg: button ? button.backgroundColor : null,
            buttonColor: button ? button.color : null,
            thColor: th ? th.color : null,
            toggleVisible: Boolean(toggle && toggle.offsetParent !== null),
            sunDisplay: sun ? sun.display : null,
            moonDisplay: moon ? moon.display : null,
          };
        }"""
    )


def contrast(page, foreground: str, background: str) -> float:
    return page.evaluate(
        """([fg, bg]) => {
          const parse = (value) => {
            const match = value.match(/rgba?\\(([^)]+)\\)/);
            if (!match) return [0, 0, 0, 1];
            const parts = match[1].split(',').map((item) => Number(item.trim()));
            return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
          };
          const channel = (value) => {
            const normalized = value / 255;
            return normalized <= 0.03928
              ? normalized / 12.92
              : Math.pow((normalized + 0.055) / 1.055, 2.4);
          };
          const luminance = (color) => {
            const [r, g, b] = parse(color);
            return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
          };
          const first = luminance(fg);
          const second = luminance(bg);
          const lighter = Math.max(first, second);
          const darker = Math.min(first, second);
          return (lighter + 0.05) / (darker + 0.05);
        }""",
        [foreground, background],
    )


def test_a_static_tokens() -> None:
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    for token in (
        "--bg-primary",
        "--bg-secondary",
        "--surface",
        "--surface-hover",
        "--text-primary",
        "--text-secondary",
        "--border",
        "--accent",
        "--success",
        "--warning",
        "--danger",
        "--info",
        "--radius-md",
        "--shadow-sm",
        "--space-4",
        "--control-height-md",
        "--text-base",
        "--leading-normal",
    ):
        check(f"A: token {token}", token in css)
    check("A: dark theme selector", '[data-theme="dark"]' in css)
    check("A: theme toggle in base", 'id="theme-toggle"' in base)
    check("A: toggle has aria-label", 'aria-label="Переключить тему"' in base)
    check("A: inline theme script", "avito-theme" in base)
    check(
        "A: theme script before stylesheet",
        base.index("avito-theme") < base.index("style.css"),
    )
    check("A: Inter fallback", "Inter, -apple-system" in css)


def test_b_system_theme(browser) -> None:
    for scheme, expected in (("light", "light"), ("dark", "dark")):
        context = browser.new_context(color_scheme=scheme)
        page = context.new_page()
        page.goto(BASE_URL, wait_until="networkidle")
        page.wait_for_selector("#events-new .event")
        check(
            f"B: system {scheme} -> {expected}",
            theme_of(page) == expected,
            theme_of(page),
        )
        check(
            f"B: no stored choice for {scheme}",
            stored_theme(page) is None,
            str(stored_theme(page)),
        )
        context.close()


def test_c_toggle_without_reload(browser) -> None:
    context = browser.new_context(color_scheme="light")
    page = context.new_page()
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    page.evaluate("() => { window.__themeMarker = 42; }")
    check("C: starts light", theme_of(page) == "light", theme_of(page))
    page.click("#theme-toggle")
    page.wait_for_function(
        "() => document.documentElement.getAttribute('data-theme') === 'dark'"
    )
    check("C: switched to dark", theme_of(page) == "dark", theme_of(page))
    check(
        "C: no reload",
        page.evaluate("() => window.__themeMarker") == 42,
    )
    check("C: stored dark", stored_theme(page) == "dark", str(stored_theme(page)))
    check(
        "C: aria-pressed",
        page.get_attribute("#theme-toggle", "aria-pressed") == "true",
        str(page.get_attribute("#theme-toggle", "aria-pressed")),
    )
    check(
        "C: label switched",
        page.get_attribute("#theme-toggle", "aria-label") == "Светлая тема",
        str(page.get_attribute("#theme-toggle", "aria-label")),
    )
    context.close()


def test_d_persistence(browser) -> None:
    context = browser.new_context(color_scheme="light")
    page = context.new_page()
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    page.click("#theme-toggle")
    page.wait_for_function(
        "() => document.documentElement.getAttribute('data-theme') === 'dark'"
    )
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    check("D: dark after reload", theme_of(page) == "dark", theme_of(page))
    check("D: stored after reload", stored_theme(page) == "dark", str(stored_theme(page)))
    context.close()


def test_e_user_overrides_system(browser) -> None:
    context = browser.new_context(color_scheme="dark")
    page = context.new_page()
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    check("E: system dark", theme_of(page) == "dark", theme_of(page))
    page.click("#theme-toggle")
    page.wait_for_function(
        "() => document.documentElement.getAttribute('data-theme') === 'light'"
    )
    check("E: manual light", theme_of(page) == "light", theme_of(page))
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    check("E: light survives reload", theme_of(page) == "light", theme_of(page))
    context.close()


def test_f_components(browser) -> None:
    styles = {}
    for scheme in ("light", "dark"):
        context = browser.new_context(color_scheme=scheme)
        page = context.new_page()
        page.goto(BASE_URL, wait_until="networkidle")
        page.wait_for_selector("#events-new .event")
        styles[scheme] = computed_styles(page)
        context.close()

    light = styles["light"]
    dark = styles["dark"]
    check(
        "F: light body background",
        light["bodyBg"] != "rgba(0, 0, 0, 0)",
        light["bodyBg"],
    )
    check(
        "F: dark body background",
        dark["bodyBg"] != "rgba(0, 0, 0, 0)",
        dark["bodyBg"],
    )
    check(
        "F: themes differ",
        light["bodyBg"] != dark["bodyBg"],
        f"{light['bodyBg']} / {dark['bodyBg']}",
    )
    check(
        "F: panel differs",
        light["panelBg"] != dark["panelBg"],
        f"{light['panelBg']} / {dark['panelBg']}",
    )
    check(
        "F: button visible",
        light["buttonBg"] != "rgba(0, 0, 0, 0)",
        light["buttonBg"],
    )
    check(
        "F: button text differs",
        light["buttonColor"] != light["buttonBg"],
        f"{light['buttonColor']} / {light['buttonBg']}",
    )
    check("F: toggle visible", light["toggleVisible"] and dark["toggleVisible"])
    check(
        "F: light icon is moon",
        light["moonDisplay"] != "none" and light["sunDisplay"] == "none",
        f"sun={light['sunDisplay']} moon={light['moonDisplay']}",
    )
    check(
        "F: dark icon is sun",
        dark["sunDisplay"] != "none" and dark["moonDisplay"] == "none",
        f"sun={dark['sunDisplay']} moon={dark['moonDisplay']}",
    )

    context = browser.new_context(color_scheme="light")
    page = context.new_page()
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    for scheme in ("light", "dark"):
        page.evaluate(
            "(theme) => document.documentElement.setAttribute('data-theme', theme)",
            scheme,
        )
        values = computed_styles(page)
        body_ratio = contrast(page, values["bodyColor"], values["bodyBg"])
        button_ratio = contrast(page, values["buttonColor"], values["buttonBg"])
        check(
            f"F: {scheme} body contrast",
            body_ratio >= 4.5,
            f"{body_ratio:.2f}",
        )
        check(
            f"F: {scheme} button contrast",
            button_ratio >= 3.0,
            f"{button_ratio:.2f}",
        )
    context.close()


def test_g_no_js_errors(browser) -> None:
    context = browser.new_context(color_scheme="light")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console",
        lambda message: errors.append(message.text)
        if message.type == "error" and "favicon" not in message.text.lower()
        else None,
    )
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    page.click("#theme-toggle")
    page.wait_for_function(
        "() => document.documentElement.getAttribute('data-theme') === 'dark'"
    )
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    check("G: no JS errors", not errors, str(errors[:3]))
    context.close()


def test_h_responsive(browser) -> None:
    context = browser.new_context(
        color_scheme="light", viewport={"width": 375, "height": 812}
    )
    page = context.new_page()
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#events-new .event")
    metrics = page.evaluate(
        """() => ({
          pageScrollWidth: document.documentElement.scrollWidth,
          viewportWidth: window.innerWidth,
          toggleVisible: Boolean(
            document.querySelector('#theme-toggle') &&
            document.querySelector('#theme-toggle').offsetParent !== null
          ),
          topbarWidth: document.querySelector('.topbar').scrollWidth,
        })"""
    )
    check(
        "H: no page overflow",
        metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
        str(metrics),
    )
    check("H: toggle visible on mobile", metrics["toggleVisible"], str(metrics))
    check(
        "H: topbar fits",
        metrics["topbarWidth"] <= metrics["viewportWidth"] + 1,
        str(metrics),
    )
    context.close()


def test_i_modal_close(browser) -> None:
    context = browser.new_context(color_scheme="light")
    page = context.new_page()
    page.goto(f"{BASE_URL}/searches", wait_until="networkidle")
    page.wait_for_selector("#searches-table")
    page.click("#add-search")
    page.wait_for_selector("#search-modal:not(.hidden)")
    check(
        "I: modal close button",
        page.locator("#search-modal .modal-close").count() == 1,
    )
    page.click("#search-modal .modal-close")
    check(
        "I: modal closed",
        page.locator("#search-modal.hidden").count() == 1,
    )
    context.close()


CONTRAST_AUDIT_JS = r"""
() => {
  const parse = (value) => {
    const match = String(value).match(/rgba?\(([^)]+)\)/);
    if (!match) return null;
    const parts = match[1].split(',').map((item) => Number(item.trim()));
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  };
  const channel = (value) => {
    const normalized = value / 255;
    return normalized <= 0.03928
      ? normalized / 12.92
      : Math.pow((normalized + 0.055) / 1.055, 2.4);
  };
  const luminance = (color) => {
    const [r, g, b] = color;
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
  };
  const contrast = (a, b) => {
    const first = luminance(a);
    const second = luminance(b);
    const lighter = Math.max(first, second);
    const darker = Math.min(first, second);
    return (lighter + 0.05) / (darker + 0.05);
  };
  const effectiveBackground = (element) => {
    let node = element;
    while (node && node !== document.documentElement) {
      const color = parse(getComputedStyle(node).backgroundColor);
      if (color && color[3] > 0.5) return color;
      node = node.parentElement;
    }
    return parse(getComputedStyle(document.body).backgroundColor) || [255, 255, 255, 1];
  };
  const results = [];
  for (const element of document.querySelectorAll(
    'body *:not(script):not(style):not(svg):not(path):not(circle)'
  )) {
    const style = getComputedStyle(element);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    if (Number(style.opacity) === 0) continue;
    const rect = element.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) continue;
    const ownText = Array.from(element.childNodes)
      .filter((node) => node.nodeType === Node.TEXT_NODE)
      .map((node) => node.textContent.trim())
      .join(' ')
      .trim();
    if (!ownText) continue;
    const foreground = parse(style.color);
    if (!foreground) continue;
    const background = effectiveBackground(element);
    const ratio = contrast(foreground, background);
    if (ratio < 2.5) {
      results.push({
        tag: element.tagName.toLowerCase(),
        className: String(element.className || '').slice(0, 80),
        text: ownText.slice(0, 60),
        ratio: Math.round(ratio * 100) / 100,
      });
    }
  }
  return results;
}
"""


def test_k_contrast_audit(browser) -> None:
    pages = ("/", "/listings", "/settings")
    for scheme in ("light", "dark"):
        context = browser.new_context(
            color_scheme=scheme, viewport={"width": 1440, "height": 1000}
        )
        page = context.new_page()
        for path in pages:
            page.goto(BASE_URL + path, wait_until="networkidle")
            page.wait_for_timeout(150)
            issues = page.evaluate(CONTRAST_AUDIT_JS)
            check(
                f"K: {scheme} {path} contrast",
                not issues,
                str(issues[:3]),
            )
        context.close()


def test_j_no_fouc(browser) -> None:
    # The inline script must set data-theme before the stylesheet is parsed.
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    check(
        "J: theme script before CSS",
        base.index("avito-theme") < base.index("style.css"),
    )
    context = browser.new_context(color_scheme="dark")
    page = context.new_page()
    page.goto(BASE_URL, wait_until="domcontentloaded")
    check("J: theme set early", theme_of(page) == "dark", theme_of(page))
    context.close()


def main() -> int:
    prepare_db()
    app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        print("server did not start")
        return 1

    try:
        test_a_static_tokens()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                test_b_system_theme(browser)
                test_c_toggle_without_reload(browser)
                test_d_persistence(browser)
                test_e_user_overrides_system(browser)
                test_f_components(browser)
                test_g_no_js_errors(browser)
                test_h_responsive(browser)
                test_i_modal_close(browser)
                test_j_no_fouc(browser)
                test_k_contrast_audit(browser)
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        remove_db(DB_PATH)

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
