#!/usr/bin/env python3
"""Automatic exact publication-time fetch for newly discovered listings.

The search card often shows only a relative date ("7 дней назад"), while the
listing detail page footer contains the exact time ("сегодня в 12:59").  New
listings with a day-precision date are queued in ``publication_queue`` and this
worker fetches the detail page in the background.

The worker never blocks the scheduler: it is a daemon thread, it shares the
scheduler's ``run_guard`` so two browsers never run at once, and every failure
is recorded with a retry delay instead of being raised.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import avito_db
import proxy_manager

BLOCKED_RETRY_MINUTES = 30
NOT_FOUND_RETRY_HOURS = 6
ERROR_RETRY_MINUTES = 15
MAX_ATTEMPTS = 5


def _future(minutes: int = 0, hours: int = 0) -> str:
    value = datetime.now(timezone.utc) + timedelta(
        minutes=minutes, hours=hours
    )
    return value.isoformat(timespec="seconds")


class PublicationRunner:
    """Fetch exact publication times for queued listings."""

    def __init__(
        self,
        db_path: str | Path,
        logger: logging.Logger | None = None,
        fetcher: Callable[..., dict[str, Any]] | None = None,
        max_per_cycle: int = 3,
        poll_seconds: float = 1.0,
        run_guard: threading.Lock | None = None,
    ):
        self.db_path = Path(db_path).resolve()
        self.logger = logger or logging.getLogger("avito_publication")
        self.fetcher = fetcher or self._default_fetcher
        self.max_per_cycle = max(1, int(max_per_cycle))
        self.poll_seconds = max(0.1, float(poll_seconds))
        self.run_guard = run_guard
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cycle_lock = threading.Lock()

    @staticmethod
    def _default_fetcher(
        avito_id: str, db_path: Path, **kwargs: Any
    ) -> dict[str, Any]:
        import public_search_probe

        return public_search_probe.collect_detail_publication(
            avito_id, db_path, **kwargs
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="avito-publication", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=max(0.0, float(timeout)))

    def trigger(self) -> None:
        self._wake.set()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while True:
            self._wake.wait(self.poll_seconds)
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self.run_cycle()
            except Exception:
                self.logger.exception("publication queue cycle crashed")

    # ------------------------------------------------------------------
    # One cycle
    # ------------------------------------------------------------------
    def run_cycle(self) -> dict[str, Any]:
        """Process one bounded batch.  Never raises."""
        if not self._cycle_lock.acquire(blocking=False):
            return {"reason": "cycle_in_progress"}
        try:
            conn = avito_db.connect(self.db_path)
            try:
                candidates = avito_db.list_publication_candidates(
                    conn, limit=self.max_per_cycle
                )
                browser = avito_db.get_browser_settings(conn)
                proxy_settings = avito_db.get_proxy_settings(conn)
                # The current setting is read on every cycle so a timezone
                # change applies without restarting the application.
                timezone_name = avito_db.get_display_timezone_name(conn)
                proxy_entries = proxy_manager.parse_proxy_list(
                    proxy_settings["list_text"]
                )
                proxy_attempts, _ = proxy_manager.build_attempts(
                    proxy_settings, proxy_entries
                )
                proxy_index = (
                    proxy_attempts[0][0] if proxy_attempts else None
                )
            finally:
                conn.close()
            summary: dict[str, Any] = {
                "processed": 0,
                "ok": 0,
                "blocked": 0,
                "failed": 0,
                "skipped": 0,
                "reason": None,
            }
            for row in candidates:
                if self._stop.is_set():
                    summary["reason"] = "stopped"
                    break
                avito_id = str(row["avito_id"])
                result = self._process_one(
                    avito_id, browser, proxy_index, timezone_name
                )
                summary["processed"] += 1
                if result.get("ok"):
                    summary["ok"] += 1
                elif result.get("error_code") == "collector_busy":
                    summary["skipped"] += 1
                elif result.get("error_code") in (
                    "http_blocked",
                    "proxy_error",
                    "publication_not_found",
                ):
                    summary["blocked"] += 1
                else:
                    summary["failed"] += 1
            return summary
        except Exception:
            self.logger.exception("publication queue cycle failed")
            return {"reason": "cycle_failed"}
        finally:
            self._cycle_lock.release()

    def _process_one(
        self,
        avito_id: str,
        browser: dict[str, Any],
        proxy_index: int | None = None,
        timezone_name: str | None = None,
    ) -> dict[str, Any]:
        if self.run_guard is not None and not self.run_guard.acquire(
            blocking=False
        ):
            return {"ok": False, "error_code": "collector_busy"}
        try:
            result = self.fetcher(
                avito_id,
                self.db_path,
                headless=not browser["visible"],
                browser_path=None,
                timeout_ms=45000,
                wait_ms=5000,
                user_agent=(
                    browser["user_agent"] if browser["ua_override"] else None
                ),
                manual_timeout_seconds=browser["manual_timeout_seconds"],
                proxy_index=proxy_index,
                timezone_name=timezone_name,
            )
        except Exception as exc:
            self.logger.exception(
                "publication fetch crashed listing=%s", avito_id
            )
            result = {
                "ok": False,
                "error_code": "unknown_error",
                "error": str(exc),
            }
        finally:
            if self.run_guard is not None:
                self.run_guard.release()

        conn = avito_db.connect(self.db_path)
        try:
            if result.get("ok"):
                avito_db.mark_publication_result(conn, avito_id, True)
                self.logger.info(
                    "publication time ok listing=%s", avito_id
                )
                return {"ok": True}
            code = str(result.get("error_code") or "")
            message = str(result.get("error") or code or "unknown error")
            if code in ("http_blocked", "proxy_error"):
                next_at = _future(minutes=BLOCKED_RETRY_MINUTES)
                avito_db.mark_publication_result(
                    conn, avito_id, False, message, next_at, MAX_ATTEMPTS
                )
                self.logger.warning(
                    "publication fetch blocked listing=%s error=%s",
                    avito_id,
                    message,
                )
                return {"ok": False, "error_code": code}
            if code == "publication_not_found":
                next_at = _future(hours=NOT_FOUND_RETRY_HOURS)
                avito_db.mark_publication_result(
                    conn, avito_id, False, message, next_at, MAX_ATTEMPTS
                )
                self.logger.warning(
                    "publication time not found listing=%s", avito_id
                )
                return {"ok": False, "error_code": code}
            if code in ("listing_not_found", "url_missing"):
                avito_db.mark_publication_result(
                    conn, avito_id, False, message, None, 1
                )
                self.logger.warning(
                    "publication fetch skipped listing=%s code=%s",
                    avito_id,
                    code,
                )
                return {"ok": False, "error_code": code}
            next_at = _future(minutes=ERROR_RETRY_MINUTES)
            avito_db.mark_publication_result(
                conn, avito_id, False, message, next_at, MAX_ATTEMPTS
            )
            self.logger.warning(
                "publication fetch failed listing=%s code=%s error=%s",
                avito_id,
                code or "unknown",
                message,
            )
            return {"ok": False, "error_code": code}
        finally:
            conn.close()
