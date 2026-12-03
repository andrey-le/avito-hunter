#!/usr/bin/env python3
"""Tests A-R for per-search Telegram settings and multi-search filtering."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_analysis  # noqa: E402
import avito_db  # noqa: E402
import telegram_notifier  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_search_telegram_settings.db"
MIGRATION_DB = TESTS_DIR / "_test_search_telegram_migration.db"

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


def fresh_db() -> sqlite3.Connection:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="test-token",
        enabled=True,
        notify_new=True,
        exclude_reserved=False,
        exclude_delivery=False,
    )
    return conn


def import_one(
    conn,
    search_id: int,
    avito_id: str,
    reserved=False,
    delivery=True,
    price: int = 100,
) -> dict:
    announcement = {
        "id": avito_id,
        "title": f"Item {avito_id}",
        "price": price,
        "link": f"https://www.avito.ru/item/{avito_id}",
        "location": "Test",
        "reserved": reserved,
        "shipping_available": delivery,
        "ready_to_ship": None,
    }
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    stats = avito_db.import_announcements(
        conn, [announcement], scan_id, search_id=search_id
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=1,
        new_listings=stats["new_listings"],
        updated_listings=stats["updated_listings"],
        price_changes=stats["price_changes"],
        status_changes=stats["status_changes"],
        errors=stats["errors"],
    )
    return stats


def outbox(conn):
    return conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_type='new_listing' ORDER BY id"
    ).fetchall()


def suppressed(conn):
    return conn.execute(
        "SELECT * FROM telegram_suppressed_events ORDER BY event_key"
    ).fetchall()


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


def add_analysis(conn, avito_id: str, score: int, verdict: str) -> None:
    result = ai_analysis.validate_analysis_result(
        {
            "score": score,
            "verdict": verdict,
            "summary": "summary",
            "positive_factors": [],
            "negative_factors": [],
            "unknown_factors": [],
            "risks": [],
            "recommendation": "recommendation",
            "confidence": "high",
            "evidence": [],
        }
    )
    avito_db.upsert_ai_analysis(
        conn, avito_id, None, None, "test-model", "1.0", result
    )


def main() -> int:
    # A — enabled search, AI filter off.
    conn = fresh_db()
    s1 = avito_db.create_search(conn, "A", "https://example.test/a", 60)
    import_one(conn, s1, "a-1")
    check("A: sent", len(outbox(conn)) == 1)
    check("A: no suppression", len(suppressed(conn)) == 0)
    conn.close()

    # B — search disabled.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn, "B", "https://example.test/b", 60, telegram_enabled=False
    )
    import_one(conn, s1, "b-1")
    check("B: no outbox", len(outbox(conn)) == 0)
    check(
        "B: reason search_disabled",
        suppressed(conn)[0]["reason"] == "search_disabled",
        str(suppressed(conn)),
    )
    conn.close()

    # C — AI score above threshold.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "C",
        "https://example.test/c",
        60,
        ai_filter_enabled=True,
        ai_min_score=60,
    )
    add_listing(conn, "c-1")
    add_analysis(conn, "c-1", 70, "interesting")
    import_one(conn, s1, "c-1")
    check("C: sent", len(outbox(conn)) == 1)
    conn.close()

    # D — AI score below threshold.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "D",
        "https://example.test/d",
        60,
        ai_filter_enabled=True,
        ai_min_score=80,
    )
    add_listing(conn, "d-1")
    add_analysis(conn, "d-1", 70, "interesting")
    import_one(conn, s1, "d-1")
    check("D: no outbox", len(outbox(conn)) == 0)
    check(
        "D: reason ai_score_low",
        suppressed(conn)[0]["reason"] == "ai_score_low",
        str(suppressed(conn)),
    )
    conn.close()

    # E — allowed verdict.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "E",
        "https://example.test/e",
        60,
        ai_filter_enabled=True,
        ai_allowed_verdicts=["priority"],
    )
    add_listing(conn, "e-1")
    add_analysis(conn, "e-1", 85, "priority")
    import_one(conn, s1, "e-1")
    check("E: sent", len(outbox(conn)) == 1)
    conn.close()

    # F — forbidden verdict.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "F",
        "https://example.test/f",
        60,
        ai_filter_enabled=True,
        ai_allowed_verdicts=["priority"],
    )
    add_listing(conn, "f-1")
    add_analysis(conn, "f-1", 70, "interesting")
    import_one(conn, s1, "f-1")
    check("F: no outbox", len(outbox(conn)) == 0)
    check(
        "F: reason ai_verdict_not_allowed",
        suppressed(conn)[0]["reason"] == "ai_verdict_not_allowed",
        str(suppressed(conn)),
    )
    conn.close()

    # G — unanalyzed, policy send.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "G",
        "https://example.test/g",
        60,
        ai_filter_enabled=True,
        ai_min_score=80,
        ai_unanalyzed_policy="send",
    )
    import_one(conn, s1, "g-1")
    check("G: sent", len(outbox(conn)) == 1)
    conn.close()

    # H — unanalyzed, policy skip.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "H",
        "https://example.test/h",
        60,
        ai_filter_enabled=True,
        ai_min_score=80,
        ai_unanalyzed_policy="skip",
    )
    import_one(conn, s1, "h-1")
    check("H: no outbox", len(outbox(conn)) == 0)
    check(
        "H: reason ai_unanalyzed_skip",
        suppressed(conn)[0]["reason"] == "ai_unanalyzed_skip",
        str(suppressed(conn)),
    )
    conn.close()

    # I — two searches, one disabled, one enabled; late link sends once.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn, "I-disabled", "https://example.test/i1", 60, telegram_enabled=False
    )
    s2 = avito_db.create_search(
        conn, "I-enabled", "https://example.test/i2", 60
    )
    import_one(conn, s1, "i-1")
    check("I: first suppressed", len(outbox(conn)) == 0)
    import_one(conn, s2, "i-1")
    rows = outbox(conn)
    check("I: late link sent", len(rows) == 1, str(rows))
    payload = json.loads(rows[0]["payload_json"])
    check(
        "I: allowed search name",
        payload.get("search_names") == ["I-enabled"],
        str(payload.get("search_names")),
    )
    conn.close()

    # J — two enabled searches, one notification.
    conn = fresh_db()
    s1 = avito_db.create_search(conn, "J1", "https://example.test/j1", 60)
    s2 = avito_db.create_search(conn, "J2", "https://example.test/j2", 60)
    import_one(conn, s1, "j-1")
    import_one(conn, s2, "j-1")
    check("J: one outbox", len(outbox(conn)) == 1)
    payload = json.loads(outbox(conn)[0]["payload_json"])
    check(
        "J: both search names",
        payload.get("search_names") == ["J1", "J2"],
        str(payload.get("search_names")),
    )
    conn.close()

    # K — global reserved filter.
    conn = fresh_db()
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="test-token",
        enabled=True,
        notify_new=True,
        exclude_reserved=True,
        exclude_delivery=False,
    )
    s1 = avito_db.create_search(conn, "K", "https://example.test/k", 60)
    import_one(conn, s1, "k-1", reserved=True)
    check("K: no outbox", len(outbox(conn)) == 0)
    check(
        "K: reason global_reserved",
        suppressed(conn)[0]["reason"] == "global_reserved",
        str(suppressed(conn)),
    )
    conn.close()

    # L — global delivery filter.
    conn = fresh_db()
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="test-token",
        enabled=True,
        notify_new=True,
        exclude_reserved=False,
        exclude_delivery=True,
    )
    s1 = avito_db.create_search(conn, "L", "https://example.test/l", 60)
    import_one(conn, s1, "l-1", delivery=False)
    check("L: no outbox", len(outbox(conn)) == 0)
    check(
        "L: reason global_delivery",
        suppressed(conn)[0]["reason"] == "global_delivery",
        str(suppressed(conn)),
    )
    conn.close()

    # M — global notify_new off has priority.
    conn = fresh_db()
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token="test-token",
        enabled=True,
        notify_new=False,
    )
    s1 = avito_db.create_search(conn, "M", "https://example.test/m", 60)
    import_one(conn, s1, "m-1")
    check("M: no outbox", len(outbox(conn)) == 0)
    check("M: no suppression", len(suppressed(conn)) == 0)
    conn.close()

    # N — repeat scan no duplicates.
    conn = fresh_db()
    s1 = avito_db.create_search(conn, "N", "https://example.test/n", 60)
    import_one(conn, s1, "n-1")
    import_one(conn, s1, "n-1")
    check("N: one outbox", len(outbox(conn)) == 1)
    conn.close()

    # O — settings change does not resend old suppressed listing.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn, "O", "https://example.test/o", 60, telegram_enabled=False
    )
    import_one(conn, s1, "o-1")
    avito_db.set_search_telegram_settings(
        conn, s1, telegram_enabled=True
    )
    import_one(conn, s1, "o-1")
    check("O: no outbox", len(outbox(conn)) == 0)
    check("O: suppression kept", len(suppressed(conn)) == 1)
    conn.close()

    # P — manual AI analysis after suppression does not send later.
    conn = fresh_db()
    s1 = avito_db.create_search(
        conn,
        "P",
        "https://example.test/p",
        60,
        ai_filter_enabled=True,
        ai_min_score=80,
        ai_unanalyzed_policy="skip",
    )
    import_one(conn, s1, "p-1")
    add_analysis(conn, "p-1", 90, "priority")
    import_one(conn, s1, "p-1")
    check("P: no outbox", len(outbox(conn)) == 0)
    check("P: suppression kept", len(suppressed(conn)) == 1)
    conn.close()

    # Q — old search settings migrate with defaults.
    remove_db(MIGRATION_DB)
    old = sqlite3.connect(str(MIGRATION_DB))
    old.execute(
        """
        CREATE TABLE search_queries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT 1,
            interval_minutes INTEGER NOT NULL DEFAULT 60,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            last_run_at DATETIME,
            next_run_at DATETIME,
            last_status TEXT,
            last_error TEXT
        )
        """
    )
    old.execute(
        "INSERT INTO search_queries(name, url, created_at, updated_at) "
        "VALUES('old', 'https://example.test/old', '2026-01-01', '2026-01-01')"
    )
    old.commit()
    old.close()
    migration = avito_db.connect(MIGRATION_DB)
    avito_db.init_db(migration)
    avito_db.init_db(migration)
    row = migration.execute(
        "SELECT * FROM search_queries WHERE name='old'"
    ).fetchone()
    check("Q: telegram_enabled default", row["telegram_enabled"] == 1)
    check("Q: ai_filter_enabled default", row["ai_filter_enabled"] == 0)
    check("Q: ai_min_score default", row["ai_min_score"] is None)
    check("Q: ai_allowed_verdicts default", row["ai_allowed_verdicts"] is None)
    check("Q: ai_unanalyzed_policy default", row["ai_unanalyzed_policy"] == "send")
    check(
        "Q: integrity",
        migration.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
    )
    migration.close()

    # R — existing outbox history and retry still work.
    conn = fresh_db()
    s1 = avito_db.create_search(conn, "R", "https://example.test/r", 60)
    import_one(conn, s1, "r-1")
    row = outbox(conn)[0]
    check("R: pending", row["status"] == "pending")
    telegram_notifier.retry_outbox(conn, row["id"])
    check(
        "R: retry keeps pending",
        conn.execute(
            "SELECT status FROM telegram_outbox WHERE id=?", (row["id"],)
        ).fetchone()["status"]
        == "pending",
    )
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
