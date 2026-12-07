#!/usr/bin/env python3
"""Tests A–H for the late AI score follow-up message.

A ``new_listing`` event released by the AI hold timeout is sent without a
score.  When the analysis appears later, the score must still reach Telegram as
a separate ``ai_score`` event.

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
        self.calls: list[dict] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(json or {})
        return FakeResponse()


def setup(notify_new: bool = True):
    directory = temp_dir("tg_ai_score_")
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
        secret_store.set_secret(conn, secret_store.TELEGRAM_TOKEN, "test-token")
    avito_db.set_telegram_settings(
        conn,
        bot_name="b",
        chat_id="1",
        enabled=True,
        notify_new=notify_new,
    )
    profile_id = avito_db.create_ai_profile(conn, "router", "", "prompt")
    search_id = avito_db.create_search(
        conn,
        "S",
        "https://example.test/1",
        60,
        ai_profile_id=profile_id,
        ai_filter_enabled=True,
        ai_min_score=30,
        ai_allowed_verdicts=["priority", "interesting", "insufficient_data"],
        ai_unanalyzed_policy="send",
    )
    return conn, profile_id, search_id


def import_listing(conn, search_id, avito_id="late-1"):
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


def add_analysis(conn, profile_id, avito_id, score, verdict, summary="Кратко"):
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
            "confidence": "low" if verdict == "insufficient_data" else "high",
            "summary": summary,
            "positive_factors": [],
            "negative_factors": [],
            "unknown_factors": ["Не указана модель"]
            if verdict == "insufficient_data"
            else [],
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


def outbox_row(conn, event_key):
    return conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = ?", (event_key,)
    ).fetchone()


def send_fallback(conn, avito_id="late-1"):
    """Release the held event through the timeout and send it."""
    force_hold_timeout(conn, avito_id)
    client = FakeClient()
    telegram_notifier.process_outbox(conn, http_client=client)
    return client


# ----------------------------------------------------------------------
# A — fallback message has no AI score
# ----------------------------------------------------------------------
def test_a_fallback_without_score() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        client = send_fallback(conn)
        check("A: one send", len(client.calls) == 1, str(len(client.calls)))
        text = client.calls[0].get("text", "")
        check("A: no AI line", "AI:" not in text, text)
        row = outbox_row(conn, "new_listing:late-1")
        check("A: sent", row["status"] == "sent", str(dict(row)))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# B — late analysis produces a follow-up with the score
# ----------------------------------------------------------------------
def test_b_late_score_followup() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        add_analysis(conn, profile_id, "late-1", 48, "insufficient_data")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("B: one follow-up", len(client.calls) == 1, str(len(client.calls)))
        text = client.calls[0].get("text", "")
        check("B: score in text", "48/100" in text, text)
        check("B: verdict in text", "insufficient_data" in text, text)
        check("B: title in text", "Listing late-1" in text, text)
        row = outbox_row(conn, "ai_score:late-1")
        check("B: event exists", row is not None)
        check("B: event sent", row["status"] == "sent", str(dict(row)))
        check(
            "B: event type",
            row["event_type"] == "ai_score",
            str(dict(row)),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# C — the follow-up is enqueued only once
# ----------------------------------------------------------------------
def test_c_idempotent() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        add_analysis(conn, profile_id, "late-1", 48, "insufficient_data")
        telegram_notifier.process_outbox(conn, http_client=FakeClient())
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("C: no repeat", len(client.calls) == 0, str(len(client.calls)))
        count = conn.execute(
            "SELECT COUNT(*) FROM telegram_outbox WHERE event_key = ?",
            ("ai_score:late-1",),
        ).fetchone()[0]
        check("C: single event", count == 1, str(count))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# D — no follow-up while the analysis is missing
# ----------------------------------------------------------------------
def test_d_no_analysis() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("D: no send", len(client.calls) == 0, str(len(client.calls)))
        check(
            "D: no event",
            outbox_row(conn, "ai_score:late-1") is None,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — no follow-up when the first message already had the score
# ----------------------------------------------------------------------
def test_e_score_already_sent() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        add_analysis(conn, profile_id, "late-1", 80, "priority")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("E: one send", len(client.calls) == 1, str(len(client.calls)))
        check(
            "E: score in first message",
            "AI: 80/100" in client.calls[0].get("text", ""),
            client.calls[0].get("text", ""),
        )
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("E: no follow-up", len(client.calls) == 0, str(len(client.calls)))
        check("E: no event", outbox_row(conn, "ai_score:late-1") is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — follow-up text is complete
# ----------------------------------------------------------------------
def test_f_text() -> None:
    text = telegram_notifier.format_message(
        "ai_score",
        {
            "title": "AV-ресивер Yamaha RX-V671",
            "ai_score": 48,
            "verdict": "insufficient_data",
            "summary": "Мало данных о состоянии.",
            "url": "https://www.avito.ru/item/1",
        },
    )
    check("F: header", "AI-оценка" in text, text)
    check("F: score", "48/100" in text, text)
    check("F: verdict", "insufficient_data" in text, text)
    check("F: summary", "Мало данных" in text, text)
    check("F: link", "https://www.avito.ru/item/1" in text, text)


# ----------------------------------------------------------------------
# G — suppressed events never get a follow-up
# ----------------------------------------------------------------------
def test_g_suppressed() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        add_analysis(conn, profile_id, "late-1", 3, "uninteresting")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("G: no send", len(client.calls) == 0, str(len(client.calls)))
        row = outbox_row(conn, "new_listing:late-1")
        check("G: filtered", row["status"] == "failed", str(dict(row)))
        check("G: no follow-up", outbox_row(conn, "ai_score:late-1") is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — disabled new-listing notifications do not stop the follow-up
# ----------------------------------------------------------------------
def test_h_notify_new_disabled() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        avito_db.set_telegram_settings(
            conn,
            bot_name="b",
            chat_id="1",
            enabled=True,
            notify_new=False,
        )
        add_analysis(conn, profile_id, "late-1", 48, "insufficient_data")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("H: follow-up sent", len(client.calls) == 1, str(len(client.calls)))
        row = outbox_row(conn, "ai_score:late-1")
        check("H: event exists", row is not None)
        check("H: event sent", row is not None and row["status"] == "sent")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — a late low score is filtered by the global AI filter
# ----------------------------------------------------------------------
def test_i_late_low_score() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        add_analysis(conn, profile_id, "late-1", 8, "uninteresting")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("I: no follow-up", len(client.calls) == 0, str(len(client.calls)))
        check("I: no event", outbox_row(conn, "ai_score:late-1") is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# J — a late score that passes the search filter but fails the profile
#     minimum is not delivered
# ----------------------------------------------------------------------
def test_j_profile_min_score() -> None:
    conn, profile_id, search_id = setup()
    try:
        profile = avito_db.list_telegram_profiles(conn)[0]
        avito_db.set_search_telegram_bindings(
            conn,
            search_id,
            [{"profile_id": profile["id"], "min_ai_score": 70}],
        )
        import_listing(conn, search_id)
        send_fallback(conn)
        add_analysis(conn, profile_id, "late-1", 48, "insufficient_data")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("J: no follow-up", len(client.calls) == 0, str(len(client.calls)))
        check("J: no event", outbox_row(conn, "ai_score:late-1") is None)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — per-binding new-listing switch does not stop the AI follow-up
# ----------------------------------------------------------------------
def test_k_binding_notify_new_disabled() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id)
        send_fallback(conn)
        profile = avito_db.list_telegram_profiles(conn)[0]
        avito_db.set_search_telegram_bindings(
            conn,
            search_id,
            [
                {
                    "profile_id": profile["id"],
                    "notify_new_listings": False,
                    "notify_ai_analyzed": True,
                }
            ],
        )
        add_analysis(conn, profile_id, "late-1", 48, "insufficient_data")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("K: follow-up sent", len(client.calls) == 1, str(len(client.calls)))
        row = outbox_row(conn, "ai_score:late-1")
        check("K: event exists", row is not None)
        check("K: event sent", row is not None and row["status"] == "sent")
    finally:
        conn.close()


def main() -> int:
    test_a_fallback_without_score()
    test_b_late_score_followup()
    test_c_idempotent()
    test_d_no_analysis()
    test_e_score_already_sent()
    test_f_text()
    test_g_suppressed()
    test_h_notify_new_disabled()
    test_i_late_low_score()
    test_j_profile_min_score()
    test_k_binding_notify_new_disabled()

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
