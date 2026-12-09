#!/usr/bin/env python3
"""Tests A-P for AI analysis Web API, filters, stats and resilience."""

from __future__ import annotations

import json
import logging
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_analysis  # noqa: E402
import ai_analysis_service  # noqa: E402
import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_analyses_web.db"
TOKEN = "secret-ai-analyses-key"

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


def add_listing(conn, avito_id: str, title: str = "Item") -> None:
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
                title,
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


def fake_analysis(result=None) -> dict:
    return {
        "result": result or valid_result(),
        "raw_content": json.dumps(result or valid_result(), ensure_ascii=False),
        "model": "test-model",
        "usage": {"total_tokens": 1},
    }


def setup_db() -> tuple[int, int]:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    add_listing(conn, "w-1", "First")
    add_listing(conn, "w-2", "Second")
    add_listing(conn, "w-3", "Third")
    p1 = avito_db.create_ai_profile(conn, "P1", "", "criteria 1")
    p2 = avito_db.create_ai_profile(conn, "P2", "", "criteria 2")
    s1 = avito_db.create_search(
        conn, "S1", "https://example.test/1", 60, ai_profile_id=p1
    )
    s2 = avito_db.create_search(
        conn, "S2", "https://example.test/2", 60, ai_profile_id=p2
    )
    with conn:
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('w-1', ?, '2026-01-01', '2026-01-01')",
            (s1,),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('w-2', ?, '2026-01-01', '2026-01-01')",
            (s1,),
        )
        conn.execute(
            "INSERT INTO listing_searches(avito_id, search_id, first_found_at, last_found_at) "
            "VALUES('w-2', ?, '2026-01-01', '2026-01-01')",
            (s2,),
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
    return p1, p2


def main() -> int:
    p1, p2 = setup_db()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — no analysis yet.
    response = client.get("/api/listings/w-1/ai-analysis")
    check("A: GET 200", response.status_code == 200, response.text)
    check("A: analysis null", response.json()["analysis"] is None)

    # B — first analysis saves one row.
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis()
    ):
        response = client.post(
            "/api/listings/w-1/ai-analysis", json={"profile_id": None}
        )
    check("B: POST 200", response.status_code == 200, response.text)
    data = response.json()
    check("B: ok", data["ok"] is True, str(data))
    check("B: score", data["analysis"]["score"] == 85)
    conn = avito_db.connect(DB_PATH)
    check(
        "B: one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )
    conn.close()

    # C — repeat updates the same row.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        return_value=fake_analysis(valid_result(70, "interesting")),
    ):
        response = client.post(
            "/api/listings/w-1/ai-analysis", json={"profile_id": None}
        )
    check("C: updated", response.json()["analysis"]["score"] == 70)
    conn = avito_db.connect(DB_PATH)
    check(
        "C: still one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )
    conn.close()

    # D — error preserves previous result.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        side_effect=ai_provider.AIProviderError("timeout", "timeout", None),
    ):
        response = client.post(
            "/api/listings/w-1/ai-analysis", json={"profile_id": None}
        )
    check("D: error ok false", response.json()["ok"] is False)
    check("D: error code", response.json()["error_code"] == "timeout")
    conn = avito_db.connect(DB_PATH)
    check(
        "D: previous kept",
        avito_db.get_ai_analysis(conn, "w-1")["score"] == 70,
    )
    conn.close()

    # E — ambiguous profile requires explicit choice.
    response = client.post(
        "/api/listings/w-2/ai-analysis", json={"profile_id": None}
    )
    check("E: ambiguous", response.json()["error_code"] == "ambiguous_profile")
    check("E: profiles listed", len(response.json()["profiles"]) == 2)

    # F — explicit profile works.
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis()
    ):
        response = client.post(
            "/api/listings/w-2/ai-analysis", json={"profile_id": p2}
        )
    check("F: explicit ok", response.json()["ok"] is True, response.text)
    check("F: profile id", response.json()["analysis"]["profile_id"] == p2)

    # G — disabled profile.
    conn = avito_db.connect(DB_PATH)
    avito_db.set_ai_profile_enabled(conn, p1, False)
    conn.close()
    response = client.post(
        "/api/listings/w-1/ai-analysis", json={"profile_id": p1}
    )
    check("G: disabled", response.json()["error_code"] == "profile_disabled")
    conn = avito_db.connect(DB_PATH)
    avito_db.set_ai_profile_enabled(conn, p1, True)
    conn.close()

    # H — listing not found.
    response = client.post(
        "/api/listings/missing/ai-analysis", json={"profile_id": None}
    )
    check("H: 404", response.status_code == 404, response.text)

    # I — analysis in progress.
    with patch.object(
        ai_analysis_service,
        "analyze_listing_and_save",
        return_value={
            "ok": False,
            "error_code": "analysis_in_progress",
            "error": "already running",
        },
    ):
        response = client.post(
            "/api/listings/w-1/ai-analysis", json={"profile_id": None}
        )
    check("I: 409", response.status_code == 409, response.text)

    # J — filters.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        return_value=fake_analysis(valid_result(20, "uninteresting")),
    ):
        client.post("/api/listings/w-3/ai-analysis", json={"profile_id": p1})
    check(
        "J: verdict filter",
        client.get("/api/listings", params={"ai_verdict": "interesting"}).json()[
            "total"
        ]
        == 1,
    )
    check(
        "J: score filter",
        client.get(
            "/api/listings", params={"ai_score_min": 60, "ai_score_max": 90}
        ).json()["total"]
        == 2,
    )
    check(
        "J: analyzed filter",
        client.get("/api/listings", params={"ai_analyzed": "true"}).json()[
            "total"
        ]
        == 3,
    )
    check(
        "J: unanalyzed filter",
        client.get("/api/listings", params={"ai_analyzed": "false"}).json()[
            "total"
        ]
        == 0,
    )
    check(
        "J: invalid verdict",
        client.get("/api/listings", params={"ai_verdict": "bad"}).status_code
        == 422,
    )

    # K — stats.
    stats = client.get("/api/ai/stats").json()
    check("K: total", stats["total_analyzed"] == 3)
    check("K: by verdict", stats["by_verdict"]["interesting"] == 1)
    check("K: average", stats["average_score"] == 58.3, str(stats))
    check("K: unanalyzed", stats["unanalyzed"] == 0)

    # L — detail includes analysis.
    detail = client.get("/api/listings/w-1").json()
    check("L: detail analysis", detail["ai_analysis"] is not None)
    check("L: detail score", detail["ai_analysis"]["score"] == 70)

    # M — no side effects.
    conn = avito_db.connect(DB_PATH)
    before_outbox = conn.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0]
    before_scans = conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
    before_listing = dict(
        conn.execute("SELECT * FROM listings WHERE avito_id='w-1'").fetchone()
    )
    conn.close()
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis()
    ):
        client.post("/api/listings/w-1/ai-analysis", json={"profile_id": None})
    conn = avito_db.connect(DB_PATH)
    check(
        "M: no outbox",
        conn.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0]
        == before_outbox,
    )
    check(
        "M: no scans",
        conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
        == before_scans,
    )
    after_listing = dict(
        conn.execute("SELECT * FROM listings WHERE avito_id='w-1'").fetchone()
    )
    check("M: listing unchanged", after_listing == before_listing)
    conn.close()
    check("M: stats still work", client.get("/api/stats").status_code == 200)
    check(
        "M: scheduler status still works",
        client.get("/api/scheduler/status").status_code == 200,
    )

    # N — API key not in response or logs.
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
            response = client.post(
                "/api/listings/w-1/ai-analysis", json={"profile_id": None}
            )
    finally:
        ai_analysis_service.AI_ANALYSIS_LOGGER.removeHandler(handler)
    check("N: key not in response", TOKEN not in response.text)
    check("N: key not in logs", all(TOKEN not in item for item in records), str(records))

    # O — HTML/JS in model text is returned as data, not executed.
    malicious = valid_result()
    malicious["summary"] = "<script>alert(1)</script>"
    with patch.object(
        ai_analysis, "analyze_listing", return_value=fake_analysis(malicious)
    ):
        response = client.post(
            "/api/listings/w-1/ai-analysis", json={"profile_id": None}
        )
    check(
        "O: script stored as text",
        response.json()["analysis"]["result"]["summary"]
        == "<script>alert(1)</script>",
    )
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("O: AI panel", 'id="ai-analysis-panel"' in js)
    check("O: analyze button", "ai-analyze-button" in js)
    check("O: escapeHtml used", "escapeHtml(result.summary" in js)

    # P — UI wiring for filters and stats.
    check("P: AI column", ">AI</th>" in html)
    check("P: AI verdict filter", 'id="filter-ai-verdict"' in html)
    check("P: AI score filter", 'id="filter-ai-score-min"' in html)
    check("P: AI analyzed filter", 'id="filter-ai-analyzed"' in html)
    check("P: AI stats", 'id="ai-stats"' in html)
    check("P: loadAIStats", "async function loadAIStats" in js)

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
