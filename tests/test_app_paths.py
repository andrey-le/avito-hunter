#!/usr/bin/env python3
"""Tests for CP-3 path resolution."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app_paths  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def test_defaults() -> None:
    paths = app_paths.resolve_paths(env={})
    check("A: no data dir", paths.data_dir is None)
    check(
        "A: default db",
        paths.db_path == ROOT / "avito_hunter.db",
        str(paths.db_path),
    )
    check(
        "A: default logs",
        paths.scheduler_log_path == ROOT / "scheduler.log"
        and paths.collector_log_path == ROOT / "scheduler_collector.log",
        str(paths.scheduler_log_path),
    )
    check(
        "A: default results",
        paths.results_dir == ROOT / "results"
        and paths.diagnostics_dir == ROOT / "results" / "diagnostics",
        str(paths.results_dir),
    )
    check(
        "A: default stop",
        paths.stop_file == ROOT / "scheduler.stop",
        str(paths.stop_file),
    )
    check(
        "A: default lock",
        paths.lock_file == ROOT / "avito_hunter.lock",
        str(paths.lock_file),
    )


def test_data_dir() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        base = Path(tmp).resolve()
        check("B: data dir", paths.data_dir == base, str(paths.data_dir))
        check("B: db", paths.db_path == base / "avito_hunter.db")
        check("B: backups", paths.backup_dir == base / "backups")
        check("B: logs", paths.logs_dir == base / "logs")
        check(
            "B: scheduler log",
            paths.scheduler_log_path == base / "logs" / "scheduler.log",
        )
        check(
            "B: collector log",
            paths.collector_log_path
            == base / "logs" / "scheduler_collector.log",
        )
        check("B: results", paths.results_dir == base / "results")
        check("B: diagnostics", paths.diagnostics_dir == base / "diagnostics")
        check("B: stop", paths.stop_file == base / "scheduler.stop")
        check("B: lock", paths.lock_file == base / "avito_hunter.lock")
        paths.ensure_directories()
        for name in ("backups", "logs", "results", "diagnostics"):
            check(f"B: created {name}", (base / name).is_dir())


def test_env_and_priority() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        env = {"AVITO_DATA_DIR": tmp}
        paths = app_paths.resolve_paths(env=env)
        check(
            "C: env data dir",
            paths.data_dir == Path(tmp).resolve(),
            str(paths.data_dir),
        )
        with tempfile.TemporaryDirectory() as other:
            paths = app_paths.resolve_paths(data_dir=other, env=env)
            check(
                "C: cli wins over env",
                paths.data_dir == Path(other).resolve(),
                str(paths.data_dir),
            )


def test_explicit_overrides() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        paths = app_paths.resolve_paths(
            data_dir=base,
            db=base / "custom.db",
            log_file=base / "custom.log",
            stop_file=base / "custom.stop",
            collector_log_file=base / "collector.log",
            results_dir=base / "res",
            diagnostics_dir=base / "diag",
            env={},
        )
        check("D: db override", paths.db_path == base / "custom.db")
        check(
            "D: backup follows db",
            paths.backup_dir == base / "backups",
            str(paths.backup_dir),
        )
        check("D: log override", paths.scheduler_log_path == base / "custom.log")
        check("D: logs dir", paths.logs_dir == base)
        check("D: stop override", paths.stop_file == base / "custom.stop")
        check(
            "D: collector log override",
            paths.collector_log_path == base / "collector.log",
        )
        check("D: results override", paths.results_dir == base / "res")
        check("D: diagnostics override", paths.diagnostics_dir == base / "diag")
        check("D: lock follows db", paths.lock_file == base / "custom.lock")


def test_relative_and_unicode() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        old = os.getcwd()
        try:
            os.chdir(tmp)
            paths = app_paths.resolve_paths(data_dir="данные с пробелами", env={})
            expected = (Path(tmp) / "данные с пробелами").resolve()
            check(
                "E: relative resolved",
                paths.data_dir == expected,
                str(paths.data_dir),
            )
            check(
                "E: unicode db",
                paths.db_path == expected / "avito_hunter.db",
                str(paths.db_path),
            )
        finally:
            os.chdir(old)


def main() -> int:
    test_defaults()
    test_data_dir()
    test_env_and_priority()
    test_explicit_overrides()
    test_relative_and_unicode()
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
