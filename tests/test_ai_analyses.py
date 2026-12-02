#!/usr/bin/env python3
"""Tests A-M for ai_analyses storage, UPSERT, filters and stats."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_analyses.db"
MIGRATION_DB = TESTS_DIR / "_test_ai_analyses_migration.db"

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


def result(score: int, verdict: str, confidence: str = "high") -> dict:
    return {
        "schema_version": "1.0",
        "score": score,
        "verdict": verdict,
        "summary": "summary",
        "positive_factors": ["positive"],
        "negative_factors": [],
        "unknown_factors": [],
        "risks": [],
        "recommendation": "recommendation",
        "confidence": confidence,
        "evidence": ["evidence"],
    }


def main() -> int:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    add_listing(conn, "a-1", "First")
    add_listing(conn, "a-2", "Second")
    add_listing(conn, "a-3", "Third")
    add_listing(conn, "a-4", "Unanalyzed")
    profile_id = avito_db.create_ai_profile(
        conn, "Profile", "", "criteria"
    )

    # A — first save creates one row.
    saved = avito_db.upsert_ai_analysis(
        conn,
        "a-1",
        profile_id,
        1,
        "model-1",
        "1.0",
        result(85, "priority"),
        "2026-12-02T20:00:00+00:00",
    )
    check("A: saved", saved["listing_id"] == "a-1")
    check("A: score", saved["score"] == 85)
    check("A: verdict", saved["verdict"] == "priority")
    check("A: profile", saved["profile_id"] == profile_id)
    check("A: profile version", saved["profile_version"] == 1)
    check("A: model", saved["model"] == "model-1")
    check("A: result parsed", saved["result"]["summary"] == "summary")
    check(
        "A: one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )

    # B — repeat updates the same row.
    saved = avito_db.upsert_ai_analysis(
        conn,
        "a-1",
        profile_id,
        2,
        "model-2",
        "1.0",
        result(70, "interesting"),
        "2026-12-02T21:00:00+00:00",
    )
    check("B: score updated", saved["score"] == 70)
    check("B: verdict updated", saved["verdict"] == "interesting")
    check("B: profile version updated", saved["profile_version"] == 2)
    check("B: model updated", saved["model"] == "model-2")
    check(
        "B: still one row",
        conn.execute("SELECT COUNT(*) FROM ai_analyses").fetchone()[0] == 1,
    )

    # C — unique listing_id.
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO ai_analyses(
                    listing_id, profile_id, profile_version, model,
                    schema_version, score, verdict, confidence,
                    result_json, analyzed_at
                ) VALUES('a-1', NULL, NULL, NULL, '1.0', 1,
                         'uninteresting', 'low', '{}', '2026-01-01')
                """
            )
        check("C: unique listing_id", False)
    except sqlite3.IntegrityError:
        check("C: unique listing_id", True)

    # D — more analyses for filters/stats.
    avito_db.upsert_ai_analysis(
        conn, "a-2", profile_id, 1, "m", "1.0", result(50, "questionable")
    )
    avito_db.upsert_ai_analysis(
        conn, "a-3", profile_id, 1, "m", "1.0", result(20, "uninteresting")
    )

    # E — filters.
    check(
        "E: verdict filter",
        avito_db.list_listings(conn, ai_verdict="priority")["total"] == 0,
    )
    check(
        "E: interesting filter",
        avito_db.list_listings(conn, ai_verdict="interesting")["total"] == 1,
    )
    check(
        "E: score range",
        avito_db.list_listings(conn, ai_score_min=40, ai_score_max=60)["total"]
        == 1,
    )
    check(
        "E: analyzed only",
        avito_db.list_listings(conn, ai_analyzed=True)["total"] == 3,
    )
    check(
        "E: unanalyzed only",
        avito_db.list_listings(conn, ai_analyzed=False)["total"] == 1,
    )
    check(
        "E: combined filters",
        avito_db.list_listings(
            conn, ai_analyzed=True, ai_score_min=40, ai_score_max=90
        )["total"]
        == 2,
    )
    items = avito_db.list_listings(conn, ai_analyzed=True)["items"]
    check(
        "E: list exposes ai fields",
        all("ai_score" in item and "ai_verdict" in item for item in items),
    )

    # F — stats.
    stats = avito_db.get_ai_analysis_stats(conn)
    check("F: total analyzed", stats["total_analyzed"] == 3)
    check("F: by verdict", stats["by_verdict"]["interesting"] == 1)
    check("F: average", stats["average_score"] == 46.7, str(stats))
    check("F: unanalyzed", stats["unanalyzed"] == 1)

    # G — detail includes analysis.
    detail = avito_db.get_listing_detail(conn, "a-1")
    check("G: detail analysis", detail["ai_analysis"] is not None)
    check("G: detail score", detail["ai_analysis"]["score"] == 70)
    check(
        "G: detail profile name",
        detail["ai_analysis"]["profile_name"] == "Profile",
    )

    # H — delete listing cascades.
    with conn:
        conn.execute("DELETE FROM listings WHERE avito_id = 'a-2'")
    check(
        "H: analysis cascaded",
        avito_db.get_ai_analysis(conn, "a-2") is None,
    )

    # I — delete profile keeps analysis and nulls profile_id.
    with conn:
        conn.execute("DELETE FROM ai_profiles WHERE id = ?", (profile_id,))
    analysis = avito_db.get_ai_analysis(conn, "a-1")
    check("I: analysis kept", analysis is not None)
    check("I: profile id null", analysis["profile_id"] is None)
    check("I: profile version kept", analysis["profile_version"] == 2)
    check("I: result kept", analysis["result"]["summary"] == "summary")

    # J — delete analysis.
    check("J: delete analysis", avito_db.delete_ai_analysis(conn, "a-1"))
    check("J: analysis gone", avito_db.get_ai_analysis(conn, "a-1") is None)
    check("J: delete missing", avito_db.delete_ai_analysis(conn, "a-1") is False)

    # K — foreign key check.
    check(
        "K: foreign keys",
        conn.execute("PRAGMA foreign_key_check").fetchall() == [],
    )

    # L — migration of an old DB.
    remove_db(MIGRATION_DB)
    old = sqlite3.connect(str(MIGRATION_DB))
    old.execute(
        """
        CREATE TABLE listings (
            avito_id TEXT PRIMARY KEY,
            title TEXT,
            price INTEGER,
            url TEXT,
            location TEXT,
            first_seen_at DATETIME,
            last_seen_at DATETIME,
            status TEXT DEFAULT 'active',
            is_reserved BOOLEAN,
            shipping_available BOOLEAN,
            ready_to_ship BOOLEAN,
            raw_json TEXT
        )
        """
    )
    old.execute(
        "INSERT INTO listings(avito_id, title, first_seen_at, last_seen_at) "
        "VALUES('old-1', 'Old', '2026-01-01', '2026-01-01')"
    )
    old.commit()
    old.close()
    migration = avito_db.connect(MIGRATION_DB)
    avito_db.init_db(migration)
    avito_db.init_db(migration)
    tables = {
        row[0]
        for row in migration.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    check("L: ai_analyses table", "ai_analyses" in tables)
    check(
        "L: old listing preserved",
        migration.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 1,
    )
    check(
        "L: integrity",
        migration.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
    )
    migration.close()

    # M — result_json is validated JSON, not raw model text.
    conn2 = avito_db.connect(DB_PATH)
    avito_db.upsert_ai_analysis(
        conn2, "a-3", None, None, "m", "1.0", result(20, "uninteresting")
    )
    row = conn2.execute(
        "SELECT result_json FROM ai_analyses WHERE listing_id='a-3'"
    ).fetchone()
    parsed = json.loads(row["result_json"])
    check("M: result_json is JSON", parsed["verdict"] == "uninteresting")
    conn2.close()

    conn.close()
    remove_db(DB_PATH)
    remove_db(MIGRATION_DB)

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
