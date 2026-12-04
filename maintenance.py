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

import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import avito_db
import app_time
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

# Storage limits (defaults; overridable through app_settings).
RESULTS_RETENTION_DAYS = 7
RESULTS_MAX_BYTES = 5 * 1024 ** 3
BACKUPS_RETENTION_DAYS = 30
BACKUPS_KEEP_LAST = 3

# Files the collector writes into results/.  Anything else (test screenshots,
# user files) is never touched by the cleanup.
_RESULT_FILE_PATTERNS = (
    re.compile(r"^page_\d+\.(html|png|json)$"),
    re.compile(r"^page\.(html|png)$"),
    re.compile(r"^announcements\.json$"),
    re.compile(r"^report\.json$"),
)
_DIAGNOSTIC_FILE_PATTERNS = (
    re.compile(r"^page_\d+\.(html|png)$"),
    re.compile(r"^page\.(html|png)$"),
)

_STORAGE_LOCK = threading.Lock()
_LOGGER = logging.getLogger("avito_maintenance")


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

    source = sqlite3.connect(str(db_path), timeout=30)
    destination = None
    try:
        source.execute("PRAGMA busy_timeout = 30000")
        # The file name is user-visible in the storage page: use the
        # application timezone, not the host clock.
        try:
            tz = avito_db.get_display_timezone(source)
        except Exception:
            tz = app_time.load_timezone(None)
        stamp = app_time.now(tz).strftime("%Y%m%d_%H%M%S")
        backup_path = backups_dir / f"{db_path.stem}_{stamp}.db"
        counter = 1
        while backup_path.exists():
            backup_path = backups_dir / f"{db_path.stem}_{stamp}_{counter}.db"
            counter += 1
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


# ----------------------------------------------------------------------
# Storage maintenance: results/ and backups/
# ----------------------------------------------------------------------
def _is_app_result(path: Path, diagnostics: bool = False) -> bool:
    patterns = (
        _DIAGNOSTIC_FILE_PATTERNS if diagnostics else _RESULT_FILE_PATTERNS
    )
    return any(pattern.match(path.name) for pattern in patterns)


def _delete_file(path: Path, stats: dict[str, Any]) -> bool:
    try:
        size = path.stat().st_size
        path.unlink()
    except OSError as exc:
        stats["errors"].append(f"{path.name}: {exc}")
        return False
    stats["deleted"] += 1
    stats["freed_bytes"] += size
    return True


def prune_results(
    results_dir: str | Path,
    retention_days: int = RESULTS_RETENTION_DAYS,
    max_bytes: int = RESULTS_MAX_BYTES,
    active_scan: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete stale collector artifacts from ``results/``.

    Only files created by the collector are considered; test screenshots and
    other user files are left alone.  The current collection is protected by
    ``active_scan`` and by a short grace period, so a file that is still being
    written is never removed.
    """
    results_dir = Path(results_dir)
    stats: dict[str, Any] = {
        "deleted": 0,
        "freed_bytes": 0,
        "kept": 0,
        "total_bytes": 0,
        "errors": [],
        "skipped": None,
    }
    if not results_dir.exists():
        stats["skipped"] = "missing_dir"
        return stats

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max(0, int(retention_days)))
    grace = now - timedelta(minutes=5)
    candidates: list[tuple[float, int, Path]] = []
    total = 0
    scan_dirs: list[tuple[Path, bool]] = [(results_dir, False)]
    diagnostics_dir = results_dir / "diagnostics"
    if diagnostics_dir.is_dir():
        scan_dirs.append((diagnostics_dir, True))
    for directory, diagnostics in scan_dirs:
        try:
            entries = list(directory.iterdir())
        except OSError as exc:
            stats["errors"].append(f"{directory.name}: {exc}")
            continue
        for path in entries:
            if not path.is_file():
                continue
            if not _is_app_result(path, diagnostics):
                continue
            try:
                stat = path.stat()
            except OSError as exc:
                stats["errors"].append(f"{path.name}: {exc}")
                continue
            total += stat.st_size
            candidates.append((stat.st_mtime, stat.st_size, path))
    candidates.sort(key=lambda item: item[0])

    deleted: set[Path] = set()
    if active_scan:
        stats["skipped"] = "active_scan"
    else:
        for mtime, size, path in candidates:
            if mtime >= cutoff.timestamp() or mtime >= grace.timestamp():
                continue
            if _delete_file(path, stats):
                deleted.add(path)
                total -= size
        if total > max_bytes:
            for mtime, size, path in candidates:
                if total <= max_bytes:
                    break
                if path in deleted or mtime >= grace.timestamp():
                    continue
                if _delete_file(path, stats):
                    deleted.add(path)
                    total -= size

    stats["kept"] = len(candidates) - len(deleted)
    stats["total_bytes"] = total
    return stats


def _managed_backup_pattern(db_stem: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(db_stem)}_\d{{8}}_\d{{6}}(_\d+)?\.db$")


def _is_valid_backup(path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except Exception:
        return False


def prune_backups(
    backups_dir: str | Path,
    db_stem: str = "avito_hunter",
    retention_days: int = BACKUPS_RETENTION_DAYS,
    keep_last: int = BACKUPS_KEEP_LAST,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete old app-managed backups, keeping the newest valid ones.

    Manual backups (names that do not match the app pattern) are never
    touched.  Nothing is deleted unless at least one valid backup remains.
    """
    backups_dir = Path(backups_dir)
    stats: dict[str, Any] = {
        "deleted": 0,
        "freed_bytes": 0,
        "kept": 0,
        "errors": [],
        "skipped": None,
    }
    if not backups_dir.exists():
        stats["skipped"] = "missing_dir"
        return stats

    pattern = _managed_backup_pattern(db_stem)
    managed: list[tuple[float, int, Path]] = []
    for path in backups_dir.glob("*.db"):
        if not path.is_file() or not pattern.match(path.name):
            continue
        try:
            stat = path.stat()
        except OSError as exc:
            stats["errors"].append(f"{path.name}: {exc}")
            continue
        managed.append((stat.st_mtime, stat.st_size, path))
    managed.sort(key=lambda item: item[0], reverse=True)

    keep_last = max(1, int(keep_last))
    protected = {path for _, _, path in managed[:keep_last]}
    newest_valid = None
    for _, _, path in managed:
        if _is_valid_backup(path):
            newest_valid = path
            break
    if newest_valid is None:
        stats["skipped"] = "no_valid_backup"
        stats["kept"] = len(managed)
        return stats
    protected.add(newest_valid)

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max(0, int(retention_days)))
    for mtime, size, path in managed:
        if path in protected or mtime >= cutoff.timestamp():
            continue
        _delete_file(path, stats)
    stats["kept"] = len(managed) - stats["deleted"]
    return stats


def run_storage_maintenance(
    db_path: str | Path,
    results_dir: str | Path | None = None,
    backups_dir: str | Path | None = None,
    settings: dict[str, Any] | None = None,
    active_scan: bool = False,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Prune ``results/`` and managed backups.  Never raises.

    A module-level lock prevents two cleanups from running at the same time.
    """
    log = logger or _LOGGER
    if not _STORAGE_LOCK.acquire(blocking=False):
        return {"skipped": "in_progress"}
    try:
        db_path = Path(db_path).resolve()
        results_dir = Path(results_dir or db_path.parent / "results")
        backups_dir = Path(backups_dir or db_path.parent / "backups")
        settings = settings or {}
        result = {
            "results": prune_results(
                results_dir,
                retention_days=settings.get(
                    "results_retention_days", RESULTS_RETENTION_DAYS
                ),
                max_bytes=settings.get(
                    "results_max_bytes", RESULTS_MAX_BYTES
                ),
                active_scan=active_scan,
            ),
            "backups": prune_backups(
                backups_dir,
                db_stem=db_path.stem,
                retention_days=settings.get(
                    "backups_retention_days", BACKUPS_RETENTION_DAYS
                ),
                keep_last=settings.get(
                    "backups_keep_last", BACKUPS_KEEP_LAST
                ),
            ),
        }
        try:
            conn = avito_db.connect(db_path)
            try:
                avito_db.set_app_setting(
                    conn, "storage_last_maintenance_at", avito_db.utcnow()
                )
            finally:
                conn.close()
        except Exception:
            log.exception("failed to record storage maintenance time")
        log.info(
            "storage maintenance: results deleted=%s freed=%s errors=%s; "
            "backups deleted=%s freed=%s errors=%s",
            result["results"]["deleted"],
            result["results"]["freed_bytes"],
            len(result["results"]["errors"]),
            result["backups"]["deleted"],
            result["backups"]["freed_bytes"],
            len(result["backups"]["errors"]),
        )
        return result
    except Exception as exc:
        log.exception("storage maintenance failed")
        return {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        _STORAGE_LOCK.release()


def _dir_stats(directory: Path) -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` for a directory tree."""
    total = 0
    files = 0
    if not directory.exists():
        return 0, 0
    try:
        entries = list(directory.rglob("*"))
    except OSError:
        return 0, 0
    for path in entries:
        if not path.is_file():
            continue
        try:
            total += path.stat().st_size
            files += 1
        except OSError:
            continue
    return total, files


def _log_stats(log_path: Path) -> tuple[int, int]:
    """Return ``(current_size, archive_count)`` for one log file."""
    size = 0
    archives = 0
    try:
        if log_path.exists():
            size = log_path.stat().st_size
    except OSError:
        pass
    try:
        archives = len(list(log_path.parent.glob(f"{log_path.name}.*")))
    except OSError:
        pass
    return size, archives


def get_status(
    conn: sqlite3.Connection,
    db_path: str | Path,
    backups_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
    scheduler_status: Any | None = None,
    results_dir: str | Path | None = None,
    log_path: str | Path | None = None,
    collector_log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return counts and whether a cleanup is currently allowed."""
    db_path = Path(db_path).resolve()
    backups_dir = Path(
        backups_dir if backups_dir is not None else db_path.parent / "backups"
    ).resolve()
    results_dir = Path(
        results_dir if results_dir is not None else db_path.parent / "results"
    ).resolve()
    log_path = Path(
        log_path if log_path is not None else db_path.parent / "scheduler.log"
    ).resolve()
    collector_log_path = Path(
        collector_log_path
        if collector_log_path is not None
        else db_path.parent / "scheduler_collector.log"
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

    scheduler_log_bytes, scheduler_archives = _log_stats(log_path)
    collector_log_bytes, collector_archives = _log_stats(collector_log_path)
    results_bytes, results_files = _dir_stats(results_dir)
    backups_bytes = 0
    backups_count = 0
    backups_valid = 0
    if backups_dir.exists():
        for path in backups_dir.glob("*.db"):
            if not path.is_file():
                continue
            try:
                backups_bytes += path.stat().st_size
            except OSError:
                continue
            backups_count += 1
            if _is_valid_backup(path):
                backups_valid += 1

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
        "results_dir": str(results_dir),
        "last_backup": last_backup,
        "storage": avito_db.get_storage_settings(conn),
        "storage_state": {
            "scheduler_log_bytes": scheduler_log_bytes,
            "collector_log_bytes": collector_log_bytes,
            "log_archive_count": scheduler_archives + collector_archives,
            "results_bytes": results_bytes,
            "results_files": results_files,
            "backups_bytes": backups_bytes,
            "backups_count": backups_count,
            "backups_valid": backups_valid,
            "last_maintenance_at": avito_db.get_app_setting(
                conn, "storage_last_maintenance_at"
            )
            or "",
        },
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
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Back up and clear accumulated data in one transaction.

    In integrated mode the application already holds ``SchedulerLock``; the
    caller passes ``guard=manager.run_guard`` and ``scheduler_status=manager``.
    In standalone mode the function acquires the file lock itself.

    After the database cleanup the storage maintenance runs: stale collector
    artifacts and old managed backups are pruned.  Its errors never fail the
    database cleanup.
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
            result = _cleanup_locked(db_path, backups_dir)
        finally:
            guard.release()
    else:
        lock = SchedulerLock(lock_path)
        if not lock.acquire():
            raise MaintenanceError(
                "Планировщик уже запущен. Остановите его и повторите очистку.",
                code="scheduler_running",
            )
        try:
            result = _cleanup_locked(db_path, backups_dir)
        finally:
            lock.release()

    result["storage"] = run_storage_maintenance(
        db_path, backups_dir=backups_dir, logger=logger
    )
    return result
