#!/usr/bin/env python3
"""Tests A–J for CP-2.1: storage settings UI and API.

All tests use temporary databases and directories.  The production database
and production results/backups are never touched.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
import scheduler  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
PORT = 8793


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def temp_dir(prefix: str = "cp21_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def set_mtime(path: Path, days_ago: float) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).timestamp()
    os.utime(path, (stamp, stamp))


def write(path: Path, data: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    return path


def make_app(directory: Path, logger=None):
    db_path = directory / "avito_hunter.db"
    return web_app.create_app(db_path, logger=logger), db_path


# ----------------------------------------------------------------------
# A — defaults
# ----------------------------------------------------------------------
def test_a_defaults() -> None:
    directory = temp_dir()
    app, _ = make_app(directory)
    with TestClient(app) as client:
        response = client.get("/api/settings/storage")
        check("A: 200", response.status_code == 200, response.text)
        data = response.json()
        check("A: log bytes", data["log_max_bytes"] == 5 * 1024 * 1024, str(data))
        check("A: log count", data["log_backup_count"] == 5, str(data))
        check("A: results days", data["results_retention_days"] == 7, str(data))
        check(
            "A: results bytes",
            data["results_max_bytes"] == 5 * 1024 ** 3,
            str(data),
        )
        check("A: backups days", data["backups_retention_days"] == 30, str(data))
        check("A: backups keep", data["backups_keep_last"] == 3, str(data))
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# B — save each parameter
# ----------------------------------------------------------------------
def test_b_save_each() -> None:
    directory = temp_dir()
    app, db_path = make_app(directory)
    values = {
        "log_max_bytes": 8 * 1024 * 1024,
        "log_backup_count": 4,
        "results_retention_days": 10,
        "results_max_bytes": 2 * 1024 ** 3,
        "backups_retention_days": 45,
        "backups_keep_last": 6,
    }
    with TestClient(app) as client:
        for key, value in values.items():
            response = client.put("/api/settings/storage", json={key: value})
            check(f"B: save {key} 200", response.status_code == 200, response.text)
            check(f"B: save {key} value", response.json()[key] == value, response.text)
        persisted = client.get("/api/settings/storage").json()
        check("B: all persisted", persisted == values, str(persisted))
    conn = avito_db.connect(db_path)
    try:
        stored = avito_db.get_storage_settings(conn)
        check("B: db persisted", stored == values, str(stored))
    finally:
        conn.close()
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# C — validation
# ----------------------------------------------------------------------
def test_c_validation() -> None:
    directory = temp_dir()
    app, _ = make_app(directory)
    invalid = [
        {"log_max_bytes": 0},
        {"log_max_bytes": -1},
        {"log_max_bytes": 2 * 1024 ** 3},
        {"log_backup_count": 0},
        {"log_backup_count": 51},
        {"results_retention_days": -1},
        {"results_retention_days": 4000},
        {"results_max_bytes": -1},
        {"backups_retention_days": -5},
        {"backups_keep_last": 0},
        {"backups_keep_last": 101},
        {"log_backup_count": "abc"},
    ]
    with TestClient(app) as client:
        for payload in invalid:
            response = client.put("/api/settings/storage", json=payload)
            check(
                f"C: rejects {payload}",
                response.status_code == 422,
                f"{response.status_code} {response.text[:120]}",
            )
        # Zero is valid for retention and results size.
        response = client.put(
            "/api/settings/storage",
            json={"results_retention_days": 0, "results_max_bytes": 0},
        )
        check("C: zero retention allowed", response.status_code == 200, response.text)
        check("C: zero stored", response.json()["results_retention_days"] == 0)
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# D — log settings applied without restart
# ----------------------------------------------------------------------
def test_d_apply_log_settings() -> None:
    directory = temp_dir()
    log_path = directory / "scheduler.log"
    logger = logging.getLogger("cp21-apply")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = scheduler.SafeRotatingFileHandler(
        log_path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    logger.addHandler(handler)
    try:
        app, _ = make_app(directory, logger=logger)
        with TestClient(app) as client:
            response = client.put(
                "/api/settings/storage",
                json={"log_max_bytes": 9 * 1024 * 1024, "log_backup_count": 7},
            )
            check("D: save 200", response.status_code == 200, response.text)
            check(
                "D: maxBytes applied",
                handler.maxBytes == 9 * 1024 * 1024,
                str(handler.maxBytes),
            )
            check(
                "D: backupCount applied",
                handler.backupCount == 7,
                str(handler.backupCount),
            )
    finally:
        logger.removeHandler(handler)
        handler.close()
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# E — status includes storage state and stays backward compatible
# ----------------------------------------------------------------------
def test_e_status() -> None:
    directory = temp_dir()
    results = directory / "results"
    backups = directory / "backups"
    write(results / "page_1.html", "x" * 100)
    write(results / "stage8_dashboard.png", "y" * 50)
    write(backups / "avito_hunter_20260101_000000.db", "z" * 10)
    log_path = directory / "scheduler.log"
    collector_log = directory / "scheduler_collector.log"
    write(log_path, "a" * 200)
    write(collector_log, "b" * 300)
    write(directory / "scheduler.log.1", "c" * 10)
    original_log = web_app.SCHEDULER_LOG
    original_collector = scheduler.COLLECTOR_LOG_PATH
    web_app.SCHEDULER_LOG = log_path
    scheduler.COLLECTOR_LOG_PATH = collector_log
    try:
        app, _ = make_app(directory)
        with TestClient(app) as client:
            response = client.get("/api/maintenance/status")
            check("E: 200", response.status_code == 200, response.text)
            data = response.json()
            for key in (
                "counts",
                "preserved",
                "total_accumulated",
                "can_cleanup",
                "reason",
                "storage",
                "storage_state",
            ):
                check(f"E: key {key}", key in data, str(sorted(data.keys())))
            state = data["storage_state"]
            check("E: scheduler log size", state["scheduler_log_bytes"] == 200, str(state))
            check("E: collector log size", state["collector_log_bytes"] == 300, str(state))
            check("E: archive count", state["log_archive_count"] == 1, str(state))
            check("E: results bytes", state["results_bytes"] == 150, str(state))
            check("E: results files", state["results_files"] == 2, str(state))
            check("E: backups bytes", state["backups_bytes"] == 10, str(state))
            check("E: backups count", state["backups_count"] == 1, str(state))
            check("E: backups valid", state["backups_valid"] == 0, str(state))
            check(
                "E: last maintenance",
                bool(state["last_maintenance_at"]),
                str(state),
            )
    finally:
        web_app.SCHEDULER_LOG = original_log
        scheduler.COLLECTOR_LOG_PATH = original_collector
        shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# F — maintenance updates statistics
# ----------------------------------------------------------------------
def test_f_prune_updates_stats() -> None:
    directory = temp_dir()
    results = directory / "results"
    app, _ = make_app(directory)
    with TestClient(app) as client:
        # Create the artifacts after the startup maintenance has run, so the
        # test measures the explicit prune call.
        old = write(results / "page_1.html", "x" * 100)
        set_mtime(old, 30)
        fresh = write(results / "page_1.json", "y" * 50)
        user = write(results / "stage8_dashboard.png", "z" * 20)
        set_mtime(user, 30)
        before = client.get("/api/maintenance/status").json()["storage_state"]
        check("F: before files", before["results_files"] == 3, str(before))
        response = client.post("/api/maintenance/prune")
        check("F: prune 200", response.status_code == 200, response.text)
        result = response.json()
        check("F: one deleted", result["results"]["deleted"] == 1, str(result))
        check("F: freed bytes", result["results"]["freed_bytes"] == 100, str(result))
        check("F: old removed", not old.exists())
        check("F: fresh kept", fresh.exists())
        check("F: user file kept", user.exists())
        after = client.get("/api/maintenance/status").json()["storage_state"]
        check("F: after files", after["results_files"] == 2, str(after))
        check(
            "F: last maintenance set",
            bool(after["last_maintenance_at"]),
            str(after),
        )
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# G — protected files are not deleted
# ----------------------------------------------------------------------
def test_g_protected_files() -> None:
    directory = temp_dir()
    results = directory / "results"
    fresh = write(results / "page_1.html", "x" * 100)
    user = write(results / "notes.txt", "y" * 100)
    set_mtime(user, 60)
    app, _ = make_app(directory)
    with TestClient(app) as client:
        response = client.post("/api/maintenance/prune")
        check("G: prune 200", response.status_code == 200, response.text)
        check("G: fresh kept", fresh.exists())
        check("G: user file kept", user.exists())
        check(
            "G: nothing deleted",
            response.json()["results"]["deleted"] == 0,
            response.text,
        )
    shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# H — UI markup
# ----------------------------------------------------------------------
def test_h_markup() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    for marker in (
        'id="storage-settings"',
        'id="storage-form"',
        'id="storage-log-mb"',
        'id="storage-log-count"',
        'id="storage-results-days"',
        'id="storage-results-gb"',
        'id="storage-backups-days"',
        'id="storage-backups-keep"',
        'id="storage-state"',
        'id="storage-prune"',
        'id="storage-prune-modal"',
        'id="storage-prune-confirm"',
        'id="storage-result"',
    ):
        check(f"H: markup {marker}", marker in html)
    for marker in (
        "function formatBytes",
        "function renderStorageState",
        "async function loadStorageSettings",
        "async function saveStorageSettings",
        "async function runStorageMaintenance",
        "function renderStorageResult",
    ):
        check(f"H: js {marker}", marker in js)
    check(
        "H: settings page loads storage",
        "await loadStorageSettings()" in js,
    )


# ----------------------------------------------------------------------
# I — browser: display, change, save, maintenance
# ----------------------------------------------------------------------
def test_i_browser() -> None:
    directory = temp_dir()
    results = directory / "results"
    old = write(results / "page_1.html", "x" * 100)
    set_mtime(old, 30)
    app, _ = make_app(directory)
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        check("I: server started", False)
        return
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1200})
            page.goto(f"http://127.0.0.1:{PORT}/settings", wait_until="networkidle")
            page.wait_for_selector("#storage-settings")
            check(
                "I: block visible",
                page.locator("#storage-settings").is_visible(),
            )
            check(
                "I: default log mb",
                page.input_value("#storage-log-mb") == "5",
                page.input_value("#storage-log-mb"),
            )
            check(
                "I: default results days",
                page.input_value("#storage-results-days") == "7",
                page.input_value("#storage-results-days"),
            )
            check(
                "I: state cards",
                page.locator("#storage-state .stat").count() >= 6,
                str(page.locator("#storage-state .stat").count()),
            )

            page.fill("#storage-log-mb", "8")
            page.fill("#storage-log-count", "4")
            page.fill("#storage-results-days", "12")
            page.fill("#storage-results-gb", "2")
            page.fill("#storage-backups-days", "40")
            page.fill("#storage-backups-keep", "6")
            page.click("#storage-form button[type=submit]")
            page.wait_for_function(
                "document.querySelector('#storage-status').textContent.includes('сохранены')",
                timeout=10000,
            )
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#storage-settings")
            check(
                "I: saved log mb",
                page.input_value("#storage-log-mb") == "8",
                page.input_value("#storage-log-mb"),
            )
            check(
                "I: saved results days",
                page.input_value("#storage-results-days") == "12",
                page.input_value("#storage-results-days"),
            )
            check(
                "I: saved backups keep",
                page.input_value("#storage-backups-keep") == "6",
                page.input_value("#storage-backups-keep"),
            )

            page.click("#storage-prune")
            page.wait_for_selector("#storage-prune-modal:not(.hidden)")
            page.click("#storage-prune-confirm")
            page.wait_for_selector("#storage-result:not(.hidden)", timeout=10000)
            result_text = page.inner_text("#storage-result")
            check(
                "I: result mentions deleted",
                "Удалено файлов результатов" in result_text,
                result_text[:200],
            )
            check(
                "I: result mentions backups",
                "Удалено резервных копий" in result_text,
                result_text[:200],
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        shutil.rmtree(directory, ignore_errors=True)


# ----------------------------------------------------------------------
# J — old API response keys are preserved
# ----------------------------------------------------------------------
def test_j_compatibility() -> None:
    directory = temp_dir()
    app, _ = make_app(directory)
    with TestClient(app) as client:
        data = client.get("/api/maintenance/status").json()
        check("J: counts", isinstance(data.get("counts"), dict))
        check("J: preserved", isinstance(data.get("preserved"), dict))
        check("J: total", isinstance(data.get("total_accumulated"), int))
        check("J: can_cleanup", isinstance(data.get("can_cleanup"), bool))
        check("J: storage settings", isinstance(data.get("storage"), dict))
        check(
            "J: storage has all keys",
            set(data["storage"]) == {
                "results_retention_days",
                "results_max_bytes",
                "backups_retention_days",
                "backups_keep_last",
                "log_max_bytes",
                "log_backup_count",
            },
            str(data["storage"]),
        )
        check(
            "J: storage_state has all keys",
            set(data["storage_state"]) == {
                "scheduler_log_bytes",
                "collector_log_bytes",
                "log_archive_count",
                "results_bytes",
                "results_files",
                "backups_bytes",
                "backups_count",
                "backups_valid",
                "last_maintenance_at",
            },
            str(data["storage_state"]),
        )
    shutil.rmtree(directory, ignore_errors=True)


def main() -> int:
    logging.getLogger("avito_maintenance").handlers.clear()
    logging.getLogger("avito_maintenance").addHandler(logging.NullHandler())
    logging.getLogger("avito_maintenance").propagate = False

    test_a_defaults()
    test_b_save_each()
    test_c_validation()
    test_d_apply_log_settings()
    test_e_status()
    test_f_prune_updates_stats()
    test_g_protected_files()
    test_h_markup()
    test_i_browser()
    test_j_compatibility()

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
