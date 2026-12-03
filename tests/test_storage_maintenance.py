#!/usr/bin/env python3
"""Tests A–R for CP-2: log rotation, results/backups pruning, paths.

All tests use temporary directories and temporary SQLite databases.  The
production database and real user files are never touched.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
import scheduler  # noqa: E402
import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def temp_dir(prefix: str = "cp2_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def set_mtime(path: Path, days_ago: float) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).timestamp()
    os.utime(path, (stamp, stamp))


def write(path: Path, data: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    return path


def make_backup(path: Path, days_ago: float) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE t(x)")
        conn.commit()
    finally:
        conn.close()
    set_mtime(path, days_ago)
    return path


# ----------------------------------------------------------------------
# A — RotatingFileHandler bounds the log
# ----------------------------------------------------------------------
def test_a_log_rotation() -> None:
    directory = temp_dir("cp2_log_")
    log_path = directory / "scheduler.log"
    handler = scheduler.SafeRotatingFileHandler(
        log_path, maxBytes=500, backupCount=3, encoding="utf-8"
    )
    logger = logging.getLogger("cp2-rotation-test")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        for index in range(200):
            logger.info("message %s with padding to grow the file", index)
    finally:
        logger.removeHandler(handler)
        handler.close()
    files = sorted(path.name for path in directory.iterdir())
    check("A: main log exists", "scheduler.log" in files, str(files))
    backups = [name for name in files if name.startswith("scheduler.log.")]
    check("A: backup count bounded", len(backups) <= 3, str(backups))
    check("A: at least one backup", len(backups) >= 1, str(backups))
    sizes = [path.stat().st_size for path in directory.iterdir()]
    check("A: every file bounded", max(sizes) <= 600, str(sizes))
    check(
        "A: no duplicate handlers",
        len(logger.handlers) == 0,
        str(logger.handlers),
    )


# ----------------------------------------------------------------------
# B — collector log rotation
# ----------------------------------------------------------------------
def test_b_collector_rotation() -> None:
    directory = temp_dir("cp2_collector_")
    log_path = directory / "scheduler_collector.log"
    write(log_path, "x" * 2000)
    check(
        "B: rotates large file",
        scheduler.rotate_log_file(log_path, max_bytes=1000, backup_count=2),
    )
    check("B: backup created", (directory / "scheduler_collector.log.1").exists())
    check("B: main removed", not log_path.exists())
    write(log_path, "y" * 2000)
    check(
        "B: second rotation",
        scheduler.rotate_log_file(log_path, max_bytes=1000, backup_count=2),
    )
    check(
        "B: backup count bounded",
        len(list(directory.glob("scheduler_collector.log.*"))) <= 2,
        str(sorted(p.name for p in directory.iterdir())),
    )
    write(log_path, "small")
    check(
        "B: small file not rotated",
        scheduler.rotate_log_file(log_path, max_bytes=1000, backup_count=2)
        is False,
    )
    check(
        "B: missing file is a no-op",
        scheduler.rotate_log_file(
            directory / "missing.log", max_bytes=1000, backup_count=2
        )
        is False,
    )


# ----------------------------------------------------------------------
# C — results age cleanup
# ----------------------------------------------------------------------
def test_c_results_age() -> None:
    directory = temp_dir("cp2_results_")
    results = directory / "results"
    diagnostics = results / "diagnostics"
    old = write(results / "page_1.html", "old")
    old_png = write(results / "page_1.png", "old")
    old_report = write(results / "report.json", "old")
    old_diag = write(diagnostics / "page_1.html", "old")
    fresh = write(results / "page_1.json", "fresh")
    for path in (old, old_png, old_report, old_diag):
        set_mtime(path, 10)
    stats = maintenance.prune_results(results, retention_days=7)
    check("C: deleted old", stats["deleted"] == 4, str(stats))
    check("C: freed bytes", stats["freed_bytes"] == 12, str(stats))
    check("C: fresh kept", fresh.exists())
    check("C: old removed", not old.exists() and not old_diag.exists())
    check("C: no errors", not stats["errors"], str(stats["errors"]))


# ----------------------------------------------------------------------
# D — results total size limit
# ----------------------------------------------------------------------
def test_d_results_size() -> None:
    directory = temp_dir("cp2_size_")
    results = directory / "results"
    paths = []
    for index in range(5):
        path = write(results / f"page_{index + 1}.json", "x" * 100)
        set_mtime(path, 10 - index)  # page_1 is the oldest
        paths.append(path)
    stats = maintenance.prune_results(
        results, retention_days=3650, max_bytes=250
    )
    check("D: deleted enough", stats["deleted"] == 3, str(stats))
    check("D: under limit", stats["total_bytes"] <= 250, str(stats))
    check("D: oldest removed first", not paths[0].exists())
    check("D: newest kept", paths[-1].exists())


# ----------------------------------------------------------------------
# E — active collection protection
# ----------------------------------------------------------------------
def test_e_active_scan() -> None:
    directory = temp_dir("cp2_active_")
    results = directory / "results"
    old = write(results / "page_1.html", "old")
    set_mtime(old, 30)
    stats = maintenance.prune_results(results, retention_days=7, active_scan=True)
    check("E: nothing deleted", stats["deleted"] == 0, str(stats))
    check("E: skipped reason", stats["skipped"] == "active_scan", str(stats))
    check("E: file kept", old.exists())


# ----------------------------------------------------------------------
# F — missing results directory
# ----------------------------------------------------------------------
def test_f_missing_dir() -> None:
    directory = temp_dir("cp2_missing_")
    stats = maintenance.prune_results(directory / "nope", retention_days=7)
    check("F: skipped", stats["skipped"] == "missing_dir", str(stats))
    check("F: no deletion", stats["deleted"] == 0)
    check("F: no errors", not stats["errors"])


# ----------------------------------------------------------------------
# G — non-app files are never deleted
# ----------------------------------------------------------------------
def test_g_user_files() -> None:
    directory = temp_dir("cp2_user_")
    results = directory / "results"
    screenshot = write(results / "stage8_dashboard.png", "shot")
    note = write(results / "notes.txt", "note")
    nested = write(results / "custom" / "page_1.html", "custom")
    for path in (screenshot, note, nested):
        set_mtime(path, 60)
    stats = maintenance.prune_results(results, retention_days=7)
    check("G: nothing deleted", stats["deleted"] == 0, str(stats))
    check("G: screenshot kept", screenshot.exists())
    check("G: note kept", note.exists())
    check("G: nested custom kept", nested.exists())


# ----------------------------------------------------------------------
# H — SQLite history is not touched
# ----------------------------------------------------------------------
def test_h_sqlite_history() -> None:
    directory = temp_dir("cp2_db_")
    db_path = directory / "avito_hunter.db"
    results = directory / "results"
    write(results / "page_1.html", "old")
    set_mtime(results / "page_1.html", 30)
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "CP2", "https://example.test/1", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        stats = avito_db.import_announcements(
            conn,
            [
                {
                    "id": "cp2-1",
                    "title": "Listing",
                    "price": 100,
                    "link": "https://www.avito.ru/item/cp2-1",
                    "location": "Уфа",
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
            new_listings=stats["new_listings"],
            errors=[],
        )
        before = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("listings", "scan_history", "search_queries")
        }
        maintenance.prune_results(results, retention_days=7)
        after = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
        check("H: counts unchanged", before == after, f"{before} != {after}")
        check(
            "H: integrity",
            conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — backup cleanup
# ----------------------------------------------------------------------
def test_i_backups() -> None:
    directory = temp_dir("cp2_backups_")
    backups = directory / "backups"
    backups.mkdir()
    managed = [
        make_backup(backups / f"avito_hunter_2026010{index}_000000.db", 40 - index)
        for index in range(1, 6)
    ]
    manual = make_backup(
        backups / "avito_hunter_20260101_000000_stage8_before.db", 40
    )
    stats = maintenance.prune_backups(
        backups, db_stem="avito_hunter", retention_days=30, keep_last=3
    )
    check("I: deleted old managed", stats["deleted"] == 2, str(stats))
    check("I: three kept", stats["kept"] == 3, str(stats))
    check("I: newest kept", managed[-1].exists())
    check("I: manual kept", manual.exists())
    check("I: oldest removed", not managed[0].exists())


# ----------------------------------------------------------------------
# J — no valid backup means no deletion
# ----------------------------------------------------------------------
def test_j_no_valid_backup() -> None:
    directory = temp_dir("cp2_invalid_")
    backups = directory / "backups"
    backups.mkdir()
    for index in range(1, 4):
        path = backups / f"avito_hunter_2026010{index}_000000.db"
        path.write_bytes(b"not a database")
        set_mtime(path, 40)
    stats = maintenance.prune_backups(
        backups, db_stem="avito_hunter", retention_days=30, keep_last=1
    )
    check("J: skipped", stats["skipped"] == "no_valid_backup", str(stats))
    check("J: nothing deleted", stats["deleted"] == 0, str(stats))
    check(
        "J: files kept",
        len(list(backups.glob("*.db"))) == 3,
        str(sorted(p.name for p in backups.iterdir())),
    )


# ----------------------------------------------------------------------
# K — log tail
# ----------------------------------------------------------------------
def test_k_log_tail() -> None:
    directory = temp_dir("cp2_tail_")
    log_path = directory / "scheduler.log"
    log_path.write_text(
        "\n".join(f"line {index}" for index in range(10000)), encoding="utf-8"
    )
    tail = web_app.read_log_tail(log_path, 5)
    check("K: five lines", len(tail) == 5, str(tail))
    check("K: last line", tail[-1] == "line 9999", str(tail))
    check("K: first line", tail[0] == "line 9995", str(tail))
    check("K: missing file", web_app.read_log_tail(directory / "nope.log", 5) == [])
    empty = directory / "empty.log"
    empty.write_text("", encoding="utf-8")
    check("K: empty file", web_app.read_log_tail(empty, 5) == [])
    check(
        "K: max lines respected",
        len(web_app.read_log_tail(log_path, 2000)) == 2000,
    )


# ----------------------------------------------------------------------
# L — default paths do not depend on the working directory
# ----------------------------------------------------------------------
def test_l_cwd_independence() -> None:
    check(
        "L: default db is absolute",
        avito_db.DEFAULT_DB_PATH.is_absolute(),
        str(avito_db.DEFAULT_DB_PATH),
    )
    check(
        "L: default db is in project",
        avito_db.DEFAULT_DB_PATH == ROOT / "avito_hunter.db",
        str(avito_db.DEFAULT_DB_PATH),
    )
    directory = temp_dir("cp2_cwd_")
    code = (
        "import sys; "
        f"sys.path.insert(0, r'{ROOT}'); "
        "import avito_db; print(avito_db.DEFAULT_DB_PATH)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(directory),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check("L: child exit 0", result.returncode == 0, result.stderr)
    printed = Path(result.stdout.strip())
    check("L: child absolute", printed.is_absolute(), str(printed))
    check("L: child project path", printed == ROOT / "avito_hunter.db", str(printed))
    check(
        "L: no db created in cwd",
        not (directory / "avito_hunter.db").exists(),
    )


# ----------------------------------------------------------------------
# M — spaces and Cyrillic in paths
# ----------------------------------------------------------------------
def test_m_unicode_paths() -> None:
    directory = temp_dir("cp2_unicode_")
    weird = directory / "папка с пробелами" / "данные"
    weird.mkdir(parents=True)
    db_path = weird / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        avito_db.set_app_setting(conn, "cp2_key", "значение")
    finally:
        conn.close()
    check("M: db created", db_path.exists())
    conn = avito_db.connect(db_path)
    try:
        check(
            "M: value roundtrip",
            avito_db.get_app_setting(conn, "cp2_key") == "значение",
        )
    finally:
        conn.close()
    results = weird / "results"
    write(results / "page_1.html", "old")
    set_mtime(results / "page_1.html", 30)
    stats = maintenance.prune_results(results, retention_days=7)
    check("M: prune works", stats["deleted"] == 1, str(stats))


# ----------------------------------------------------------------------
# N — smoke script uses an absolute path
# ----------------------------------------------------------------------
def test_n_smoke_script() -> None:
    source = (ROOT / "_smoke_web.py").read_text(encoding="utf-8")
    check("N: uses __file__", "__file__" in source)
    check("N: no bare relative db", "create_app('avito_hunter.db')" not in source)


# ----------------------------------------------------------------------
# O — storage settings
# ----------------------------------------------------------------------
def test_o_storage_settings() -> None:
    directory = temp_dir("cp2_settings_")
    conn = avito_db.connect(directory / "avito_hunter.db")
    try:
        avito_db.init_db(conn)
        defaults = avito_db.get_storage_settings(conn)
        check("O: results days", defaults["results_retention_days"] == 7)
        check("O: results bytes", defaults["results_max_bytes"] == 5 * 1024 ** 3)
        check("O: backups days", defaults["backups_retention_days"] == 30)
        check("O: keep last", defaults["backups_keep_last"] == 3)
        check("O: log bytes", defaults["log_max_bytes"] == 5 * 1024 * 1024)
        check("O: log backups", defaults["log_backup_count"] == 5)

        updated = avito_db.set_storage_settings(
            conn, results_retention_days=14, backups_keep_last=5
        )
        check("O: updated days", updated["results_retention_days"] == 14)
        check("O: updated keep", updated["backups_keep_last"] == 5)
        check(
            "O: persisted",
            avito_db.get_storage_settings(conn)["results_retention_days"] == 14,
        )
        for bad in (
            {"results_retention_days": -1},
            {"backups_keep_last": 0},
            {"log_backup_count": 0},
            {"unknown": 1},
        ):
            try:
                avito_db.set_storage_settings(conn, **bad)
                check(f"O: rejects {bad}", False)
            except ValueError:
                check(f"O: rejects {bad}", True)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# P — storage maintenance is single-flight and idempotent
# ----------------------------------------------------------------------
def test_p_single_flight() -> None:
    directory = temp_dir("cp2_lock_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
    finally:
        conn.close()
    acquired = maintenance._STORAGE_LOCK.acquire(blocking=False)
    check("P: lock acquired", acquired)
    try:
        result = maintenance.run_storage_maintenance(db_path)
        check("P: skipped", result.get("skipped") == "in_progress", str(result))
    finally:
        maintenance._STORAGE_LOCK.release()
    first = maintenance.run_storage_maintenance(db_path)
    second = maintenance.run_storage_maintenance(db_path)
    check("P: first runs", "results" in first, str(first))
    check("P: second runs", "results" in second, str(second))
    check(
        "P: idempotent",
        first["results"]["deleted"] == second["results"]["deleted"] == 0,
        f"{first} / {second}",
    )


# ----------------------------------------------------------------------
# Q — cleanup_database includes storage maintenance
# ----------------------------------------------------------------------
def test_q_cleanup_integration() -> None:
    directory = temp_dir("cp2_cleanup_")
    db_path = directory / "avito_hunter.db"
    backups = directory / "backups"
    results = directory / "results"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "CP2 cleanup", "https://example.test/1", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "cp2-clean-1",
                    "title": "Listing",
                    "price": 100,
                    "link": "https://www.avito.ru/item/cp2-clean-1",
                    "location": "Уфа",
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn, scan_id, status="success", cards_found=1, new_listings=1, errors=[]
        )
    finally:
        conn.close()
    write(results / "page_1.html", "old")
    set_mtime(results / "page_1.html", 30)
    result = maintenance.cleanup_database(
        db_path, backups_dir=backups, lock_path=db_path.with_suffix(".lock")
    )
    check("Q: cleanup ok", result["integrity_check"] == "ok", str(result))
    check("Q: storage block", "storage" in result, str(result.keys()))
    check(
        "Q: results pruned",
        result["storage"]["results"]["deleted"] == 1,
        str(result["storage"]),
    )
    check("Q: backup created", Path(result["backup_path"]).exists())
    check(
        "Q: backup kept",
        result["storage"]["backups"]["deleted"] == 0,
        str(result["storage"]),
    )


# ----------------------------------------------------------------------
# R — API returns a bounded log tail
# ----------------------------------------------------------------------
def test_r_api_log_tail() -> None:
    directory = temp_dir("cp2_api_")
    db_path = directory / "avito_hunter.db"
    log_path = directory / "scheduler.log"
    log_path.write_text(
        "\n".join(f"line {index}" for index in range(5000)), encoding="utf-8"
    )
    original = web_app.SCHEDULER_LOG
    web_app.SCHEDULER_LOG = log_path
    try:
        app = web_app.create_app(db_path)
        with TestClient(app) as client:
            response = client.get("/api/scheduler/log")
            check("R: default 200", response.status_code == 200, response.text)
            lines = response.json()["lines"]
            check("R: default lines", len(lines) == 200, str(len(lines)))
            check("R: last line", lines[-1] == "line 4999", str(lines[-1]))
            response = client.get("/api/scheduler/log?lines=5")
            check("R: custom lines", len(response.json()["lines"]) == 5)
            response = client.get("/api/scheduler/log?lines=0")
            check("R: zero rejected", response.status_code == 422, response.text)
            response = client.get("/api/scheduler/log?lines=5000")
            check("R: too many rejected", response.status_code == 422, response.text)
    finally:
        web_app.SCHEDULER_LOG = original


def main() -> int:
    logging.getLogger("avito_maintenance").handlers.clear()
    logging.getLogger("avito_maintenance").addHandler(logging.NullHandler())
    logging.getLogger("avito_maintenance").propagate = False

    test_a_log_rotation()
    test_b_collector_rotation()
    test_c_results_age()
    test_d_results_size()
    test_e_active_scan()
    test_f_missing_dir()
    test_g_user_files()
    test_h_sqlite_history()
    test_i_backups()
    test_j_no_valid_backup()
    test_k_log_tail()
    test_l_cwd_independence()
    test_m_unicode_paths()
    test_n_smoke_script()
    test_o_storage_settings()
    test_p_single_flight()
    test_q_cleanup_integration()
    test_r_api_log_tail()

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
