#!/usr/bin/env python3
"""Tests for TG-MULTI-2.1 edge cases of multi-profile Telegram delivery.

Covers per-profile suppression, late AI score re-evaluation, settings changes
during the AI hold, and the ``notify_ai_passed`` semantics.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import secret_store  # noqa: E402
import telegram_notifier  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"ok": True, "result": {"message_id": 1}}


class FakeClient:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(json or {})
        return FakeResponse()


def setup_two(
    filter_enabled: bool = False,
    min_score: int | None = None,
    allowed: list[str] | None = None,
    policy: str = "send",
):
    directory = temp_dir("tg_multi21_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    avito_db.set_ai_settings(
        conn,
        provider_name="p",
        base_url="http://127.0.0.1:1/v1",
        model="m",
    )
    avito_db.set_ai_auto_settings(conn, True, 5, 120)
    with conn:
        secret_store.set_secret(
            conn, secret_store.TELEGRAM_TOKEN, "test-token"
        )
    avito_db.set_telegram_settings(
        conn, bot_name="b", chat_id="1", enabled=True, notify_new=True
    )
    first = avito_db.create_telegram_profile(conn, "A", "111", "111:t")
    second = avito_db.create_telegram_profile(conn, "B", "222", "222:t")
    ai_profile = avito_db.create_ai_profile(conn, "router", "", "prompt")
    search_id = avito_db.create_search(
        conn,
        "S",
        "https://example.test/1",
        60,
        ai_profile_id=ai_profile,
        ai_filter_enabled=filter_enabled,
        ai_min_score=min_score,
        ai_allowed_verdicts=allowed or [],
        ai_unanalyzed_policy=policy,
    )
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [{"profile_id": first["id"]}, {"profile_id": second["id"]}],
    )
    return conn, first, second, search_id, ai_profile


def setup_one(
    binding: dict,
    filter_enabled: bool = False,
    min_score: int | None = None,
    allowed: list[str] | None = None,
):
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=filter_enabled,
        min_score=min_score,
        allowed=allowed,
    )
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [{"profile_id": first["id"], **binding}],
    )
    return conn, first, search_id, ai_profile


def import_listing(conn, search_id, avito_id="x-1"):
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    avito_db.import_announcements(
        conn,
        [
            {
                "id": avito_id,
                "title": f"Listing {avito_id}",
                "price": 100,
                "link": f"https://www.avito.ru/item/{avito_id}",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            }
        ],
        scan_id,
        search_id=search_id,
    )
    avito_db.finish_scan(
        conn, scan_id, status="success", cards_found=1, new_listings=1, errors=[]
    )


def add_analysis(conn, ai_profile, avito_id, score, verdict):
    avito_db.upsert_ai_analysis(
        conn,
        avito_id,
        ai_profile,
        1,
        "m",
        "1.0",
        {
            "score": score,
            "verdict": verdict,
            "confidence": "high",
            "summary": "s",
            "positive_factors": [],
            "negative_factors": [],
            "unknown_factors": [],
            "risks": [],
            "recommendation": "r",
            "evidence": [],
            "schema_version": "1.0",
        },
    )


def force_hold_timeout(conn, avito_id):
    with conn:
        conn.execute(
            "UPDATE telegram_outbox SET next_attempt_at = ? "
            "WHERE event_key = ?",
            ("2020-01-01T00:00:00+00:00", f"new_listing:{avito_id}"),
        )


def prepare_listing(conn, search_id, avito_id):
    """Create the listing and its search link, then drop the first outbox."""
    import_listing(conn, search_id, avito_id)
    with conn:
        conn.execute(
            "DELETE FROM telegram_outbox WHERE event_key = ?",
            (f"new_listing:{avito_id}",),
        )


def reenqueue(conn, search_id, avito_id):
    with conn:
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": avito_id,
                "title": f"Listing {avito_id}",
                "price": 100,
                "link": f"https://www.avito.ru/item/{avito_id}",
                "location": "Пермь",
                "reserved": False,
                "shipping_available": True,
            },
            None,
            None,
            100,
            None,
            False,
            True,
            search_id,
            avito_db.utcnow(),
        )


def outbox(conn, event_key):
    return conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = ? ORDER BY profile_id",
        (event_key,),
    ).fetchall()


def suppressed(conn, event_key):
    return conn.execute(
        "SELECT * FROM telegram_suppressed_events "
        "WHERE event_key = ? ORDER BY profile_id",
        (event_key,),
    ).fetchall()


def process(conn):
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    return client, stats


def main() -> int:
    # ------------------------------------------------------------------
    # A — per-profile suppression
    # ------------------------------------------------------------------
    conn, first, second, search_id, ai_profile = setup_two()
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 90},
            {"profile_id": second["id"]},
        ],
    )
    prepare_listing(conn, search_id, "a-1")
    add_analysis(conn, ai_profile, "a-1", 50, "interesting")
    reenqueue(conn, search_id, "a-1")
    rows = outbox(conn, "new_listing:a-1")
    check(
        "A1: A filtered, B pending",
        [(row["profile_id"], row["status"]) for row in rows]
        == [(first["id"], "failed"), (second["id"], "pending")],
        str([(row["profile_id"], row["status"]) for row in rows]),
    )
    marks = suppressed(conn, "new_listing:a-1")
    check(
        "A1: only A suppressed",
        [row["profile_id"] for row in marks] == [first["id"]],
        str([row["profile_id"] for row in marks]),
    )
    client, stats = process(conn)
    check("A1: B sent", stats["sent"] == 1, str(stats))
    check(
        "A1: B chat id",
        [call.get("chat_id") for call in client.calls] == ["222"],
        str(client.calls),
    )
    conn.close()

    # A2 — one event suppressed for several profiles independently.
    conn, first, second, search_id, ai_profile = setup_two()
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 90},
            {"profile_id": second["id"], "min_ai_score": 90},
        ],
    )
    prepare_listing(conn, search_id, "a-2")
    add_analysis(conn, ai_profile, "a-2", 50, "interesting")
    reenqueue(conn, search_id, "a-2")
    marks = suppressed(conn, "new_listing:a-2")
    check(
        "A2: both profiles suppressed",
        sorted(row["profile_id"] for row in marks)
        == sorted([first["id"], second["id"]]),
        str([row["profile_id"] for row in marks]),
    )
    conn.close()

    # A3 — repeated processing does not duplicate deliveries or markers.
    conn, first, second, search_id, ai_profile = setup_two()
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 90},
            {"profile_id": second["id"]},
        ],
    )
    prepare_listing(conn, search_id, "a-3")
    add_analysis(conn, ai_profile, "a-3", 50, "interesting")
    reenqueue(conn, search_id, "a-3")
    client, _ = process(conn)
    client2, _ = process(conn)
    check("A3: one delivery", len(client.calls) == 1, str(len(client.calls)))
    check("A3: no repeat", len(client2.calls) == 0, str(len(client2.calls)))
    check(
        "A3: one marker",
        len(suppressed(conn, "new_listing:a-3")) == 1,
        str(suppressed(conn, "new_listing:a-3")),
    )
    conn.close()

    # A4 — outbox cleanup does not suppress another profile.
    conn, first, second, search_id, ai_profile = setup_two()
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 90},
            {"profile_id": second["id"]},
        ],
    )
    prepare_listing(conn, search_id, "a-4")
    add_analysis(conn, ai_profile, "a-4", 50, "interesting")
    reenqueue(conn, search_id, "a-4")
    with conn:
        conn.execute(
            "DELETE FROM telegram_outbox WHERE event_key = 'new_listing:a-4'"
        )
    reenqueue(conn, search_id, "a-4")
    rows = outbox(conn, "new_listing:a-4")
    check(
        "A4: B recreated after cleanup",
        [(row["profile_id"], row["status"]) for row in rows]
        == [(second["id"], "pending")],
        str([(row["profile_id"], row["status"]) for row in rows]),
    )
    conn.close()

    # A5 — legacy suppression rows are migrated safely.
    directory = temp_dir("tg_multi21_mig_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    profile = avito_db.create_telegram_profile(conn, "A", "111", "111:t")
    avito_db.create_telegram_profile(conn, "B", "222", "222:t")
    now = avito_db.utcnow()
    with conn:
        conn.execute("DROP TABLE telegram_suppressed_events")
        conn.execute(
            """
            CREATE TABLE telegram_suppressed_events (
                event_key TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                avito_id TEXT,
                reason TEXT,
                created_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO telegram_suppressed_events("
            "event_key, event_type, avito_id, reason, created_at"
            ") VALUES('new_listing:map', 'new_listing', 'map', 'ai_score', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO telegram_suppressed_events("
            "event_key, event_type, avito_id, reason, created_at"
            ") VALUES('new_listing:orphan', 'new_listing', 'orphan', "
            "'ai_score', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO telegram_outbox("
            "event_type, event_key, payload_json, status, attempts, "
            "created_at, next_attempt_at, profile_id"
            ") VALUES('new_listing', 'new_listing:map', '{}', 'sent', 1, "
            "?, ?, ?)",
            (now, now, profile["id"]),
        )
        conn.execute("PRAGMA user_version = 3")
    avito_db.init_db(conn)
    check(
        "A5: schema version current",
        conn.execute("PRAGMA user_version").fetchone()[0]
        == avito_db.DB_SCHEMA_VERSION,
    )
    mapped = conn.execute(
        "SELECT profile_id FROM telegram_suppressed_events "
        "WHERE event_key = 'new_listing:map'"
    ).fetchone()
    orphan = conn.execute(
        "SELECT profile_id FROM telegram_suppressed_events "
        "WHERE event_key = 'new_listing:orphan'"
    ).fetchone()
    check(
        "A5: legacy row mapped to outbox profile",
        mapped is not None and mapped["profile_id"] == profile["id"],
        str(dict(mapped) if mapped else None),
    )
    check(
        "A5: orphan row kept as legacy",
        orphan is not None and orphan["profile_id"] == 0,
        str(dict(orphan) if orphan else None),
    )
    check(
        "A5: explicit profile not blocked by legacy",
        not avito_db.is_event_suppressed(
            conn, "new_listing:orphan", profile["id"]
        ),
    )
    check(
        "A5: legacy marker still visible",
        avito_db.is_event_suppressed(conn, "new_listing:orphan", 0),
    )
    backups = list((directory / "backups").glob("*.db"))
    check("A5: backup created", len(backups) == 1, str(backups))
    avito_db.init_db(conn)
    check(
        "A5: idempotent row count",
        conn.execute(
            "SELECT COUNT(*) FROM telegram_suppressed_events"
        ).fetchone()[0]
        == 2,
    )
    conn.close()

    # A6 — ambiguous legacy markers with several profiles.
    directory = temp_dir("tg_multi21_mig_multi_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    first = avito_db.create_telegram_profile(conn, "A", "111", "111:t")
    second = avito_db.create_telegram_profile(conn, "B", "222", "222:t")
    third = avito_db.create_telegram_profile(conn, "C", "333", "333:t")
    now = avito_db.utcnow()
    with conn:
        conn.execute("DROP TABLE telegram_suppressed_events")
        conn.execute(
            """
            CREATE TABLE telegram_suppressed_events (
                event_key TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                avito_id TEXT,
                reason TEXT,
                created_at DATETIME NOT NULL
            )
            """
        )
        for key in (
            "new_listing:multi",
            "new_listing:single",
            "new_listing:orphan",
        ):
            conn.execute(
                "INSERT INTO telegram_suppressed_events("
                "event_key, event_type, avito_id, reason, created_at"
                ") VALUES(?, 'new_listing', ?, 'ai_score', ?)",
                (key, key.split(":")[-1], now),
            )
        for key, profile_id in (
            ("new_listing:multi", first["id"]),
            ("new_listing:multi", second["id"]),
            ("new_listing:single", third["id"]),
        ):
            conn.execute(
                "INSERT INTO telegram_outbox("
                "event_type, event_key, payload_json, status, attempts, "
                "created_at, next_attempt_at, profile_id"
                ") VALUES('new_listing', ?, '{}', 'sent', 1, ?, ?, ?)",
                (key, now, now, profile_id),
            )
        conn.execute("PRAGMA user_version = 3")
    avito_db.init_db(conn)
    multi = conn.execute(
        "SELECT profile_id FROM telegram_suppressed_events "
        "WHERE event_key = 'new_listing:multi' ORDER BY profile_id"
    ).fetchall()
    single = conn.execute(
        "SELECT profile_id FROM telegram_suppressed_events "
        "WHERE event_key = 'new_listing:single' ORDER BY profile_id"
    ).fetchall()
    orphan = conn.execute(
        "SELECT profile_id FROM telegram_suppressed_events "
        "WHERE event_key = 'new_listing:orphan' ORDER BY profile_id"
    ).fetchall()
    check(
        "A6: ambiguous marker copied to every outbox profile",
        [row["profile_id"] for row in multi]
        == [first["id"], second["id"]],
        str([row["profile_id"] for row in multi]),
    )
    check(
        "A6: single outbox profile mapped",
        [row["profile_id"] for row in single] == [third["id"]],
        str([row["profile_id"] for row in single]),
    )
    check(
        "A6: orphan stays legacy with several profiles",
        [row["profile_id"] for row in orphan] == [0],
        str([row["profile_id"] for row in orphan]),
    )
    check(
        "A6: multi marker blocks A and B",
        avito_db.is_event_suppressed(conn, "new_listing:multi", first["id"])
        and avito_db.is_event_suppressed(
            conn, "new_listing:multi", second["id"]
        ),
    )
    check(
        "A6: multi marker does not block C",
        not avito_db.is_event_suppressed(
            conn, "new_listing:multi", third["id"]
        ),
    )
    check(
        "A6: single marker blocks C",
        avito_db.is_event_suppressed(
            conn, "new_listing:single", third["id"]
        ),
    )
    check(
        "A6: orphan does not block explicit profiles",
        not avito_db.is_event_suppressed(
            conn, "new_listing:orphan", first["id"]
        ),
    )
    avito_db.init_db(conn)
    check(
        "A6: idempotent row count",
        conn.execute(
            "SELECT COUNT(*) FROM telegram_suppressed_events"
        ).fetchone()[0]
        == 4,
    )
    conn.close()

    # ------------------------------------------------------------------
    # B — late AI score re-evaluation
    # ------------------------------------------------------------------
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=True, min_score=0
    )
    import_listing(conn, search_id, "b-1")
    force_hold_timeout(conn, "b-1")
    process(conn)
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 40},
            {"profile_id": second["id"], "min_ai_score": 60},
        ],
    )
    add_analysis(conn, ai_profile, "b-1", 50, "interesting")
    telegram_notifier.enqueue_late_ai_scores(conn)
    late = outbox(conn, "ai_score:b-1")
    check(
        "B1: only A gets late score",
        [row["profile_id"] for row in late] == [first["id"]],
        str([row["profile_id"] for row in late]),
    )
    client, _ = process(conn)
    check(
        "B1: A chat id",
        [call.get("chat_id") for call in client.calls] == ["111"],
        str(client.calls),
    )
    conn.close()

    # B2 — profile disabled after the original event.
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=True, min_score=0
    )
    import_listing(conn, search_id, "b-2")
    force_hold_timeout(conn, "b-2")
    process(conn)
    avito_db.update_telegram_profile(conn, second["id"], enabled=False)
    add_analysis(conn, ai_profile, "b-2", 50, "interesting")
    telegram_notifier.enqueue_late_ai_scores(conn)
    late = outbox(conn, "ai_score:b-2")
    check(
        "B2: disabled B skipped",
        [row["profile_id"] for row in late] == [first["id"]],
        str([row["profile_id"] for row in late]),
    )
    conn.close()

    # B3 — binding removed before the analysis.
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=True, min_score=0
    )
    import_listing(conn, search_id, "b-3")
    force_hold_timeout(conn, "b-3")
    process(conn)
    avito_db.set_search_telegram_bindings(
        conn, search_id, [{"profile_id": first["id"]}]
    )
    add_analysis(conn, ai_profile, "b-3", 50, "interesting")
    telegram_notifier.enqueue_late_ai_scores(conn)
    late = outbox(conn, "ai_score:b-3")
    check(
        "B3: unbound B skipped",
        [row["profile_id"] for row in late] == [first["id"]],
        str([row["profile_id"] for row in late]),
    )
    conn.close()

    # B4 — global AI filter not passed.
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=True, min_score=60, allowed=["interesting"]
    )
    import_listing(conn, search_id, "b-4")
    force_hold_timeout(conn, "b-4")
    process(conn)
    add_analysis(conn, ai_profile, "b-4", 50, "interesting")
    telegram_notifier.enqueue_late_ai_scores(conn)
    check(
        "B4: no late score when global filter fails",
        outbox(conn, "ai_score:b-4") == [],
        str(outbox(conn, "ai_score:b-4")),
    )
    conn.close()

    # B5 — late event does not bypass a profile minimum.
    conn, first, second, search_id, ai_profile = setup_two(
        filter_enabled=True, min_score=0
    )
    import_listing(conn, search_id, "b-5")
    force_hold_timeout(conn, "b-5")
    process(conn)
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 90},
            {"profile_id": second["id"]},
        ],
    )
    add_analysis(conn, ai_profile, "b-5", 50, "interesting")
    telegram_notifier.enqueue_late_ai_scores(conn)
    late = outbox(conn, "ai_score:b-5")
    check(
        "B5: A minimum blocks late score",
        [row["profile_id"] for row in late] == [second["id"]],
        str([row["profile_id"] for row in late]),
    )
    conn.close()

    # ------------------------------------------------------------------
    # C — settings changed during the AI hold
    # ------------------------------------------------------------------
    # C1 — minimum score changed before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-1")
    add_analysis(conn, ai_profile, "c-1", 50, "interesting")
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {
                "profile_id": first["id"],
                "notify_ai_analyzed": True,
                "min_ai_score": 70,
            }
        ],
    )
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-1")[0]
    check(
        "C1: new minimum filters",
        row["status"] == "failed"
        and row["last_error"] == "ai_filtered:ai_score",
        str(dict(row)),
    )
    conn.close()

    # C1b — lowered minimum releases.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-1b")
    add_analysis(conn, ai_profile, "c-1b", 50, "interesting")
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {
                "profile_id": first["id"],
                "notify_ai_analyzed": True,
                "min_ai_score": 40,
            }
        ],
    )
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-1b")[0]
    check("C1b: lowered minimum releases", row["status"] == "pending", str(dict(row)))
    conn.close()

    # C2 — notifications disabled before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-2")
    add_analysis(conn, ai_profile, "c-2", 50, "interesting")
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {
                "profile_id": first["id"],
                "notify_new_listings": False,
                "notify_ai_analyzed": True,
            }
        ],
    )
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-2")[0]
    check(
        "C2: disabled notifications fail",
        row["status"] == "failed" and row["last_error"] == "notify_disabled",
        str(dict(row)),
    )
    conn.close()

    # C3 — notify_ai_analyzed disabled before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-3")
    avito_db.set_search_telegram_bindings(
        conn, search_id, [{"profile_id": first["id"]}]
    )
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-3")[0]
    check(
        "C3: AI hold removed releases fallback",
        row["status"] == "pending"
        and json.loads(row["payload_json"]).get("ai_fallback") is True,
        str(dict(row)),
    )
    conn.close()

    # C4 — notify_ai_passed changed before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_passed": True}
    )
    import_listing(conn, search_id, "c-4")
    add_analysis(conn, ai_profile, "c-4", 50, "interesting")
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {
                "profile_id": first["id"],
                "notify_ai_analyzed": True,
                "notify_ai_passed": False,
            }
        ],
    )
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-4")[0]
    check(
        "C4: passed removed releases analyzed",
        row["status"] == "pending",
        str(dict(row)),
    )
    conn.close()

    # C5 — profile deleted before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-5")
    avito_db.delete_telegram_profile(conn, first["id"])
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-5")[0]
    check(
        "C5: deleted profile fails",
        row["status"] == "failed" and row["last_error"] == "binding_removed",
        str(dict(row)),
    )
    conn.close()

    # C6 — profile unbound before release.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "c-6")
    avito_db.set_search_telegram_bindings(conn, search_id, [])
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:c-6")[0]
    check(
        "C6: unbound profile fails",
        row["status"] == "failed" and row["last_error"] == "binding_removed",
        str(dict(row)),
    )
    conn.close()

    # ------------------------------------------------------------------
    # D — notify_ai_passed semantics
    # ------------------------------------------------------------------
    # D1 — analyzed works without passed.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_analyzed": True}
    )
    import_listing(conn, search_id, "d-1")
    add_analysis(conn, ai_profile, "d-1", 10, "uninteresting")
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:d-1")[0]
    check(
        "D1: analyzed releases without global filter",
        row["status"] == "pending",
        str(dict(row)),
    )
    conn.close()

    # D2 — passed is unavailable without a global filter.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_passed": True}
    )
    import_listing(conn, search_id, "d-2")
    add_analysis(conn, ai_profile, "d-2", 10, "uninteresting")
    force_hold_timeout(conn, "d-2")
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:d-2")[0]
    check(
        "D2: passed unavailable without filter",
        row["status"] == "failed"
        and row["last_error"] == "ai_filtered:ai_passed_unavailable",
        str(dict(row)),
    )
    conn.close()

    # D3 — passed uses the search filter when it is active.
    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_passed": True},
        filter_enabled=True,
        min_score=60,
        allowed=["interesting"],
    )
    import_listing(conn, search_id, "d-3")
    add_analysis(conn, ai_profile, "d-3", 70, "interesting")
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:d-3")[0]
    check("D3: passed releases", row["status"] == "pending", str(dict(row)))
    conn.close()

    conn, first, search_id, ai_profile = setup_one(
        {"notify_ai_passed": True},
        filter_enabled=True,
        min_score=60,
        allowed=["interesting"],
    )
    import_listing(conn, search_id, "d-3b")
    add_analysis(conn, ai_profile, "d-3b", 50, "interesting")
    telegram_notifier.release_held_events(conn)
    row = outbox(conn, "new_listing:d-3b")[0]
    check(
        "D3b: failed search filter blocks",
        row["status"] == "failed"
        and row["last_error"] == "ai_filtered:ai_score_low",
        str(dict(row)),
    )
    conn.close()

    # D4 — per-profile minimum at enqueue.
    conn, first, second, search_id, ai_profile = setup_two()
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [
            {"profile_id": first["id"], "min_ai_score": 40},
            {"profile_id": second["id"], "min_ai_score": 60},
        ],
    )
    prepare_listing(conn, search_id, "d-4")
    add_analysis(conn, ai_profile, "d-4", 50, "interesting")
    reenqueue(conn, search_id, "d-4")
    rows = outbox(conn, "new_listing:d-4")
    check(
        "D4: per-profile minimum",
        [(row["profile_id"], row["status"]) for row in rows]
        == [(first["id"], "pending"), (second["id"], "failed")],
        str([(row["profile_id"], row["status"]) for row in rows]),
    )
    conn.close()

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
