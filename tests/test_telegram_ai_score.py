#!/usr/bin/env python3
"""Tests A–P for the AI score line in Telegram new-listing messages.

The AI score is shown only when a stored ``ai_analyses`` row already exists.
No extra AI request is made: the notifier only reads the saved score.  Held
events use the analysis that released them, and fallback events sent after the
hold timeout never show a score.

All tests use temporary databases and a fake HTTP client.  No real Telegram or
AI requests are made.
"""

from __future__ import annotations

import json
import re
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
AI_MARK = "🤖 AI:"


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


def setup(
    auto: bool = True,
    provider: bool = True,
    policy: str = "send",
    filter_enabled: bool = True,
):
    directory = temp_dir("tg_ai_score_")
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


def import_listing(conn, search_id, avito_id="score-1", reserved=False):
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


def payload_of(row):
    return json.loads(row["payload_json"])


def sent_text(client, index=0):
    return client.calls[index].get("text", "")


def base_payload(**overrides):
    payload = {
        "avito_id": "x-1",
        "title": "Router",
        "price": 100,
        "price_text": "100 ₽",
        "location": "Пермь",
        "url": "https://www.avito.ru/item/x-1",
        "search_names": ["S"],
    }
    payload.update(overrides)
    return payload


# ----------------------------------------------------------------------
# A — the AI line is present when a score is available
# ----------------------------------------------------------------------
def test_a_line_present() -> None:
    text = telegram_notifier.format_message(
        "new_listing", base_payload(ai_score=73)
    )
    check("A: AI line present", AI_MARK in text, text)
    check("A: AI line is separate", "\n🤖 AI: 73/100\n" in text, text)
    check("A: score and max", "73/100" in text, text)
    without = telegram_notifier.format_message("new_listing", base_payload())
    check(
        "A: rest of the message unchanged",
        text.replace("🤖 AI: 73/100\n", "") == without,
        text,
    )


# ----------------------------------------------------------------------
# B — the actual stored score is displayed
# ----------------------------------------------------------------------
def test_b_actual_score() -> None:
    for score in (0, 3, 42, 73, 100):
        text = telegram_notifier.format_message(
            "new_listing", base_payload(ai_score=score)
        )
        check(
            f"B: score {score}",
            f"🤖 AI: {score}/100" in text,
            text,
        )
    text = telegram_notifier.format_message(
        "new_listing", base_payload(ai_score="73")
    )
    check("B: numeric string accepted", "🤖 AI: 73/100" in text, text)


# ----------------------------------------------------------------------
# C — no AI line without a valid score
# ----------------------------------------------------------------------
def test_c_no_line() -> None:
    for value in (None, "", "abc", True, False, -1, 101):
        payload = base_payload()
        if value is not None:
            payload["ai_score"] = value
        text = telegram_notifier.format_message("new_listing", payload)
        check(f"C: no AI line for {value!r}", AI_MARK not in text, text)

    legacy = (
        "🆕 <b>Новое объявление</b>\n\n"
        "<b>Название:</b> Router\n"
        "<b>Цена:</b> 100 ₽\n"
        "<b>Местоположение:</b> Пермь\n"
        "<b>Найдено в поиске:</b> S\n\n"
        '<a href="https://www.avito.ru/item/x-1">Ссылка</a>'
    )
    check(
        "C: legacy format unchanged",
        telegram_notifier.format_message("new_listing", base_payload()) == legacy,
        telegram_notifier.format_message("new_listing", base_payload()),
    )


# ----------------------------------------------------------------------
# D — only new_listing gets the AI line
# ----------------------------------------------------------------------
def test_d_other_events() -> None:
    payload = base_payload(
        ai_score=73, old_price=100, new_price=90, change=10
    )
    for event_type in ("price_drop", "reservation", "search_error", "http_429"):
        text = telegram_notifier.format_message(event_type, payload)
        check(f"D: {event_type} has no AI line", AI_MARK not in text, text)


# ----------------------------------------------------------------------
# E — an existing analysis is included at enqueue time
# ----------------------------------------------------------------------
def test_e_enqueue_with_analysis() -> None:
    conn, profile_id, search_id = setup(auto=False)
    try:
        add_listing(conn, "pre-1")
        link_listing(conn, "pre-1", search_id)
        add_analysis(conn, profile_id, "pre-1", 80, "priority")
        telegram_notifier.enqueue_import_events(
            conn,
            {
                "id": "pre-1",
                "title": "Pre analysed",
                "price": 100,
                "link": "https://www.avito.ru/item/pre-1",
                "location": "Пермь",
            },
            existing=None,
            old_price=None,
            new_price=None,
            old_reserved=None,
            new_reserved=False,
            new_shipping=True,
            search_id=search_id,
            observed_at=avito_db.utcnow(),
        )
        row = outbox_row(conn, "pre-1")
        check("E: event created", row is not None)
        payload = payload_of(row)
        check("E: score stored", payload.get("ai_score") == 80, str(payload))
        check("E: text has AI line", "🤖 AI: 80/100" in payload["text"], payload["text"])
    finally:
        conn.close()


# ----------------------------------------------------------------------
# F — no analysis means no AI line
# ----------------------------------------------------------------------
def test_f_no_analysis() -> None:
    conn, _, search_id = setup(auto=False)
    try:
        import_listing(conn, search_id, "no-ai-1")
        row = outbox_row(conn, "no-ai-1")
        check("F: pending", row["status"] == "pending", str(dict(row)))
        check("F: no score in payload", "ai_score" not in payload_of(row))
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("F: one send", len(client.calls) == 1, str(len(client.calls)))
        check("F: no AI line", AI_MARK not in sent_text(client), sent_text(client))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — a held event uses the analysis that released it
# ----------------------------------------------------------------------
def test_g_held_release() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id, "held-1")
        check("G: held", outbox_row(conn, "held-1")["status"] == "held")
        add_analysis(conn, profile_id, "held-1", 80, "priority")
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("G: one send", len(client.calls) == 1, str(stats))
        check("G: sent", outbox_row(conn, "held-1")["status"] == "sent")
        check(
            "G: released score shown",
            "🤖 AI: 80/100" in sent_text(client),
            sent_text(client),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# H — fallback after the hold timeout never shows a score
# ----------------------------------------------------------------------
def test_h_fallback() -> None:
    conn, _, search_id = setup()
    try:
        import_listing(conn, search_id, "fallback-1")
        with conn:
            conn.execute(
                "UPDATE telegram_outbox SET next_attempt_at = ? "
                "WHERE event_key = 'new_listing:fallback-1'",
                ("2020-01-01T00:00:00+00:00",),
            )
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("H: one send", len(client.calls) == 1, str(stats))
        check("H: no AI line", AI_MARK not in sent_text(client), sent_text(client))
        payload = payload_of(outbox_row(conn, "fallback-1"))
        check("H: fallback marker", payload.get("ai_fallback") is True, str(payload))
        check("H: no score", "ai_score" not in payload, str(payload))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — the AI line is not duplicated on repeated processing
# ----------------------------------------------------------------------
def test_i_no_duplication() -> None:
    conn, profile_id, search_id = setup(auto=False)
    try:
        import_listing(conn, search_id, "dup-1")
        add_analysis(conn, profile_id, "dup-1", 65, "interesting")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("I: one send", len(client.calls) == 1, str(len(client.calls)))
        text = sent_text(client)
        check("I: one AI line", text.count(AI_MARK) == 1, text)
        before = len(client.calls)
        telegram_notifier.process_outbox(conn, http_client=client)
        check("I: no second send", len(client.calls) == before)
        # Re-formatting the same payload is idempotent.
        payload = payload_of(outbox_row(conn, "dup-1"))
        first = telegram_notifier.format_message("new_listing", payload)
        second = telegram_notifier.format_message("new_listing", payload)
        check("I: format idempotent", first == second, first)
        check("I: still one AI line", second.count(AI_MARK) == 1, second)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# J — a held event keeps the score it was released with
# ----------------------------------------------------------------------
def test_j_frozen_score() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id, "frozen-1")
        add_analysis(conn, profile_id, "frozen-1", 80, "priority")
        released = telegram_notifier.release_held_events(conn)
        check("J: released", released["released"] == 1, str(released))
        payload = payload_of(outbox_row(conn, "frozen-1"))
        check("J: frozen score", payload.get("ai_score") == 80, str(payload))
        # A later re-analysis must not rewrite the already released message.
        add_analysis(conn, profile_id, "frozen-1", 20, "uninteresting")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("J: one send", len(client.calls) == 1, str(len(client.calls)))
        check(
            "J: release score kept",
            "🤖 AI: 80/100" in sent_text(client),
            sent_text(client),
        )
        check(
            "J: new score not used",
            "🤖 AI: 20/100" not in sent_text(client),
            sent_text(client),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — an analysis that appears while pending is used at send time
# ----------------------------------------------------------------------
def test_k_pending_refresh() -> None:
    conn, profile_id, search_id = setup(auto=False)
    try:
        import_listing(conn, search_id, "late-1")
        check("K: pending", outbox_row(conn, "late-1")["status"] == "pending")
        add_analysis(conn, profile_id, "late-1", 65, "interesting")
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("K: one send", len(client.calls) == 1, str(len(client.calls)))
        check(
            "K: late score shown",
            "🤖 AI: 65/100" in sent_text(client),
            sent_text(client),
        )
        payload = payload_of(outbox_row(conn, "late-1"))
        check("K: score persisted", payload.get("ai_score") == 65, str(payload))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# L — existing AI filters keep working
# ----------------------------------------------------------------------
def test_l_filters_unchanged() -> None:
    conn, profile_id, search_id = setup()
    try:
        import_listing(conn, search_id, "low-1")
        add_analysis(conn, profile_id, "low-1", 3, "uninteresting")
        client = FakeClient()
        stats = telegram_notifier.process_outbox(conn, http_client=client)
        check("L: low score not sent", len(client.calls) == 0, str(stats))
        row = outbox_row(conn, "low-1")
        check("L: low score failed", row["status"] == "failed", str(dict(row)))
        check(
            "L: low score reason",
            row["last_error"] == "ai_filtered:ai_score_low",
            str(dict(row)),
        )
        stats = telegram_notifier.get_outbox_stats(conn)
        check("L: filtered counted", stats["filtered"] == 1, str(stats))
        check("L: failed excludes filtered", stats["failed"] == 0, str(stats))
        check(
            "L: last_error excludes filtered",
            stats["last_error"] is None,
            str(stats),
        )
        check(
            "L: last_filtered",
            stats["last_filtered"] == "ai_filtered:ai_score_low",
            str(stats),
        )

        import_listing(conn, search_id, "high-1")
        add_analysis(conn, profile_id, "high-1", 80, "priority")
        telegram_notifier.process_outbox(conn, http_client=client)
        check("L: high score sent", len(client.calls) == 1, str(len(client.calls)))
        check(
            "L: high score AI line",
            "🤖 AI: 80/100" in sent_text(client),
            sent_text(client),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# M — HTML escaping and Telegram length limit
# ----------------------------------------------------------------------
def test_m_escaping_and_length() -> None:
    text = telegram_notifier.format_message(
        "new_listing",
        base_payload(title="<script>alert(1)</script>", ai_score=42),
    )
    check("M: script tag escaped", "<script>" not in text, text)
    check("M: escaped text present", "&lt;script&gt;" in text, text)
    check("M: AI line survives escaping", "🤖 AI: 42/100" in text, text)

    long_text = telegram_notifier.format_message(
        "new_listing", base_payload(title="X" * 3000, ai_score=42)
    )
    check(
        "M: 3000-char title within limit",
        len(long_text) <= 4096,
        str(len(long_text)),
    )
    check("M: AI line kept for 3000 chars", "🤖 AI: 42/100" in long_text)

    huge_text = telegram_notifier.format_message(
        "new_listing", base_payload(title="X" * 5000, ai_score=42)
    )
    check("M: huge title within limit", len(huge_text) <= 4096, str(len(huge_text)))
    opens = re.findall(r"<([a-zA-Z][a-zA-Z0-9]*)[^>]*>", huge_text)
    closes = re.findall(r"</([a-zA-Z][a-zA-Z0-9]*)>", huge_text)
    check("M: tags balanced", sorted(opens) == sorted(closes), f"{opens} / {closes}")

    balanced = telegram_notifier._limit_message(
        "<b>" + "Y" * 5000 + "</b>"
    )
    check("M: helper within limit", len(balanced) <= 4096, str(len(balanced)))
    check("M: helper closes tag", balanced.endswith("</b>"), balanced[-20:])


# ----------------------------------------------------------------------
# N — a pre-existing text field does not duplicate the AI line
# ----------------------------------------------------------------------
def test_n_existing_text() -> None:
    payload = base_payload(ai_score=73)
    payload["text"] = telegram_notifier.format_message("new_listing", payload)
    text = telegram_notifier.format_message("new_listing", payload)
    check("N: one AI line", text.count(AI_MARK) == 1, text)
    check("N: same text", text == payload["text"], text)


# ----------------------------------------------------------------------
# O — the score is read from the database, not from an AI request
# ----------------------------------------------------------------------
def test_o_no_ai_request() -> None:
    conn, profile_id, search_id = setup(auto=False)
    try:
        import_listing(conn, search_id, "read-1")
        add_analysis(conn, profile_id, "read-1", 55, "questionable")
        # The notifier reads the score from the stored row; no provider call is
        # made and no extra AI request is needed to build the message.
        score = telegram_notifier._stored_ai_score(conn, "read-1")
        check("O: stored score read", score == 55, str(score))
        check(
            "O: missing score is None",
            telegram_notifier._stored_ai_score(conn, "missing") is None,
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# P — enriching search names keeps exactly one AI line
# ----------------------------------------------------------------------
def test_p_enrichment() -> None:
    conn, profile_id, search_id = setup(auto=False)
    try:
        second = avito_db.create_search(
            conn, "S2", "https://example.test/2", 60
        )
        import_listing(conn, search_id, "enrich-1")
        add_analysis(conn, profile_id, "enrich-1", 65, "interesting")
        import_listing(conn, second, "enrich-1")
        payload = payload_of(outbox_row(conn, "enrich-1"))
        check(
            "P: search names merged",
            payload.get("search_names") == ["S", "S2"],
            str(payload.get("search_names")),
        )
        check("P: score added", payload.get("ai_score") == 65, str(payload))
        check(
            "P: one AI line after merge",
            payload["text"].count(AI_MARK) == 1,
            payload["text"],
        )
        # A repeated import must not add a second line.
        import_listing(conn, second, "enrich-1")
        payload = payload_of(outbox_row(conn, "enrich-1"))
        check(
            "P: still one AI line",
            payload["text"].count(AI_MARK) == 1,
            payload["text"],
        )
        client = FakeClient()
        telegram_notifier.process_outbox(conn, http_client=client)
        check("P: one send", len(client.calls) == 1, str(len(client.calls)))
        check(
            "P: sent with one AI line",
            sent_text(client).count(AI_MARK) == 1,
            sent_text(client),
        )
    finally:
        conn.close()


def main() -> int:
    test_a_line_present()
    test_b_actual_score()
    test_c_no_line()
    test_d_other_events()
    test_e_enqueue_with_analysis()
    test_f_no_analysis()
    test_g_held_release()
    test_h_fallback()
    test_i_no_duplication()
    test_j_frozen_score()
    test_k_pending_refresh()
    test_l_filters_unchanged()
    test_m_escaping_and_length()
    test_n_existing_text()
    test_o_no_ai_request()
    test_p_enrichment()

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
