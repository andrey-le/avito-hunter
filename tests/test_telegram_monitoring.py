#!/usr/bin/env python3
"""Tests for TG-MULTI-3 Telegram delivery monitoring and retry."""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import uvicorn
from fastapi.testclient import TestClient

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
import web_app  # noqa: E402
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


def setup():
    directory = temp_dir("tg_monitor_")
    db_path = directory / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    avito_db.set_telegram_settings(
        conn,
        bot_name="@Bot",
        chat_id="111",
        bot_token="111:token",
        enabled=True,
        notify_new=True,
    )
    first = avito_db.list_telegram_profiles(conn)[0]
    second = avito_db.create_telegram_profile(
        conn, "Роутеры", "222", "222:token"
    )
    search_id = avito_db.create_search(
        conn, "S", "https://example.test/1", 60
    )
    avito_db.set_search_telegram_bindings(
        conn,
        search_id,
        [{"profile_id": first["id"]}, {"profile_id": second["id"]}],
    )
    return conn, db_path, first, second, search_id


def add_outbox(
    conn,
    profile_id,
    event_key,
    status="pending",
    last_error=None,
    event_type="new_listing",
    search_id=1,
    search_name="S",
    created_at=None,
    sent_at=None,
    attempts=0,
):
    now = created_at or avito_db.utcnow()
    payload = {
        "avito_id": event_key.split(":")[-1],
        "title": "Item",
        "search_id": search_id,
        "search_name": search_name,
        "text": "text",
    }
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO telegram_outbox(
                event_type, event_key, payload_json, status, attempts,
                created_at, next_attempt_at, sent_at, last_error, profile_id
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_type,
                event_key,
                json.dumps(payload, ensure_ascii=False),
                status,
                attempts,
                now,
                now,
                sent_at,
                last_error,
                profile_id,
            ),
        )
    return int(cursor.lastrowid)


def add_history(
    conn,
    outbox_id,
    profile_id,
    status="failed",
    http_status=500,
    error="boom",
    error_type="api",
    route="direct",
    elapsed_ms=10,
    attempt=1,
    response_json=None,
    attempted_at=None,
):
    with conn:
        conn.execute(
            """
            INSERT INTO telegram_delivery_history(
                outbox_id, profile_id, attempted_at, status, http_status,
                error, response_json, error_type, route, elapsed_ms, attempt
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                outbox_id,
                profile_id,
                attempted_at or avito_db.utcnow(),
                status,
                http_status,
                error,
                response_json,
                error_type,
                route,
                elapsed_ms,
                attempt,
            ),
        )


def test_g_parallel_retry() -> None:
    conn, db_path, first, second, search_id = setup()
    row = add_outbox(
        conn, first["id"], "new_listing:parallel", "failed", "timeout"
    )
    add_history(
        conn,
        row,
        first["id"],
        "failed",
        None,
        "timeout",
        "timeout",
        "direct",
        10,
        1,
    )
    conn.close()

    app = web_app.create_app(db_path, start_scheduler=False, auth_required=False)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=8792, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)

    def call_retry(_index: int) -> int:
        with httpx.Client(timeout=10) as client:
            return client.post(
                f"http://127.0.0.1:8792/api/telegram/outbox/{row}/retry"
            ).status_code

    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            codes = list(pool.map(call_retry, range(5)))
        check(
            "G: one parallel retry accepted",
            codes.count(200) == 1,
            str(codes),
        )
        check(
            "G: other parallel retries conflict",
            all(code in (200, 409) for code in codes),
            str(codes),
        )
        conn = avito_db.connect(db_path)
        try:
            current = conn.execute(
                "SELECT status, attempts FROM telegram_outbox WHERE id = ?",
                (row,),
            ).fetchone()
            check(
                "G: row pending once",
                current["status"] == "pending" and current["attempts"] == 0,
                str(dict(current)),
            )
            fake = FakeClient()
            stats = telegram_notifier.process_outbox(conn, http_client=fake)
            check("G: retry sent", stats["sent"] == 1, str(stats))
            sent = conn.execute(
                "SELECT status FROM telegram_outbox WHERE id = ?", (row,)
            ).fetchone()
            check("G: final status sent", sent["status"] == "sent", str(dict(sent)))
            attempts = telegram_notifier.list_outbox_attempts(conn, row)
            check(
                "G: both attempts in history",
                len(attempts) == 2
                and [item["status"] for item in attempts]
                == ["failed", "sent"],
                str(attempts),
            )
            profile_stats = telegram_notifier.get_profile_stats(
                conn, first["id"]
            )
            check(
                "G: stats count once",
                profile_stats["counts"]["sent"] == 1
                and profile_stats["counts"]["failed"] == 0,
                str(profile_stats),
            )
            with httpx.Client(timeout=10) as client:
                again = client.post(
                    f"http://127.0.0.1:8792/api/telegram/outbox/{row}/retry"
                )
            check(
                "G: sent retry rejected",
                again.status_code == 409,
                str(again.status_code),
            )
        finally:
            conn.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def main() -> int:
    conn, db_path, first, second, search_id = setup()

    # A — per-profile counters and state.
    sent_at = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat(timespec="seconds")
    sent_a = add_outbox(
        conn, first["id"], "new_listing:a-sent", "sent", sent_at=sent_at
    )
    add_history(conn, sent_a, first["id"], "sent", 200, None, None, "direct", 5, 1)
    add_outbox(conn, first["id"], "new_listing:a-pending", "pending")
    failed_a = add_outbox(
        conn, first["id"], "new_listing:a-failed", "failed", "network: boom"
    )
    add_history(
        conn,
        failed_a,
        first["id"],
        "failed",
        None,
        "network: boom",
        "network",
        "direct",
        10,
        1,
    )
    filtered_a = add_outbox(
        conn,
        first["id"],
        "new_listing:a-filtered",
        "failed",
        "ai_filtered:ai_score",
    )
    add_outbox(conn, second["id"], "new_listing:b-sent", "sent", sent_at=avito_db.utcnow())
    with conn:
        conn.execute(
            "INSERT INTO telegram_suppressed_events("
            "event_key, profile_id, event_type, avito_id, reason, created_at"
            ") VALUES('new_listing:a-suppressed', ?, 'new_listing', 'a', "
            "'ai_score', ?)",
            (first["id"], avito_db.utcnow()),
        )
    stats_a = telegram_notifier.get_profile_stats(conn, first["id"])
    stats_b = telegram_notifier.get_profile_stats(conn, second["id"])
    check(
        "A: A counters",
        stats_a["counts"]["sent"] == 1
        and stats_a["counts"]["pending"] == 1
        and stats_a["counts"]["failed"] == 1
        and stats_a["counts"]["filtered"] == 1,
        str(stats_a),
    )
    check("A: A suppressed", stats_a["suppressed"] == 1, str(stats_a))
    check(
        "A: B counters",
        stats_b["counts"]["sent"] == 1 and stats_b["counts"]["failed"] == 0,
        str(stats_b),
    )
    add_outbox(conn, second["id"], "new_listing:b-pending", "pending")
    check(
        "A: pending state",
        telegram_notifier.get_profile_stats(conn, second["id"])["state"]
        == "pending",
    )
    check(
        "A: filtered is not failed",
        stats_a["counts"]["failed"] == 1,
        str(stats_a),
    )
    check(
        "A: last error diagnostics",
        stats_a["last_error"] == "network: boom"
        and stats_a["last_error_type"] == "network"
        and stats_a["last_route"] == "direct",
        str(stats_a),
    )

    # B — states.
    avito_db.update_telegram_profile(conn, second["id"], enabled=False)
    check(
        "B: disabled state",
        telegram_notifier.get_profile_stats(conn, second["id"])["state"]
        == "disabled",
    )
    avito_db.update_telegram_profile(conn, second["id"], enabled=True)
    unconfigured = avito_db.create_telegram_profile(conn, "Empty", "", None)
    check(
        "B: unconfigured state",
        telegram_notifier.get_profile_stats(conn, unconfigured["id"])["state"]
        == "unconfigured",
    )
    check(
        "B: error state",
        stats_a["state"] == "error",
        str(stats_a),
    )

    # C — history filters and diagnostics.
    add_outbox(
        conn,
        second["id"],
        "price_drop:b-1",
        "failed",
        "timeout",
        event_type="price_drop",
        search_id=2,
        search_name="S2",
    )
    by_profile = telegram_notifier.list_outbox(conn, profile_id=first["id"])
    check(
        "C: profile filter",
        all(item["profile_id"] == first["id"] for item in by_profile["items"]),
        str(by_profile["total"]),
    )
    by_search = telegram_notifier.list_outbox(conn, search_id=2)
    check(
        "C: search filter",
        by_search["total"] == 1
        and by_search["items"][0]["search_name"] == "S2",
        str(by_search),
    )
    failed_only = telegram_notifier.list_outbox(conn, status="failed")
    check(
        "C: failed excludes filtered",
        all(not item["filtered"] for item in failed_only["items"]),
        str(failed_only["total"]),
    )
    filtered_only = telegram_notifier.list_outbox(conn, status="filtered")
    check(
        "C: filtered filter",
        filtered_only["total"] == 1
        and filtered_only["items"][0]["id"] == filtered_a,
        str(filtered_only),
    )
    by_event = telegram_notifier.list_outbox(conn, event_type="price_drop")
    check("C: event filter", by_event["total"] == 1, str(by_event))
    item = telegram_notifier.list_outbox(conn, profile_id=first["id"])["items"]
    failed_item = next(item for item in item if item["id"] == failed_a)
    check(
        "C: last attempt diagnostics",
        failed_item["last_attempt"]["error_type"] == "network"
        and failed_item["last_attempt"]["route"] == "direct",
        str(failed_item["last_attempt"]),
    )
    attempts = telegram_notifier.list_outbox_attempts(conn, failed_a)
    check("C: attempts list", len(attempts) == 1, str(attempts))

    # D — retry safety.
    retry_row = add_outbox(
        conn, first["id"], "new_listing:retry", "failed", "timeout"
    )
    add_history(
        conn,
        retry_row,
        first["id"],
        "failed",
        None,
        "timeout",
        "timeout",
        "direct",
        10,
        1,
    )
    result = telegram_notifier.retry_outbox_detailed(conn, retry_row)
    check("D: retry queued", result["ok"], str(result))
    check(
        "D: retry pending",
        conn.execute(
            "SELECT status, attempts FROM telegram_outbox WHERE id = ?",
            (retry_row,),
        ).fetchone()["status"]
        == "pending",
    )
    check(
        "D: retry resets attempts",
        conn.execute(
            "SELECT attempts FROM telegram_outbox WHERE id = ?", (retry_row,)
        ).fetchone()["attempts"]
        == 0,
    )
    check(
        "D: retry history kept",
        len(telegram_notifier.list_outbox_attempts(conn, retry_row)) == 1,
    )
    check(
        "D: double retry blocked",
        telegram_notifier.retry_outbox_detailed(conn, retry_row)["reason"]
        == "already_queued",
    )
    check(
        "D: sent retry blocked",
        telegram_notifier.retry_outbox_detailed(conn, sent_a)["reason"]
        == "already_sent",
    )
    check(
        "D: filtered retry blocked",
        telegram_notifier.retry_outbox_detailed(conn, filtered_a)["reason"]
        == "filtered",
    )
    avito_db.update_telegram_profile(conn, second["id"], enabled=False)
    disabled_row = add_outbox(
        conn, second["id"], "new_listing:disabled", "failed", "timeout"
    )
    check(
        "D: disabled profile blocked",
        telegram_notifier.retry_outbox_detailed(conn, disabled_row)["reason"]
        == "profile_disabled",
    )
    avito_db.update_telegram_profile(conn, second["id"], enabled=True)
    permanent_row = add_outbox(
        conn, first["id"], "new_listing:permanent", "failed", "Unauthorized"
    )
    add_history(
        conn,
        permanent_row,
        first["id"],
        "failed",
        401,
        "Unauthorized",
        "token",
        "direct",
        10,
        1,
    )
    permanent = telegram_notifier.retry_outbox_detailed(conn, permanent_row)
    check(
        "D: permanent blocked",
        permanent["reason"] == "permanent" and "Bot Token" in permanent["message"],
        str(permanent),
    )
    rate_row = add_outbox(
        conn, first["id"], "new_listing:rate", "failed", "Too Many Requests"
    )
    add_history(
        conn,
        rate_row,
        first["id"],
        "failed",
        429,
        "Too Many Requests",
        "rate_limit",
        "direct",
        10,
        1,
        response_json=json.dumps({"parameters": {"retry_after": 60}}),
    )
    rate = telegram_notifier.retry_outbox_detailed(conn, rate_row)
    check("D: 429 retry queued", rate["ok"], str(rate))
    next_at = datetime.fromisoformat(rate["next_attempt_at"])
    check(
        "D: retry_after respected",
        next_at > datetime.now(timezone.utc) + timedelta(seconds=30),
        str(next_at),
    )

    # E — API.
    client = TestClient(web_app.create_app(db_path, start_scheduler=False, auth_required=False))
    profiles = client.get("/api/telegram/profiles").json()
    check(
        "E: profiles stats",
        len(profiles) >= 2 and "counts" in profiles[0] and "state" in profiles[0],
        str(profiles[:1]),
    )
    check(
        "E: profiles hide chat id and token",
        all(
            "chat_id" not in item
            and "token" not in item
            and "bot_token" not in item
            for item in profiles
        ),
        str(profiles[:1]),
    )
    history = client.get(
        f"/api/telegram/history?profile_id={first['id']}&status=failed"
    ).json()
    check(
        "E: history API filter",
        all(item["profile_id"] == first["id"] for item in history["items"]),
        str(history["total"]),
    )
    check(
        "E: history hides chat id",
        all(
            "profile_chat_id" not in item and "chat_id" not in item
            for item in history["items"]
        ),
        str(history["items"][:1]),
    )
    attempts_api = client.get(
        f"/api/telegram/outbox/{failed_a}/history"
    ).json()
    check("E: attempts API", len(attempts_api) == 1, str(attempts_api))
    check(
        "E: attempts hide chat id",
        all("chat_id" not in item for item in attempts_api),
        str(attempts_api),
    )
    retry_api = client.post(f"/api/telegram/outbox/{retry_row}/retry")
    check("E: retry API conflict", retry_api.status_code == 409, str(retry_api.status_code))
    stats_api = client.get(
        f"/api/telegram/profiles/{first['id']}/stats"
    ).json()
    check("E: stats API", stats_api["profile_id"] == first["id"], str(stats_api))

    # F — one profile failure does not stop another.
    conn2, db_path2, a, b, search2 = setup()
    add_outbox(conn2, a["id"], "new_listing:a-fail", "failed", "network")
    add_outbox(conn2, b["id"], "new_listing:b-ok", "pending")
    fake = FakeClient()
    stats = telegram_notifier.process_outbox(conn2, http_client=fake)
    check("F: B sent despite A failed", stats["sent"] == 1, str(stats))
    check("F: one call", len(fake.calls) == 1, str(fake.calls))
    conn2.close()

    test_g_parallel_retry()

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
