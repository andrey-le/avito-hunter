#!/usr/bin/env python3
"""Tests A-T for Telegram transactional outbox and delivery."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_telegram.db"
FIXTURE = Path(__file__).parent / "fixtures" / "listings_40.json"
TOKEN = "secret-token-telegram-test"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class FakeResponse:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class FakeClient:
    def __init__(self, responses=None, exc=None):
        self.responses = list(responses or [])
        self.exc = exc
        self.calls: list[tuple[str, str, dict | None]] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(("post", url, json))
        if self.exc:
            raise self.exc
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(200, {"ok": True, "result": {"message_id": 1}})

    def get(self, url, timeout=None):
        self.calls.append(("get", url, None))
        if self.exc:
            raise self.exc
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(
            200,
            {"ok": True, "result": {"first_name": "Test", "username": "test_bot"}},
        )


def fresh_db() -> tuple[int, int]:
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    first = avito_db.create_search(conn, "first", "https://example.test/1", 60)
    second = avito_db.create_search(conn, "second", "https://example.test/2", 60)
    conn.close()
    return first, second


def enable(conn, **toggles):
    values = {
        "enabled": True,
        "notify_new": False,
        "notify_price_drop": False,
        "notify_reserved": False,
        "notify_errors": False,
        "notify_429": False,
    }
    values.update(toggles)
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token=TOKEN,
        **values,
    )


def load_announcement() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["announcements"][0]


def import_one(conn, search_id: int, announcement: dict) -> dict:
    started_at = avito_db.utcnow()
    scan_id = avito_db.start_scan(conn, started_at=started_at, search_id=search_id)
    stats = avito_db.import_announcements(
        conn, [announcement], scan_id, search_id=search_id
    )
    finished_at = avito_db.utcnow()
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
        finished_at=finished_at,
    )
    avito_db.update_search_run(
        conn,
        search_id,
        status="success",
        error=None,
        started_at=started_at,
        finished_at=finished_at,
    )
    return stats


def outbox(conn, event_type=None):
    if event_type:
        return conn.execute(
            "SELECT * FROM telegram_outbox WHERE event_type = ? ORDER BY id",
            (event_type,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM telegram_outbox ORDER BY id"
    ).fetchall()


def main() -> int:
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    announcement = load_announcement()

    # A — new listing creates one notification.
    import_one(conn, first, announcement)
    rows = outbox(conn, "new_listing")
    check("A: one new_listing event", len(rows) == 1, str(len(rows)))
    fake = FakeClient(
        [FakeResponse(200, {"ok": True, "result": {"message_id": 42}})]
    )
    stats = telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    check("A: sent", stats["sent"] == 1, str(stats))
    check("A: status sent", row["status"] == "sent")
    check("A: message_id saved", row["telegram_message_id"] == "42")

    # B — repeated import does not duplicate.
    import_one(conn, first, announcement)
    check("B: still one event", len(outbox(conn, "new_listing")) == 1)

    # C — second search does not duplicate.
    import_one(conn, second, announcement)
    check("C: still one event", len(outbox(conn, "new_listing")) == 1)

    # N — sent event is not sent again.
    before_calls = len(fake.calls)
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("N: no duplicate send", len(fake.calls) == before_calls)

    # D — price drop.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_price_drop=True)
    item = load_announcement()
    item["price"] = 1000
    import_one(conn, first, item)
    item2 = dict(item)
    item2["price"] = 900
    import_one(conn, first, item2)
    check("D: price_drop event", len(outbox(conn, "price_drop")) == 1)

    # E — price increase does not notify.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_price_drop=True)
    item = load_announcement()
    item["price"] = 1000
    import_one(conn, first, item)
    item2 = dict(item)
    item2["price"] = 1100
    import_one(conn, first, item2)
    check("E: no price_drop on increase", len(outbox(conn, "price_drop")) == 0)

    # F/G — reservation false -> true, then repeat.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_reserved=True)
    item = load_announcement()
    item["reserved"] = False
    import_one(conn, first, item)
    item2 = dict(item)
    item2["reserved"] = True
    import_one(conn, first, item2)
    check("F: reservation event", len(outbox(conn, "reservation")) == 1)
    import_one(conn, first, item2)
    check("G: no duplicate reservation", len(outbox(conn, "reservation")) == 1)

    # H — HTTP 429 deduplication by search/hour.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_429=True)
    search = avito_db.get_search(conn, first)
    with conn:
        telegram_notifier.enqueue_http_429(
            conn, search, "HTTP 429", "2026-12-02T10:00:00+00:00"
        )
        telegram_notifier.enqueue_http_429(
            conn, search, "HTTP 429", "2026-12-02T10:30:00+00:00"
        )
    check("H: one 429 event", len(outbox(conn, "http_429")) == 1)

    # I — search error.
    enable(conn, notify_errors=True)
    with conn:
        telegram_notifier.enqueue_search_error(
            conn, search, "collector failed", 7, "2026-12-02T10:00:00+00:00"
        )
    check("I: search_error event", len(outbox(conn, "search_error")) == 1)

    # J — disabled notifications create nothing.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, enabled=False, notify_new=True)
    import_one(conn, first, load_announcement())
    check("J: disabled creates nothing", len(outbox(conn)) == 0)

    # K — Telegram unavailable does not break import.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    import_one(conn, first, load_announcement())
    fake = FakeClient(exc=httpx.ConnectError("telegram down"))
    stats = telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    payload = json.loads(row["payload_json"])
    check(
        "K: import listing exists",
        avito_db.get_listing(conn, payload["avito_id"]) is not None,
    )
    check("K: outbox kept", row["status"] == "pending")
    check("K: attempt recorded", row["attempts"] == 1)

    # L — send error keeps outbox.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    import_one(conn, first, load_announcement())
    fake = FakeClient(
        [FakeResponse(500, {"ok": False, "description": "server error"})]
    )
    telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    check("L: outbox kept after 500", row["status"] == "pending")
    check("L: next_attempt_at set", row["next_attempt_at"] is not None)

    # M — success saves message_id.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    import_one(conn, first, load_announcement())
    fake = FakeClient(
        [FakeResponse(200, {"ok": True, "result": {"message_id": 99}})]
    )
    telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    check("M: message_id saved", row["telegram_message_id"] == "99")

    # O — Telegram 429 retry_after.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    import_one(conn, first, load_announcement())
    fake = FakeClient(
        [
            FakeResponse(
                429,
                {
                    "ok": False,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 30},
                },
            )
        ]
    )
    telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    check("O: 429 stays pending", row["status"] == "pending")
    check("O: retry_after applied", row["next_attempt_at"] is not None)

    # P — invalid token becomes failed and is not retried.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    enable(conn, notify_new=True)
    import_one(conn, first, load_announcement())
    fake = FakeClient(
        [FakeResponse(401, {"ok": False, "description": "Unauthorized"})]
    )
    telegram_notifier.process_outbox(conn, http_client=fake)
    row = outbox(conn, "new_listing")[0]
    check("P: invalid token failed", row["status"] == "failed")
    calls = len(fake.calls)
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("P: no infinite retry", len(fake.calls) == calls)

    # Q — recover sending after crash.
    conn.close()
    first, second = fresh_db()
    conn = avito_db.connect(DB_PATH)
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(
        timespec="seconds"
    )
    with conn:
        conn.execute(
            """
            INSERT INTO telegram_outbox(
                event_type, event_key, payload_json, status, attempts,
                created_at, next_attempt_at
            ) VALUES('new_listing', 'stuck:1', '{}', 'sending', 1, ?, ?)
            """,
            (old, old),
        )
    recovered = telegram_notifier.recover_stuck_sending(conn)
    row = conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = 'stuck:1'"
    ).fetchone()
    check("Q: sending recovered", recovered == 1 and row["status"] == "pending")

    # R — token not in API/logs.
    enable(conn, notify_new=True)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.get("/api/settings/telegram")
    check("R: token not in settings API", TOKEN not in response.text)
    status_response = client.get("/api/telegram/status")
    check("R: token not in status API", TOKEN not in status_response.text)
    blob = conn.execute(
        "SELECT value FROM telegram_secrets WHERE key = 'bot_token'"
    ).fetchone()["value"]
    check("R: token not plaintext in DB", TOKEN.encode() not in blob)
    for log_path in (ROOT / "scheduler.log", ROOT / "scheduler_collector.log"):
        if log_path.exists():
            check(
                f"R: token not in {log_path.name}",
                TOKEN not in log_path.read_text(encoding="utf-8", errors="replace"),
            )

    # S — settings persist after restart.
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    settings2 = client2.get("/api/settings/telegram").json()
    check("S: settings persist", settings2["enabled"] is True and settings2["notify_new"] is True)

    # T — retry failed.
    profile = avito_db.list_telegram_profiles(conn)[0]
    with conn:
        conn.execute(
            """
            INSERT INTO telegram_outbox(
                event_type, event_key, payload_json, status, attempts,
                created_at, next_attempt_at, last_error, profile_id
            ) VALUES('new_listing', 'failed:1', '{}', 'failed', 5, ?, ?, 'bad', ?)
            """,
            (avito_db.utcnow(), avito_db.utcnow(), profile["id"]),
        )
    failed_id = conn.execute(
        "SELECT id FROM telegram_outbox WHERE event_key = 'failed:1'"
    ).fetchone()["id"]
    check("T: retry failed", telegram_notifier.retry_outbox(conn, failed_id))
    check(
        "T: retry pending",
        conn.execute(
            "SELECT status FROM telegram_outbox WHERE id = ?", (failed_id,)
        ).fetchone()["status"]
        == "pending",
    )

    # Extra: getMe and test message with mock HTTP.
    fake = FakeClient(
        [
            FakeResponse(
                200,
                {
                    "ok": True,
                    "result": {
                        "id": 123,
                        "first_name": "Bot",
                        "username": "bot",
                    },
                },
            )
        ]
    )
    me = telegram_notifier.check_connection(TOKEN, http_client=fake)
    check(
        "Extra: getMe ok",
        me["ok"] and me["username"] == "bot" and me["bot_id"] == 123,
        str(me),
    )
    fake = FakeClient(
        [FakeResponse(200, {"ok": True, "result": {"message_id": 7}})]
    )
    test_result = telegram_notifier.send_test_message(
        TOKEN, "12345", http_client=fake
    )
    check("Extra: test message ok", test_result["ok"] and test_result["message_id"] == "7")

    conn.close()
    if DB_PATH.exists():
        DB_PATH.unlink()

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
