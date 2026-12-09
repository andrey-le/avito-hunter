#!/usr/bin/env python3
"""Integration tests for CP-3 data-directory behaviour."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app_paths  # noqa: E402
import avito_db  # noqa: E402
import maintenance  # noqa: E402
import scheduler  # noqa: E402
import scheduler_manager  # noqa: E402
import secret_store  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def announcement(avito_id: str = "cp3-1") -> dict:
    return {
        "id": avito_id,
        "title": f"CP3 {avito_id}",
        "price": 100,
        "link": f"https://www.avito.ru/item/{avito_id}",
        "location": "Москва",
        "published_at": "2026-12-04T00:00:00+05:00",
        "published_at_text": "сегодня",
        "published_at_precision": "day",
        "published_at_source": "item-date",
        "published_at_confidence": "high",
        "date_candidates": [],
    }


def test_persistence() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        paths.ensure_directories()
        conn = avito_db.connect(paths.db_path)
        try:
            avito_db.init_db(conn)
            avito_db.set_display_timezone(conn, "Asia/Yekaterinburg")
            avito_db.set_proxy_settings(
                conn,
                list_text="http://proxy.example.com:8080",
                mode="manual",
                selected="http://proxy.example.com:8080",
            )
            avito_db.set_telegram_settings(
                conn,
                bot_name="bot",
                chat_id="123",
                bot_token="telegram-token",
                enabled=True,
            )
            avito_db.set_ai_settings(
                conn,
                provider_name="Provider",
                base_url="http://ai.example/v1",
                model="model",
                api_key="ai-key",
            )
            avito_db.import_announcements(
                conn, [announcement()], scan_id=1
            )
        finally:
            conn.close()

        conn = avito_db.connect(paths.db_path)
        try:
            check(
                "A: timezone persisted",
                avito_db.get_display_timezone_name(conn)
                == "Asia/Yekaterinburg",
            )
            proxy = avito_db.get_proxy_settings(conn)
            check(
                "A: proxy persisted",
                proxy["list_text"] == "http://proxy.example.com:8080"
                and proxy["mode"] == "manual",
                str(proxy),
            )
            telegram = avito_db.get_telegram_settings(conn)
            check(
                "A: telegram persisted",
                telegram["bot_name"] == "bot"
                and telegram["chat_id"] == "123"
                and telegram["token_configured"],
                str(telegram),
            )
            ai = avito_db.get_ai_settings(conn)
            check(
                "A: ai persisted",
                ai["provider_name"] == "Provider"
                and ai["base_url"] == "http://ai.example/v1"
                and ai["model"] == "model"
                and ai["api_key_configured"],
                str(ai),
            )
            check(
                "A: ai secret persisted",
                secret_store.get_secret(conn, secret_store.AI_API_KEY)
                == "ai-key",
            )
            check(
                "A: telegram secret persisted",
                secret_store.get_secret(
                    conn, secret_store.TELEGRAM_TOKEN
                )
                == "telegram-token",
            )
            check(
                "A: listing persisted",
                avito_db.get_listing(conn, "cp3-1") is not None,
            )
        finally:
            conn.close()


def test_scheduler_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        paths.ensure_directories()
        manager = scheduler_manager.SchedulerManager(
            db_path=paths.db_path,
            stop_file=paths.stop_file,
            log_path=paths.scheduler_log_path,
            collector_log_path=paths.collector_log_path,
            results_dir=paths.results_dir,
            diagnostics_dir=paths.diagnostics_dir,
            lock_path=paths.lock_file,
            headless=True,
        )
        check("B: lock path", manager.lock_path == paths.lock_file)
        check("B: stop path", manager.stop_file == paths.stop_file)
        check(
            "B: collector log path",
            manager.collector_log_path == paths.collector_log_path,
        )
        check("B: results path", manager.results_dir == paths.results_dir)
        check(
            "B: diagnostics path",
            manager.diagnostics_dir == paths.diagnostics_dir,
        )
        runner = manager._collector_runner
        check(
            "B: runner collector log",
            runner.collector_log_path == paths.collector_log_path,
        )
        check("B: runner results", runner.results_dir == paths.results_dir)
        check(
            "B: runner diagnostics",
            runner.diagnostics_dir == paths.diagnostics_dir,
        )

        command = scheduler.collector_command(
            1,
            paths.db_path,
            results_dir=paths.results_dir,
            diagnostics_dir=paths.diagnostics_dir,
        )
        check(
            "B: command results",
            "--results-dir" in command
            and str(paths.results_dir) in command,
            str(command),
        )
        check(
            "B: command diagnostics",
            "--diagnostics-dir" in command
            and str(paths.diagnostics_dir) in command,
            str(command),
        )
        for handler in list(manager.logger.handlers):
            try:
                handler.close()
            except Exception:
                pass
            manager.logger.removeHandler(handler)


def test_web_app_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        paths.ensure_directories()
        paths.scheduler_log_path.write_text(
            "configured-log-line\n", encoding="utf-8"
        )
        (paths.results_dir / "page_1.json").write_text(
            json.dumps(
                {
                    "user_agent": "CP3-UA",
                    "browser_mode": "headless",
                    "blocked": False,
                }
            ),
            encoding="utf-8",
        )
        conn = avito_db.connect(paths.db_path)
        try:
            avito_db.init_db(conn)
        finally:
            conn.close()
        client = TestClient(
            web_app.create_app(paths=paths, start_scheduler=False, auth_required=False)
        )
        response = client.get("/api/scheduler/log?lines=10")
        check(
            "C: scheduler log from data dir",
            response.status_code == 200
            and "configured-log-line" in response.json()["lines"],
            response.text[:300],
        )
        response = client.get("/api/browser/diagnostics")
        check(
            "C: diagnostics from data dir",
            response.status_code == 200
            and response.json().get("user_agent") == "CP3-UA",
            response.text[:300],
        )
        response = client.get("/api/maintenance/status")
        check(
            "C: maintenance status",
            response.status_code == 200
            and "storage_state" in response.json(),
            response.text[:300],
        )
        for path in (
            "/api/stats",
            "/api/searches",
            "/api/listings",
            "/api/scans",
            "/api/scheduler/status",
            "/api/settings/proxy",
            "/api/settings/schedule",
            "/api/settings/ai",
            "/api/settings/telegram",
            "/api/settings/storage",
            "/api/settings/browser",
            "/api/ai/profiles",
            "/api/telegram/status",
        ):
            response = client.get(path)
            check(
                f"C: {path}",
                response.status_code == 200,
                response.text[:200],
            )


def test_maintenance_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        paths.ensure_directories()
        conn = avito_db.connect(paths.db_path)
        try:
            avito_db.init_db(conn)
        finally:
            conn.close()

        backup = maintenance.create_backup(
            paths.db_path, paths.backup_dir
        )
        check(
            "D: backup in data dir",
            backup.parent == paths.backup_dir and backup.exists(),
            str(backup),
        )

        old_result = paths.results_dir / "page_1.html"
        old_result.write_text("old", encoding="utf-8")
        old_time = time.time() - 600
        os.utime(old_result, (old_time, old_time))
        outside = paths.data_dir / "keep.txt"
        outside.write_text("keep", encoding="utf-8")
        maintenance.run_storage_maintenance(
            paths.db_path,
            results_dir=paths.results_dir,
            backups_dir=paths.backup_dir,
            settings={
                "results_retention_days": 0,
                "results_max_bytes": 10 ** 9,
                "backups_retention_days": 30,
                "backups_keep_last": 3,
                "log_max_bytes": 5 * 1024 * 1024,
                "log_backup_count": 5,
            },
        )
        check("D: old result removed", not old_result.exists())
        check("D: outside file kept", outside.exists())

        conn = avito_db.connect(paths.db_path)
        try:
            status = maintenance.get_status(
                conn,
                paths.db_path,
                backups_dir=paths.backup_dir,
                results_dir=paths.results_dir,
                log_path=paths.scheduler_log_path,
                collector_log_path=paths.collector_log_path,
                lock_path=paths.lock_file,
            )
            check(
                "D: status results",
                status["storage_state"]["results_files"] >= 0,
                str(status.get("storage_state")),
            )
            check(
                "D: status backups",
                status["storage_state"]["backups_count"] >= 1,
                str(status.get("storage_state")),
            )
            check(
                "D: status paths",
                status["results_dir"] == str(paths.results_dir)
                and status["backups_dir"] == str(paths.backup_dir),
                str(status.get("results_dir")),
            )
        finally:
            conn.close()


def test_no_project_root_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        base = Path(tmp).resolve()
        for name, value in (
            ("db", paths.db_path),
            ("backups", paths.backup_dir),
            ("logs", paths.logs_dir),
            ("scheduler log", paths.scheduler_log_path),
            ("collector log", paths.collector_log_path),
            ("results", paths.results_dir),
            ("diagnostics", paths.diagnostics_dir),
            ("stop", paths.stop_file),
            ("lock", paths.lock_file),
        ):
            check(
                f"E: {name} under data dir",
                value == base or base in value.parents,
                str(value),
            )


def main() -> int:
    test_persistence()
    test_scheduler_paths()
    test_web_app_paths()
    test_maintenance_paths()
    test_no_project_root_paths()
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
