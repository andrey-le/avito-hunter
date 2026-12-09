#!/usr/bin/env python3
"""Tests A-O for Telegram new-listing filters.

The delivery filter suppresses a new listing when Avito Delivery is known to be
unavailable (``shipping_available = false``).  Unknown delivery is not treated
as "no delivery".

The tests use a temporary SQLite database and a fake HTTP client.  They never
send real Telegram messages and never call Avito.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import maintenance  # noqa: E402
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_telegram_filters.db"
BACKUPS_DIR = TESTS_DIR / "_test_telegram_filters_backups"
TOKEN = "secret-token-filter-test"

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
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls: list[tuple[str, str, dict | None]] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(("post", url, json))
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(200, {"ok": True, "result": {"message_id": 1}})

    def get(self, url, timeout=None):
        self.calls.append(("get", url, None))
        return FakeResponse(200, {"ok": True, "result": {}})


def remove_db(path: Path) -> None:
    for item in (
        path,
        path.with_name(path.name + "-wal"),
        path.with_name(path.name + "-shm"),
        path.with_suffix(".lock"),
    ):
        item.unlink(missing_ok=True)


def fresh_db() -> tuple[object, int]:
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "filter test", "https://example.test/1", 60
    )
    return conn, search_id


def configure(conn, **toggles) -> None:
    values = {
        "enabled": True,
        "notify_new": True,
        "notify_price_drop": False,
        "notify_reserved": False,
        "notify_errors": False,
        "notify_429": False,
        "exclude_reserved": False,
        "exclude_delivery": False,
    }
    values.update(toggles)
    avito_db.set_telegram_settings(
        conn,
        bot_name="@TestBot",
        chat_id="12345",
        bot_token=TOKEN,
        **values,
    )


def import_one(
    conn,
    search_id: int,
    avito_id: str,
    reserved,
    delivery,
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


def outbox(conn, event_type: str | None = None):
    if event_type:
        return conn.execute(
            "SELECT * FROM telegram_outbox WHERE event_type = ? ORDER BY id",
            (event_type,),
        ).fetchall()
    return conn.execute("SELECT * FROM telegram_outbox ORDER BY id").fetchall()


def suppressed(conn):
    return conn.execute(
        "SELECT * FROM telegram_suppressed_events ORDER BY event_key"
    ).fetchall()


def main() -> int:
    # A — both filters off keeps the old behaviour.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=False, exclude_delivery=False)
    import_one(conn, search_id, "a-reserved", True, True)
    import_one(conn, search_id, "a-plain", False, False)
    import_one(conn, search_id, "a-unknown", None, None)
    check("A: reserved still notified", len(outbox(conn, "new_listing")) == 3)
    check("A: nothing suppressed", len(suppressed(conn)) == 0)
    conn.close()

    # B — only the reservation filter.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=False)
    import_one(conn, search_id, "b-reserved", True, False)
    import_one(conn, search_id, "b-plain", False, True)
    import_one(conn, search_id, "b-unknown", None, True)
    import_one(conn, search_id, "b-reserved-unknown-delivery", True, None)
    keys = {row["event_key"] for row in outbox(conn, "new_listing")}
    check("B: reserved suppressed", "new_listing:b-reserved" not in keys)
    check("B: reserved+unknown delivery suppressed", "new_listing:b-reserved-unknown-delivery" not in keys)
    check("B: unreserved notified", "new_listing:b-plain" in keys)
    check("B: unknown reservation notified", "new_listing:b-unknown" in keys)
    check("B: two suppressed rows", len(suppressed(conn)) == 2, str(len(suppressed(conn))))
    check(
        "B: suppressed reason reserved",
        {row["reason"] for row in suppressed(conn)} == {"global_reserved"},
    )
    conn.close()

    # C — only the delivery filter: suppress when delivery is known to be absent.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=False, exclude_delivery=True)
    import_one(conn, search_id, "c-delivery", False, True)
    import_one(conn, search_id, "c-no-delivery", False, False)
    import_one(conn, search_id, "c-unknown-delivery", False, None)
    import_one(conn, search_id, "c-unknown-reservation", None, True)
    import_one(conn, search_id, "c-unknown-reservation-no-delivery", None, False)
    keys = {row["event_key"] for row in outbox(conn, "new_listing")}
    check("C: delivery available notified", "new_listing:c-delivery" in keys)
    check("C: no delivery suppressed", "new_listing:c-no-delivery" not in keys)
    check(
        "C: unknown reservation + no delivery suppressed",
        "new_listing:c-unknown-reservation-no-delivery" not in keys,
    )
    check(
        "C: unknown delivery notified",
        "new_listing:c-unknown-delivery" in keys,
    )
    check(
        "C: unknown reservation + delivery notified",
        "new_listing:c-unknown-reservation" in keys,
    )
    check(
        "C: suppressed reason delivery",
        {row["reason"] for row in suppressed(conn)} == {"global_delivery"},
    )
    conn.close()

    # D — both filters: either condition suppresses.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "d-reserved", True, False)
    import_one(conn, search_id, "d-delivery", False, True)
    import_one(conn, search_id, "d-both", True, True)
    import_one(conn, search_id, "d-plain", False, False)
    import_one(conn, search_id, "d-unknown", None, None)
    keys = {row["event_key"] for row in outbox(conn, "new_listing")}
    check("D: reserved suppressed", "new_listing:d-reserved" not in keys)
    check("D: delivery available notified", "new_listing:d-delivery" in keys)
    check("D: both suppressed", "new_listing:d-both" not in keys)
    check("D: no delivery suppressed", "new_listing:d-plain" not in keys)
    check("D: unknown notified", "new_listing:d-unknown" in keys)
    check(
        "D: both reason recorded",
        any(
            row["reason"] == "global_reserved,global_delivery"
            for row in suppressed(conn)
        ),
    )
    conn.close()

    # E — filtered listings stay in SQLite and in the Web UI.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "e-reserved", True, True)
    check("E: listing saved", avito_db.get_listing(conn, "e-reserved") is not None)
    listing = avito_db.list_listings(conn, page_size=10)["items"][0]
    check("E: listing visible in list", listing["avito_id"] == "e-reserved")
    check("E: status is red", listing["status"]["color"] == "red")
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    api_items = client.get("/api/listings", params={"page_size": 10}).json()["items"]
    check("E: listing visible in API", api_items[0]["avito_id"] == "e-reserved")
    check("E: API status is red", api_items[0]["status"]["color"] == "red")
    conn.close()

    # F — suppressed events never enter the pending outbox.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "f-reserved", True, True)
    stats = telegram_notifier.get_outbox_stats(conn)
    check("F: pending is zero", stats["pending"] == 0, str(stats))
    check("F: outbox total is zero", stats["total"] == 0, str(stats))
    check("F: suppressed counted", stats["suppressed"] == 1, str(stats))
    pending = telegram_notifier.list_outbox(conn, status="pending")
    check("F: pending list empty", pending["total"] == 0, str(pending))
    fake = FakeClient()
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("F: no HTTP call", len(fake.calls) == 0, str(fake.calls))
    conn.close()

    # G — changing settings does not send suppressed listings retroactively.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=False)
    import_one(conn, search_id, "g-reserved", True, False)
    configure(conn, exclude_reserved=False, exclude_delivery=False)
    import_one(conn, search_id, "g-reserved", False, False)
    check("G: no retroactive event", len(outbox(conn, "new_listing")) == 0)
    check("G: suppression marker kept", len(suppressed(conn)) == 1)
    fake = FakeClient()
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("G: no retroactive HTTP call", len(fake.calls) == 0)
    conn.close()

    # H — an already sent listing is not sent again.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=False, exclude_delivery=False)
    import_one(conn, search_id, "h-sent", False, False)
    fake = FakeClient(
        [FakeResponse(200, {"ok": True, "result": {"message_id": 7}})]
    )
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("H: sent once", len(fake.calls) == 1)
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "h-sent", True, True)
    check("H: still one outbox row", len(outbox(conn, "new_listing")) == 1)
    check("H: row is sent", outbox(conn, "new_listing")[0]["status"] == "sent")
    before = len(fake.calls)
    telegram_notifier.process_outbox(conn, http_client=fake)
    check("H: no duplicate send", len(fake.calls) == before)
    conn.close()

    # I — price_drop keeps working with filters enabled.
    conn, search_id = fresh_db()
    configure(
        conn,
        exclude_reserved=True,
        exclude_delivery=True,
        notify_price_drop=True,
    )
    import_one(conn, search_id, "i-plain", False, True, price=1000)
    import_one(conn, search_id, "i-plain", False, True, price=900)
    check("I: new_listing created", len(outbox(conn, "new_listing")) == 1)
    check("I: price_drop created", len(outbox(conn, "price_drop")) == 1)
    import_one(conn, search_id, "i-reserved", True, True, price=1000)
    import_one(conn, search_id, "i-reserved", True, True, price=900)
    check(
        "I: reserved new_listing suppressed",
        len(outbox(conn, "new_listing")) == 1,
    )
    check(
        "I: reserved price_drop still created",
        len(outbox(conn, "price_drop")) == 2,
    )
    conn.close()

    # J — settings survive an application restart.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    first = client.get("/api/settings/telegram").json()
    check("J: reserved filter saved", first["exclude_reserved"] is True)
    check("J: delivery filter saved", first["exclude_delivery"] is True)
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    second = client2.get("/api/settings/telegram").json()
    check("J: reserved filter persists", second["exclude_reserved"] is True)
    check("J: delivery filter persists", second["exclude_delivery"] is True)
    conn.close()

    # K — repeated scans do not duplicate events or suppression markers.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "k-reserved", True, True)
    import_one(conn, search_id, "k-reserved", True, True)
    import_one(conn, search_id, "k-reserved", False, False)
    check("K: one suppression marker", len(suppressed(conn)) == 1)
    check("K: no new_listing", len(outbox(conn, "new_listing")) == 0)
    import_one(conn, search_id, "k-plain", False, True)
    import_one(conn, search_id, "k-plain", False, True)
    check("K: one new_listing", len(outbox(conn, "new_listing")) == 1)
    conn.close()

    # L — cleanup preserves filter settings and clears suppression markers.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "l-reserved", True, True)
    conn.close()
    result = maintenance.cleanup_database(
        DB_PATH,
        backups_dir=BACKUPS_DIR,
        lock_path=DB_PATH.with_suffix(".lock"),
    )
    check("L: cleanup deleted listings", result["deleted"]["listings"] == 1)
    check(
        "L: cleanup deleted suppression markers",
        result["deleted"]["telegram_suppressed_events"] == 1,
    )
    conn = avito_db.connect(DB_PATH)
    settings = avito_db.get_telegram_settings(conn)
    check("L: reserved filter preserved", settings["exclude_reserved"] is True)
    check("L: delivery filter preserved", settings["exclude_delivery"] is True)
    check("L: token preserved", settings["token_configured"] is True)
    conn.close()

    # M — a suppression marker is terminal even if the listing row is removed.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=False)
    import_one(conn, search_id, "m-reserved", True, False)
    with conn:
        conn.execute("DELETE FROM listings WHERE avito_id = 'm-reserved'")
    import_one(conn, search_id, "m-reserved", False, False)
    check("M: no event after re-import", len(outbox(conn, "new_listing")) == 0)
    check("M: marker still present", len(suppressed(conn)) == 1)
    conn.close()

    # N — the API exposes the suppressed counter and never the token.
    conn, search_id = fresh_db()
    configure(conn, exclude_reserved=True, exclude_delivery=True)
    import_one(conn, search_id, "n-reserved", True, True)
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    status = client.get("/api/telegram/status")
    check("N: status 200", status.status_code == 200)
    check("N: suppressed counter", status.json()["queue"]["suppressed"] == 1)
    check("N: token not exposed", TOKEN not in status.text)
    settings_response = client.get("/api/settings/telegram")
    check("N: token not in settings", TOKEN not in settings_response.text)
    conn.close()

    # O — filters default to off on a fresh database.
    conn, search_id = fresh_db()
    defaults = avito_db.get_telegram_settings(conn)
    check("O: reserved filter default off", defaults["exclude_reserved"] is False)
    check("O: delivery filter default off", defaults["exclude_delivery"] is False)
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
