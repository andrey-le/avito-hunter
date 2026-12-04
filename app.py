#!/usr/bin/env python3
"""Single entry point for Avito Hunter: Web UI + Scheduler.

The FastAPI application stays in the main thread.  The scheduler runs in a
managed background thread and the Playwright collector remains a managed child
process.  The old ``web_app.py`` and ``scheduler.py`` entry points are kept for
backward compatibility and diagnostics.

All mutable data can be placed in one directory with ``--data-dir`` or
``AVITO_DATA_DIR``.  Without those options the historical project-root layout
is preserved.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn

import app_paths
import avito_db
import publication_runner
import scheduler as scheduler_module
import scheduler_manager as scheduler_manager_module
import web_app

ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = ROOT / "avito_hunter.db"
DEFAULT_LOG_PATH = ROOT / "scheduler.log"
DEFAULT_STOP_FILE = ROOT / "scheduler.stop"


def configure_stdout() -> None:
    """Make console output UTF-8 safe on POSIX with a non-UTF-8 locale."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def main() -> int:
    configure_stdout()
    parser = argparse.ArgumentParser(
        description="Avito Hunter: Web UI и встроенный планировщик"
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help=(
            "Единый каталог данных (БД, backups, logs, results, diagnostics). "
            "По умолчанию — историческое расположение в корне проекта"
        ),
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Путь к SQLite (приоритет над --data-dir)",
    )
    parser.add_argument("--host", default=web_app.HOST, help="Адрес Web UI")
    parser.add_argument("--port", type=int, default=web_app.PORT, help="Порт Web UI")
    parser.add_argument(
        "--delay-seconds",
        type=int,
        default=scheduler_module.DEFAULT_DELAY_SECONDS,
        help="Пауза между сборами",
    )
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=scheduler_module.DEFAULT_POLL_SECONDS,
        help="Пауза при пустой очереди",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=scheduler_module.DEFAULT_TIMEOUT_SECONDS,
        help="Таймаут одного сбора",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Путь к scheduler.log (приоритет над --data-dir)",
    )
    parser.add_argument(
        "--collector-log-file",
        default=None,
        help="Путь к scheduler_collector.log (приоритет над --data-dir)",
    )
    parser.add_argument(
        "--results-dir",
        default=None,
        help="Каталог results/ (приоритет над --data-dir)",
    )
    parser.add_argument(
        "--diagnostics-dir",
        default=None,
        help="Каталог diagnostics/ (приоритет над --data-dir)",
    )
    parser.add_argument(
        "--stop-file",
        default=None,
        help="Файл запроса остановки планировщика (приоритет над --data-dir)",
    )
    parser.add_argument(
        "--no-scheduler",
        action="store_true",
        help="Запустить только Web UI, без встроенного планировщика",
    )
    parser.add_argument(
        "--show-browser",
        action="store_true",
        help="Диагностический режим: показывать окно Chromium (по умолчанию headless)",
    )
    args = parser.parse_args()

    paths = app_paths.resolve_paths(
        data_dir=args.data_dir,
        db=args.db,
        log_file=args.log_file,
        stop_file=args.stop_file,
        collector_log_file=args.collector_log_file,
        results_dir=args.results_dir,
        diagnostics_dir=args.diagnostics_dir,
    )
    paths.ensure_directories()

    # Keep the web app's module-level fallbacks in sync with the CLI.
    web_app.STOP_FILE = paths.stop_file
    web_app.SCHEDULER_LOG = paths.scheduler_log_path
    web_app.RESULTS_DIR = paths.results_dir
    web_app.DIAGNOSTICS_DIR = paths.diagnostics_dir

    logger = scheduler_module.configure_logging(paths.scheduler_log_path)

    manager = None
    if not args.no_scheduler:
        manager = scheduler_manager_module.SchedulerManager(
            db_path=paths.db_path,
            delay_seconds=args.delay_seconds,
            poll_seconds=args.poll_seconds,
            timeout_seconds=args.timeout_seconds,
            logger=logger,
            stop_file=paths.stop_file,
            log_path=paths.scheduler_log_path,
            collector_log_path=paths.collector_log_path,
            results_dir=paths.results_dir,
            diagnostics_dir=paths.diagnostics_dir,
            lock_path=paths.lock_file,
            headless=not args.show_browser,
        )
        if scheduler_module.is_locked(paths.lock_file):
            print(
                "Планировщик уже запущен "
                f"(lock: {paths.lock_file}). Остановите его или запустите "
                "с --no-scheduler.",
                file=sys.stderr,
            )
            return 2

    init_conn = avito_db.connect(paths.db_path)
    try:
        avito_db.init_db(init_conn)
    finally:
        init_conn.close()

    publication = None
    if manager is not None and not os.environ.get(
        "AVITO_DISABLE_PUBLICATION_RUNNER"
    ):
        publication = publication_runner.PublicationRunner(
            db_path=paths.db_path,
            logger=logger,
            run_guard=manager.run_guard,
            poll_seconds=30,
        )
        publication.start()

    app = web_app.create_app(
        db_path=paths.db_path,
        scheduler_manager=manager,
        logger=logger,
        paths=paths,
    )

    try:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            reload=False,
            workers=1,
            log_level="info",
            timeout_graceful_shutdown=args.timeout_seconds + 30,
        )
    except OSError as exc:
        print(
            f"Не удалось запустить Avito Hunter на {args.host}:{args.port}: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        if publication is not None:
            publication.stop()
        for handler in list(logger.handlers):
            try:
                handler.close()
            except Exception:
                pass
            logger.removeHandler(handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
