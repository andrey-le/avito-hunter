#!/usr/bin/env python3
"""Lifecycle manager for the integrated Avito Hunter application.

The manager owns the cross-process scheduler lock, the scheduler thread, the
stop/wake events, the maintenance guard and the managed collector runner.  It
is deliberately independent from FastAPI so it can be tested in isolation.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import avito_db
import scheduler as scheduler_module
from scheduler import CollectorResult, CollectorRunner, Scheduler, SchedulerLock

DEFAULT_DB_PATH = scheduler_module.DEFAULT_DB_PATH
DEFAULT_STOP_FILE = scheduler_module.DEFAULT_STOP_FILE
DEFAULT_LOG_PATH = scheduler_module.DEFAULT_LOG_PATH


class SchedulerAlreadyRunning(RuntimeError):
    """Raised when the scheduler lock is already held."""


class SchedulerBusy(RuntimeError):
    """Raised when maintenance cannot start because a collection is active."""


class SchedulerManager:
    """Own the scheduler thread and its process-wide lock."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        runner: Callable[[int, Path], CollectorResult] | None = None,
        delay_seconds: int = scheduler_module.DEFAULT_DELAY_SECONDS,
        poll_seconds: int = scheduler_module.DEFAULT_POLL_SECONDS,
        timeout_seconds: int = scheduler_module.DEFAULT_TIMEOUT_SECONDS,
        logger: logging.Logger | None = None,
        stop_file: str | Path | None = None,
        log_path: str | Path | None = None,
        collector_log_path: str | Path | None = None,
        results_dir: str | Path | None = None,
        diagnostics_dir: str | Path | None = None,
        lock_path: str | Path | None = None,
        headless: bool = True,
    ):
        self.db_path = Path(db_path).resolve()
        self.lock_path = (
            Path(lock_path).resolve()
            if lock_path is not None
            else self.db_path.with_suffix(".lock")
        )
        self.stop_file = Path(
            stop_file if stop_file is not None else DEFAULT_STOP_FILE
        ).resolve()
        self.collector_log_path = (
            Path(collector_log_path).resolve()
            if collector_log_path is not None
            else None
        )
        self.results_dir = (
            Path(results_dir).resolve() if results_dir is not None else None
        )
        self.diagnostics_dir = (
            Path(diagnostics_dir).resolve()
            if diagnostics_dir is not None
            else None
        )
        self.delay_seconds = max(0, int(delay_seconds))
        self.poll_seconds = max(1, int(poll_seconds))
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.headless = bool(headless)

        self._owns_logger = logger is None
        self.logger = logger or scheduler_module.configure_logging(
            Path(log_path if log_path is not None else DEFAULT_LOG_PATH).resolve()
        )

        self._collector_runner = runner or CollectorRunner(
            timeout_seconds=self.timeout_seconds,
            headless=self.headless,
            collector_log_path=self.collector_log_path,
            results_dir=self.results_dir,
            diagnostics_dir=self.diagnostics_dir,
        )
        self._lock = SchedulerLock(self.lock_path)
        self._state_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._scheduler: Scheduler | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._run_guard = threading.Lock()
        self._started = False
        self._lock_held = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Acquire the lock and start the scheduler thread."""
        with self._state_lock:
            if self.is_running:
                raise SchedulerAlreadyRunning("Scheduler is already running")

            # A previous thread may have crashed without a clean stop().
            if self._thread is not None and not self._thread.is_alive():
                self._thread = None
                self._scheduler = None
                self._started = False
                self._release_lock_if_held()

            if not self._lock.acquire():
                raise SchedulerAlreadyRunning(
                    f"Scheduler lock is already held: {self.lock_path}"
                )
            self._lock_held = True

            try:
                self.stop_file.unlink(missing_ok=True)
                self._stop_event.clear()
                self._wake_event.clear()

                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.init_db(conn)
                    avito_db.set_scheduler_state(
                        conn, "started_at", scheduler_module.utcnow()
                    )
                    avito_db.set_scheduler_state(
                        conn, "current_search_id", ""
                    )
                finally:
                    conn.close()

                self._scheduler = Scheduler(
                    db_path=self.db_path,
                    runner=self._collector_runner,
                    delay_seconds=self.delay_seconds,
                    poll_seconds=self.poll_seconds,
                    timeout_seconds=self.timeout_seconds,
                    logger=self.logger,
                    stop_file=self.stop_file,
                    wake_event=self._wake_event,
                    run_guard=self._run_guard,
                    collector_log_path=self.collector_log_path,
                    results_dir=self.results_dir,
                    diagnostics_dir=self.diagnostics_dir,
                )
                self._thread = threading.Thread(
                    target=self._run,
                    name="avito-scheduler",
                    daemon=False,
                )
                self._started = True
                self._thread.start()
            except Exception:
                self._started = False
                self._thread = None
                self._scheduler = None
                self._release_lock_if_held()
                raise

    def _run(self) -> None:
        try:
            if self._scheduler is not None:
                self._scheduler.run_forever()
        except Exception:
            self.logger.exception("scheduler thread crashed")
        finally:
            # The thread may have been stopped through the Web UI without a
            # subsequent manager.stop(); record the stopped state immediately.
            self._update_stopped_state()
            try:
                self.stop_file.unlink(missing_ok=True)
            except OSError:
                pass

    def request_stop(self) -> None:
        """Ask the scheduler to stop after the current collection."""
        self._stop_event.set()
        self._wake_event.set()
        try:
            self.stop_file.write_text("stop", encoding="utf-8")
        except OSError:
            pass

    def stop(self, timeout: float | None = None) -> bool:
        """Stop the thread, terminate the collector if needed, release the lock.

        Returns ``True`` when the thread has stopped and the lock was released.
        The lock is deliberately retained while the thread is still alive.
        """
        with self._state_lock:
            thread = self._thread
            if thread is None:
                self._release_lock_if_held()
                return True

            self.request_stop()
            wait_timeout = (
                self.timeout_seconds + 10
                if timeout is None
                else max(0.0, float(timeout))
            )
            thread.join(timeout=wait_timeout)

            if thread.is_alive():
                terminate = getattr(self._collector_runner, "terminate", None)
                if callable(terminate):
                    try:
                        terminate()
                    except Exception:
                        self.logger.exception(
                            "failed to terminate collector process tree"
                        )
                thread.join(timeout=10)

            if thread.is_alive():
                self.logger.error(
                    "scheduler thread did not stop; lock retained at %s",
                    self.lock_path,
                )
                return False

            self._thread = None
            self._scheduler = None
            self._started = False
            self._update_stopped_state()
            self.stop_file.unlink(missing_ok=True)
            self._release_lock_if_held()
            self._close_logger()
            return True

    def wake(self) -> None:
        """Wake an idle scheduler so it re-reads the queue immediately."""
        self._wake_event.set()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def is_collecting(self) -> bool:
        scheduler = self._scheduler
        return bool(scheduler is not None and scheduler.is_collecting.is_set())

    @property
    def current_search_id(self) -> int | None:
        scheduler = self._scheduler
        return scheduler.current_search_id if scheduler is not None else None

    @property
    def scheduler(self) -> Scheduler | None:
        return self._scheduler

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    @property
    def run_guard(self) -> threading.Lock:
        return self._run_guard

    @property
    def collector_runner(self) -> Any:
        return self._collector_runner

    def status(self) -> dict[str, Any]:
        return {
            "running": self.is_running,
            "collecting": self.is_collecting,
            "current_search_id": self.current_search_id,
            "thread_alive": bool(self._thread and self._thread.is_alive()),
            "lock_held": self._lock_held,
            "lock_path": str(self.lock_path),
        }

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------
    @contextmanager
    def maintenance_guard(self) -> Iterator[None]:
        """Block a new collection while maintenance runs.

        Raises :class:`SchedulerBusy` when a collection is already active.
        """
        if self.is_collecting:
            raise SchedulerBusy("collector is running")
        if not self._run_guard.acquire(blocking=False):
            raise SchedulerBusy("collector is running")
        try:
            if self.is_collecting:
                raise SchedulerBusy("collector is running")
            yield
        finally:
            self._run_guard.release()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _update_stopped_state(self) -> None:
        try:
            conn = avito_db.connect(self.db_path)
            try:
                avito_db.init_db(conn)
                avito_db.set_scheduler_state(
                    conn, "stopped_at", scheduler_module.utcnow()
                )
                avito_db.set_scheduler_state(conn, "current_search_id", "")
            finally:
                conn.close()
        except Exception:
            self.logger.exception("failed to update scheduler_state on stop")

    def _release_lock_if_held(self) -> None:
        if self._lock_held:
            self._lock.release()
            self._lock_held = False

    def _close_logger(self) -> None:
        if not self._owns_logger:
            return
        for handler in list(self.logger.handlers):
            try:
                handler.close()
            except Exception:
                pass
            self.logger.removeHandler(handler)
