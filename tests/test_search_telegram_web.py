#!/usr/bin/env python3
"""Tests A-H for per-search Telegram settings Web API."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_search_telegram_web.db"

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


def main() -> int:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    conn.close()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — defaults.
    response = client.post(
        "/api/searches",
        json={
            "name": "Defaults",
            "url": "https://example.test/defaults",
            "interval_minutes": 60,
            "enabled": True,
        },
    )
    check("A: create 201", response.status_code == 201, response.text)
    data = response.json()
    check("A: telegram enabled", data["telegram_enabled"] is True)
    check("A: ai filter off", data["ai_filter_enabled"] is False)
    check("A: min score null", data["ai_min_score"] is None)
    check("A: verdicts empty", data["ai_allowed_verdicts"] == [])
    check("A: policy send", data["ai_unanalyzed_policy"] == "send")

    # B — create with settings.
    response = client.post(
        "/api/searches",
        json={
            "name": "Configured",
            "url": "https://example.test/configured",
            "interval_minutes": 30,
            "enabled": True,
            "telegram_enabled": False,
            "ai_filter_enabled": True,
            "ai_min_score": 70,
            "ai_allowed_verdicts": ["priority", "interesting"],
            "ai_unanalyzed_policy": "skip",
        },
    )
    check("B: create 201", response.status_code == 201, response.text)
    configured = response.json()
    configured_id = configured["id"]
    check("B: telegram disabled", configured["telegram_enabled"] is False)
    check("B: ai filter on", configured["ai_filter_enabled"] is True)
    check("B: min score", configured["ai_min_score"] == 70)
    check(
        "B: verdicts",
        configured["ai_allowed_verdicts"] == ["priority", "interesting"],
    )
    check("B: policy skip", configured["ai_unanalyzed_policy"] == "skip")

    # C — list and get.
    response = client.get("/api/searches")
    check("C: list 200", response.status_code == 200)
    listed = {item["id"]: item for item in response.json()}
    check("C: list settings", listed[configured_id]["ai_min_score"] == 70)
    response = client.get(f"/api/searches/{configured_id}")
    check("C: get 200", response.status_code == 200)
    check("C: get verdicts", response.json()["ai_allowed_verdicts"] == ["priority", "interesting"])

    # D — update settings.
    response = client.put(
        f"/api/searches/{configured_id}",
        json={
            "telegram_enabled": True,
            "ai_filter_enabled": False,
            "ai_min_score": None,
            "ai_allowed_verdicts": [],
            "ai_unanalyzed_policy": "send",
        },
    )
    check("D: update 200", response.status_code == 200, response.text)
    updated = response.json()
    check("D: telegram enabled", updated["telegram_enabled"] is True)
    check("D: ai filter off", updated["ai_filter_enabled"] is False)
    check("D: min score cleared", updated["ai_min_score"] is None)
    check("D: verdicts cleared", updated["ai_allowed_verdicts"] == [])
    check("D: policy send", updated["ai_unanalyzed_policy"] == "send")

    # E — persistence after restart.
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    persisted = client2.get(f"/api/searches/{configured_id}").json()
    check("E: telegram persists", persisted["telegram_enabled"] is True)
    check("E: policy persists", persisted["ai_unanalyzed_policy"] == "send")

    # F — validation.
    response = client.put(
        f"/api/searches/{configured_id}",
        json={"ai_unanalyzed_policy": "bad"},
    )
    check("F: bad policy 422", response.status_code == 422, response.text)
    response = client.put(
        f"/api/searches/{configured_id}",
        json={"ai_allowed_verdicts": ["bad"]},
    )
    check("F: bad verdict 422", response.status_code == 422, response.text)
    response = client.put(
        f"/api/searches/{configured_id}",
        json={"ai_min_score": 101},
    )
    check("F: bad score 422", response.status_code == 422, response.text)

    # G — independent settings.
    response = client.get("/api/searches")
    items = {item["name"]: item for item in response.json()}
    check(
        "G: defaults independent",
        items["Defaults"]["ai_filter_enabled"] is False
        and items["Defaults"]["ai_min_score"] is None,
    )
    check(
        "G: configured independent",
        items["Configured"]["ai_unanalyzed_policy"] == "send",
    )

    # H — UI wiring.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("H: telegram block", "Telegram-уведомления" in html)
    check("H: search telegram enabled", 'id="search-telegram-enabled"' in html)
    check("H: search ai filter", 'id="search-ai-filter-enabled"' in html)
    check("H: search min score", 'id="search-ai-min-score"' in html)
    check("H: search policy", 'id="search-ai-unanalyzed-policy"' in html)
    check("H: verdict checkboxes", 'class="search-ai-verdict"' in html)
    check("H: payload telegram", "telegram_enabled:" in js)
    check("H: payload verdicts", "ai_allowed_verdicts:" in js)
    check("H: payload policy", "ai_unanalyzed_policy:" in js)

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
