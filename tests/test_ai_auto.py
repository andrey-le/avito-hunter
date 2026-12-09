#!/usr/bin/env python3
"""Tests A-Q for automatic AI analysis of new listings (stage AI-4).

No real Avito, Telegram or AI requests are made.  The AI provider is a local
stub HTTP server; the timeout case uses an injected fake HTTP client.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_analysis_service  # noqa: E402
import ai_auto_analysis  # noqa: E402
import avito_db  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from scheduler import CollectorResult, Scheduler  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_auto.db"
SINCE = "2026-01-01T00:00:00+00:00"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def null_logger(name: str = "test-ai-auto") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def remove_db(path: Path) -> None:
    for item in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    ):
        item.unlink(missing_ok=True)


def setup_db():
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def valid_result(score: int = 85, verdict: str = "priority") -> dict:
    return {
        "score": score,
        "verdict": verdict,
        "summary": "summary",
        "positive_factors": ["positive"],
        "negative_factors": [],
        "unknown_factors": [],
        "risks": [],
        "recommendation": "recommendation",
        "confidence": "high",
        "evidence": ["evidence"],
    }


# ----------------------------------------------------------------------
# Stub AI HTTP server
# ----------------------------------------------------------------------
class _StubHandler(BaseHTTPRequestHandler):
    server_version = "StubAI/1.0"

    def log_message(self, *args):  # keep the test output clean
        pass

    def do_POST(self):  # noqa: N802 - http.server API
        stub = self.server.stub  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        stub.requests.append(
            {"path": self.path, "body": body, "headers": dict(self.headers)}
        )
        mode = stub.next_mode()
        if mode == "429":
            self._send(429, {"error": {"message": "rate limited"}})
        elif mode == "503":
            self._send(503, {"error": {"message": "unavailable"}})
        elif mode == "invalid_json":
            self._send(200, None, raw=b"<html>not json</html>")
        elif mode == "invalid_content":
            self._send(
                200, {"choices": [{"message": {"content": "not a json result"}}]}
            )
        elif mode == "slow":
            time.sleep(stub.delay)
            self._send(200, self._success_payload())
        else:
            self._send(200, self._success_payload())

    @staticmethod
    def _success_payload() -> dict:
        return {
            "model": "stub-model",
            "choices": [
                {
                    "message": {"content": json.dumps(valid_result())},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }

    def _send(self, status: int, payload, raw: bytes | None = None) -> None:
        data = raw if raw is not None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class StubAIServer:
    def __init__(self) -> None:
        self.modes: list[str] = []
        self.requests: list[dict] = []
        self.delay = 0.4
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        self._httpd.stub = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def reset(self, modes: list[str] | None = None) -> None:
        self.requests.clear()
        self.modes = list(modes or [])

    def next_mode(self) -> str:
        return self.modes.pop(0) if self.modes else "success"


class TimeoutClient:
    """Fake HTTP client that always raises a timeout."""

    def __init__(self) -> None:
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        raise httpx.TimeoutException("stub timeout")


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------
def configure_ai(conn, base_url: str) -> None:
    avito_db.set_ai_settings(
        conn,
        provider_name="Stub",
        base_url=base_url,
        model="stub-model",
        temperature=0.0,
        max_tokens=256,
        timeout_seconds=30,
    )


def enable_auto(
    conn,
    since: str = SINCE,
    max_per_cycle: int = 5,
    timeout_seconds: int = 120,
) -> None:
    avito_db.set_ai_auto_settings(conn, True, max_per_cycle, timeout_seconds)
    avito_db.set_ai_auto_enabled_at(conn, since)


def add_profile(conn, name: str = "Profile", enabled: bool = True) -> int:
    return avito_db.create_ai_profile(
        conn, name, "desc", "Интересуют сетевые устройства", enabled=enabled
    )


def add_search(conn, name: str, profile_id: int | None = None) -> int:
    return avito_db.create_search(
        conn,
        name,
        f"https://example.test/{name}",
        60,
        ai_profile_id=profile_id,
    )


def add_listing(conn, avito_id: str, first_seen_at: str) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO listings(
                avito_id, title, price, url, location, first_seen_at,
                last_seen_at, status, is_reserved, shipping_available,
                ready_to_ship, raw_json
            ) VALUES(?, ?, 100, ?, 'Test', ?, ?, 'active', 0, 1, NULL, ?)
            """,
            (
                avito_id,
                f"Item {avito_id}",
                f"https://www.avito.ru/item/{avito_id}",
                first_seen_at,
                first_seen_at,
                json.dumps({"description": "test"}, ensure_ascii=False),
            ),
        )


def link(conn, avito_id: str, search_id: int, at: str = SINCE) -> None:
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO listing_searches("
            "avito_id, search_id, first_found_at, last_found_at"
            ") VALUES(?, ?, ?, ?)",
            (avito_id, search_id, at, at),
        )


def count(conn, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def make_runner(stub: StubAIServer, http_client=None) -> ai_auto_analysis.AutoAnalysisRunner:
    return ai_auto_analysis.AutoAnalysisRunner(
        DB_PATH,
        logger=null_logger(),
        http_client=http_client,
        poll_seconds=0.05,
    )


# ----------------------------------------------------------------------
# A — automatic analysis disabled
# ----------------------------------------------------------------------
def test_a_disabled(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "A", profile)
        add_listing(conn, "a-1", "2026-06-01T00:00:01+00:00")
        link(conn, "a-1", search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("A: disabled flag", summary["enabled"] is False, str(summary))
        check("A: nothing analyzed", summary["analyzed"] == 0, str(summary))
        check("A: no AI request", len(stub.requests) == 0, str(len(stub.requests)))
        check("A: no ai_analyses row", count(conn, "ai_analyses") == 0)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# B — automatic analysis enabled
# ----------------------------------------------------------------------
def test_b_enabled(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "B", profile)
        enable_auto(conn)
        add_listing(conn, "b-1", "2026-06-01T00:00:01+00:00")
        link(conn, "b-1", search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("B: enabled flag", summary["enabled"] is True, str(summary))
        check("B: one analyzed", summary["analyzed"] == 1, str(summary))
        check("B: one AI request", len(stub.requests) == 1, str(len(stub.requests)))
        check("B: ai_analyses row", count(conn, "ai_analyses") == 1)
        row = conn.execute(
            "SELECT profile_id, score, verdict FROM ai_analyses "
            "WHERE listing_id = 'b-1'"
        ).fetchone()
        check("B: profile stored", row is not None and row["profile_id"] == profile)
        check("B: score stored", row is not None and row["score"] == 85)
        check("B: counter", avito_db.get_ai_auto_settings(conn)["analyzed_total"] == 1)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# C — no suitable profile
# ----------------------------------------------------------------------
def test_c_no_profile(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        search = add_search(conn, "C", None)
        enable_auto(conn)
        add_listing(conn, "c-1", "2026-06-01T00:00:01+00:00")
        link(conn, "c-1", search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("C: nothing analyzed", summary["analyzed"] == 0, str(summary))
        check("C: no AI request", len(stub.requests) == 0)
        check("C: no pending", summary["pending"] == 0, str(summary))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# D — profile disabled
# ----------------------------------------------------------------------
def test_d_profile_disabled(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn, "Disabled", enabled=False)
        search = add_search(conn, "D", profile)
        enable_auto(conn)
        add_listing(conn, "d-1", "2026-06-01T00:00:01+00:00")
        link(conn, "d-1", search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("D: nothing analyzed", summary["analyzed"] == 0, str(summary))
        check("D: no AI request", len(stub.requests) == 0)
        check("D: no ai_analyses row", count(conn, "ai_analyses") == 0)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — several searches, one listing, deterministic profile
# ----------------------------------------------------------------------
def test_e_multiple_searches(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        first_profile = add_profile(conn, "First")
        second_profile = add_profile(conn, "Second")
        first_search = add_search(conn, "E1", first_profile)
        second_search = add_search(conn, "E2", second_profile)
        enable_auto(conn)
        add_listing(conn, "e-1", "2026-06-01T00:00:01+00:00")
        link(conn, "e-1", first_search)
        link(conn, "e-1", second_search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("E: one analyzed", summary["analyzed"] == 1, str(summary))
        check("E: one AI request", len(stub.requests) == 1, str(len(stub.requests)))
        check("E: one ai_analyses row", count(conn, "ai_analyses") == 1)
        row = conn.execute(
            "SELECT profile_id FROM ai_analyses WHERE listing_id = 'e-1'"
        ).fetchone()
        check(
            "E: first search profile wins",
            row is not None and row["profile_id"] == first_profile,
            str(dict(row) if row else None),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — already analyzed listing is never re-analyzed
# ----------------------------------------------------------------------
def test_f_no_repeat(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "F", profile)
        enable_auto(conn)
        add_listing(conn, "f-1", "2026-06-01T00:00:01+00:00")
        link(conn, "f-1", search)
        stub.reset()

        first = make_runner(stub).run_cycle()
        second = make_runner(stub).run_cycle()

        check("F: first cycle analyzed", first["analyzed"] == 1, str(first))
        check("F: second cycle analyzed nothing", second["analyzed"] == 0, str(second))
        check("F: only one AI request", len(stub.requests) == 1, str(len(stub.requests)))
        check("F: one ai_analyses row", count(conn, "ai_analyses") == 1)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — one AI error does not stop the other listings
# ----------------------------------------------------------------------
def test_g_error_continues(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "G", profile)
        enable_auto(conn)
        add_listing(conn, "g-1", "2026-06-01T00:00:01+00:00")
        add_listing(conn, "g-2", "2026-06-01T00:00:02+00:00")
        link(conn, "g-1", search)
        link(conn, "g-2", search)
        stub.reset(["503", "success"])

        summary = make_runner(stub).run_cycle()

        check("G: one error", summary["errors"] == 1, str(summary))
        check("G: one analyzed", summary["analyzed"] == 1, str(summary))
        check("G: two AI requests", len(stub.requests) == 2, str(len(stub.requests)))
        check("G: only success stored", count(conn, "ai_analyses") == 1)
        settings = avito_db.get_ai_auto_settings(conn)
        check("G: error counter", settings["errors_total"] == 1, str(settings))
        check(
            "G: last error cleared after success",
            settings["last_error"] == "",
            str(settings),
        )
        check(
            "G: failed listing stays pending",
            avito_db.count_ai_auto_pending(conn, SINCE) == 1,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — 429 does not break the scheduler; the next cycle recovers
# ----------------------------------------------------------------------
def test_h_429_recovery(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "H", profile)
        enable_auto(conn)
        add_listing(conn, "h-1", "2026-06-01T00:00:01+00:00")
        link(conn, "h-1", search)
        stub.reset(["429"])

        failed = make_runner(stub).run_cycle()
        check("H: 429 counted as error", failed["errors"] == 1, str(failed))
        check("H: no result stored", count(conn, "ai_analyses") == 0)
        failed_settings = avito_db.get_ai_auto_settings(conn)
        check(
            "H: last error recorded",
            bool(failed_settings["last_error"]),
            str(failed_settings),
        )

        stub.reset()
        recovered = make_runner(stub).run_cycle()
        check("H: next cycle recovers", recovered["analyzed"] == 1, str(recovered))
        check("H: result stored", count(conn, "ai_analyses") == 1)
        recovered_settings = avito_db.get_ai_auto_settings(conn)
        check(
            "H: last error cleared",
            recovered_settings["last_error"] == "",
            str(recovered_settings),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — timeout keeps the collector and scheduler operational
# ----------------------------------------------------------------------
def test_i_timeout(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "I", profile)
        enable_auto(conn)
        add_listing(conn, "i-1", "2026-06-01T00:00:01+00:00")
        link(conn, "i-1", search)
        stub.reset()

        client = TimeoutClient()
        summary = make_runner(stub, http_client=client).run_cycle()

        check("I: timeout counted", summary["errors"] == 1, str(summary))
        check("I: client called", client.calls == 1, str(client.calls))
        check("I: no result stored", count(conn, "ai_analyses") == 0)
        check(
            "I: database still healthy",
            conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
        )

        # The scheduler still runs a scan after the timeout.
        recording = RecordingAuto()
        scheduler = Scheduler(
            db_path=DB_PATH,
            runner=FakeCollector(),
            delay_seconds=0,
            poll_seconds=1,
            timeout_seconds=5,
            logger=null_logger("test-ai-auto-scheduler"),
            auto_analysis=recording,
        )
        results = scheduler.run_due(once=True)
        check("I: scheduler still runs", len(results) == 1, str(results))
        check("I: auto cycle invoked", recording.cycles == 1, str(recording.cycles))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# J — per-cycle limit defers the rest
# ----------------------------------------------------------------------
def test_j_limit(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "J", profile)
        enable_auto(conn, max_per_cycle=2)
        for index in range(1, 4):
            avito_id = f"j-{index}"
            add_listing(conn, avito_id, f"2026-06-01T00:00:0{index}+00:00")
            link(conn, avito_id, search)
        stub.reset()

        first = make_runner(stub).run_cycle()
        check("J: two analyzed", first["analyzed"] == 2, str(first))
        check("J: one pending", first["pending"] == 1, str(first))
        check("J: two requests", len(stub.requests) == 2, str(len(stub.requests)))

        second = make_runner(stub).run_cycle()
        check("J: deferred analyzed", second["analyzed"] == 1, str(second))
        check("J: nothing pending", second["pending"] == 0, str(second))
        check("J: three rows", count(conn, "ai_analyses") == 3)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — disabling auto does not disable manual analysis
# ----------------------------------------------------------------------
def test_k_manual_when_disabled(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "K", profile)
        add_listing(conn, "k-1", "2026-06-01T00:00:01+00:00")
        link(conn, "k-1", search)
        stub.reset()

        result = ai_analysis_service.analyze_listing_and_save(
            DB_PATH, "k-1", profile_id=profile
        )

        check("K: manual ok", result.get("ok") is True, str(result))
        check("K: manual request", len(stub.requests) == 1, str(len(stub.requests)))
        check("K: row stored", count(conn, "ai_analyses") == 1)
        check(
            "K: auto still disabled",
            avito_db.get_ai_auto_settings(conn)["enabled"] is False,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# L — manual re-analysis works while auto is enabled
# ----------------------------------------------------------------------
def test_l_manual_reanalysis(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "L", profile)
        enable_auto(conn)
        add_listing(conn, "l-1", "2026-06-01T00:00:01+00:00")
        link(conn, "l-1", search)
        stub.reset()

        first = ai_analysis_service.analyze_listing_and_save(
            DB_PATH, "l-1", profile_id=profile
        )
        check("L: first manual ok", first.get("ok") is True, str(first))

        auto = make_runner(stub).run_cycle()
        check("L: auto skips analyzed", auto["analyzed"] == 0, str(auto))
        check("L: one request so far", len(stub.requests) == 1, str(len(stub.requests)))

        second = ai_analysis_service.analyze_listing_and_save(
            DB_PATH, "l-1", profile_id=profile
        )
        check("L: re-analysis ok", second.get("ok") is True, str(second))
        check("L: second request", len(stub.requests) == 2, str(len(stub.requests)))
        check("L: still one row", count(conn, "ai_analyses") == 1)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# M — concurrent tasks never duplicate AI requests
# ----------------------------------------------------------------------
def test_m_concurrency(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "M", profile)
        enable_auto(conn)
        add_listing(conn, "m-1", "2026-06-01T00:00:01+00:00")
        link(conn, "m-1", search)
        stub.reset(["slow"])

        runner = make_runner(stub)
        barrier = threading.Barrier(2)
        summaries: list[dict] = []

        def cycle() -> None:
            barrier.wait(5)
            summaries.append(runner.run_cycle())

        threads = [threading.Thread(target=cycle) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        reasons = sorted(str(item.get("reason")) for item in summaries)
        check(
            "M: one cycle skipped",
            "cycle_in_progress" in reasons,
            str(reasons),
        )
        check("M: one AI request", len(stub.requests) == 1, str(len(stub.requests)))
        check("M: one row", count(conn, "ai_analyses") == 1)

        # The per-listing lock also blocks a concurrent manual analysis.
        stub.reset(["slow"])
        barrier2 = threading.Barrier(2)
        outcomes: list[dict] = []

        def manual() -> None:
            barrier2.wait(5)
            outcomes.append(
                ai_analysis_service.analyze_listing_and_save(
                    DB_PATH, "m-1", profile_id=profile
                )
            )

        threads = [threading.Thread(target=manual) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        codes = sorted(str(item.get("error_code")) for item in outcomes)
        check(
            "M: listing lock blocks duplicate",
            "analysis_in_progress" in codes,
            str(codes),
        )
        check("M: one manual request", len(stub.requests) == 1, str(len(stub.requests)))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# N — restart does not re-analyze successful listings
# ----------------------------------------------------------------------
def test_n_restart(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "N", profile)
        enable_auto(conn)
        add_listing(conn, "n-1", "2026-06-01T00:00:01+00:00")
        link(conn, "n-1", search)
        stub.reset()

        make_runner(stub).run_cycle()
        check("N: analyzed once", count(conn, "ai_analyses") == 1)

        # A brand new runner simulates an application restart.
        restarted = make_runner(stub).run_cycle()
        check("N: restart analyzed nothing", restarted["analyzed"] == 0, str(restarted))
        check("N: still one request", len(stub.requests) == 1, str(len(stub.requests)))
        check("N: still one row", count(conn, "ai_analyses") == 1)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# O — Telegram behaviour is unchanged
# ----------------------------------------------------------------------
def test_o_telegram(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "O", profile)
        enable_auto(conn)
        avito_db.set_telegram_settings(
            conn,
            bot_name="stub-bot",
            chat_id="12345",
            bot_token=None,
            enabled=True,
            notify_new=True,
        )
        stub.reset()

        scan_id = avito_db.start_scan(conn)
        stats = avito_db.import_announcements(
            conn,
            [
                {
                    "id": "o-1",
                    "title": "Telegram listing",
                    "price": 1000,
                    "link": "https://www.avito.ru/item/o-1",
                    "location": "Уфа",
                    "reserved": False,
                    "shipping_available": True,
                }
            ],
            scan_id,
            search_id=search,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=stats["new_listings"],
            errors=[],
        )
        outbox_before = count(conn, "telegram_outbox")
        suppressed_before = count(conn, "telegram_suppressed_events")
        check("O: import enqueued one event", outbox_before == 1, str(outbox_before))

        summary = make_runner(stub).run_cycle()

        check("O: auto analyzed", summary["analyzed"] == 1, str(summary))
        check(
            "O: no extra Telegram event",
            count(conn, "telegram_outbox") == outbox_before,
            str(count(conn, "telegram_outbox")),
        )
        check(
            "O: no extra suppressed event",
            count(conn, "telegram_suppressed_events") == suppressed_before,
        )
        check(
            "O: outbox still pending",
            conn.execute(
                "SELECT status FROM telegram_outbox WHERE event_key = 'new_listing:o-1'"
            ).fetchone()["status"]
            == "pending",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# P — settings validation and API
# ----------------------------------------------------------------------
def test_p_settings(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        defaults = avito_db.get_ai_auto_settings(conn)
        check("P: default disabled", defaults["enabled"] is False)
        check("P: default max per cycle", defaults["max_per_cycle"] == 5)
        check("P: default timeout", defaults["timeout_seconds"] == 120)

        for bad in (0, 51):
            try:
                avito_db.set_ai_auto_settings(conn, True, bad, 120)
                check(f"P: rejects max_per_cycle={bad}", False)
            except ValueError:
                check(f"P: rejects max_per_cycle={bad}", True)

        for bad in (9, 601):
            try:
                avito_db.set_ai_auto_settings(conn, True, 5, bad)
                check(f"P: rejects timeout={bad}", False)
            except ValueError:
                check(f"P: rejects timeout={bad}", True)

        app = web_app.create_app(DB_PATH, auth_required=False)
        with TestClient(app) as client:
            response = client.get("/api/settings/ai/auto")
            check("P: GET 200", response.status_code == 200, response.text)
            check("P: GET disabled", response.json()["enabled"] is False)

            response = client.put(
                "/api/settings/ai/auto",
                json={"enabled": True, "max_per_cycle": 0, "timeout_seconds": 120},
            )
            check("P: PUT 422 max", response.status_code == 422, response.text)

            response = client.put(
                "/api/settings/ai/auto",
                json={"enabled": True, "max_per_cycle": 5, "timeout_seconds": 5},
            )
            check("P: PUT 422 timeout", response.status_code == 422, response.text)

            response = client.put(
                "/api/settings/ai/auto",
                json={"enabled": True, "max_per_cycle": 3, "timeout_seconds": 60},
            )
            check("P: PUT 200", response.status_code == 200, response.text)
            payload = response.json()
            check("P: PUT enabled", payload["enabled"] is True, str(payload))
            check("P: PUT max", payload["max_per_cycle"] == 3, str(payload))
            check("P: PUT timeout", payload["timeout_seconds"] == 60, str(payload))
            check("P: enabled_at set", bool(payload["enabled_at"]), str(payload))

            stats = client.get("/api/ai/stats").json()
            check("P: stats auto block", "auto" in stats, str(stats.keys()))
            check("P: stats auto enabled", stats["auto"]["enabled"] is True)

            # A partial update keeps the stored limits.
            response = client.put(
                "/api/settings/ai/auto", json={"enabled": False}
            )
            check("P: partial PUT 200", response.status_code == 200, response.text)
            partial = response.json()
            check("P: partial keeps max", partial["max_per_cycle"] == 3, str(partial))
            check(
                "P: partial keeps timeout",
                partial["timeout_seconds"] == 60,
                str(partial),
            )
            check("P: partial disables", partial["enabled"] is False, str(partial))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Q — old listings are never analysed after enabling
# ----------------------------------------------------------------------
def test_q_old_listings(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "Q", profile)
        add_listing(conn, "q-old", "2025-01-01T00:00:00+00:00")
        link(conn, "q-old", search)
        enable_auto(conn, since=SINCE)
        add_listing(conn, "q-new", "2026-06-01T00:00:01+00:00")
        link(conn, "q-new", search)
        stub.reset()

        summary = make_runner(stub).run_cycle()

        check("Q: only new analyzed", summary["analyzed"] == 1, str(summary))
        check("Q: one request", len(stub.requests) == 1, str(len(stub.requests)))
        row = conn.execute(
            "SELECT listing_id FROM ai_analyses"
        ).fetchone()
        check(
            "Q: old listing untouched",
            row is not None and row["listing_id"] == "q-new",
            str(dict(row) if row else None),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# R — background worker thread
# ----------------------------------------------------------------------
def test_r_worker_thread(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        search = add_search(conn, "R", profile)
        enable_auto(conn)
        add_listing(conn, "r-1", "2026-06-01T00:00:01+00:00")
        link(conn, "r-1", search)
        stub.reset()

        runner = make_runner(stub)
        runner.start()
        check("R: worker running", runner.is_running)
        runner.trigger()
        deadline = time.time() + 10
        while time.time() < deadline and not stub.requests:
            time.sleep(0.05)
        runner.stop()
        check("R: worker stopped", not runner.is_running)
        check("R: worker analyzed", len(stub.requests) == 1, str(len(stub.requests)))
        check("R: row stored", count(conn, "ai_analyses") == 1)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Scheduler helpers
# ----------------------------------------------------------------------
class FakeCollector:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, search_id, db_path):
        self.calls.append(search_id)
        return CollectorResult(
            returncode=0,
            scan_row={
                "id": 1,
                "status": "success",
                "cards_found": 1,
                "new_listings": 1,
                "errors": "[]",
            },
            error=None,
        )


class RecordingAuto:
    def __init__(self) -> None:
        self.triggers = 0
        self.cycles = 0

    def trigger(self) -> None:
        self.triggers += 1

    def run_cycle(self) -> dict:
        self.cycles += 1
        return {}

    def start(self) -> None:
        pass

    def stop(self, timeout: float = 5.0) -> None:
        pass


# ----------------------------------------------------------------------
# S — scheduler triggers the automatic step after a scan
# ----------------------------------------------------------------------
def test_s_scheduler_trigger(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        configure_ai(conn, stub.base_url)
        profile = add_profile(conn)
        add_search(conn, "S", profile)
        recording = RecordingAuto()
        collector = FakeCollector()
        scheduler = Scheduler(
            db_path=DB_PATH,
            runner=collector,
            delay_seconds=0,
            poll_seconds=1,
            timeout_seconds=5,
            logger=null_logger("test-ai-auto-trigger"),
            auto_analysis=recording,
        )

        results = scheduler.run_due(once=True)

        check("S: scan executed", len(results) == 1, str(results))
        check("S: collector called", collector.calls == [1], str(collector.calls))
        check("S: trigger after scan", recording.triggers == 1, str(recording.triggers))
        check("S: cycle after once", recording.cycles == 1, str(recording.cycles))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# T — settings page exposes the new controls (no browser required)
# ----------------------------------------------------------------------
def test_t_ui_markup(stub: StubAIServer) -> None:
    conn = setup_db()
    try:
        app = web_app.create_app(DB_PATH, auth_required=False)
        with TestClient(app) as client:
            response = client.get("/settings")
            check("T: settings 200", response.status_code == 200, response.text[:200])
            html = response.text
            for marker in (
                'id="ai-auto-form"',
                'id="ai-auto-enabled"',
                'id="ai-auto-max-per-cycle"',
                'id="ai-auto-timeout"',
                'id="ai-auto-status"',
            ):
                check(f"T: markup {marker}", marker in html)

            response = client.get("/ai-profiles")
            check("T: ai profiles 200", response.status_code == 200)

            response = client.get("/static/js/app.js")
            check("T: app.js 200", response.status_code == 200)
            script = response.text
            check("T: loadAIAuto defined", "async function loadAIAuto" in script)
            check("T: saveAIAuto bound", 'addEventListener("submit", saveAIAuto)' in script)
            check("T: auto stats card", "Авто проанализировано" in script)
    finally:
        conn.close()


def test_u_stop_timeout_no_second_worker(stub: StubAIServer) -> None:
    runner = make_runner(stub)
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def slow_cycle() -> None:
        calls.append(1)
        started.set()
        release.wait(5)

    runner.run_cycle = slow_cycle  # type: ignore[method-assign]
    runner.start()
    runner.trigger()
    check("U: cycle started", started.wait(5))
    runner.stop(timeout=0.1)
    check("U: thread still alive", runner.is_running)
    runner.start()
    runner.trigger()
    time.sleep(0.2)
    check("U: no second worker", len(calls) == 1, str(len(calls)))
    release.set()
    deadline = time.time() + 5
    while time.time() < deadline and runner.is_running:
        time.sleep(0.05)
    check("U: worker exited", not runner.is_running)
    check("U: one cycle", len(calls) == 1, str(len(calls)))


def main() -> int:
    # The service logs every AI failure on purpose; keep the test output clean.
    ai_logger = logging.getLogger("avito_ai")
    ai_logger.handlers.clear()
    ai_logger.addHandler(logging.NullHandler())
    ai_logger.propagate = False

    stub = StubAIServer()
    stub.start()
    try:
        test_a_disabled(stub)
        test_b_enabled(stub)
        test_c_no_profile(stub)
        test_d_profile_disabled(stub)
        test_e_multiple_searches(stub)
        test_f_no_repeat(stub)
        test_g_error_continues(stub)
        test_h_429_recovery(stub)
        test_i_timeout(stub)
        test_j_limit(stub)
        test_k_manual_when_disabled(stub)
        test_l_manual_reanalysis(stub)
        test_m_concurrency(stub)
        test_n_restart(stub)
        test_o_telegram(stub)
        test_p_settings(stub)
        test_q_old_listings(stub)
        test_r_worker_thread(stub)
        test_s_scheduler_trigger(stub)
        test_t_ui_markup(stub)
        test_u_stop_timeout_no_second_worker(stub)
    finally:
        stub.stop()
        remove_db(DB_PATH)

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
