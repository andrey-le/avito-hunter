#!/usr/bin/env python3
"""Tests A-N for AI profile Web API, test analysis and resilience."""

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
import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import maintenance  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_profiles_web.db"
BACKUPS_DIR = TESTS_DIR / "_test_ai_profiles_web_backups"
TOKEN = "secret-ai-profile-key"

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


def fresh_db() -> None:
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    with conn:
        conn.execute(
            """
            INSERT INTO listings(
                avito_id, title, price, url, location, first_seen_at,
                last_seen_at, status, is_reserved, shipping_available,
                ready_to_ship, raw_json
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 'active', 0, 1, NULL, ?)
            """,
            (
                "listing-1",
                "MediaTek Filogic router",
                5000,
                "https://www.avito.ru/item/listing-1",
                "Москва",
                "2026-12-02T19:19:59+00:00",
                "2026-12-02T19:19:59+00:00",
                json.dumps(
                    {
                        "description": "MediaTek Filogic 820, OpenWrt, полный комплект",
                        "price": 5000,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    conn.close()


def valid_result() -> dict:
    return {
        "score": 85,
        "verdict": "priority",
        "summary": "Подходит по критериям.",
        "positive_factors": ["MediaTek Filogic"],
        "negative_factors": [],
        "unknown_factors": [],
        "risks": [],
        "recommendation": "Проверить версию прошивки.",
        "confidence": "high",
        "evidence": ["В описании указан MediaTek Filogic"],
    }


def profile_payload(**overrides) -> dict:
    values = {
        "name": "Routers",
        "description": "MediaTek Filogic",
        "prompt": "Интересуют роутеры на MediaTek Filogic с OpenWrt.",
        "enabled": True,
    }
    values.update(overrides)
    return values


def main() -> int:
    fresh_db()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — profile CRUD.
    response = client.post("/api/ai/profiles", json=profile_payload())
    check("A: create 201", response.status_code == 201, response.text)
    profile = response.json()
    profile_id = profile["id"]
    check("A: name", profile["name"] == "Routers")
    check("A: version 1", profile["version"] == 1)
    check("A: enabled", profile["enabled"] == 1)
    check("A: usage 0", profile["usage_count"] == 0)
    response = client.get("/api/ai/profiles")
    check("A: list 200", response.status_code == 200)
    check("A: list one", len(response.json()) == 1)
    response = client.get(f"/api/ai/profiles/{profile_id}")
    check("A: get 200", response.status_code == 200)
    check("A: get name", response.json()["name"] == "Routers")

    # B — update name/description does not bump version.
    response = client.put(
        f"/api/ai/profiles/{profile_id}",
        json={"name": "Routers v2", "description": "Updated"},
    )
    check("B: update 200", response.status_code == 200, response.text)
    check("B: name updated", response.json()["name"] == "Routers v2")
    check("B: version unchanged", response.json()["version"] == 1)

    # C — prompt update bumps version.
    response = client.put(
        f"/api/ai/profiles/{profile_id}",
        json={"prompt": "Интересуют роутеры на Qualcomm IPQ с OpenWrt."},
    )
    check("C: prompt update 200", response.status_code == 200, response.text)
    check("C: version bumped", response.json()["version"] == 2)

    # D — enable/disable.
    response = client.post(f"/api/ai/profiles/{profile_id}/disable")
    check("D: disable 200", response.status_code == 200)
    check("D: disabled", response.json()["enabled"] == 0)
    response = client.post(f"/api/ai/profiles/{profile_id}/enable")
    check("D: enable 200", response.status_code == 200)
    check("D: enabled", response.json()["enabled"] == 1)

    # E — search binding.
    response = client.post(
        "/api/searches",
        json={
            "name": "Routers search",
            "url": "https://example.test/routers",
            "interval_minutes": 60,
            "enabled": True,
            "ai_profile_id": profile_id,
        },
    )
    check("E: search create 201", response.status_code == 201, response.text)
    search = response.json()
    search_id = search["id"]
    check("E: search profile id", search["ai_profile_id"] == profile_id)
    check("E: search profile name", search["ai_profile_name"] == "Routers v2")
    response = client.get("/api/searches")
    check(
        "E: list search profile",
        response.json()[0]["ai_profile_name"] == "Routers v2",
    )
    response = client.put(
        f"/api/searches/{search_id}",
        json={"clear_ai_profile": True},
    )
    check("E: clear profile 200", response.status_code == 200, response.text)
    check("E: profile cleared", response.json()["ai_profile_id"] is None)

    # F — delete profile with linked search.
    client.put(
        f"/api/searches/{search_id}",
        json={"ai_profile_id": profile_id},
    )
    response = client.delete(f"/api/ai/profiles/{profile_id}")
    check("F: delete blocked 409", response.status_code == 409, response.text)
    check("F: delete message", "used by searches" in response.text)
    response = client.delete(
        f"/api/ai/profiles/{profile_id}?detach_searches=true"
    )
    check("F: detach delete 200", response.status_code == 200, response.text)
    check(
        "F: search detached",
        client.get(f"/api/searches/{search_id}").json()["ai_profile_id"] is None,
    )

    # Recreate a profile for the test endpoint.
    response = client.post("/api/ai/profiles", json=profile_payload())
    profile_id = response.json()["id"]

    # G — AI not configured.
    response = client.post(
        f"/api/ai/profiles/{profile_id}/test",
        json={"avito_id": "listing-1"},
    )
    check("G: not configured 200", response.status_code == 200, response.text)
    check("G: not configured code", response.json()["error_code"] == "ai_not_configured")

    # Configure AI provider without a key.
    client.put(
        "/api/settings/ai",
        json={
            "provider_name": "Local",
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "test-model",
            "temperature": 0.1,
            "max_tokens": 4096,
            "timeout_seconds": 30,
            "api_key": None,
            "clear_api_key": False,
        },
    )

    # H — successful test analysis, no side effects.
    conn = avito_db.connect(DB_PATH)
    before_outbox = conn.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0]
    before_scans = conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
    before_listing = dict(
        conn.execute("SELECT * FROM listings WHERE avito_id='listing-1'").fetchone()
    )
    conn.close()
    with patch.object(
        ai_analysis,
        "analyze_listing",
        return_value={
            "result": ai_analysis.validate_analysis_result(valid_result()),
            "raw_content": json.dumps(valid_result(), ensure_ascii=False),
            "model": "test-model",
            "usage": {"total_tokens": 10},
        },
    ):
        response = client.post(
            f"/api/ai/profiles/{profile_id}/test",
            json={"avito_id": "listing-1"},
        )
    check("H: test 200", response.status_code == 200, response.text)
    data = response.json()
    check("H: test ok", data["ok"] is True, str(data))
    check("H: score", data["result"]["score"] == 85)
    check("H: schema version", data["result"]["schema_version"] == "1.0")
    check("H: profile version", data["profile"]["version"] == 1)
    conn = avito_db.connect(DB_PATH)
    check(
        "H: no outbox",
        conn.execute("SELECT COUNT(*) FROM telegram_outbox").fetchone()[0]
        == before_outbox,
    )
    check(
        "H: no scans",
        conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
        == before_scans,
    )
    after_listing = dict(
        conn.execute("SELECT * FROM listings WHERE avito_id='listing-1'").fetchone()
    )
    check("H: listing unchanged", after_listing == before_listing)
    conn.close()
    check("H: stats still work", client.get("/api/stats").status_code == 200)
    check(
        "H: scheduler status still works",
        client.get("/api/scheduler/status").status_code == 200,
    )

    # I — disabled profile.
    client.post(f"/api/ai/profiles/{profile_id}/disable")
    response = client.post(
        f"/api/ai/profiles/{profile_id}/test",
        json={"avito_id": "listing-1"},
    )
    check("I: disabled code", response.json()["error_code"] == "profile_disabled")
    client.post(f"/api/ai/profiles/{profile_id}/enable")

    # J — provider errors and resilience.
    for code in (
        "connection_error",
        "timeout",
        "auth_error",
        "provider_error",
        "invalid_response",
    ):
        with patch.object(
            ai_analysis,
            "analyze_listing",
            side_effect=ai_provider.AIProviderError(code, f"error {code}", 500),
        ):
            response = client.post(
                f"/api/ai/profiles/{profile_id}/test",
                json={"avito_id": "listing-1"},
            )
        check(f"J: {code} ok false", response.json()["ok"] is False)
        check(f"J: {code} code", response.json()["error_code"] == code)
        check(
            f"J: {code} app alive",
            client.get("/api/stats").status_code == 200,
        )

    # K — invalid analysis schema.
    with patch.object(
        ai_analysis,
        "analyze_listing",
        side_effect=ai_analysis.AnalysisValidationError("bad schema"),
    ):
        response = client.post(
            f"/api/ai/profiles/{profile_id}/test",
            json={"avito_id": "listing-1"},
        )
    check("K: invalid analysis", response.json()["error_code"] == "invalid_analysis")

    # L — API key is not leaked in response or logs.
    client.put(
        "/api/settings/ai",
        json={
            "provider_name": "Local",
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "test-model",
            "temperature": 0.1,
            "max_tokens": 4096,
            "timeout_seconds": 30,
            "api_key": TOKEN,
            "clear_api_key": False,
        },
    )
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Capture()
    web_app.AI_LOGGER.addHandler(handler)
    web_app.AI_LOGGER.setLevel(logging.DEBUG)
    try:
        with patch.object(
            ai_analysis,
            "analyze_listing",
            side_effect=ai_provider.AIProviderError(
                "provider_error", f"bad key {TOKEN}", 500
            ),
        ):
            response = client.post(
                f"/api/ai/profiles/{profile_id}/test",
                json={"avito_id": "listing-1"},
            )
    finally:
        web_app.AI_LOGGER.removeHandler(handler)
    check("L: key not in response", TOKEN not in response.text)
    check("L: key not in logs", all(TOKEN not in item for item in records), str(records))

    # M — cleanup preserves profiles and search bindings.
    client.put(
        f"/api/searches/{search_id}",
        json={"ai_profile_id": profile_id},
    )
    result = maintenance.cleanup_database(
        DB_PATH,
        backups_dir=BACKUPS_DIR,
        lock_path=DB_PATH.with_suffix(".lock"),
    )
    check("M: cleanup ok", result["integrity_check"] == "ok", str(result))
    conn = avito_db.connect(DB_PATH)
    check(
        "M: profile preserved",
        conn.execute("SELECT COUNT(*) FROM ai_profiles").fetchone()[0] == 1,
    )
    check(
        "M: search binding preserved",
        conn.execute(
            "SELECT ai_profile_id FROM search_queries WHERE id = ?", (search_id,)
        ).fetchone()[0]
        == profile_id,
    )
    conn.close()

    # N — UI wiring.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("N: AI profiles page", "active_page == 'ai_profiles'" in html)
    check("N: profile form", 'id="ai-profile-form"' in html)
    check("N: prompt textarea", 'id="ai-profile-prompt"' in html)
    check("N: test modal", 'id="ai-test-modal"' in html)
    check("N: search profile select", 'id="search-ai-profile"' in html)
    check("N: loadAIProfiles", "async function loadAIProfiles" in js)
    check("N: runAITest", "async function runAITest" in js)
    check("N: renderAITestResult", "function renderAITestResult" in js)
    check("N: no key in HTML", TOKEN not in html)
    check("N: no key in JS", TOKEN not in js)

    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)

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
