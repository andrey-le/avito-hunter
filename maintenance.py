#!/usr/bin/env python3
"""Safe database maintenance for Avito Hunter.

The cleanup is intentionally available only through the Web UI.  There is no
CLI entry point: an accidental command-line invocation must not be able to
erase accumulated data.

The operation:

* takes the project's existing cross-process scheduler lock for its whole
  duration, so a new collection cannot start in the middle of the cleanup;
* refuses to run while the scheduler holds the lock or while a collector has a
  ``scan_history`` row in the ``running`` state;
* creates a consistent SQLite backup with the SQLite Backup API (WAL-safe);
* deletes accumulated tables in one transaction and rolls back on any error;
* resets only the last-run statistics of saved searches and the scheduler
  service state, preserving URLs, enabled flags, intervals and schedules;
* verifies the database with ``PRAGMA integrity_check``.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import avito_db
import scheduler as scheduler_module
from scheduler import SchedulerLock

# Display order used by the UI and by the result payload.
ACCUMULATED_TABLES: tuple[str, ...] = (
    "listings",
    "price_history",
    "listing_status_history",
    "listing_searches",
    "scan_history",
    "ai_analyses",
    "telegram_outbox",
    "telegram_delivery_history",
    "telegram_suppressed_events",
)

# Foreign keys require child tables to be cleared before ``listings``.
DELETE_ORDER: tuple[str, ...] = (
    "telegram_delivery_history",
    "telegram_outbox",
    "telegram_suppressed_events",
    "ai_analyses",
    "listing_searches",
    "price_history",
    "listing_status_history",
    "scan_history",
    "listings",
)

PRESERVED_TABLES: tuple[str, ...] = (
    "search_queries",
    "app_settings",
    "secret_settings",
    "telegram_secrets",
    "ai_secrets",
    "ai_profiles",
)


class MaintenanceError(RuntimeError):
    """A safe, user-facing maintenance failure."""

    def __init__(self, message: str, code: str = "maintenance_error"):
        super().__init__(message)
        self.code = code


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _delete_table(conn: sqlite3.Connection, table: str) -> None:
    conn.execute(f'DELETE FROM "{table}"')


def _running_scans(conn: sqlite3.Connection) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM scan_history WHERE status = 'running'"
        ).fetchone()[0]
    )


def create_backup(
    db_path: str | Path,
    backups_dir: str | Path | None = None,
) -> Path:
    """Create a consistent SQLite backup using the SQLite Backup API.

    A plain file copy is not safe for a live WAL database.  ``Connection.backup``
    copies a consistent snapshot, including committed WAL content.
    """
    db_path = Path(db_path).resolve()
    backups_dir = Path(
        backups_dir if backups_dir is not None else db_path.parent / "backups"
    ).resolve()
    backups_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backups_dir / f"{db_path.stem}_{stamp}.db"
    counter = 1
    while backup_path.exists():
        backup_path = backups_dir / f"{db_path.stem}_{stamp}_{counter}.db"
        counter += 1

    source = sqlite3.connect(str(db_path), timeout=30)
    destination = None
    try:
        source.execute("PRAGMA busy_timeout = 30000")
        destination = sqlite3.connect(str(backup_path))
        source.backup(destination)
        # Keep the backup as a single self-contained file instead of a WAL DB.
        destination.execute("PRAGMA journal_mode = DELETE")
        destination.commit()
    except Exception as exc:
        if destination is not None:
            destination.close()
            destination = None
        backup_path.unlink(missing_ok=True)
        raise MaintenanceError(
            f"Не удалось создать резервную копию: {exc}",
            code="backup_failed",
        ) from exc
    finally:
        if destination is not None:
            destination.close()
        source.close()

    check = sqlite3.connect(str(backup_path))
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if integrity != "ok":
        backup_path.unlink(missing_ok=True)
        raise MaintenanceError(
            f"Резервная копия повреждена (PRAGMA integrity_check: {integrity!r}).",
            code="backup_failed",
        )
    return backup_path


def get_status(
    conn: sqlite3.Connection,
    db_path: str | Path,
    backups_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
    scheduler_status: Any | None = None,
) -> dict[str, Any]:
    """Return counts and whether a cleanup is currently allowed."""
    db_path = Path(db_path).resolve()
    backups_dir = Path(
        backups_dir if backups_dir is not None else db_path.parent / "backups"
    ).resolve()
    lock_path = Path(
        lock_path if lock_path is not None else db_path.with_suffix(".lock")
    ).resolve()

    counts = {table: _count(conn, table) for table in ACCUMULATED_TABLES}
    preserved = {table: _count(conn, table) for table in PRESERVED_TABLES}
    active_scan = _running_scans(conn)

    if scheduler_status is not None:
        scheduler_running = bool(scheduler_status.is_running)
        collecting = bool(scheduler_status.is_collecting)
        if collecting or active_scan:
            reason = "Выполняется сбор объявлений. Дождитесь завершения."
        else:
            reason = None
    else:
        scheduler_running = scheduler_module.is_locked(lock_path)
        collecting = False
        if scheduler_running:
            reason = "Планировщик работает. Остановите его перед очисткой."
        elif active_scan:
            reason = "Выполняется сбор объявлений. Дождитесь завершения."
        else:
            reason = None

    last_backup = None
    if backups_dir.exists():
        backups = sorted(
            backups_dir.glob("*.db"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if backups:
            last_backup = str(backups[0])

    return {
        "counts": counts,
        "preserved": preserved,
        "total_accumulated": sum(counts.values()),
        "scheduler_running": scheduler_running,
        "active_scan": active_scan,
        "collecting": collecting,
        "can_cleanup": reason is None,
        "reason": reason,
        "backups_dir": str(backups_dir),
        "last_backup": last_backup,
    }


def _cleanup_locked(
    db_path: Path,
    backups_dir: Path,
) -> dict[str, Any]:
    """Run the backup/cleanup transaction. The caller owns the lock/guard."""
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = avito_db.connect(db_path)
            avito_db.init_db(conn)

            if _running_scans(conn):
                raise MaintenanceError(
                    "Выполняется сбор объявлений. Дождитесь завершения и "
                    "повторите очистку.",
                    code="active_scan",
                )

            backup_path = create_backup(db_path, backups_dir)

            deleted: dict[str, int] = {}
            search_queries_reset = 0
            scheduler_state_reset = 0
            try:
                conn.execute("BEGIN IMMEDIATE")
                for table in DELETE_ORDER:
                    before = _count(conn, table)
                    _delete_table(conn, table)
                    after = _count(conn, table)
                    deleted[table] = before - after

                cursor = conn.execute(
                    "UPDATE search_queries "
                    "SET last_run_at = NULL, last_status = NULL, last_error = NULL"
                )
                search_queries_reset = int(cursor.rowcount)
                cursor = conn.execute("DELETE FROM scheduler_state")
                scheduler_state_reset = int(cursor.rowcount)

                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise MaintenanceError(
                        "PRAGMA integrity_check обнаружил ошибку; изменения "
                        f"отменены: {integrity!r}",
                        code="integrity_check_failed",
                    )
                conn.commit()
            except MaintenanceError:
                conn.rollback()
                raise
            except Exception as exc:
                conn.rollback()
                raise MaintenanceError(
                    "Очистка отменена, данные не изменены: "
                    f"{exc}",
                    code="cleanup_failed",
                ) from exc

            integrity_after = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity_after != "ok":
                raise MaintenanceError(
                    "PRAGMA integrity_check после очистки обнаружил ошибку: "
                    f"{integrity_after!r}. Резервная копия: {backup_path}",
                    code="integrity_check_failed",
                )

            ordered_deleted = {
                table: deleted.get(table, 0) for table in ACCUMULATED_TABLES
            }
            return {
                "backup_path": str(backup_path),
                "deleted": ordered_deleted,
                "total_deleted": sum(ordered_deleted.values()),
                "search_queries_reset": search_queries_reset,
                "scheduler_state_reset": scheduler_state_reset,
                "integrity_check": integrity_after,
                "preserved": {
                    table: _count(conn, table) for table in PRESERVED_TABLES
                },
            }
        except MaintenanceError:
            raise
        except Exception as exc:
            raise MaintenanceError(
                f"Очистка не выполнена: {exc}",
                code="cleanup_failed",
            ) from exc
    finally:
        if conn is not None:
            conn.close()


def cleanup_database(
    db_path: str | Path,
    backups_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
    guard: Any | None = None,
    scheduler_status: Any | None = None,
) -> dict[str, Any]:
    """Back up and clear accumulated data in one transaction.

    In integrated mode the application already holds ``SchedulerLock``; the
    caller passes ``guard=manager.run_guard`` and ``scheduler_status=manager``.
    In standalone mode the function acquires the file lock itself.
    """
    db_path = Path(db_path).resolve()
    backups_dir = Path(
        backups_dir if backups_dir is not None else db_path.parent / "backups"
    ).resolve()
    lock_path = Path(
        lock_path if lock_path is not None else db_path.with_suffix(".lock")
    ).resolve()

    if guard is not None:
        if scheduler_status is not None and scheduler_status.is_collecting:
            raise MaintenanceError(
                "Выполняется сбор объявлений. Дождитесь завершения и "
                "повторите очистку.",
                code="active_scan",
            )
        if not guard.acquire(blocking=False):
            raise MaintenanceError(
                "Выполняется сбор объявлений. Дождитесь завершения и "
                "повторите очистку.",
                code="active_scan",
            )
        try:
            if scheduler_status is not None and scheduler_status.is_collecting:
                raise MaintenanceError(
                    "Выполняется сбор объявлений. Дождитесь завершения и "
                    "повторите очистку.",
                    code="active_scan",
                )
            return _cleanup_locked(db_path, backups_dir)
        finally:
            guard.release()

    lock = SchedulerLock(lock_path)
    if not lock.acquire():
        raise MaintenanceError(
            "Планировщик уже запущен. Остановите его и повторите очистку.",
            code="scheduler_running",
        )
    try:
        return _cleanup_locked(db_path, backups_dir)
    finally:
        lock.release()
