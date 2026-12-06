#!/usr/bin/env python3
"""Sequential scheduler for Avito Hunter saved searches.

The scheduler never imports Playwright itself.  It invokes the existing
``public_search_probe.py --search-id`` collector as a subprocess, one search at
a time, and updates only the schedule fields in ``search_queries``.
"""

from __future__ import annotations

import argparse
import contextvars
import inspect
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable

import ai_auto_analysis
import app_paths
import avito_db
import block_detection
import log_context
import proxy_manager
import telegram_notifier

PROJECT_ROOT = Path(__file__).resolve().parent
PROBE_PATH = PROJECT_ROOT / "public_search_probe.py"
DEFAULT_DB_PATH = PROJECT_ROOT / "avito_hunter.db"
DEFAULT_LOG_PATH = PROJECT_ROOT / "scheduler.log"
COLLECTOR_LOG_PATH = PROJECT_ROOT / "scheduler_collector.log"
DEFAULT_STOP_FILE = PROJECT_ROOT / "scheduler.stop"
DEFAULT_DELAY_SECONDS = 15
DEFAULT_POLL_SECONDS = 30
DEFAULT_TIMEOUT_SECONDS = 180

# Log rotation: 5 MB per file, 5 backups, UTF-8.
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 5


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# The run context is set by the scheduler thread before it invokes the
# collector runner, so the runner can pass the same run_id to the subprocess.
_CURRENT_RUN: contextvars.ContextVar[log_context.RunContext | None] = (
    contextvars.ContextVar("avito_run", default=None)
)


@dataclass
class CollectorResult:
    returncode: int
    scan_row: Any | None = None
    error: str | None = None
    pid: int | None = None
    duration_seconds: float | None = None
    timed_out: bool = False
    killed: bool = False
    browser_mode: str | None = None


@dataclass
class RunResult:
    search_id: int
    name: str
    status: str
    returncode: int
    cards_found: int
    new_listings: int
    error: str | None
    started_at: str
    finished_at: str
    duration_seconds: float
    next_run_at: str | None


class SchedulerLock:
    """Cross-process lock that is released automatically on process exit."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._file: Any | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path, "a+b")
        self._file.seek(0, os.SEEK_END)
        if self._file.tell() == 0:
            self._file.write(b"0")
            self._file.flush()
        self._file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self._file.close()
            self._file = None
            return False

    def release(self) -> None:
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._file.close()
            self._file = None

    def __enter__(self) -> "SchedulerLock":
        if not self.acquire():
            raise RuntimeError(f"lock is already held: {self.path}")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


def is_locked(path: str | Path) -> bool:
    """Return True when another process holds the scheduler lock."""
    lock = SchedulerLock(path)
    if lock.acquire():
        lock.release()
        return False
    return True


class SafeRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that keeps logging if rotation fails.

    On Windows another process may hold the log file open, so the rename in
    ``doRollover`` can fail.  Instead of losing records the handler reopens
    the current file and keeps appending; rotation is retried on the next
    rollover.
    """

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                try:
                    self.stream = self._open()
                except OSError:
                    pass


def rotate_log_file(
    path: Path,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> bool:
    """Rotate *path* if it exceeds *max_bytes*.

    The collector log is written by a child process through stdout
    redirection, so it cannot use ``RotatingFileHandler`` directly.  Only the
    scheduler process calls this, before starting a new collector, so there is
    a single writer.  A locked file or a read-only directory is reported by
    returning ``False``; the caller keeps appending.
    """
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return False
    except OSError:
        return False
    try:
        for index in range(backup_count - 1, 0, -1):
            source = path.with_name(f"{path.name}.{index}")
            target = path.with_name(f"{path.name}.{index + 1}")
            if source.exists():
                if target.exists():
                    target.unlink()
                source.rename(target)
        first = path.with_name(f"{path.name}.1")
        if first.exists():
            first.unlink()
        path.rename(first)
        return True
    except OSError:
        return False


def configure_logging(log_path: Path) -> logging.Logger:
    logger = logging.getLogger("avito_scheduler")
    logger.setLevel(log_context.resolve_level())
    logger.handlers.clear()
    formatter = log_context.DiagnosticFormatter()
    file_handler = SafeRotatingFileHandler(
        log_path,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(log_context.ComponentFilter("scheduler"))
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(log_context.ComponentFilter("scheduler"))
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def apply_log_settings(
    logger: logging.Logger, max_bytes: int, backup_count: int
) -> None:
    """Apply new rotation limits to an existing logger without a restart."""
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            handler.maxBytes = max(1, int(max_bytes))
            handler.backupCount = max(0, int(backup_count))


def _popen_kwargs() -> dict[str, Any]:
    """Start the collector in its own process group/session.

    This lets the parent terminate the whole collector tree (including
    Chromium) instead of only the Python wrapper.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def terminate_process_tree(process: subprocess.Popen) -> None:
    """Best-effort termination of the collector and its browser children."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except Exception:
            pass
        try:
            process.kill()
        except Exception:
            pass
        return

    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except Exception:
        try:
            process.terminate()
        except Exception:
            pass
    try:
        process.wait(timeout=5)
        return
    except Exception:
        pass
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def collector_command(
    search_id: int,
    db_path: Path,
    headless: bool = True,
    user_agent: str | None = None,
    manual_timeout_seconds: int | None = None,
    manual_action_file: Path | None = None,
    proxy_index: int | None = None,
    results_dir: Path | None = None,
    diagnostics_dir: Path | None = None,
    timezone_name: str | None = None,
    run_id: str | None = None,
    source: str | None = None,
    super_debug: bool = False,
) -> list[str]:
    """Build the collector subprocess command.

    The collector is headless by default.  ``headless=False`` is the explicit
    diagnostic mode and is forwarded as ``--show-browser``.  The experimental
    User-Agent and manual-interaction settings are forwarded only when set.
    ``timezone_name`` is the application timezone used to resolve relative
    dates; it is passed explicitly so the child process never depends on the
    host timezone.  ``run_id`` and ``source`` keep the collector log lines in
    the same run as the scheduler.
    """
    command = [
        sys.executable,
        str(PROBE_PATH),
        "--search-id",
        str(search_id),
        "--db-path",
        str(db_path),
    ]
    if run_id:
        command.extend(["--run-id", str(run_id)])
    if source:
        command.extend(["--source", str(source)])
    if timezone_name:
        command.extend(["--timezone", str(timezone_name)])
    if not headless:
        command.append("--show-browser")
    if super_debug:
        command.append("--super-debug")
    if user_agent:
        command.extend(["--user-agent", user_agent])
    if manual_timeout_seconds is not None:
        command.extend(
            ["--manual-timeout-seconds", str(int(manual_timeout_seconds))]
        )
    if manual_action_file is not None:
        command.extend(["--manual-action-file", str(manual_action_file)])
    if proxy_index is not None:
        command.extend(["--proxy-index", str(int(proxy_index))])
    if results_dir is not None:
        command.extend(["--results-dir", str(results_dir)])
    if diagnostics_dir is not None:
        command.extend(["--diagnostics-dir", str(diagnostics_dir)])
    return command


def _read_log_tail(
    path: Path, max_lines: int = 40, max_bytes: int = 64 * 1024
) -> list[str]:
    """Return the last lines of a log file without reading all of it."""
    try:
        if not path.exists():
            return []
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size == 0:
                return []
            block = min(size, max_bytes)
            handle.seek(size - block)
            data = handle.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if block < size and lines:
        lines = lines[1:]
    return lines[-max(1, int(max_lines)):]


def _forward_collector_tail(
    logger: logging.Logger,
    log_path: Path,
    returncode: int,
    max_lines: int = 40,
    max_chars: int = 8000,
) -> None:
    """Copy a bounded collector output tail into the application log."""
    lines = _read_log_tail(log_path, max_lines)
    if not lines:
        return
    text = "\n".join(line[:500] for line in lines)
    if len(text) > max_chars:
        text = text[-max_chars:]
    level = logging.DEBUG if returncode == 0 else logging.WARNING
    logger.log(
        level,
        "collector output (last %s lines):\n%s",
        len(lines),
        text,
        extra={"component": "collector"},
    )


def _run_collector_impl(
    search_id: int,
    db_path: Path,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    on_process: Callable[[subprocess.Popen | None], None] | None = None,
    headless: bool = True,
    proxy_index: int | None = None,
    collector_log_path: Path | None = None,
    results_dir: Path | None = None,
    diagnostics_dir: Path | None = None,
    run_id: str | None = None,
    source: str | None = None,
    logger: logging.Logger | None = None,
) -> CollectorResult:
    """Run the collector subprocess and read its scan_history row.

    ``on_process`` is used by :class:`CollectorRunner` to keep a handle for
    shutdown.  ``run_collector`` keeps the original public signature.
    """
    context = _CURRENT_RUN.get()
    if run_id is None and context is not None:
        run_id = context.run_id
    if source is None and context is not None:
        source = context.source
    run_id = run_id or log_context.new_run_id()
    source = source or "scheduler"
    base_logger = logger or logging.getLogger("avito_scheduler")
    run_logger = log_context.context_logger(
        base_logger,
        log_context.RunContext(run_id, search_id, source, "scheduler"),
    )
    started = time.monotonic()
    db_path = Path(db_path).resolve()

    run_logger.info(
        "collector prepare db=%s cwd=%s python=%s script=%s headless=%s "
        "timeout=%ss proxy_index=%s",
        db_path,
        PROJECT_ROOT,
        sys.executable,
        PROBE_PATH,
        headless,
        timeout_seconds,
        proxy_index,
    )
    for label, path in (
        ("python", Path(sys.executable)),
        ("script", PROBE_PATH),
        ("database", db_path),
    ):
        if not path.exists():
            run_logger.error(
                "collector prepare missing %s=%s", label, path
            )

    try:
        conn = avito_db.connect(db_path)
        try:
            before_id = int(
                conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM scan_history"
                ).fetchone()[0]
            )
            storage = avito_db.get_storage_settings(conn)
            browser = avito_db.get_browser_settings(conn)
            # Read the current setting on every run: a timezone change in the
            # Web UI must apply to the next collection without a restart.
            timezone_name = avito_db.get_display_timezone_name(conn)
        finally:
            conn.close()
    except Exception as exc:
        run_logger.error(
            "collector prepare database error db=%s: %s\n%s",
            db_path,
            exc,
            traceback.format_exc(),
        )
        return CollectorResult(
            returncode=-1,
            error=f"collector prepare failed: {exc}",
            duration_seconds=time.monotonic() - started,
        )

    effective_headless = headless and not browser["visible"]
    browser_mode = "headless" if effective_headless else "visible"
    effective_user_agent = (
        browser["user_agent"] if browser["ua_override"] else None
    )
    manual_timeout = int(browser["manual_timeout_seconds"])
    effective_timeout = timeout_seconds + (
        manual_timeout if not effective_headless else 0
    )
    manual_action_file = db_path.with_suffix(".manual")

    command = collector_command(
        search_id,
        db_path,
        headless=effective_headless,
        user_agent=effective_user_agent,
        manual_timeout_seconds=manual_timeout,
        manual_action_file=manual_action_file,
        proxy_index=proxy_index,
        results_dir=results_dir,
        diagnostics_dir=diagnostics_dir,
        timezone_name=timezone_name,
        run_id=run_id,
        source=source,
        super_debug=bool(browser["super_debug_enabled"]),
    )
    run_logger.debug("collector command=%s", command)
    log_path = collector_log_path or COLLECTOR_LOG_PATH
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rotate_log_file(
        log_path,
        max_bytes=storage["log_max_bytes"],
        backup_count=storage["log_backup_count"],
    )

    process: subprocess.Popen | None = None
    returncode = -1
    timed_out = False
    killed = False
    try:
        collector_log = open(log_path, "a", encoding="utf-8")
    except OSError as exc:
        run_logger.error(
            "collector log open failed path=%s: %s\n%s",
            log_path,
            exc,
            traceback.format_exc(),
        )
        return CollectorResult(
            returncode=-1,
            error=f"collector log open failed: {exc}",
            duration_seconds=time.monotonic() - started,
        )

    try:
        try:
            process = subprocess.Popen(
                command,
                cwd=str(PROJECT_ROOT),
                stdout=collector_log,
                stderr=subprocess.STDOUT,
                **_popen_kwargs(),
            )
        except Exception as exc:
            run_logger.error(
                "collector spawn failed stage=spawn type=%s error=%s\n%s",
                type(exc).__name__,
                exc,
                traceback.format_exc(),
            )
            return CollectorResult(
                returncode=-1,
                error=f"collector spawn failed: {type(exc).__name__}: {exc}",
                duration_seconds=time.monotonic() - started,
            )
        pid = getattr(process, "pid", None)
        run_logger.info(
            "collector started pid=%s timeout=%ss waiting", pid, effective_timeout
        )
        if on_process is not None:
            on_process(process)
        try:
            try:
                returncode = process.wait(timeout=effective_timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                killed = True
                run_logger.warning(
                    "collector timeout pid=%s timeout=%ss; terminating",
                    pid,
                    effective_timeout,
                )
                terminate_process_tree(process)
                process.wait()
                duration = time.monotonic() - started
                run_logger.error(
                    "collector killed after timeout pid=%s duration=%.1fs",
                    pid,
                    duration,
                )
                return CollectorResult(
                    returncode=-1,
                    scan_row=None,
                    error=f"collector timeout after {effective_timeout}s",
                    pid=pid,
                    duration_seconds=duration,
                    timed_out=True,
                    killed=True,
                    browser_mode=browser_mode,
                )
            except KeyboardInterrupt:
                # Let the current collection finish before the scheduler exits.
                try:
                    returncode = process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    killed = True
                    terminate_process_tree(process)
                    process.wait()
                    duration = time.monotonic() - started
                    run_logger.error(
                        "collector interrupted and killed pid=%s duration=%.1fs",
                        pid,
                        duration,
                    )
                    return CollectorResult(
                        returncode=-2,
                        scan_row=None,
                        error="collector interrupted and killed",
                        pid=pid,
                        duration_seconds=duration,
                        killed=True,
                        browser_mode=browser_mode,
                    )
        finally:
            if on_process is not None:
                on_process(None)
    finally:
        collector_log.close()

    duration = time.monotonic() - started
    run_logger.info(
        "collector finished pid=%s exit=%s duration=%.1fs",
        pid,
        returncode,
        duration,
    )
    _forward_collector_tail(base_logger, log_path, returncode)

    try:
        conn = avito_db.connect(db_path)
        try:
            scan_row = conn.execute(
                "SELECT * FROM scan_history "
                "WHERE id > ? AND search_id = ? ORDER BY id DESC LIMIT 1",
                (before_id, search_id),
            ).fetchone()
            if scan_row is None:
                recent = conn.execute(
                    "SELECT id, search_id, status FROM scan_history "
                    "WHERE id > ? ORDER BY id DESC LIMIT 3",
                    (before_id,),
                ).fetchall()
                if recent:
                    run_logger.warning(
                        "scan_history rows after run belong to other searches: %s",
                        [dict(row) for row in recent],
                    )
        finally:
            conn.close()
    except Exception as exc:
        run_logger.error(
            "scan_history read failed db=%s: %s\n%s",
            db_path,
            exc,
            traceback.format_exc(),
        )
        return CollectorResult(
            returncode=returncode,
            scan_row=None,
            error=f"scan_history read failed: {exc}",
            pid=pid,
            duration_seconds=duration,
            browser_mode=browser_mode,
        )

    if scan_row is None:
        if returncode != 0:
            reason = (
                f"collector exited with code {returncode} "
                "before writing scan_history"
            )
        else:
            reason = (
                "collector exited successfully but produced no scan_history row"
            )
        run_logger.error(
            "%s (db=%s before_id=%s pid=%s)",
            reason,
            db_path,
            before_id,
            pid,
        )
        return CollectorResult(
            returncode=returncode,
            scan_row=None,
            error=reason,
            pid=pid,
            duration_seconds=duration,
            browser_mode=browser_mode,
        )
    run_logger.info(
        "scan_history found id=%s status=%s cards=%s new=%s",
        scan_row["id"],
        scan_row["status"],
        scan_row["cards_found"],
        scan_row["new_listings"],
    )
    return CollectorResult(
        returncode=returncode,
        scan_row=scan_row,
        error=None,
        pid=pid,
        duration_seconds=duration,
        browser_mode=browser_mode,
    )


def run_collector(
    search_id: int,
    db_path: Path,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    headless: bool = True,
    proxy_index: int | None = None,
    collector_log_path: Path | None = None,
    results_dir: Path | None = None,
    diagnostics_dir: Path | None = None,
) -> CollectorResult:
    """Run the existing collector as a subprocess and read its scan_history row."""
    return _run_collector_impl(
        search_id,
        db_path,
        timeout_seconds=timeout_seconds,
        headless=headless,
        proxy_index=proxy_index,
        collector_log_path=collector_log_path,
        results_dir=results_dir,
        diagnostics_dir=diagnostics_dir,
    )


class _WindowsJob:
    """Best-effort Windows Job Object for the collector process tree.

    If the process cannot be assigned to the job (for example because the
    parent already runs inside a job), the caller falls back to
    ``taskkill /T /F``.
    """

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

    def __init__(self):
        self._handle = None
        self._kernel32 = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            class LARGE_INTEGER(ctypes.Structure):
                _fields_ = [("QuadPart", ctypes.c_longlong)]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", LARGE_INTEGER),
                    ("PerJobUserTimeLimit", LARGE_INTEGER),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [
                ctypes.c_void_p,
                wintypes.LPCWSTR,
            ]
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            kernel32.AssignProcessToJobObject.argtypes = [
                wintypes.HANDLE,
                wintypes.HANDLE,
            ]
            kernel32.TerminateJobObject.argtypes = [
                wintypes.HANDLE,
                wintypes.UINT,
            ]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not kernel32.SetInformationJobObject(
                handle,
                self.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                kernel32.CloseHandle(handle)
                return
            self._handle = handle
            self._kernel32 = kernel32
        except Exception:
            self._handle = None
            self._kernel32 = None

    def assign(self, process: subprocess.Popen) -> bool:
        if not self._handle or self._kernel32 is None:
            return False
        try:
            return bool(
                self._kernel32.AssignProcessToJobObject(
                    self._handle, int(process._handle)
                )
            )
        except Exception:
            return False

    def terminate(self) -> None:
        if not self._handle or self._kernel32 is None:
            return
        try:
            self._kernel32.TerminateJobObject(self._handle, 1)
        except Exception:
            pass

    def close(self) -> None:
        if not self._handle or self._kernel32 is None:
            return
        try:
            self._kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        self._handle = None
        self._kernel32 = None


class CollectorRunner:
    """Managed collector subprocess used by the integrated application."""

    def __init__(
        self,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        headless: bool = True,
        collector_log_path: Path | None = None,
        results_dir: Path | None = None,
        diagnostics_dir: Path | None = None,
    ):
        self.timeout_seconds = timeout_seconds
        self.headless = bool(headless)
        self.collector_log_path = collector_log_path
        self.results_dir = results_dir
        self.diagnostics_dir = diagnostics_dir
        self._process: subprocess.Popen | None = None
        self._job: _WindowsJob | None = None
        self._lock = threading.Lock()

    def __call__(
        self,
        search_id: int,
        db_path: Path,
        proxy_index: int | None = None,
    ) -> CollectorResult:
        job = _WindowsJob() if os.name == "nt" else None
        with self._lock:
            self._job = job
        try:
            return _run_collector_impl(
                search_id,
                db_path,
                timeout_seconds=self.timeout_seconds,
                on_process=self._set_process,
                headless=self.headless,
                proxy_index=proxy_index,
                collector_log_path=self.collector_log_path,
                results_dir=self.results_dir,
                diagnostics_dir=self.diagnostics_dir,
            )
        finally:
            with self._lock:
                job = self._job
                self._job = None
            if job is not None:
                job.close()

    def _set_process(self, process: subprocess.Popen | None) -> None:
        with self._lock:
            self._process = process
            job = self._job
        if process is not None and job is not None:
            job.assign(process)

    def terminate(self) -> None:
        with self._lock:
            process = self._process
            job = self._job
        if job is not None:
            job.terminate()
        if process is not None:
            terminate_process_tree(process)

    def is_running(self) -> bool:
        with self._lock:
            process = self._process
        return process is not None and process.poll() is None


class Scheduler:
    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        runner: Callable[[int, Path], CollectorResult] | None = None,
        delay_seconds: int = DEFAULT_DELAY_SECONDS,
        poll_seconds: int = DEFAULT_POLL_SECONDS,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        logger: logging.Logger | None = None,
        stop_file: str | Path | None = None,
        wake_event: threading.Event | None = None,
        run_guard: threading.Lock | None = None,
        headless: bool = True,
        auto_analysis: ai_auto_analysis.AutoAnalysisRunner | None = None,
        collector_log_path: str | Path | None = None,
        results_dir: str | Path | None = None,
        diagnostics_dir: str | Path | None = None,
    ):
        self.db_path = Path(db_path).resolve()
        self.headless = bool(headless)
        self.collector_log_path = (
            Path(collector_log_path).resolve()
            if collector_log_path
            else None
        )
        self.results_dir = (
            Path(results_dir).resolve() if results_dir else None
        )
        self.diagnostics_dir = (
            Path(diagnostics_dir).resolve() if diagnostics_dir else None
        )
        self.runner = runner or (
            lambda search_id, path: run_collector(
                search_id,
                path,
                timeout_seconds=timeout_seconds,
                headless=self.headless,
                collector_log_path=self.collector_log_path,
                results_dir=self.results_dir,
                diagnostics_dir=self.diagnostics_dir,
            )
        )
        self.delay_seconds = max(0, int(delay_seconds))
        self.poll_seconds = max(1, int(poll_seconds))
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.logger = logger or logging.getLogger("avito_scheduler")
        self.auto_analysis = auto_analysis or ai_auto_analysis.AutoAnalysisRunner(
            db_path=self.db_path, logger=self.logger
        )
        self.stop_event = threading.Event()
        self.wake_event = wake_event or threading.Event()
        self.run_guard = run_guard or threading.Lock()
        self.is_collecting = threading.Event()
        self.current_search_id: int | None = None
        self.stop_file = (
            Path(stop_file).resolve() if stop_file else DEFAULT_STOP_FILE
        )

    def _wait(self, seconds: float) -> None:
        """Wait for a delay or until a manual run/stop wakes the scheduler."""
        deadline = time.monotonic() + max(0.0, float(seconds))
        while not self.stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if self.wake_event.wait(min(remaining, 0.5)):
                break
        self.wake_event.clear()

    def _connect(self):
        conn = avito_db.connect(self.db_path)
        avito_db.init_db(conn)
        browser = avito_db.get_browser_settings(conn)
        avito_db.recover_stale_scans(
            conn,
            older_than_minutes=avito_db.stale_scan_minutes(
                self.timeout_seconds, browser["manual_timeout_seconds"]
            ),
        )
        return conn

    def due_searches(self, conn: Any, now: str | None = None) -> list[Any]:
        now = now or utcnow()
        return conn.execute(
            """
            SELECT * FROM search_queries
            WHERE enabled = 1
              AND (next_run_at IS NULL OR next_run_at <= ?)
            ORDER BY COALESCE(next_run_at, created_at) ASC, id ASC
            """,
            (now,),
        ).fetchall()

    @staticmethod
    def _is_due(search: Any, now: str | None = None) -> bool:
        if not search or not search["enabled"]:
            return False
        now = now or utcnow()
        return not search["next_run_at"] or search["next_run_at"] <= now

    def _run_one(self, conn: Any, search: Any) -> RunResult:
        search_id = int(search["id"])
        name = search["name"]
        with self.run_guard:
            if self.stop_event.is_set():
                now = utcnow()
                return RunResult(
                    search_id=search_id,
                    name=name,
                    status="stopped",
                    returncode=0,
                    cards_found=0,
                    new_listings=0,
                    error=None,
                    started_at=now,
                    finished_at=now,
                    duration_seconds=0.0,
                    next_run_at=search["next_run_at"],
                )
            self.is_collecting.set()
            self.current_search_id = search_id
            try:
                return self._run_one_inner(conn, search)
            finally:
                self.is_collecting.clear()
                self.current_search_id = None
                # The scan is committed at this point: let the automatic AI
                # worker pick up the listings it has just discovered.  The
                # call only sets an event and never blocks the scheduler.
                self.auto_analysis.trigger()

    def _call_runner(
        self, search_id: int, proxy_index: int | None
    ) -> CollectorResult:
        """Call the configured runner, passing a proxy when it supports it."""
        try:
            params = inspect.signature(self.runner).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_proxy = "proxy_index" in params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in params.values()
        )
        if accepts_proxy:
            return self.runner(
                search_id, self.db_path, proxy_index=proxy_index
            )
        return self.runner(search_id, self.db_path)

    def _run_with_proxies(
        self, conn: Any, search: Any, search_id: int
    ) -> CollectorResult:
        """Run one search, switching proxies according to the NET-1 settings."""
        settings = avito_db.get_proxy_settings(conn)
        entries = proxy_manager.parse_proxy_list(settings["list_text"])
        attempts, start = proxy_manager.build_attempts(settings, entries)
        if not attempts:
            error = "Прокси не выбран или список прокси пуст"
            proxy_manager.record_proxy_event(
                conn,
                search_id,
                search["name"],
                None,
                "error",
                error,
                switched=False,
                final_result="error",
            )
            conn.commit()
            return CollectorResult(
                returncode=8, scan_row=None, error=error
            )

        last: CollectorResult | None = None
        for position, (proxy_index, entry) in enumerate(attempts):
            result = self._call_runner(search_id, proxy_index)
            last = result
            success = (
                result.returncode == 0
                and result.scan_row is not None
                and result.scan_row["status"] == "success"
            )
            error = result.error
            if not error and result.scan_row is not None:
                error = result.scan_row["errors"]
            if not error:
                error = f"collector exit code {result.returncode}"
            if success:
                proxy_manager.record_proxy_event(
                    conn,
                    search_id,
                    search["name"],
                    entry,
                    "success",
                    switched=position > 0,
                    final_result="success",
                )
                conn.commit()
                break
            next_entry = (
                attempts[position + 1][1]
                if position + 1 < len(attempts)
                else None
            )
            switch = (
                proxy_manager.should_switch(
                    result.returncode,
                    error,
                    proxy_configured=entry is not None,
                )
                and next_entry is not None
            )
            proxy_manager.record_proxy_event(
                conn,
                search_id,
                search["name"],
                entry,
                "error",
                error,
                switched=switch,
                next_proxy=next_entry,
                final_result="switched" if switch else "error",
            )
            conn.commit()
            if not switch:
                break

        if settings["mode"] in ("auto", "auto_wrap") and entries:
            avito_db.set_proxy_position(
                conn,
                proxy_manager.advance_position(settings, entries, start),
            )
        return last or CollectorResult(
            returncode=8, scan_row=None, error="Прокси не выбран"
        )

    def _run_source(self, conn: Any, search_id: int) -> str:
        """Return ``manual`` when the web UI queued this search explicitly."""
        state = avito_db.get_scheduler_state(conn)
        marker = state.get("manual_search_id")
        if marker and str(marker) == str(search_id):
            avito_db.set_scheduler_state(conn, "manual_search_id", "")
            return "manual"
        return "scheduler"

    def _run_one_inner(self, conn: Any, search: Any) -> RunResult:
        search_id = int(search["id"])
        name = search["name"]
        run_id = log_context.new_run_id()
        source = self._run_source(conn, search_id)
        context = log_context.RunContext(
            run_id, search_id, source, "scheduler"
        )
        run_logger = log_context.context_logger(self.logger, context)
        token = _CURRENT_RUN.set(context)
        started_at = utcnow()
        planned_at = search["next_run_at"]
        try:
            delay = 0.0
            if planned_at:
                try:
                    delay = (
                        datetime.fromisoformat(started_at)
                        - datetime.fromisoformat(planned_at)
                    ).total_seconds()
                except ValueError:
                    delay = 0.0
            run_logger.info(
                "selected search name=%s planned=%s actual=%s delay=%.1fs",
                name,
                planned_at,
                started_at,
                delay,
            )
            avito_db.set_scheduler_state(conn, "last_check_at", started_at)
            avito_db.set_scheduler_state(
                conn, "current_search_id", str(search_id)
            )
            collector = self._run_with_proxies(conn, search, search_id)
        finally:
            _CURRENT_RUN.reset(token)
        finished_at = utcnow()
        scan_row = collector.scan_row
        success = (
            collector.returncode == 0
            and scan_row is not None
            and scan_row["status"] == "success"
        )
        status = "success" if success else "error"
        if success:
            error = None
        else:
            error = collector.error
            if not error and scan_row is not None:
                error = scan_row["errors"]
            if not error:
                error = f"collector exit code {collector.returncode}"
            if error:
                error = proxy_manager.sanitize_proxy_text(error)

        # A CAPTCHA block pauses this search instead of retrying at the normal
        # interval.  The pause is configured in the experimental settings and
        # never shortens the interval (see avito_db.update_search_run).
        captcha_pause: int | None = None
        if not success and collector.returncode == 2:
            if block_detection.classify_block(error) == "captcha":
                pause = int(
                    avito_db.get_browser_settings(conn)["captcha_pause_minutes"]
                )
                if pause > 0:
                    captcha_pause = pause

        avito_db.update_search_run(
            conn,
            search_id,
            status=status,
            error=error,
            started_at=started_at,
            finished_at=finished_at,
            pause_minutes=captcha_pause,
        )
        avito_db.set_scheduler_state(conn, "current_search_id", "")
        avito_db.set_scheduler_state(conn, "last_finished_at", finished_at)
        avito_db.set_scheduler_state(conn, "last_error", error or "")
        try:
            if not success:
                scan_id = None
                if scan_row is not None:
                    try:
                        scan_id = int(scan_row["id"])
                    except (KeyError, TypeError, ValueError):
                        scan_id = None
                with conn:
                    telegram_notifier.enqueue_search_error(
                        conn, search, error or "unknown error", scan_id, finished_at
                    )
                    if "429" in (error or ""):
                        telegram_notifier.enqueue_http_429(
                            conn, search, error or "HTTP 429", finished_at
                        )
            telegram_notifier.process_outbox(conn, limit=10)
        except Exception as exc:
            run_logger.error("telegram notification error: %s", exc)
        updated = avito_db.get_search(conn, search_id)
        next_run_at = updated["next_run_at"] if updated else None
        if captcha_pause:
            run_logger.info(
                "captcha pause applied minutes=%s next_run_at=%s",
                captcha_pause,
                next_run_at,
            )
        cards_found = int(scan_row["cards_found"]) if scan_row else 0
        new_listings = int(scan_row["new_listings"]) if scan_row else 0
        try:
            duration = (
                datetime.fromisoformat(finished_at)
                - datetime.fromisoformat(started_at)
            ).total_seconds()
        except ValueError:
            duration = 0.0

        run_logger.info(
            "schedule search_id=%s old_next=%s new_next=%s interval=%s "
            "reason=%s",
            search_id,
            planned_at,
            next_run_at,
            search["interval_minutes"],
            "success" if success else "error",
        )
        http_status = "-"
        if error:
            match = re.search(r"HTTP\s+(\d{3})", error)
            if match:
                http_status = match.group(1)
        summary = (
            "run summary status=%s duration=%.1fs collector=%s pid=%s "
            "exit=%s browser=%s http=%s cards=%s new=%s scan_history=%s "
            "next_run_at=%s error=%s"
        )
        summary_args = (
            status,
            duration,
            "ok" if collector.returncode == 0 else "error",
            collector.pid,
            collector.returncode,
            collector.browser_mode or "-",
            http_status,
            cards_found,
            new_listings,
            "yes" if scan_row is not None else "no",
            next_run_at,
            error or "-",
        )
        if success:
            run_logger.info(summary, *summary_args)
        else:
            run_logger.error(summary, *summary_args)

        return RunResult(
            search_id=search_id,
            name=name,
            status=status,
            returncode=collector.returncode,
            cards_found=cards_found,
            new_listings=new_listings,
            error=error,
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=duration,
            next_run_at=next_run_at,
        )

    def _safe_run_one(self, conn: Any, search: Any) -> RunResult:
        try:
            return self._run_one(conn, search)
        except Exception as exc:
            search_id = int(search["id"])
            now = utcnow()
            avito_db.set_scheduler_state(conn, "current_search_id", "")
            avito_db.set_scheduler_state(conn, "last_error", str(exc))
            self.logger.exception(
                "search id=%s crashed: %s", search_id, exc
            )
            try:
                avito_db.update_search_run(
                    conn,
                    search_id,
                    status="error",
                    error=str(exc),
                    started_at=now,
                    finished_at=now,
                )
            except Exception:
                pass
            updated = avito_db.get_search(conn, search_id)
            return RunResult(
                search_id=search_id,
                name=search["name"],
                status="error",
                returncode=-1,
                cards_found=0,
                new_listings=0,
                error=str(exc),
                started_at=now,
                finished_at=now,
                duration_seconds=0.0,
                next_run_at=updated["next_run_at"] if updated else None,
            )

    def run_due(self, once: bool = True, dry_run: bool = False) -> list[RunResult]:
        conn = self._connect()
        results: list[RunResult] = []
        try:
            avito_db.set_scheduler_state(conn, "last_check_at", utcnow())
            try:
                telegram_notifier.process_outbox(conn, limit=10)
            except Exception as exc:
                self.logger.error("telegram notification error: %s", exc)
            if dry_run:
                due = self.due_searches(conn)
                for search in due:
                    current = avito_db.get_search(conn, int(search["id"]))
                    if not current or not current["enabled"]:
                        continue
                    if not self._is_due(current):
                        continue
                    self.logger.info(
                        "would run search id=%s name=%s next_run_at=%s",
                        current["id"],
                        current["name"],
                        current["next_run_at"],
                    )
                    results.append(
                        RunResult(
                            search_id=int(current["id"]),
                            name=current["name"],
                            status="dry_run",
                            returncode=0,
                            cards_found=0,
                            new_listings=0,
                            error=None,
                            started_at=utcnow(),
                            finished_at=utcnow(),
                            duration_seconds=0.0,
                            next_run_at=current["next_run_at"],
                        )
                    )
                return results

            processed: set[int] = set()
            while not self.stop_event.is_set():
                if self.stop_file.exists():
                    self.logger.info("stop file detected")
                    self.stop_event.set()
                    break
                try:
                    due = [
                        search
                        for search in self.due_searches(conn)
                        if int(search["id"]) not in processed
                    ]
                except sqlite3.OperationalError as exc:
                    self.logger.error("sqlite busy while reading queue: %s", exc)
                    break
                if not due:
                    break
                search = due[0]
                search_id = int(search["id"])
                processed.add(search_id)
                current = avito_db.get_search(conn, search_id)
                if not current:
                    self.logger.warning(
                        "skip search id=%s: removed from database", search_id
                    )
                    continue
                if not current["enabled"]:
                    self.logger.info(
                        "skip search id=%s: disabled", search_id
                    )
                    continue
                if not self._is_due(current):
                    self.logger.info(
                        "skip search id=%s: next_run_at=%s is in the future",
                        search_id,
                        current["next_run_at"],
                    )
                    continue
                results.append(self._safe_run_one(conn, current))
                if self.stop_event.is_set():
                    break
                if self.delay_seconds:
                    try:
                        more = [
                            search
                            for search in self.due_searches(conn)
                            if int(search["id"]) not in processed
                        ]
                    except sqlite3.OperationalError:
                        more = []
                    if more:
                        self._wait(self.delay_seconds)
        finally:
            conn.close()
        if not dry_run:
            # ``--once`` exits right after this call, so the automatic AI step
            # runs synchronously instead of in the background worker.
            self.auto_analysis.run_cycle()
        return results

    def run_forever(self) -> None:
        self.logger.info(
            "scheduler starting db=%s poll=%ss delay=%ss timeout=%ss",
            self.db_path,
            self.poll_seconds,
            self.delay_seconds,
            self.timeout_seconds,
        )
        conn = self._connect()
        self.auto_analysis.start()
        idle_cycles = 0
        try:
            while not self.stop_event.is_set():
                if self.stop_file.exists():
                    self.logger.info(
                        "scheduler stop requested: stop file %s",
                        self.stop_file,
                    )
                    self.stop_event.set()
                    break
                avito_db.set_scheduler_state(conn, "last_check_at", utcnow())
                try:
                    due = self.due_searches(conn)
                    active = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM search_queries "
                            "WHERE enabled = 1"
                        ).fetchone()[0]
                    )
                except sqlite3.OperationalError as exc:
                    self.logger.error("sqlite busy while reading queue: %s", exc)
                    self._wait(self.poll_seconds)
                    continue
                if not due:
                    idle_cycles += 1
                    try:
                        telegram_notifier.process_outbox(conn, limit=10)
                    except Exception as exc:
                        self.logger.error(
                            "telegram notification error: %s", exc
                        )
                    if idle_cycles == 1 or idle_cycles % 20 == 0:
                        self.logger.info(
                            "no due searches; active=%s due=0 "
                            "next_check_in=%ss",
                            active,
                            self.poll_seconds,
                        )
                    else:
                        self.logger.debug(
                            "no due searches; active=%s due=0", active
                        )
                    self._wait(self.poll_seconds)
                    continue
                idle_cycles = 0
                search = due[0]
                search_id = int(search["id"])
                current = avito_db.get_search(conn, search_id)
                if not current:
                    self.logger.warning(
                        "skip search id=%s: removed from database", search_id
                    )
                    continue
                if not current["enabled"]:
                    self.logger.info(
                        "skip search id=%s: disabled", search_id
                    )
                    continue
                if not self._is_due(current):
                    self.logger.info(
                        "skip search id=%s: next_run_at=%s is in the future",
                        search_id,
                        current["next_run_at"],
                    )
                    continue
                self._safe_run_one(conn, current)
                if self.stop_event.is_set() or self.stop_file.exists():
                    self.stop_event.set()
                    break
                if self.delay_seconds:
                    self._wait(self.delay_seconds)
        except Exception:
            self.logger.exception("scheduler crashed")
            raise
        finally:
            self.auto_analysis.stop()
            conn.close()
            self.logger.info("scheduler stopped")


def print_status(db_path: Path) -> int:
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        rows = avito_db.list_searches(conn)
        if not rows:
            print("Поисков нет")
            return 0
        now = utcnow()
        print(
            "id | enabled | interval | last_status | last_run_at | "
            "next_run_at | due | name"
        )
        for row in rows:
            due = "yes" if Scheduler._is_due(row, now) else "no"
            print(
                f"{row['id']} | {bool(row['enabled'])} | "
                f"{row['interval_minutes']} | {row['last_status']} | "
                f"{row['last_run_at']} | {row['next_run_at']} | {due} | "
                f"{row['name']}"
            )
        print("scheduler_state:", avito_db.get_scheduler_state(conn))
        return 0
    finally:
        conn.close()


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
    parser = argparse.ArgumentParser(description="Планировщик Avito Hunter")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Единый каталог данных (БД, logs, results, diagnostics)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Путь к SQLite (приоритет над --data-dir)",
    )
    parser.add_argument("--once", action="store_true", help="Обработать очередь и выйти")
    parser.add_argument("--status", action="store_true", help="Показать расписание")
    parser.add_argument(
        "--dry-run", action="store_true", help="Показать очередь без запуска"
    )
    parser.add_argument(
        "--delay-seconds",
        type=int,
        default=DEFAULT_DELAY_SECONDS,
        help="Пауза между сборами",
    )
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=DEFAULT_POLL_SECONDS,
        help="Пауза при пустой очереди",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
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
    db_path = paths.db_path
    if args.status:
        return print_status(db_path)

    logger = configure_logging(paths.scheduler_log_path)
    lock = SchedulerLock(paths.lock_file)
    if not lock.acquire():
        message = f"Планировщик уже запущен (lock: {lock.path})"
        print(message, file=sys.stderr)
        logger.error(message)
        return 2

    stop_file = paths.stop_file
    stop_file.unlink(missing_ok=True)
    scheduler = Scheduler(
        db_path=db_path,
        delay_seconds=args.delay_seconds,
        poll_seconds=args.poll_seconds,
        timeout_seconds=args.timeout_seconds,
        logger=logger,
        stop_file=stop_file,
        collector_log_path=paths.collector_log_path,
        results_dir=paths.results_dir,
        diagnostics_dir=paths.diagnostics_dir,
        headless=not args.show_browser,
    )

    def handle_stop_signal(signum: int, frame: Any) -> None:
        # A second signal must not restart the shutdown or duplicate the log.
        if scheduler.stop_event.is_set():
            return
        logger.info(
            "signal %s received; stopping after current collection", signum
        )
        scheduler.stop_event.set()

    signal.signal(signal.SIGINT, handle_stop_signal)
    if os.name != "nt":
        # POSIX services stop the process with SIGTERM (kill, systemctl stop,
        # docker stop).  Windows keeps its existing Ctrl+C-only behaviour.
        signal.signal(signal.SIGTERM, handle_stop_signal)

    try:
        state_conn = avito_db.connect(db_path)
        try:
            avito_db.init_db(state_conn)
            storage = avito_db.get_storage_settings(state_conn)
            avito_db.set_scheduler_state(state_conn, "started_at", utcnow())
            avito_db.set_scheduler_state(state_conn, "current_search_id", "")
        finally:
            state_conn.close()
        apply_log_settings(
            logger, storage["log_max_bytes"], storage["log_backup_count"]
        )
        logger.info("scheduler started db=%s", db_path)
        if args.dry_run:
            results = scheduler.run_due(dry_run=True)
            if not results:
                print("Просроченных поисков нет")
            for result in results:
                print(
                    f"would run: id={result.search_id} name={result.name} "
                    f"next_run_at={result.next_run_at}"
                )
            return 0
        if args.once:
            results = scheduler.run_due(once=True)
            if not results:
                print("Просроченных поисков нет")
            for result in results:
                print(
                    f"id={result.search_id} status={result.status} "
                    f"cards={result.cards_found} new={result.new_listings} "
                    f"next_run_at={result.next_run_at}"
                )
            return 0
        scheduler.run_forever()
        return 0
    except KeyboardInterrupt:
        logger.info("scheduler interrupted")
        return 130
    finally:
        stop_file.unlink(missing_ok=True)
        try:
            state_conn = avito_db.connect(db_path)
            try:
                avito_db.init_db(state_conn)
                avito_db.set_scheduler_state(
                    state_conn, "stopped_at", utcnow()
                )
                avito_db.set_scheduler_state(
                    state_conn, "current_search_id", ""
                )
            finally:
                state_conn.close()
        except Exception as exc:
            logger.error("failed to update scheduler_state: %s", exc)
        lock.release()
        logger.info("scheduler stopped")


if __name__ == "__main__":
    raise SystemExit(main())
