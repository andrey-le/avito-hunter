#!/usr/bin/env python3
"""Tests for per-binding Telegram notification filters (TG-MULTI-2)."""

from __future__ import annotations

import json
import shutil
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
import telegram_notifier  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_telegram_binding_filters.db"
BACKUPS_DIR = TESTS_DIR / "backups"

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


class FakeResponse:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data or {}

    def json(self):
        return self._data


class FakeClient:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(json or {})
        return FakeResponse(200, {"ok": True, "result": {"message_id": 1}})


def fresh_db():
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def setup(conn, bindings):
    first = avito_db.create_telegram_profile(conn, "Основной", "111", "111:t")
    second = avito_db.create_telegram_profile(conn, "Роутеры", "222", "222:t")
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:t",
        enabled=True,
        notify_new=True,
        notify_price_drop=True,
        notify_reserved=True,
        notify_errors=True,
        notify_429=True,
    )
    search_id = avito_db.create_search(
        conn, "S", "https://example.test/1", 60
    )
    resolved = []
    for item in bindings:
        binding = dict(item)
        binding["profile_id"] = (
            first["id"]
            if binding.pop("which") == "first"
            else second["id"]
        )
        resolved.append(binding)
    avito_db.set_search_telegram_bindings(conn, search_id, resolved)
    ai_profile = avito_db.create_ai_profile(conn, "P", "d", "p")
    return first, second, search_id, ai_profile


def import_listing(conn, search_id, avito_id):
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    avito_db.import_announcements(
        conn,
        [
            {
                "id": avito_id,
                "title": f"Item {avito_id}",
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


def rows(conn, event_key):
    return conn.execute(
        "SELECT profile_id, status, last_error FROM telegram_outbox "
        "WHERE event_key = ? ORDER BY profile_id",
        (event_key,),
    ).fetchall()


def main() -> int:
    # A — default binding sends all new listings.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first"}]
    )
    import_listing(conn, search_id, "a-1")
    check(
        "A: default sends",
        [(row["profile_id"], row["status"]) for row in rows(conn, "new_listing:a-1")]
        == [(first["id"], "pending")],
    )
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("A: sent", stats["sent"] == 1, str(stats))
    conn.close()

    # B — only after AI analysis: held, then released.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first", "notify_ai_analyzed": True}]
    )
    import_listing(conn, search_id, "b-1")
    check(
        "B: held without analysis",
        rows(conn, "new_listing:b-1")[0]["status"] == "held",
        str(rows(conn, "new_listing:b-1")),
    )
    add_analysis(conn, ai_profile, "b-1", 50, "questionable")
    telegram_notifier.release_held_events(conn)
    check(
        "B: released after analysis",
        rows(conn, "new_listing:b-1")[0]["status"] == "pending",
        str(rows(conn, "new_listing:b-1")),
    )
    conn.close()

    # C — only AI-passed: filtered when the analysis fails the filter.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first", "notify_ai_passed": True}]
    )
    avito_db.set_search_telegram_settings(
        conn,
        search_id,
        ai_filter_enabled=True,
        ai_min_score=50,
        ai_allowed_verdicts=["priority", "interesting", "uninteresting"],
    )
    import_listing(conn, search_id, "c-1")
    add_analysis(conn, ai_profile, "c-1", 20, "uninteresting")
    telegram_notifier.release_held_events(conn)
    row = rows(conn, "new_listing:c-1")[0]
    check("C: filtered", row["status"] == "failed", str(row))
    check(
        "C: filter reason",
        row["last_error"] == "ai_filtered:ai_score_low",
        str(row),
    )
    conn.close()

    # D — two profiles of one search get different listings.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn,
        [
            {"which": "first"},
            {
                "which": "second",
                "notify_ai_analyzed": True,
                "notify_ai_passed": True,
                "min_ai_score": 70,
            },
        ],
    )
    avito_db.set_search_telegram_settings(
        conn,
        search_id,
        ai_filter_enabled=True,
        ai_min_score=50,
        ai_allowed_verdicts=["priority", "interesting"],
    )
    import_listing(conn, search_id, "d-1")
    add_analysis(conn, ai_profile, "d-1", 80, "priority")
    telegram_notifier.release_held_events(conn)
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("D: both sent", stats["sent"] == 2, str(stats))
    check(
        "D: both chat ids",
        {call.get("chat_id") for call in client.calls} == {"111", "222"},
        str(client.calls),
    )
    import_listing(conn, search_id, "d-2")
    add_analysis(conn, ai_profile, "d-2", 30, "uninteresting")
    telegram_notifier.release_held_events(conn)
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("D: only first sent", stats["sent"] == 1, str(stats))
    check(
        "D: second filtered",
        rows(conn, "new_listing:d-2")[1]["status"] == "failed",
        str(rows(conn, "new_listing:d-2")),
    )
    conn.close()

    # E — min AI score threshold.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first", "min_ai_score": 70}]
    )
    import_listing(conn, search_id, "e-1")
    add_analysis(conn, ai_profile, "e-1", 69, "interesting")
    telegram_notifier.release_held_events(conn)
    check(
        "E: below threshold filtered",
        rows(conn, "new_listing:e-1")[0]["status"] == "failed",
        str(rows(conn, "new_listing:e-1")),
    )
    import_listing(conn, search_id, "e-2")
    add_analysis(conn, ai_profile, "e-2", 70, "interesting")
    telegram_notifier.release_held_events(conn)
    check(
        "E: at threshold sent",
        rows(conn, "new_listing:e-2")[0]["status"] == "pending",
        str(rows(conn, "new_listing:e-2")),
    )
    conn.close()

    # F — no analysis and AI required: filtered after the hold timeout.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first", "notify_ai_analyzed": True}]
    )
    import_listing(conn, search_id, "f-1")
    with conn:
        conn.execute(
            "UPDATE telegram_outbox SET next_attempt_at = ? "
            "WHERE event_key = 'new_listing:f-1'",
            ("2020-01-01T00:00:00+00:00",),
        )
    telegram_notifier.release_held_events(conn)
    row = rows(conn, "new_listing:f-1")[0]
    check("F: filtered without AI", row["status"] == "failed", str(row))
    check(
        "F: reason ai_unavailable",
        row["last_error"] == "ai_filtered:ai_unavailable",
        str(row),
    )
    check(
        "F: not left pending",
        telegram_notifier.get_outbox_stats(conn)["pending"] == 0,
        str(telegram_notifier.get_outbox_stats(conn)),
    )
    conn.close()

    # G — AI unavailable does not block the all-new profile.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn,
        [
            {"which": "first"},
            {"which": "second", "notify_ai_analyzed": True},
        ],
    )
    import_listing(conn, search_id, "g-1")
    with conn:
        conn.execute(
            "UPDATE telegram_outbox SET next_attempt_at = ? "
            "WHERE event_key = 'new_listing:g-1'",
            ("2020-01-01T00:00:00+00:00",),
        )
    telegram_notifier.release_held_events(conn)
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("G: all-new profile sent", stats["sent"] == 1, str(stats))
    check(
        "G: AI profile filtered",
        rows(conn, "new_listing:g-1")[1]["status"] == "failed",
        str(rows(conn, "new_listing:g-1")),
    )
    conn.close()

    # H — notify_new_listings off creates no row.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first", "notify_new_listings": False}]
    )
    import_listing(conn, search_id, "h-1")
    check("H: no row", rows(conn, "new_listing:h-1") == [])
    conn.close()

    # I — telegram_enabled is still the master switch.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first"}]
    )
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:t",
        enabled=False,
        notify_new=True,
    )
    import_listing(conn, search_id, "i-1")
    check("I: master switch off", rows(conn, "new_listing:i-1") == [])
    conn.close()

    # J — per-binding error and 429 switches.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn,
        [
            {"which": "first", "notify_errors": False, "notify_429": False},
            {"which": "second"},
        ],
    )
    search = avito_db.get_search(conn, search_id)
    with conn:
        telegram_notifier.enqueue_search_error(
            conn, search, "boom", 1, avito_db.utcnow()
        )
        telegram_notifier.enqueue_http_429(
            conn, search, "HTTP 429", avito_db.utcnow()
        )
    error_rows = conn.execute(
        "SELECT profile_id FROM telegram_outbox WHERE event_type = 'search_error'"
    ).fetchall()
    check(
        "J: errors only for second",
        [row["profile_id"] for row in error_rows] == [second["id"]],
        str([row["profile_id"] for row in error_rows]),
    )
    rate_rows = conn.execute(
        "SELECT profile_id FROM telegram_outbox WHERE event_type = 'http_429'"
    ).fetchall()
    check(
        "J: 429 only for second",
        [row["profile_id"] for row in rate_rows] == [second["id"]],
        str([row["profile_id"] for row in rate_rows]),
    )
    conn.close()

    # K — repeated processing does not duplicate deliveries.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first"}]
    )
    import_listing(conn, search_id, "k-1")
    client = FakeClient()
    telegram_notifier.process_outbox(conn, http_client=client)
    telegram_notifier.process_outbox(conn, http_client=client)
    check("K: one delivery", len(client.calls) == 1, str(len(client.calls)))
    check(
        "K: one row",
        len(rows(conn, "new_listing:k-1")) == 1,
        str(rows(conn, "new_listing:k-1")),
    )
    conn.close()

    # L — pending deliveries survive a restart.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first"}]
    )
    import_listing(conn, search_id, "l-1")
    conn.close()
    conn = avito_db.connect(DB_PATH)
    client = FakeClient()
    stats = telegram_notifier.process_outbox(conn, http_client=client)
    check("L: sent after restart", stats["sent"] == 1, str(stats))
    conn.close()

    # M — migration keeps existing bindings and adds defaults.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "first"}]
    )
    with conn:
        conn.execute("PRAGMA user_version = 2")
        conn.execute(
            "UPDATE search_telegram_profiles SET notify_new_listings = 1, "
            "notify_ai_analyzed = 0, notify_ai_passed = 0, min_ai_score = NULL"
        )
    avito_db.init_db(conn)
    binding = avito_db.get_search_telegram_bindings(conn, search_id)[0]
    check(
        "M: binding kept",
        binding["id"] == first["id"],
        str(binding),
    )
    check(
        "M: defaults applied",
        binding["notify_new_listings"] == 1
        and binding["notify_ai_analyzed"] == 0
        and binding["notify_ai_passed"] == 0
        and binding["min_ai_score"] is None,
        str(binding),
    )
    check(
        "M: schema version",
        conn.execute("PRAGMA user_version").fetchone()[0]
        == avito_db.DB_SCHEMA_VERSION,
    )
    conn.close()

    # N — explicit bindings to disabled profiles do not fall back.
    conn = fresh_db()
    first, second, search_id, ai_profile = setup(
        conn, [{"which": "second"}]
    )
    avito_db.update_telegram_profile(conn, second["id"], enabled=False)
    import_listing(conn, search_id, "n-1")
    check(
        "N: no fallback to another profile",
        rows(conn, "new_listing:n-1") == [],
        str(rows(conn, "new_listing:n-1")),
    )
    conn.close()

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
