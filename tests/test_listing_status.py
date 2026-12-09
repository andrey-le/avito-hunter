#!/usr/bin/env python3
"""Tests A-D for combined reservation/delivery status and UI rendering."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_listing_status.db"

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


def import_one(conn, search_id: int, announcement: dict) -> dict:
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


def main() -> int:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "status test", "https://example.test/1", 60
    )

    # A — status matrix.
    matrix = [
        (True, True, "red"),
        (True, False, "red"),
        (True, None, "red"),
        (False, True, "green"),
        (None, True, "green"),
        (False, False, "yellow"),
        (None, False, "yellow"),
        (False, None, "yellow"),
        (None, None, "yellow"),
    ]
    for reserved, delivery, expected in matrix:
        status = avito_db.listing_status(reserved, delivery)
        check(
            f"A: {reserved}/{delivery} -> {expected}",
            status["color"] == expected,
            str(status),
        )
    check(
        "A: SQLite 1/0 values",
        avito_db.listing_status(0, 0)["color"] == "yellow"
        and avito_db.listing_status(0, 1)["color"] == "green"
        and avito_db.listing_status(1, 0)["color"] == "red",
    )
    check(
        "A: NULL reservation treated as not reserved",
        avito_db.listing_status(None, True)["color"] == "green"
        and avito_db.listing_status(None, False)["color"] == "yellow"
        and avito_db.listing_status(None, None)["color"] == "yellow",
    )
    check(
        "A: no gray status for known combinations",
        all(
            avito_db.listing_status(reserved, delivery)["color"] != "gray"
            for reserved, delivery, _ in matrix
        ),
    )

    # B — status is exposed by recent events, listings and detail.
    announcement = {
        "id": "status-1",
        "title": "Status item",
        "price": 100,
        "link": "https://www.avito.ru/item/status-1",
        "location": "Test",
        "reserved": False,
        "shipping_available": True,
        "ready_to_ship": None,
    }
    import_one(conn, search_id, announcement)
    changed = dict(announcement)
    changed["price"] = 90
    changed["reserved"] = True
    import_one(conn, search_id, changed)

    events = avito_db.get_recent_events(conn)
    check(
        "B: new listing status",
        events["new_listings"][0]["status"]["color"] == "red",
        str(events["new_listings"][0]),
    )
    check(
        "B: price change status",
        events["price_changes"][0]["status"]["color"] == "red",
        str(events["price_changes"][0]),
    )
    check(
        "B: reservation change status",
        events["reservation_changes"][0]["status"]["color"] == "red",
        str(events["reservation_changes"][0]),
    )
    listing = avito_db.list_listings(conn, page_size=10)["items"][0]
    check("B: list status", listing["status"]["color"] == "red", str(listing["status"]))
    detail = avito_db.get_listing_detail(conn, "status-1")
    check(
        "B: detail status",
        detail["listing"]["status"]["color"] == "red",
        str(detail["listing"]["status"]),
    )

    # C — API exposes the same status.
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    stats = client.get("/api/stats").json()["events"]
    check(
        "C: API new status",
        stats["new_listings"][0]["status"]["color"] == "red",
    )
    check(
        "C: API price status",
        stats["price_changes"][0]["status"]["color"] == "red",
    )
    items = client.get("/api/listings", params={"page_size": 10}).json()["items"]
    check("C: API list status", items[0]["status"]["color"] == "red")
    detail = client.get("/api/listings/status-1").json()
    check("C: API detail status", detail["listing"]["status"]["color"] == "red")

    # D — UI uses one compact status column and the status helper.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    check("D: status header", "<th>Статус</th>" in html)
    check("D: no separate reserve header", "<th>Резерв</th>" not in html)
    check("D: no separate delivery header", "<th>Доставка</th>" not in html)
    check("D: status helper", "function listingStatus" in js)
    check("D: list uses status dot", "listingStatusDot(x.status)" in js)
    check("D: detail uses status dot", "listingStatusDot(l.status)" in js)
    check("D: red dot", ".listing-status.red .dot" in css)
    check("D: yellow dot", ".listing-status.yellow .dot" in css)
    check("D: green dot", ".listing-status.green .dot" in css)
    check("D: gray dot", ".listing-status.gray .dot" in css)

    # E — a later scan with unknown values must not erase known values.
    unknown_update = dict(changed)
    unknown_update["reserved"] = None
    unknown_update["shipping_available"] = None
    import_one(conn, search_id, unknown_update)
    row = conn.execute(
        "SELECT is_reserved, shipping_available FROM listings "
        "WHERE avito_id = 'status-1'"
    ).fetchone()
    check("E: known reservation preserved", row["is_reserved"] == 1, str(dict(row)))
    check("E: known delivery preserved", row["shipping_available"] == 1, str(dict(row)))
    check(
        "E: status still red after unknown scan",
        avito_db.get_listing_detail(conn, "status-1")["listing"]["status"]["color"]
        == "red",
    )

    # E2 — NULL reservation stays NULL in SQLite but is displayed as
    # not reserved.
    unknown_announcement = {
        "id": "status-unknown",
        "title": "Unknown reservation",
        "price": 100,
        "link": "https://www.avito.ru/item/status-unknown",
        "location": "Test",
        "reserved": None,
        "shipping_available": True,
        "ready_to_ship": None,
    }
    import_one(conn, search_id, unknown_announcement)
    unknown_row = conn.execute(
        "SELECT is_reserved, shipping_available FROM listings "
        "WHERE avito_id = 'status-unknown'"
    ).fetchone()
    check(
        "E2: NULL reservation stored as NULL",
        unknown_row["is_reserved"] is None,
        str(dict(unknown_row)),
    )
    check(
        "E2: NULL reservation displayed green",
        avito_db.get_listing_detail(conn, "status-unknown")["listing"]["status"][
            "color"
        ]
        == "green",
    )

    # F — tooltips describe the real state.
    red = avito_db.listing_status(True, None)
    check(
        "F: red tooltip mentions reservation",
        "Зарезервировано" in red["description"],
        red["description"],
    )
    green = avito_db.listing_status(False, True)
    check(
        "F: green tooltip mentions delivery",
        "Доставка доступна" in green["description"],
        green["description"],
    )
    yellow = avito_db.listing_status(False, False)
    check(
        "F: yellow tooltip mentions no delivery",
        "недоступна" in yellow["description"],
        yellow["description"],
    )
    yellow_unknown = avito_db.listing_status(None, None)
    check(
        "F: yellow tooltip mentions unknown delivery",
        yellow_unknown["color"] == "yellow"
        and "не указана" in yellow_unknown["description"].lower(),
        yellow_unknown["description"],
    )

    # G — the dashboard and the listings page render the compact dot.
    check(
        "G: dashboard uses status dot",
        js.count("listingStatusDot(x.status)") >= 4,
        str(js.count("listingStatusDot(x.status)")),
    )
    check(
        "G: detail uses status dot",
        js.count("listingStatusDot(l.status)") >= 1,
        str(js.count("listingStatusDot(l.status)")),
    )
    check("G: dashboard new section", 'id="events-new"' in html)

    # H — exactly one compact status column in the listings table.
    listings_block = html.split("{% if active_page == 'listings' %}")[1].split(
        'id="listings-table"'
    )[0]
    check(
        "H: one status column in listings",
        listings_block.count(">Статус</th>") == 1
        and 'class="col-status"' in listings_block,
        str(listings_block.count(">Статус</th>")),
    )
    check(
        "H: no reserve/delivery columns",
        "<th>Резерв</th>" not in listings_block
        and "<th>Доставка</th>" not in listings_block,
    )

    conn.close()
    remove_db(DB_PATH)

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
