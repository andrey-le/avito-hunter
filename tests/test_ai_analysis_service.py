#!/usr/bin/env python3
"""Tests A-N for the AI analysis service and persistence semantics."""

from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_analysis  # noqa: E402
import ai_analysis_service  # noqa: E402
import ai_provider  # noqa: E402
import avito_db  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_analysis_service.db"
TOKEN = "secret-service-key"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def remove_db(path: Path) -> None:
    for item in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    ):
        item.unlink(missing_ok=True)


def add_listing(conn, avito_id: str) -> None:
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
                "2026-12-02T19:19:59+00:00",
                "2026-12-02T19:19:59+00:00",
                json.dumps({"description": "test"}, ensure_ascii=False),
            ),
        )


def valid_result(score: int = 85, verdict: str = "priority") -> dict:
    return ai_analysis.validate_analysis_result(
        {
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
    )


def fake_analysis(result=None, model="test-model") -> dict:
    return {
        "result": result or valid_result(),
        "raw_content": json.dumps(result or valid_result(), ensure_ascii=False),
        "model": model,
        "usage": {"total_tokens": 1},
    }


def setup_db() -> tuple[int, int, int]:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    add_listing(conn, "s-1")
    add_listing(conn, "s-2")
    add_listing(conn, "s-3")
    p1 = avito_db.create_ai_profile(conn, "P1", "", "criteria 1")
    p2 = avito_db.create_ai_profile(conn, "P2", "", "criteria 2")
    s1 = avito_db.create_search(
        conn, "S1", "https://example.test/1", 60, ai_profile_id=p1
    )
    s2 = avito_db.create_search(
        conn, "S2", "https://example.test/2", 60, ai_profile_id=p2
    )
    s3 = avito_db.create_search(conn, "S3", "https://example.test/3", 60)
    with conn:
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('s-1', ?, '2026-01-01', '2026-01-01')",
            (s1,),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('s-2', ?, '2026-01-01', '2026-01-01')",
            (s1,),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('s-2', ?, '2026-01-01', '2026-01-01')",
            (s2,),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('s-3', ?, '2026-01-01', '2026-01-01')",
            (s3,),
        )
    avito_db.set_ai_settings(
        conn,
        provider_name="Local",
        base_url="http://127.0.0.1:8080/v1",
        model="test-model",
        temperature=0.1,
        max_tokens=4096,
        timeout_seconds=30,
        api_key=TOKEN,
    )
    conn.close()
    return p1, p2, s1


def main() -> int:
    p1, p2, s1 = setup_db()

    # A — resolve one linked profile.
    conn = avito_db.connect(DB_PATH)
    resolved = ai_analysis_service.resolve_profile(conn, "s-1")
    check("A: one profile", resolved["ok"] is True, str(resolved))
    check("A: profile id", resolved["profile"]["id"] == p1)
    conn.close()

    # B — no profile.
    conn = avito_db.connect(DB_PATH)
    resolved = ai_analysis_service.resolve_profile(conn, "s-3")
    check("B: no profile", resolved["error_code"] == "profile_required")
    conn.close()

    # C — ambiguous profile.
    conn = avito_db.connect(DB_PATH)
    resolved = ai_analysis_service.resolve_profile(conn, "s-2")
    check("C: ambiguous", resolved["error_code"] == "ambiguous_profile")
    check("C: profiles listed", len(resolved["profiles"]) == 2)
    conn.close()

    # D — explicit profile.
    conn = avito_db.connect(DB_PATH)
    resolved = ai_analysis_service.resolve_profile(conn, "s-2", p2)
    check("D: explicit", resolved["ok"] is True)
    check("D: explicit id", resolved["profile"]["id"] == p2)
    conn.close()

    # E — disabled profile.
    conn = avito_db.connect(DB_PATH)
    avito_db.set_ai_profile_enabled(conn, p1, False)
    resolved = ai_analysis_service.resolve_profile(conn, "s-1")
    check("E: disabled", resolved["error_code"] == "profile_disabled")
    avito_db.set_ai_profile_enabled(conn, p1, True)
    conn.close()

    # F — successful analysis saves one row.
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis()
    ):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("F: ok", result["ok"] is True, str(result))
    check("F: score", result["analysis"]["score"] == 85)
    conn = avito_db.connect(DB_PATH)
    check(
        "F: one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )
    conn.close()

    # G — repeat updates the same row.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        return_value=fake_analysis(valid_result(70, "interesting")),
    ):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("G: updated", result["analysis"]["score"] == 70)
    conn = avito_db.connect(DB_PATH)
    check(
        "G: still one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )
    conn.close()

    # H — error preserves previous result.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        side_effect=ai_provider.AIProviderError("timeout", "timeout", None),
    ):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("H: error", result["ok"] is False)
    conn = avito_db.connect(DB_PATH)
    analysis = avito_db.get_ai_analysis(conn, "s-1")
    check("H: previous kept", analysis["score"] == 70)
    conn.close()

    # I — invalid result not saved.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        side_effect=ai_analysis.AnalysisValidationError("bad schema"),
    ):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("I: invalid", result["error_code"] == "invalid_analysis")
    conn = avito_db.connect(DB_PATH)
    check(
        "I: previous kept",
        avito_db.get_ai_analysis(conn, "s-1")["score"] == 70,
    )
    conn.close()

    # J — profile changed during the call is not saved.
    def change_profile(*args, **kwargs):
        c = avito_db.connect(DB_PATH)
        avito_db.update_ai_profile(c, p1, prompt="changed criteria")
        c.close()
        return fake_analysis(valid_result(99, "priority"))

    with patch.object(ai_analysis, "analyze_listing", side_effect=change_profile):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("J: profile changed", result["error_code"] == "profile_changed")
    conn = avito_db.connect(DB_PATH)
    check(
        "J: previous kept",
        avito_db.get_ai_analysis(conn, "s-1")["score"] == 70,
    )
    conn.close()

    # K — profile disabled during the call is not saved.
    def disable_profile(*args, **kwargs):
        c = avito_db.connect(DB_PATH)
        avito_db.set_ai_profile_enabled(c, p1, False)
        c.close()
        return fake_analysis(valid_result(99, "priority"))

    with patch.object(ai_analysis, "analyze_listing", side_effect=disable_profile):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("K: profile disabled", result["error_code"] == "profile_disabled")
    conn = avito_db.connect(DB_PATH)
    check(
        "K: previous kept",
        avito_db.get_ai_analysis(conn, "s-1")["score"] == 70,
    )
    avito_db.set_ai_profile_enabled(conn, p1, True)
    conn.close()

    # L — concurrent analysis is rejected.
    entered = threading.Event()
    release = threading.Event()

    def slow_analysis(*args, **kwargs):
        entered.set()
        release.wait(timeout=5)
        return fake_analysis(valid_result(88, "priority"))

    thread_result = {}

    def run_first():
        with patch.object(ai_analysis, "analyze_listing", side_effect=slow_analysis):
            thread_result.update(
                ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
            )

    thread = threading.Thread(target=run_first)
    thread.start()
    entered.wait(timeout=5)
    second = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("L: in progress", second["error_code"] == "analysis_in_progress")
    release.set()
    thread.join(timeout=10)
    check("L: first ok", thread_result.get("ok") is True, str(thread_result))

    # M — no SQLite write lock during the AI call.
    def write_during_analysis(*args, **kwargs):
        c = avito_db.connect(DB_PATH)
        avito_db.set_app_setting(c, "ai_test_write", "1")
        c.close()
        return fake_analysis(valid_result(77, "interesting"))

    with patch.object(
        ai_analysis, "analyze_listing", side_effect=write_during_analysis
    ):
        result = ai_analysis_service.analyze_listing_and_save(DB_PATH, "s-1")
    check("M: analysis ok", result["ok"] is True, str(result))
    conn = avito_db.connect(DB_PATH)
    check(
        "M: write succeeded",
        avito_db.get_app_setting(conn, "ai_test_write") == "1",
    )
    conn.close()

    # N — API key is not leaked in logs.
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Capture()
    ai_analysis_service.AI_ANALYSIS_LOGGER.addHandler(handler)
    ai_analysis_service.AI_ANALYSIS_LOGGER.setLevel(logging.DEBUG)
    try:
        with patch.object(
            ai_analysis,
            "analyze_listing",
            side_effect=ai_provider.AIProviderError(
                "provider_error", f"bad key {TOKEN}", 500
            ),
        ):
            result = ai_analysis_service.analyze_listing_and_save(
                DB_PATH, "s-1"
            )
    finally:
        ai_analysis_service.AI_ANALYSIS_LOGGER.removeHandler(handler)
    check("N: key not in response", TOKEN not in str(result))
    check("N: key not in logs", all(TOKEN not in item for item in records), str(records))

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
