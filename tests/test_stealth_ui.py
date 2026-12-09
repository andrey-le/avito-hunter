# -*- coding: utf-8 -*-
"""Tests for the Stealth block on the scheduler page.

Uses a temporary database, a local uvicorn server and headless Chromium.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

PORT = 8797
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details if not condition else "")


def write_diagnostics(work: Path, payload: dict) -> None:
    diagnostics = work / "results" / "diagnostics"
    diagnostics.mkdir(parents=True, exist_ok=True)
    (diagnostics / "super_debug_run-1.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def sample_payload() -> dict:
    return {
        "run_id": "run-1",
        "environment": {"os": "Windows"},
        "stealth": {
            "available": True,
            "enabled": True,
            "package_version": "2.0.3",
            "profile": {
                "id": "avito-hunter-static",
                "version": "1.0.0",
                "platform": "windows",
                "arch": "x86_64",
                "validation": {"status": "ok", "errors": [], "warnings": []},
            },
            "components": [
                {
                    "name": "navigator_webdriver",
                    "enabled": True,
                    "applied": True,
                    "applied_via": ["init_script", "cli_arg"],
                    "verified": True,
                    "script": "navigator_webdriver",
                },
                {
                    "name": "navigator_platform",
                    "enabled": True,
                    "applied": True,
                    "applied_via": ["init_script"],
                    "verified": True,
                    "script": "navigator_platform",
                },
                {
                    "name": "chrome_runtime",
                    "enabled": False,
                    "applied": False,
                    "initialization_status": "disabled",
                    "script": "chrome_runtime",
                },
            ],
        },
        "stealth_verification": {
            "status": "partially_verified",
            "checks": [
                {
                    "component": "navigator_platform",
                    "property": "navigator.platform",
                    "expected": "Win32",
                    "observed": "Win32",
                    "result": "matches",
                },
                {
                    "component": "navigator_hardware_concurrency",
                    "property": "navigator_hardware_concurrency",
                    "expected": "script in payload",
                    "observed": "script absent",
                    "result": "not_applied",
                },
            ],
            "observations": {},
        },
    }


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="stealth_ui_"))
    db = work / "stealth.db"
    conn = avito_db.connect(db)
    try:
        avito_db.init_db(conn)
    finally:
        conn.close()
    write_diagnostics(work, sample_payload())

    app = web_app.create_app(db, start_scheduler=False, auth_required=False)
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
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{PORT}/scheduler", wait_until="load")
                page.wait_for_selector("#stealth-content table", timeout=15000)

                check(
                    "A: block present",
                    page.locator("#stealth-block").count() == 1,
                )
                text = page.inner_text("#stealth-content")
                check("A: profile id", "avito-hunter-static" in text, text[:200])
                check("A: profile version", "1.0.0" in text)
                check("A: package version", "2.0.3" in text)
                check("A: platform", "windows" in text and "x86_64" in text)
                check(
                    "A: run time",
                    "диагностический запуск" in text.lower(),
                    text[:200],
                )

                item = page.locator(".stealth-meta-item").first
                label_box = item.locator(".label").bounding_box()
                value_box = item.locator(".value").bounding_box()
                check(
                    "A: label above value",
                    bool(label_box and value_box)
                    and value_box["y"] >= label_box["y"] + label_box["height"] - 1,
                    f"{label_box} / {value_box}",
                )

                check(
                    "B: changed values table",
                    page.locator("#stealth-content table").count() >= 2,
                )
                check(
                    "B: applied status",
                    page.locator("#stealth-content .badge.ok").count() >= 1,
                )
                check(
                    "B: not applied status",
                    page.locator("#stealth-content .badge.warn").count() >= 1,
                )
                check(
                    "B: active component",
                    "navigator_webdriver" in text,
                )
                check(
                    "B: disabled section",
                    page.locator("#stealth-content details").count() == 1,
                )
                details_text = page.text_content("#stealth-content details") or ""
                check("B: disabled component listed", "chrome_runtime" in details_text)

                # A newer file without the stealth section must not look like success.
                diagnostics = work / "results" / "diagnostics"
                (diagnostics / "super_debug_old.json").write_text(
                    json.dumps({"run_id": "old"}), encoding="utf-8"
                )
                page.reload(wait_until="load")
                page.wait_for_selector("#stealth-content", timeout=15000)
                page.wait_for_timeout(500)
                text = page.inner_text("#stealth-content")
                check("C: missing stealth is not success", "Нет данных" in text, text[:200])
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        shutil.rmtree(work, ignore_errors=True)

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
