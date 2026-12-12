#!/usr/bin/env python3
"""Automatic AI analysis of newly discovered listings (stage AI-4).

The runner is a small worker thread owned by the :class:`scheduler.Scheduler`.
It is triggered after every collection and processes a bounded batch of
listings that were first seen after the feature was enabled and still have no
stored AI result.

Design notes
------------
* The Playwright collector never talks to the AI provider.  The analysis runs
  only after the scan has been committed to SQLite.
* The worker is a daemon thread, so a slow provider can never keep the process
  alive or block the collection loop.
* A listing is analysed at most once per cycle and only when it has no
  ``ai_analyses`` row.  ``ai_analysis_service`` keeps a per-listing lock, so a
  manual analysis and an automatic one never run concurrently.
* AI is an optional subsystem: every failure is logged and counted, never
  raised, and never stops the scheduler or the collector.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import ai_analysis_service
import ai_provider
import avito_db

# Result codes that mean "nothing to do right now" rather than an AI failure.
SKIP_ERROR_CODES = frozenset(
    {
        "analysis_in_progress",
        "profile_disabled",
        "profile_changed",
        "profile_not_found",
        "listing_not_found",
    }
)


class AutoAnalysisRunner:
    """Run automatic AI analysis in a background thread."""

    def __init__(
        self,
        db_path: str | Path,
        logger: logging.Logger | None = None,
        http_client: Any | None = None,
        poll_seconds: float = 1.0,
    ):
        self.db_path = Path(db_path).resolve()
        self.logger = logger or logging.getLogger("avito_ai")
        self.http_client = http_client
        self.poll_seconds = max(0.1, float(poll_seconds))
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cycle_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = None
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="avito-ai-auto", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, float(timeout)))
            # Keep the reference while the thread is still finishing a slow
            # provider call: start() must not create a second worker.
            if not thread.is_alive():
                self._thread = None

    def trigger(self) -> None:
        """Ask the worker to run a cycle as soon as possible."""
        self._wake.set()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while True:
            self._wake.wait(self.poll_seconds)
            if self._stop.is_set():
                return
            if not self._wake.is_set():
                continue
            self._wake.clear()
            try:
                self.run_cycle()
            except Exception:
                self.logger.exception("auto AI analysis cycle crashed")

    # ------------------------------------------------------------------
    # One cycle
    # ------------------------------------------------------------------
    def run_cycle(self) -> dict[str, Any]:
        """Process one bounded batch.  Never raises."""
        if not self._cycle_lock.acquire(blocking=False):
            return self._summary(reason="cycle_in_progress")
        try:
            return self._run_cycle_locked()
        except Exception:
            self.logger.exception("auto AI analysis cycle failed")
            return self._summary(reason="cycle_failed")
        finally:
            self._cycle_lock.release()

    @staticmethod
    def _summary(**overrides: Any) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "enabled": False,
            "analyzed": 0,
            "errors": 0,
            "skipped": 0,
            "pending": 0,
            "tokens": 0,
            "reasoning": 0,
            "failed": 0,
            "reason": None,
        }
        summary.update(overrides)
        return summary

    def _run_cycle_locked(self) -> dict[str, Any]:
        settings, ai_settings = self._read_settings()
        summary = self._summary(enabled=settings["enabled"])
        if not settings["enabled"]:
            return summary
        if not ai_settings["base_url"] or not ai_settings["model"]:
            self.logger.info(
                "auto AI analysis skipped: AI provider is not configured"
            )
            summary["reason"] = "ai_not_configured"
            return summary

        since = settings["enabled_at"]
        if not since:
            # The feature was switched on before the timestamp existed: start
            # the window now so the accumulated database is never re-analysed.
            self._set_enabled_at(avito_db.utcnow())
            summary["reason"] = "enabled_at_initialized"
            return summary

        candidates = self._list_candidates(since, settings["max_per_cycle"])
        cycle = {"tokens": 0, "reasoning": 0, "failed": 0}
        for row in candidates:
            if self._stop.is_set():
                summary["reason"] = "stopped"
                break
            avito_id = str(row["avito_id"])
            try:
                stats = self._process_one(avito_id, settings, summary)
                for key in cycle:
                    cycle[key] += int(stats.get(key, 0) or 0)
            except Exception:
                summary["errors"] += 1
                self.logger.exception(
                    "auto AI analysis crashed for listing=%s", avito_id
                )

        summary.update(cycle)
        self._mark_run()
        summary["pending"] = self._count_pending(since)
        return summary

    def _process_one(
        self, avito_id: str, settings: dict[str, Any], summary: dict[str, Any]
    ) -> dict[str, int]:
        profile = self._resolve_profile(avito_id)
        if profile is None:
            summary["skipped"] += 1
            return {"tokens": 0, "reasoning": 0, "failed": 0}
        result = ai_analysis_service.analyze_listing_and_save(
            self.db_path,
            avito_id,
            profile_id=int(profile["id"]),
            http_client=self.http_client,
            timeout_seconds=settings["timeout_seconds"],
        )
        tokens = ai_provider.usage_tokens(result.get("usage"))
        total = int(tokens.get("total_tokens") or 0)
        reasoning = int(tokens.get("reasoning_tokens") or 0)
        if result.get("ok"):
            summary["analyzed"] += 1
            self._record(True, None, total, reasoning)
            self.logger.info(
                "auto AI analysis ok listing=%s profile=%s tokens=%s",
                avito_id,
                profile["id"],
                total,
            )
            return {"tokens": total, "reasoning": reasoning, "failed": 0}
        code = str(result.get("error_code") or "")
        if code in SKIP_ERROR_CODES:
            summary["skipped"] += 1
            return {"tokens": total, "reasoning": reasoning, "failed": 0}
        summary["errors"] += 1
        message = str(result.get("error") or code or "unknown error")
        self._record(False, message, total, reasoning)
        self.logger.warning(
            "auto AI analysis failed listing=%s code=%s error=%s tokens=%s",
            avito_id,
            code or "unknown",
            message,
            total,
        )
        return {"tokens": total, "reasoning": reasoning, "failed": total}

    # ------------------------------------------------------------------
    # Short-lived database helpers
    # ------------------------------------------------------------------
    def _read_settings(
        self,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        conn = avito_db.connect(self.db_path)
        try:
            return (
                avito_db.get_ai_auto_settings(conn),
                avito_db.get_ai_settings(conn),
            )
        finally:
            conn.close()

    def _set_enabled_at(self, value: str) -> None:
        conn = avito_db.connect(self.db_path)
        try:
            avito_db.set_ai_auto_enabled_at(conn, value)
        finally:
            conn.close()

    def _list_candidates(self, since: str, limit: int) -> list[Any]:
        conn = avito_db.connect(self.db_path)
        try:
            return avito_db.list_ai_auto_candidates(conn, since, limit)
        finally:
            conn.close()

    def _count_pending(self, since: str) -> int:
        conn = avito_db.connect(self.db_path)
        try:
            return avito_db.count_ai_auto_pending(conn, since)
        finally:
            conn.close()

    def _resolve_profile(self, avito_id: str) -> dict[str, Any] | None:
        conn = avito_db.connect(self.db_path)
        try:
            return ai_analysis_service.resolve_auto_profile(conn, avito_id)
        finally:
            conn.close()

    def _record(
        self,
        ok: bool,
        error: str | None,
        tokens_total: int = 0,
        reasoning_tokens: int = 0,
    ) -> None:
        conn = avito_db.connect(self.db_path)
        try:
            avito_db.record_ai_auto_result(
                conn,
                ok,
                error,
                tokens_total=tokens_total,
                reasoning_tokens=reasoning_tokens,
            )
        finally:
            conn.close()

    def _mark_run(self) -> None:
        conn = avito_db.connect(self.db_path)
        try:
            avito_db.mark_ai_auto_run(conn)
        finally:
            conn.close()
