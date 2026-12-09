#!/usr/bin/env python3
"""Tests A–O for CP-3.1: experimental browser settings.

All tests use temporary databases and directories.  No real Avito, Telegram
or AI requests are made; the browser is never launched for real.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import uvicorn
from fastapi.testclient import TestClient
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
import public_search_probe  # noqa: E402
import scheduler  # noqa: E402
import web_app  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
PORT = 8795


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def make_app(directory: Path):
    db_path = directory / "avito_hunter.db"
    return web_app.create_app(db_path, auth_required=False), db_path


class FakePopen:
    last_command: list[str] = []

    def __init__(self, command, **kwargs):
        self.command = command
        self.returncode = 0
        FakePopen.last_command = list(command)

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode


# ----------------------------------------------------------------------
# A — defaults
# ----------------------------------------------------------------------
def test_a_defaults() -> None:
    directory = temp_dir()
    app, _ = make_app(directory)
    with TestClient(app) as client:
        response = client.get("/api/settings/browser")
        check("A: 200", response.status_code == 200, response.text)
        data = response.json()
        check("A: ua off", data["ua_override"] is False, str(data))
        check("A: ua empty", data["user_agent"] == "", str(data))
        check("A: visible off", data["visible"] is False, str(data))
        check(
            "A: manual timeout",
            data["manual_timeout_seconds"] == 600,
            str(data),
        )
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# B — save and load
# ----------------------------------------------------------------------
def test_b_save() -> None:
    directory = temp_dir()
    app, db_path = make_app(directory)
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/browser",
            json={
                "ua_override": True,
                "user_agent": "Mozilla/5.0 TestAgent",
                "visible": True,
            },
        )
        check("B: save 200", response.status_code == 200, response.text)
        data = response.json()
        check("B: ua on", data["ua_override"] is True, str(data))
        check("B: ua value", data["user_agent"] == "Mozilla/5.0 TestAgent", str(data))
        check("B: visible on", data["visible"] is True, str(data))
        persisted = client.get("/api/settings/browser").json()
        check("B: persisted", persisted == data, str(persisted))
    conn = avito_db.connect(db_path)
    try:
        stored = avito_db.get_browser_settings(conn)
        check("B: db persisted", stored["user_agent"] == "Mozilla/5.0 TestAgent")
    finally:
        conn.close()
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# C — validation
# ----------------------------------------------------------------------
def test_c_validation() -> None:
    directory = temp_dir()
    app, _ = make_app(directory)
    with TestClient(app) as client:
        for payload in (
            {"user_agent": "bad\nagent"},
            {"user_agent": "bad\ragent"},
            {"user_agent": "x" * 2000},
            {"manual_timeout_seconds": 10},
            {"manual_timeout_seconds": 4000},
        ):
            response = client.put("/api/settings/browser", json=payload)
            check(
                f"C: rejects {str(payload)[:40]}",
                response.status_code == 422,
                f"{response.status_code} {response.text[:120]}",
            )
        response = client.put(
            "/api/settings/browser", json={"user_agent": "  UA/1  "}
        )
        check("C: trims", response.json()["user_agent"] == "UA/1", response.text)
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# D — collector command flags
# ----------------------------------------------------------------------
def test_d_command() -> None:
    db_path = Path("C:/tmp/avito_hunter.db")
    headless = scheduler.collector_command(7, db_path, headless=True)
    check("D: headless no show", "--show-browser" not in headless, str(headless))
    visible = scheduler.collector_command(
        7,
        db_path,
        headless=False,
        user_agent="UA/1",
        manual_timeout_seconds=600,
        manual_action_file=db_path.with_suffix(".manual"),
    )
    check("D: show-browser", "--show-browser" in visible, str(visible))
    check("D: user-agent", "--user-agent" in visible and "UA/1" in visible, str(visible))
    check(
        "D: manual timeout",
        "--manual-timeout-seconds" in visible and "600" in visible,
        str(visible),
    )
    check(
        "D: manual file",
        "--manual-action-file" in visible
        and any("avito_hunter.manual" in item for item in visible),
        str(visible),
    )
    no_ua = scheduler.collector_command(7, db_path, headless=True)
    check("D: no ua by default", "--user-agent" not in no_ua, str(no_ua))


# ----------------------------------------------------------------------
# E — the runner applies the DB settings
# ----------------------------------------------------------------------
def test_e_runner_settings() -> None:
    directory = temp_dir()
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        avito_db.set_browser_settings(
            conn, ua_override=True, user_agent="UA/1", visible=True
        )
    finally:
        conn.close()
    original_log = scheduler.COLLECTOR_LOG_PATH
    scheduler.COLLECTOR_LOG_PATH = directory / "collector.log"
    try:
        with patch.object(scheduler.subprocess, "Popen", FakePopen):
            scheduler._run_collector_impl(
                1, db_path, timeout_seconds=5, headless=True
            )
        command = FakePopen.last_command
        check("E: visible applied", "--show-browser" in command, str(command))
        check("E: ua applied", "UA/1" in command, str(command))
        check(
            "E: manual timeout applied",
            "--manual-timeout-seconds" in command,
            str(command),
        )
        check(
            "E: manual file applied",
            "--manual-action-file" in command,
            str(command),
        )
    finally:
        scheduler.COLLECTOR_LOG_PATH = original_log
        shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# F — manual state storage
# ----------------------------------------------------------------------
def test_f_manual_state() -> None:
    directory = temp_dir()
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        avito_db.set_browser_manual_state(conn, "waiting", "captcha", 42)
        state = avito_db.get_browser_manual_state(conn)
        check("F: waiting", state["state"] == "waiting", str(state))
        check("F: reason", state["reason"] == "captcha", str(state))
        check("F: scan id", state["scan_id"] == 42, str(state))
        check("F: started", bool(state["started_at"]), str(state))
        avito_db.clear_browser_manual_state(conn)
        cleared = avito_db.get_browser_manual_state(conn)
        check("F: cleared", cleared["state"] == "", str(cleared))
        check("F: reason cleared", cleared["reason"] == "", str(cleared))
    finally:
        conn.close()
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# G — manual action API
# ----------------------------------------------------------------------
def test_g_manual_api() -> None:
    directory = temp_dir()
    app, db_path = make_app(directory)
    with TestClient(app) as client:
        response = client.post("/api/browser/manual", json={"action": "continue"})
        check("G: not waiting 409", response.status_code == 409, response.text)
        conn = avito_db.connect(db_path)
        try:
            avito_db.set_browser_manual_state(conn, "waiting", "captcha", 1)
        finally:
            conn.close()
        response = client.post("/api/browser/manual", json={"action": "continue"})
        check("G: continue 200", response.status_code == 200, response.text)
        action_file = db_path.with_suffix(".manual")
        check("G: file written", action_file.exists())
        check(
            "G: file content",
            action_file.read_text(encoding="utf-8") == "continue",
        )
        response = client.post("/api/browser/manual", json={"action": "bad"})
        check("G: bad action 422", response.status_code == 422, response.text)
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# H — wait_for_manual_action
# ----------------------------------------------------------------------
def test_h_wait() -> None:
    directory = temp_dir()
    action_file = directory / "avito_hunter.manual"
    action_file.write_text("continue", encoding="utf-8")
    check(
        "H: continue",
        public_search_probe.wait_for_manual_action(action_file, 5) == "continue",
    )
    check("H: file removed", not action_file.exists())
    action_file.write_text("cancel", encoding="utf-8")
    check(
        "H: cancel",
        public_search_probe.wait_for_manual_action(action_file, 5) == "cancel",
    )
    started = time.monotonic()
    check(
        "H: timeout",
        public_search_probe.wait_for_manual_action(action_file, 1) == "timeout",
    )
    check("H: timeout waited", time.monotonic() - started >= 0.9)
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# I — block classification
# ----------------------------------------------------------------------
def test_i_classify() -> None:
    check(
        "I: http 403",
        public_search_probe.classify_block("HTTP 403 — доступ ограничен")
        == "ip_block",
    )
    check(
        "I: http 429",
        public_search_probe.classify_block("HTTP 429 — доступ ограничен")
        == "ip_block",
    )
    check(
        "I: ip phrase",
        public_search_probe.classify_block(
            "На странице найдена фраза: «запросы, поступающие с вашего ip»"
        )
        == "ip_block",
    )
    check(
        "I: captcha phrase",
        public_search_probe.classify_block(
            "На странице найдена фраза: «подтвердите, что вы не робот»"
        )
        == "captcha",
    )
    check(
        "I: captcha node",
        public_search_probe.classify_block(
            "На странице найдено видимых элементов CAPTCHA: 1"
        )
        == "captcha",
    )
    check(
        "I: interactive",
        public_search_probe.classify_block("URL указывает на защитную страницу")
        == "interactive_check",
    )
    check("I: empty", public_search_probe.classify_block(None) == "")


# ----------------------------------------------------------------------
# J — manual pause sets and clears the state
# ----------------------------------------------------------------------
def test_j_pause() -> None:
    directory = temp_dir()
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
    finally:
        conn.close()
    action_file = db_path.with_suffix(".manual")
    state_path = directory / "manual_state.json"

    class FakeContext:
        def __init__(self):
            self.saved = None

        def storage_state(self, path):
            self.saved = path

    context = FakeContext()
    outcome: dict[str, str] = {}
    # A stale action from a previous scan must be ignored.
    action_file.write_text("continue", encoding="utf-8")

    def run() -> None:
        worker_conn = avito_db.connect(db_path)
        try:
            outcome["action"] = public_search_probe.handle_manual_pause(
                {"block_kind": "captcha"},
                context,
                worker_conn,
                7,
                action_file,
                state_path,
                10,
            )
        finally:
            worker_conn.close()

    thread = threading.Thread(target=run)
    thread.start()
    poll_conn = avito_db.connect(db_path)
    try:
        deadline = time.time() + 5
        state = {}
        while time.time() < deadline:
            state = avito_db.get_browser_manual_state(poll_conn)
            if state["state"] == "waiting":
                break
            time.sleep(0.05)
        check("J: waiting", state.get("state") == "waiting", str(state))
        check("J: reason", state.get("reason") == "captcha", str(state))
        check("J: scan id", state.get("scan_id") == 7, str(state))
        check("J: state saved", context.saved == str(state_path), str(context.saved))
        check(
            "J: stale action cleared",
            not action_file.exists(),
            str(action_file),
        )
        action_file.write_text("continue", encoding="utf-8")
        thread.join(10)
        check("J: action", outcome.get("action") == "continue", str(outcome))
        check(
            "J: cleared",
            avito_db.get_browser_manual_state(poll_conn)["state"] == "",
        )
    finally:
        poll_conn.close()
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# K — visible mode support
# ----------------------------------------------------------------------
def test_k_visible_support() -> None:
    with patch.object(public_search_probe.sys, "platform", "linux"):
        with patch.dict(os.environ, {}, clear=True):
            check(
                "K: linux no display",
                public_search_probe.visible_mode_supported() is False,
            )
        with patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
            check(
                "K: linux display",
                public_search_probe.visible_mode_supported() is True,
            )
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True):
            check(
                "K: linux wayland",
                public_search_probe.visible_mode_supported() is True,
            )
    with patch.object(public_search_probe.sys, "platform", "win32"):
        check(
            "K: windows",
            public_search_probe.visible_mode_supported() is True,
        )


# ----------------------------------------------------------------------
# K2 — visible mode without a display falls back to headless
# ----------------------------------------------------------------------
def test_k2_headless_fallback() -> None:
    with patch.object(public_search_probe.sys, "platform", "linux"):
        with patch.dict(os.environ, {}, clear=True):
            check(
                "K2: no display falls back",
                public_search_probe.resolve_headless(False) == (True, True),
            )
            check(
                "K2: headless stays headless",
                public_search_probe.resolve_headless(True) == (True, False),
            )
        with patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
            check(
                "K2: display keeps visible",
                public_search_probe.resolve_headless(False) == (False, False),
            )
    with patch.object(public_search_probe.sys, "platform", "win32"):
        check(
            "K2: windows keeps visible",
            public_search_probe.resolve_headless(False) == (False, False),
        )


# ----------------------------------------------------------------------
# L — UI markup
# ----------------------------------------------------------------------
def test_l_markup() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    for marker in (
        'id="browser-experimental"',
        'id="browser-form"',
        'id="browser-ua-override"',
        'id="browser-ua-preset"',
        'id="browser-ua-value"',
        'id="browser-visible"',
        'id="browser-diagnostics"',
        'id="manual-banner"',
        'id="manual-continue"',
        'id="manual-cancel"',
    ):
        check(f"L: markup {marker}", marker in html)
    for marker in (
        "async function loadBrowserSettings",
        "async function saveBrowserSettings",
        "function updateBrowserUaFields",
        "async function loadBrowserDiagnostics",
        "function renderManualState",
        "async function sendManualAction",
    ):
        check(f"L: js {marker}", marker in js)
    check(
        "L: warning text",
        "Эти параметры изменяют поведение браузера" in html,
    )


# ----------------------------------------------------------------------
# M — browser: settings and manual banner
# ----------------------------------------------------------------------
def test_m_browser() -> None:
    directory = temp_dir()
    app, db_path = make_app(directory)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        check("M: server started", False)
        return
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1400})
            page.goto(f"http://127.0.0.1:{PORT}/settings", wait_until="networkidle")
            page.wait_for_selector("#browser-experimental")
            check(
                "M: block visible",
                page.locator("#browser-experimental").is_visible(),
            )
            check(
                "M: ua off",
                page.is_checked("#browser-ua-override") is False,
            )
            page.check("#browser-ua-override")
            page.wait_for_selector("#browser-ua-fields:not(.hidden)")
            page.select_option("#browser-ua-preset", "custom")
            page.wait_for_selector("#browser-ua-custom-row:not(.hidden)")
            page.fill("#browser-ua-value", "Mozilla/5.0 CP31Test")
            page.check("#browser-visible")
            page.click("#browser-form button[type=submit]")
            page.wait_for_function(
                "document.querySelector('#browser-status').textContent.includes('сохранены')",
                timeout=10000,
            )
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#browser-experimental")
            check(
                "M: ua persisted",
                page.is_checked("#browser-ua-override") is True,
            )
            check(
                "M: visible persisted",
                page.is_checked("#browser-visible") is True,
            )
            check(
                "M: ua value persisted",
                page.input_value("#browser-ua-value") == "Mozilla/5.0 CP31Test",
                page.input_value("#browser-ua-value"),
            )

            # Simulate the collector waiting for manual interaction.
            conn = avito_db.connect(db_path)
            try:
                avito_db.set_browser_manual_state(conn, "waiting", "captcha", 1)
            finally:
                conn.close()
            page.goto(f"http://127.0.0.1:{PORT}/scheduler", wait_until="networkidle")
            page.wait_for_selector("#manual-banner:not(.hidden)", timeout=10000)
            check(
                "M: banner visible",
                page.locator("#manual-banner").is_visible(),
            )
            check(
                "M: reason shown",
                "CAPTCHA" in page.inner_text("#manual-reason"),
                page.inner_text("#manual-reason"),
            )
            page.click("#manual-continue")
            action_file = db_path.with_suffix(".manual")
            deadline = time.time() + 10
            while time.time() < deadline and not action_file.exists():
                time.sleep(0.05)
            check("M: action file", action_file.exists())
            check(
                "M: action content",
                action_file.exists()
                and action_file.read_text(encoding="utf-8") == "continue",
            )
            # Simulate the collector clearing the state after reading the file.
            conn = avito_db.connect(db_path)
            try:
                avito_db.clear_browser_manual_state(conn)
            finally:
                conn.close()
            page.wait_for_function(
                "document.querySelector('#manual-banner').classList.contains('hidden')",
                timeout=10000,
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# N — old settings are preserved
# ----------------------------------------------------------------------
def test_n_old_settings() -> None:
    directory = temp_dir()
    app, db_path = make_app(directory)
    with TestClient(app) as client:
        client.put(
            "/api/settings/browser",
            json={"ua_override": True, "user_agent": "UA/1", "visible": True},
        )
        storage = client.get("/api/settings/storage").json()
        check(
            "N: storage defaults",
            storage["results_retention_days"] == 7,
            str(storage),
        )
        telegram = client.get("/api/settings/telegram").json()
        check(
            "N: telegram untouched",
            telegram["token_configured"] is False,
            str(telegram),
        )
        ai = client.get("/api/settings/ai").json()
        check(
            "N: ai untouched",
            ai["api_key_configured"] is False,
            str(ai),
        )
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# O — 403/429 are classified and never retried
# ----------------------------------------------------------------------
def test_o_no_retry() -> None:
    check(
        "O: 403 ip_block",
        public_search_probe.classify_block("HTTP 403 — доступ ограничен")
        == "ip_block",
    )
    check(
        "O: 429 ip_block",
        public_search_probe.classify_block("HTTP 429 — доступ ограничен")
        == "ip_block",
    )
    source = (ROOT / "public_search_probe.py").read_text(encoding="utf-8")
    check(
        "O: no retry loop on block",
        "while True" not in source.split("def main()")[1][:20000]
        or "stop_reason = \"blocked\"" in source,
    )
    check(
        "O: collector supports proxy index",
        "--proxy-index" in source,
    )
    check(
        "O: collector does not switch proxies itself",
        "build_attempts" not in source and "should_switch" not in source,
    )


def main() -> int:
    logging.getLogger("avito_maintenance").handlers.clear()
    logging.getLogger("avito_maintenance").addHandler(logging.NullHandler())
    logging.getLogger("avito_maintenance").propagate = False

    test_a_defaults()
    test_b_save()
    test_c_validation()
    test_d_command()
    test_e_runner_settings()
    test_f_manual_state()
    test_g_manual_api()
    test_h_wait()
    test_i_classify()
    test_j_pause()
    test_k_visible_support()
    test_k2_headless_fallback()
    test_l_markup()
    test_m_browser()
    test_n_old_settings()
    test_o_no_retry()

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
