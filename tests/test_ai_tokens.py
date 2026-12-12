#!/usr/bin/env python3
"""Tests for AI token accounting (AI-TOKENS-1)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import ai_analysis  # noqa: E402
import ai_analysis_service  # noqa: E402
import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import web_app  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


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


def fake_analysis(
    usage: dict | None = None,
    finish_reason: str = "stop",
    duration_ms: int = 321,
) -> dict:
    result = valid_result()
    return {
        "result": result,
        "raw_content": json.dumps(result, ensure_ascii=False),
        "model": "test-model",
        "usage": usage
        or {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "completion_tokens_details": {"reasoning_tokens": 150},
            "prompt_tokens_details": {"cached_tokens": 400},
        },
        "finish_reason": finish_reason,
        "duration_ms": duration_ms,
    }


def setup_db(tmp: Path) -> tuple[Path, int]:
    db_path = tmp / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    profile_id = avito_db.create_ai_profile(conn, "P", "", "prompt")
    add_listing(conn, "1")
    avito_db.set_ai_settings(
        conn,
        "Test",
        "https://example.test",
        "test-model",
        api_key="secret-key",
    )
    conn.close()
    return db_path, profile_id


def main() -> int:
    # A — usage extraction.
    tokens = ai_provider.usage_tokens(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "completion_tokens_details": {"reasoning_tokens": 150},
            "prompt_tokens_details": {"cached_tokens": 400},
        }
    )
    check(
        "A: usage details",
        tokens
        == {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "reasoning_tokens": 150,
            "cached_tokens": 400,
        },
        str(tokens),
    )
    check(
        "A: missing usage",
        all(value is None for value in ai_provider.usage_tokens(None).values()),
    )
    check(
        "A: partial usage",
        ai_provider.usage_tokens({"total_tokens": 5})["total_tokens"] == 5
        and ai_provider.usage_tokens({"total_tokens": 5})["prompt_tokens"]
        is None,
    )

    # B — attempts table and stats.
    tmp = temp_dir("ai_tokens_db_")
    db_path, profile_id = setup_db(tmp)
    conn = avito_db.connect(db_path)
    try:
        ok_id = avito_db.record_ai_analysis_attempt(
            conn,
            "1",
            profile_id,
            1,
            "test-model",
            "ok",
            finish_reason="stop",
            prompt_tokens=1000,
            completion_tokens=200,
            total_tokens=1200,
            reasoning_tokens=150,
            cached_tokens=400,
            duration_ms=321,
            usage_json={"total_tokens": 1200},
        )
        avito_db.record_ai_analysis_attempt(
            conn,
            "1",
            profile_id,
            1,
            "test-model",
            "error",
            error_code="invalid_analysis",
            finish_reason="length",
            prompt_tokens=1000,
            completion_tokens=3200,
            total_tokens=4200,
            reasoning_tokens=3200,
            duration_ms=900,
        )
        rows = avito_db.get_ai_analysis_attempts(conn, listing_id="1")
        check("B: attempts count", len(rows) == 2, str(rows))
        check(
            "B: attempts order",
            rows[0]["status"] == "error" and rows[1]["status"] == "ok",
            str([row["status"] for row in rows]),
        )
        stats = avito_db.get_ai_analysis_attempt_stats(conn)
        check(
            "B: stats totals",
            stats["tokens_total"] == 5400
            and stats["tokens_reasoning"] == 3350
            and stats["failed_tokens"] == 4200
            and stats["failed_attempts"] == 1,
            str(stats),
        )
        check(
            "B: average tokens",
            stats["avg_tokens_per_analysis"] == 1200.0,
            str(stats),
        )
        saved = avito_db.upsert_ai_analysis(
            conn,
            "1",
            profile_id,
            1,
            "test-model",
            "1.0",
            valid_result(),
            attempt_id=ok_id,
        )
        check("B: analysis attempt link", saved["attempt_id"] == ok_id, str(saved))
        analysis = avito_db.get_ai_analysis(conn, "1")
        check(
            "B: analysis token fields",
            analysis["total_tokens"] == 1200
            and analysis["reasoning_tokens"] == 150
            and analysis["finish_reason"] == "stop",
            str(analysis),
        )
        ai_stats = avito_db.get_ai_analysis_stats(conn)
        check(
            "B: stats tokens block",
            ai_stats["tokens"]["total"] == 5400
            and ai_stats["tokens"]["failed_tokens"] == 4200,
            str(ai_stats["tokens"]),
        )
    finally:
        conn.close()

    # C — service records attempts on success and failure.
    tmp = temp_dir("ai_tokens_service_")
    db_path, profile_id = setup_db(tmp)
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis()
    ):
        result = ai_analysis_service.analyze_listing_and_save(
            db_path, "1", profile_id=profile_id
        )
    check("C: service ok", result.get("ok") is True, str(result))
    check(
        "C: service usage returned",
        result.get("usage", {}).get("total_tokens") == 1200,
        str(result.get("usage")),
    )
    conn = avito_db.connect(db_path)
    try:
        rows = avito_db.get_ai_analysis_attempts(conn, listing_id="1")
        analysis = avito_db.get_ai_analysis(conn, "1")
    finally:
        conn.close()
    check(
        "C: service attempt ok",
        len(rows) == 1
        and rows[0]["status"] == "ok"
        and rows[0]["total_tokens"] == 1200
        and rows[0]["reasoning_tokens"] == 150,
        str(rows),
    )
    check(
        "C: service analysis linked",
        analysis is not None and analysis["attempt_id"] == rows[0]["id"],
        str(analysis),
    )

    tmp = temp_dir("ai_tokens_invalid_")
    db_path, profile_id = setup_db(tmp)
    error = ai_analysis.AnalysisValidationError(
        "AI вернул некорректный JSON"
    )
    error.usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 3200,
        "total_tokens": 4200,
        "completion_tokens_details": {"reasoning_tokens": 3200},
    }
    error.finish_reason = "length"
    error.duration_ms = 900
    error.model = "test-model"
    with patch.object(ai_analysis, "analyze_listing", side_effect=error):
        result = ai_analysis_service.analyze_listing_and_save(
            db_path, "1", profile_id=profile_id
        )
    check(
        "C: invalid result",
        result.get("ok") is False
        and result.get("error_code") == "invalid_analysis",
        str(result),
    )
    conn = avito_db.connect(db_path)
    try:
        rows = avito_db.get_ai_analysis_attempts(conn, listing_id="1")
    finally:
        conn.close()
    check(
        "C: invalid attempt recorded",
        len(rows) == 1
        and rows[0]["status"] == "error"
        and rows[0]["error_code"] == "invalid_analysis"
        and rows[0]["total_tokens"] == 4200
        and rows[0]["reasoning_tokens"] == 3200
        and rows[0]["finish_reason"] == "length",
        str(rows),
    )

    tmp = temp_dir("ai_tokens_provider_")
    db_path, profile_id = setup_db(tmp)
    with patch.object(
        ai_analysis,
        "analyze_listing",
        side_effect=ai_provider.AIProviderError("timeout", "timeout"),
    ):
        result = ai_analysis_service.analyze_listing_and_save(
            db_path, "1", profile_id=profile_id
        )
    check(
        "C: provider error",
        result.get("ok") is False and result.get("error_code") == "timeout",
        str(result),
    )
    conn = avito_db.connect(db_path)
    try:
        rows = avito_db.get_ai_analysis_attempts(conn, listing_id="1")
    finally:
        conn.close()
    check(
        "C: provider attempt recorded",
        len(rows) == 1
        and rows[0]["status"] == "error"
        and rows[0]["error_code"] == "timeout"
        and rows[0]["total_tokens"] is None,
        str(rows),
    )

    # D — API exposes tokens and attempts.
    tmp = temp_dir("ai_tokens_api_")
    db_path, profile_id = setup_db(tmp)
    conn = avito_db.connect(db_path)
    try:
        attempt_id = avito_db.record_ai_analysis_attempt(
            conn,
            "1",
            profile_id,
            1,
            "test-model",
            "ok",
            finish_reason="stop",
            prompt_tokens=1000,
            completion_tokens=200,
            total_tokens=1200,
            reasoning_tokens=150,
            cached_tokens=400,
            duration_ms=321,
        )
        avito_db.upsert_ai_analysis(
            conn,
            "1",
            profile_id,
            1,
            "test-model",
            "1.0",
            valid_result(),
            attempt_id=attempt_id,
        )
    finally:
        conn.close()
    client = TestClient(
        web_app.create_app(db_path, auth_required=False, start_scheduler=False)
    )
    response = client.get("/api/listings/1/ai-analysis")
    payload = response.json()
    check("D: listing analysis 200", response.status_code == 200, response.text)
    check(
        "D: listing analysis tokens",
        payload["analysis"]["total_tokens"] == 1200
        and payload["analysis"]["reasoning_tokens"] == 150,
        str(payload.get("analysis")),
    )
    check(
        "D: listing attempts",
        len(payload.get("attempts") or []) == 1,
        str(payload.get("attempts")),
    )
    response = client.get("/api/ai/attempts?listing_id=1")
    check(
        "D: attempts API",
        response.status_code == 200
        and len(response.json().get("items") or []) == 1,
        response.text,
    )
    response = client.get("/api/ai/stats")
    stats = response.json()
    check(
        "D: stats tokens",
        stats["tokens"]["total"] == 1200
        and stats["tokens"]["reasoning"] == 150,
        str(stats.get("tokens")),
    )

    # E — migration is idempotent and creates the table.
    tmp = temp_dir("ai_tokens_migration_")
    db_path = tmp / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='ai_analysis_attempts'"
        ).fetchone()
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(ai_analyses)").fetchall()
        }
        avito_db.init_db(conn)
        version_again = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    check("E: schema version", version == 8, str(version))
    check("E: attempts table", table is not None, str(table))
    check("E: attempt_id column", "attempt_id" in columns, str(columns))
    check("E: idempotent", version_again == 8, str(version_again))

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
