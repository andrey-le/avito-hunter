#!/usr/bin/env python3
"""Tests A–M for deferred Telegram sending until the AI analysis exists.

All tests use temporary databases and a fake HTTP client.  No real Telegram
requests are made.
"""

from __future__ import annotations

import sys
import tempfile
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
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        return FakeResponse()


def setup(
    auto: bool = True,
    provider: bool = True,
    policy: str = "send",
    filter_enabled: bool = True,
):
    directory = temp_dir("tg_hold_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    if provider:
        avito_db.set_ai_settings(
            conn,
            provider_name="p",
            base_url="http://127.0.0.1:1/v1",
            model="m",
        )
    avito_db.set_ai_auto_settings(conn, auto, 5, 120)
    with conn:
        secret_store.set_secret(
            conn, secret_store.TELEGRAM_TOKEN, "test-token"
        )
    avito_db.set_telegram_settings(
        conn, bot_name="b", chat_id="1", enabled=True, notify_new=True
    )
    profile_id = avito_db.create_ai_profile(conn, "router", "", "prompt")
    search_id = avito_db.create_search(
        conn,
        "S",
        "https://example.test/1",
        60,
        ai_profile_id=profile_id,
        ai_filter_enabled=filter_enabled,
        ai_min_score=30,
        ai_allowed_verdicts=["priority", "interesting", "insufficient_data"],
        ai_unanalyzed_policy=policy,
    )
    return conn, profile_id, search_id


def import_listing(conn, search_id, avito_id="hold-1", reserved=False):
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
                "reserved": reserved,
                "shipping_available": True,
            }
        ],
        scan_id,
        search_id=search_id,
    )
    avito_db.finish_scan(
        conn, scan_id, status="success", cards_found=1, new_listings=1, errors=[]
    )


def add_listing(conn, avito_id):
    now = avito_db.utcnow()
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO listings("
            "avito_id, title, price, url, location, first_seen_at, "
            "last_seen_at, status) VALUES(?, ?, 100, ?, 'Test', ?, ?, 'active')",
            (
                avito_id,
                f"L {avito_id}",
                f"https://www.avito.ru/item/{avito_id}",
                now,
                now,
            ),
        )


def link_listing(conn, avito_id, search_id):
    now = avito_db.utcnow()
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO listing_searches("
            "avito_id, search_id, first_found_at, last_found_at) "
            "VALUES(?, ?, ?, ?)",
            (avito_id, search_id, now, now),
        )


def add_analysis(conn, profile_id, avito_id, score, verdict):
    add_listing(conn, avito_id)
    avito_db.upsert_ai_analysis(
        conn,
        avito_id,
        profile_id,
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


def outbox_row(conn, avito_id):
    return conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = ?",
        (f"new_listing:{avito_id}",),
    ).fetchone()


# ----------------------------------------------------------------------
# A — hold decision
# ----------------------------------------------------------------------
def test_a_hold_decision() -> None:
    conn, _, search_id = setup()
    try:
        add_listing(conn, "x-1")
        link_listing(conn, "x-1", search_id)
        check(
            "A: holds new listing",
            telegram_notifier.should_hold_for_ai(conn, "x-1") is True,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# B — auto analysis disabled
# ----------------------------------------------------------------------
def test_b_auto_disabled() -> None:
    conn, _, _ = setup(auto=False)
    try:
        check(
            "B: no hold when auto off",
            telegram_notifier.should_hold_for_ai(conn, "x-1") is False,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# C — provider not configured
# ----------------------------------------------------------------------
def test_c_provider_missing() -> None:
    conn, _, _ = setup(provider=False)
    try:
        check(
            "C: no hold without provider",
            telegram_notifier.should_hold_for_ai(conn, "x-1") is False,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# D — analysis already exists
# ----------------------------------------------------------------------
def test_d_analysis_exists() -> None:
    conn, profile_id, _ = setup()
    try:
        add_analysis(conn, profile_id, "x-1", 80, "priority")
        check(
            "D: no hold with analysis",
            telegram_notifier.should_hold_for_ai(conn, "x-1") is False,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — policy skip
# ----------------------------------------------------------------------
def test_e_policy_skip() -> None:
    conn, _, _ = setup(policy="skip")
    try:
        check(
            "E: no hold with skip policy",
            telegram_notifier.should_hold_for_ai(conn, "x-1") is False,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — import creates a held event
# ----------------------------------------------------------------------
def test_f_import_held() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        row = outbox_row(conn, "hold-1")
        check("F: row exists", row is not None)
        check("F: status held", row["status"] == "held", str(dict(row)))
        check(
            "F: deadline set",
            row["next_attempt_at"] > row["created_at"],
            str(dict(row)),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — held events are not sent
# ----------------------------------------------------------------------
def test_g_not_sent() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("G: no send", len(client.calls) == 0, str(stats))
        check("G: still held", outbox_row(conn, "hold-1")["status"] == "held")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — uninteresting analysis suppresses the event
# ----------------------------------------------------------------------
def test_h_suppressed() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        add_analysis(conn, profile_id, "hold-1", 3, "uninteresting")
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("H: no send", len(client.calls) == 0, str(stats))
        row = outbox_row(conn, "hold-1")
        check("H: failed", row["status"] == "failed", str(dict(row)))
        check(
            "H: reason",
            row["last_error"] == "ai_filtered:ai_score_low",
            str(dict(row)),
        )
        suppressed = conn.execute(
            "SELECT reason FROM telegram_suppressed_events WHERE avito_id = 'hold-1'"
        ).fetchone()
        check(
            "H: suppressed recorded",
            suppressed is not None and suppressed["reason"] == "ai_score_low",
            str(dict(suppressed) if suppressed else None),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — interesting analysis releases and sends
# ----------------------------------------------------------------------
def test_i_sent() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        add_analysis(conn, profile_id, "hold-1", 80, "priority")
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("I: one send", len(client.calls) == 1, str(stats))
        check("I: sent", outbox_row(conn, "hold-1")["status"] == "sent")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# J — timeout fallback sends
# ----------------------------------------------------------------------
def test_j_timeout() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        with conn:
            conn.execute(
                "UPDATE telegram_outbox SET next_attempt_at = ? "
                "WHERE event_key = 'new_listing:hold-1'",
                ("2020-01-01T00:00:00+00:00",),
            )
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("J: one send", len(client.calls) == 1, str(stats))
        row = outbox_row(conn, "hold-1")
        check("J: sent", row["status"] == "sent", str(dict(row)))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — stats include held
# ----------------------------------------------------------------------
def test_k_stats() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        stats = telegram_notifier.get_outbox_stats(conn)
        check("K: held count", stats["held"] == 1, str(stats))
        check("K: pending count", stats["pending"] == 0, str(stats))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# L — auto disabled keeps the immediate behaviour
# ----------------------------------------------------------------------
def test_l_immediate() -> None:
    conn, _, search_id = setup(auto=False)
    try:
        import_listing(conn, search_id)
        row = outbox_row(conn, "hold-1")
        check("L: pending", row["status"] == "pending", str(dict(row)))
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("L: sent", len(client.calls) == 1, str(stats))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# M — evaluate_ai_filter
# ----------------------------------------------------------------------
def test_m_evaluate() -> None:
    conn, profile_id, search_id = setup()
    try:
        add_listing(conn, "x-1")
        link_listing(conn, "x-1", search_id)
        check(
            "M: no analysis allows",
            telegram_notifier.evaluate_ai_filter(conn, "x-1")["allowed"] is True,
        )
        add_analysis(conn, profile_id, "x-1", 3, "uninteresting")
        decision = telegram_notifier.evaluate_ai_filter(conn, "x-1")
        check("M: low score denied", decision["allowed"] is False, str(decision))
        check(
            "M: reason",
            decision["reason"] == "ai_score_low",
            str(decision),
        )
        add_listing(conn, "x-2")
        link_listing(conn, "x-2", search_id)
        add_analysis(conn, profile_id, "x-2", 80, "priority")
        check(
            "M: priority allowed",
            telegram_notifier.evaluate_ai_filter(conn, "x-2")["allowed"] is True,
        )
    finally:
        conn.close()


def main() -> int:
    test_a_hold_decision()
    test_b_auto_disabled()
    test_c_provider_missing()
    test_d_analysis_exists()
    test_e_policy_skip()
    test_f_import_held()
    test_g_not_sent()
    test_h_suppressed()
    test_i_sent()
    test_j_timeout()
    test_k_stats()
    test_l_immediate()
    test_m_evaluate()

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
