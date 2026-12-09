#!/usr/bin/env python3
"""Tests A-Q for the Avito Hunter web UI/API."""

from __future__ import annotations

import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_web.db"
UFA_JSON = Path(__file__).parent / "fixtures" / "ufa_40.json"
SEARCH2_JSON = Path(__file__).parent / "fixtures" / "search2_20.json"

UFA_URL = "https://www.avito.ru/ufa/bytovaya_elektronika?q=ax+router"
FED_URL = "https://www.avito.ru/all/tovary_dlya_kompyutera?q=router"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def load_json(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["announcements"]


def import_fixture(conn, announcements: list[dict], search_id: int) -> None:
    started_at = avito_db.utcnow()
    scan_id = avito_db.start_scan(
        conn, started_at=started_at, search_id=search_id
    )
    stats = avito_db.import_announcements(
        conn, announcements, scan_id, search_id=search_id
    )
    finished_at = avito_db.utcnow()
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=len(announcements),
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


def fresh_db() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    search1 = avito_db.create_search(conn, "Уфа", UFA_URL, 45)
    search2 = avito_db.create_search(conn, "Все регионы", FED_URL, 60)
    import_fixture(conn, load_json(UFA_JSON), search1)
    import_fixture(conn, load_json(SEARCH2_JSON), search2)
    conn.close()


def main() -> int:
    fresh_db()
    ufa = load_json(UFA_JSON)
    search2 = load_json(SEARCH2_JSON)
    ufa_ids = {item["id"] for item in ufa}
    search2_ids = {item["id"] for item in search2}
    overlap = len(ufa_ids & search2_ids)
    all_items = {item["id"]: item for item in ufa}
    all_items.update({item["id"]: item for item in search2})
    total = len(all_items)
    reserved_true = sum(
        1 for item in all_items.values() if item.get("reserved") is True
    )
    reserved_false = sum(
        1 for item in all_items.values() if item.get("reserved") is False
    )
    reserved_unknown = sum(
        1 for item in all_items.values() if item.get("reserved") is None
    )
    shipping_true = sum(
        1
        for item in all_items.values()
        if item.get("shipping_available") is True
    )
    active = total - reserved_true
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — dashboard stats match SQLite.
    response = client.get("/api/stats")
    check("A: stats 200", response.status_code == 200)
    stats = response.json()["stats"]
    check(f"A: total {total}", stats["total_listings"] == total, str(stats))
    check(f"A: active {active}", stats["active_listings"] == active)
    check(f"A: reserved {reserved_true}", stats["reserved"] == reserved_true)
    check(
        f"A: unknown {reserved_unknown}",
        stats["unknown_reservation"] == reserved_unknown,
    )
    check("A: searches 2", stats["search_queries"] == 2)
    check("A: enabled 2", stats["enabled_searches"] == 2)
    check(f"A: multi {overlap}", stats["multi_search"] == overlap)

    # B — searches list.
    response = client.get("/api/searches")
    searches = response.json()
    check("B: two searches", len(searches) == 2, str(searches))
    check("B: names", {s["name"] for s in searches} == {"Уфа", "Все регионы"})
    check("B: URLs", {s["url"] for s in searches} == {UFA_URL, FED_URL})

    # C — add and update search.
    response = client.post(
        "/api/searches",
        json={
            "name": "Test search",
            "url": "https://www.avito.ru/test",
            "interval_minutes": 30,
            "enabled": True,
        },
    )
    check("C: create 201", response.status_code == 201, response.text)
    created = response.json()
    created_id = created["id"]
    response = client.put(
        f"/api/searches/{created_id}",
        json={
            "name": "Test search updated",
            "url": "https://www.avito.ru/test2",
            "interval_minutes": 45,
        },
    )
    updated = response.json()
    check("C: update 200", response.status_code == 200)
    check("C: name updated", updated["name"] == "Test search updated")
    check("C: url updated", updated["url"] == "https://www.avito.ru/test2")
    check("C: interval updated", updated["interval_minutes"] == 45)
    check("C: next_run_at recalculated", updated["next_run_at"] is not None)
    client.delete(f"/api/searches/{created_id}")

    # D — disable and enable.
    response = client.post("/api/searches/2/disable")
    check("D: disable 200", response.status_code == 200)
    check("D: disabled", response.json()["enabled"] == 0)
    response = client.post("/api/searches/2/enable")
    check("D: enable 200", response.status_code == 200)
    check("D: enabled", response.json()["enabled"] == 1)
    check("D: next_run_at set", response.json()["next_run_at"] is not None)

    # F — listing filters.
    def listing_total(**params):
        return client.get("/api/listings", params=params).json()["total"]

    check(
        f"F: reserved true {reserved_true}",
        listing_total(reserved="true") == reserved_true,
    )
    check(
        f"F: reserved unknown {reserved_unknown}",
        listing_total(reserved="unknown") == reserved_unknown,
    )
    check(
        f"F: reserved false {reserved_false}",
        listing_total(reserved="false") == reserved_false,
    )
    check(
        f"F: shipping true {shipping_true}",
        listing_total(shipping="true") == shipping_true,
    )
    check(f"F: search 1 {len(ufa)}", listing_total(search_id=1) == len(ufa))
    check("F: price range", listing_total(price_min=1000, price_max=2000) > 0)
    check("F: location", listing_total(location="Москва") > 0)
    check(f"F: new only {total}", listing_total(new_only="true") == total)
    check("F: price changed 0", listing_total(price_changed="true") == 0)

    # G — NULL is not false.
    unknown_items = client.get(
        "/api/listings", params={"reserved": "unknown", "page_size": 100}
    ).json()["items"]
    check(
        "G: unknown items are NULL",
        all(item["is_reserved"] is None for item in unknown_items),
    )
    false_items = client.get(
        "/api/listings", params={"reserved": "false", "page_size": 100}
    ).json()["items"]
    check(
        "G: false items are 0",
        all(item["is_reserved"] == 0 for item in false_items),
    )

    # H — price history.
    response = client.get("/api/listings/8554036500/price-history")
    check("H: price history 200", response.status_code == 200)
    check("H: price history non-empty", len(response.json()) >= 1)

    # I — status history.
    response = client.get("/api/listings/8554036500/status-history")
    check("I: status history 200", response.status_code == 200)
    check(
        "I: reservation event",
        any(item["status_type"] == "reservation" for item in response.json()),
    )

    # J — scan history.
    response = client.get("/api/scans")
    scans = response.json()
    check("J: scans 200", response.status_code == 200)
    check("J: two scans", scans["total"] == 2, str(scans["total"]))
    check("J: scan fields", "cards_found" in scans["items"][0])

    # E — delete search removes only its links.
    conn = avito_db.connect(DB_PATH)
    search3 = avito_db.create_search(conn, "Delete me", "https://www.avito.ru/delete", 60)
    import_fixture(conn, [load_json(UFA_JSON)[0]], search3)
    before_listings = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
    before_prices = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    before_status = conn.execute(
        "SELECT COUNT(*) FROM listing_status_history"
    ).fetchone()[0]
    conn.close()
    response = client.delete(f"/api/searches/{search3}")
    check("E: delete 200", response.status_code == 200)
    conn = avito_db.connect(DB_PATH)
    check("E: search removed", avito_db.get_search(conn, search3) is None)
    check(
        "E: links removed",
        conn.execute(
            "SELECT COUNT(*) FROM listing_searches WHERE search_id = ?",
            (search3,),
        ).fetchone()[0]
        == 0,
    )
    check(
        "E: listings preserved",
        conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        == before_listings,
    )
    check(
        "E: price history preserved",
        conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
        == before_prices,
    )
    check(
        "E: status history preserved",
        conn.execute("SELECT COUNT(*) FROM listing_status_history").fetchone()[0]
        == before_status,
    )
    conn.close()

    # K — API starts the scheduler, not Playwright directly.
    with patch.object(web_app, "scheduler_is_running", return_value=False), patch.object(
        web_app, "start_scheduler_process"
    ) as start_mock:
        response = client.post("/api/searches/1/run")
        check("K: run 202", response.status_code == 202, response.text)
        check("K: scheduler started", start_mock.called)
        check(
            "K: one-off scheduler",
            start_mock.call_args.kwargs.get("once") is True,
        )

    # L — manual run while scheduler is running is queued.
    with patch.object(web_app, "scheduler_is_running", return_value=True), patch.object(
        web_app, "start_scheduler_process"
    ) as start_mock:
        response = client.post("/api/searches/1/run")
        check("L: queued 202", response.status_code == 202)
        check(
            "L: queued status",
            response.json()["status"] in ("queued", "already_queued"),
            response.text,
        )
        check("L: no second process", not start_mock.called)
    conn = avito_db.connect(DB_PATH)
    check(
        "L: next_run_at set",
        avito_db.get_search(conn, 1)["next_run_at"] is not None,
    )
    conn.close()

    # M — Telegram settings persist after app restart.
    token = "secret-token-123"
    response = client.put(
        "/api/settings/telegram",
        json={
            "bot_name": "@TestBot",
            "chat_id": "12345",
            "bot_token": token,
        },
    )
    check("M: save 200", response.status_code == 200, response.text)
    check("M: token configured", response.json()["token_configured"] is True)
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response2 = client2.get("/api/settings/telegram")
    check("M: bot name persisted", response2.json()["bot_name"] == "@TestBot")
    check("M: chat id persisted", response2.json()["chat_id"] == "12345")
    check("M: token persisted", response2.json()["token_configured"] is True)

    # N — token is not returned by API.
    check("N: token not in response", token not in response2.text)
    check(
        "N: token masked",
        response2.json()["token_masked"] != "Не настроено",
    )

    # O — token is not stored in plaintext or logs.
    conn = avito_db.connect(DB_PATH)
    blob = conn.execute(
        "SELECT value FROM telegram_secrets WHERE key = 'bot_token'"
    ).fetchone()["value"]
    decrypted = avito_db.get_telegram_token(conn)
    conn.close()
    check("O: token not plaintext in DB", token.encode() not in blob)
    check("O: secret roundtrip", decrypted == token)
    # Always capture the application log during a token save, even when the
    # production log files do not exist on a clean checkout.
    log_dir = Path(tempfile.mkdtemp(prefix="web_log_"))
    log_file = log_dir / "test.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        client.put(
            "/api/settings/telegram",
            json={
                "bot_name": "@TestBot",
                "chat_id": "12345",
                "bot_token": token,
            },
        )
    finally:
        handler.flush()
        handler.close()
        root_logger.removeHandler(handler)
    check(
        "O: token not in captured log",
        token not in log_file.read_text(encoding="utf-8", errors="replace"),
    )
    shutil.rmtree(log_dir, ignore_errors=True)
    for log_path in (ROOT / "scheduler.log", ROOT / "scheduler_collector.log"):
        if log_path.exists():
            check(
                f"O: token not in {log_path.name}",
                token not in log_path.read_text(encoding="utf-8", errors="replace"),
            )

    # P — empty settings show "Не настроено".
    response = client.delete("/api/settings/telegram")
    check("P: clear 200", response.status_code == 200)
    check("P: empty masked", response.json()["token_masked"] == "Не настроено")
    check("P: empty configured", response.json()["token_configured"] is False)

    # Q — local-only host.
    check("Q: host 127.0.0.1", web_app.HOST == "127.0.0.1")
    check("Q: port 8000", web_app.PORT == 8000)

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
