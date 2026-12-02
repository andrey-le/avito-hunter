#!/usr/bin/env python3
"""Tests A-H for the Avito Hunter SQLite layer."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "listings_40.json"
DB_PATH = Path(__file__).parent / "_test_avito_hunter.db"
MIGRATION_DB = Path(__file__).parent / "_test_migration.db"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def fresh_db() -> sqlite3.Connection:
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def load_fixture() -> list[dict]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data["announcements"]


def run_import(conn: sqlite3.Connection, announcements: list[dict]) -> tuple[int, dict]:
    scan_id = avito_db.start_scan(conn)
    stats = avito_db.import_announcements(conn, announcements, scan_id)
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
    )
    return scan_id, stats


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def status_events(
    conn: sqlite3.Connection, avito_id: str, status_type: str
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listing_status_history "
        "WHERE avito_id = ? AND status_type = ? ORDER BY id",
        (avito_id, status_type),
    ).fetchall()


def main() -> int:
    conn = fresh_db()
    announcements = load_fixture()

    # Test A — first import.
    scan_id, stats = run_import(conn, announcements)
    check("A: 40 new listings", stats["new_listings"] == 40, str(stats))
    check("A: 0 updated", stats["updated_listings"] == 0)
    check("A: 40 rows in listings", count(conn, "listings") == 40)
    check("A: 40 initial price rows", count(conn, "price_history") == 40)
    check("A: no duplicate IDs", count(conn, "listings") == len({a["id"] for a in announcements}))
    scan_row = conn.execute("SELECT * FROM scan_history WHERE id = ?", (scan_id,)).fetchone()
    check("A: scan_history success", scan_row["status"] == "success")

    # Test B — repeated import.
    price_before = count(conn, "price_history")
    status_before = count(conn, "listing_status_history")
    scan_id, stats = run_import(conn, announcements)
    check("B: 0 new", stats["new_listings"] == 0, str(stats))
    check("B: 40 updated/checked", stats["updated_listings"] == 40)
    check("B: 0 price changes", stats["price_changes"] == 0)
    check("B: 0 status changes", stats["status_changes"] == 0)
    check("B: price history unchanged", count(conn, "price_history") == price_before)
    check("B: status history unchanged", count(conn, "listing_status_history") == status_before)

    # Test C — price change.
    price_target = announcements[0]
    old_price = price_target["price"]
    price_target["price"] = old_price + 100
    scan_id, stats = run_import(conn, announcements)
    row = avito_db.get_listing(conn, price_target["id"])
    check("C: 1 price change", stats["price_changes"] == 1, str(stats))
    check("C: one new price row", count(conn, "price_history") == price_before + 1)
    check("C: listing price updated", row["price"] == old_price + 100)
    check("C: last_price_change_at set", row["last_price_change_at"] is not None)

    # Test D — false -> true reservation.
    reservation_target = next(a for a in announcements if a["reserved"] is False)
    reservation_target["reserved"] = True
    reservation_target["reserved_text"] = "Забронировано"
    scan_id, stats = run_import(conn, announcements)
    row = avito_db.get_listing(conn, reservation_target["id"])
    check("D: is_reserved true", row["is_reserved"] == 1)
    check("D: reserved_at set", row["reserved_at"] is not None)
    events = status_events(conn, reservation_target["id"], "reservation")
    check(
        "D: false -> true event",
        any(e["old_value"] == "false" and e["new_value"] == "true" for e in events),
        str([dict(e) for e in events]),
    )
    active_ids = {r["avito_id"] for r in avito_db.get_active_listings(conn)}
    check("D: excluded from active", reservation_target["id"] not in active_ids)
    first_reserved_at = row["reserved_at"]

    # Test E — true -> false, then true again; reserved_at must not be overwritten.
    reservation_target["reserved"] = False
    reservation_target["reserved_text"] = None
    scan_id, stats = run_import(conn, announcements)
    row = avito_db.get_listing(conn, reservation_target["id"])
    check("E: is_reserved false", row["is_reserved"] == 0)
    check("E: reserved_at preserved", row["reserved_at"] == first_reserved_at)
    events = status_events(conn, reservation_target["id"], "reservation")
    check(
        "E: true -> false event",
        any(e["old_value"] == "true" and e["new_value"] == "false" for e in events),
        str([dict(e) for e in events]),
    )
    active_ids = {r["avito_id"] for r in avito_db.get_active_listings(conn)}
    check("E: back in active", reservation_target["id"] in active_ids)

    reservation_target["reserved"] = True
    reservation_target["reserved_text"] = "Забронировано"
    scan_id, stats = run_import(conn, announcements)
    row = avito_db.get_listing(conn, reservation_target["id"])
    check("E: reserved_at still first", row["reserved_at"] == first_reserved_at)

    # Test F — shipping and ready_to_ship are independent.
    shipping_target = next(
        a
        for a in announcements
        if a["shipping_available"] is True and a["id"] != reservation_target["id"]
    )
    ready_target = next(
        a
        for a in announcements
        if a["id"] not in (reservation_target["id"], shipping_target["id"])
    )
    old_ready_shipping = ready_target["shipping_available"]
    shipping_target["shipping_available"] = False
    shipping_target["shipping_text"] = "Доставки нет"
    ready_target["ready_to_ship"] = True
    ready_target["shipping_text"] = "Готов к отправке"
    scan_id, stats = run_import(conn, announcements)
    shipping_row = avito_db.get_listing(conn, shipping_target["id"])
    ready_row = avito_db.get_listing(conn, ready_target["id"])
    check("F: shipping false", shipping_row["shipping_available"] == 0)
    check("F: ready true", ready_row["ready_to_ship"] == 1)
    check(
        "F: ready did not change shipping",
        ready_row["shipping_available"] == old_ready_shipping,
    )
    shipping_events = status_events(conn, shipping_target["id"], "shipping_available")
    ready_events = status_events(conn, ready_target["id"], "ready_to_ship")
    check(
        "F: shipping true -> false event",
        any(e["old_value"] == "true" and e["new_value"] == "false" for e in shipping_events),
    )
    check(
        "F: ready null -> true event",
        any(e["old_value"] == "null" and e["new_value"] == "true" for e in ready_events),
    )

    # Test G — unknown values do not overwrite known values.
    unknown_target = next(
        a
        for a in announcements
        if a["shipping_available"] is True
        and a["id"] not in (reservation_target["id"], shipping_target["id"], ready_target["id"])
    )
    old_shipping = unknown_target["shipping_available"]
    old_reserved = unknown_target["reserved"]
    old_ready = unknown_target["ready_to_ship"]
    unknown_target["shipping_available"] = None
    unknown_target["reserved"] = None
    unknown_target["ready_to_ship"] = None
    status_before = count(conn, "listing_status_history")
    scan_id, stats = run_import(conn, announcements)
    row = avito_db.get_listing(conn, unknown_target["id"])
    check("G: shipping preserved", row["shipping_available"] == old_shipping)
    check("G: reservation preserved", row["is_reserved"] == old_reserved)
    check("G: ready preserved", row["ready_to_ship"] == old_ready)
    check("G: no status events for unknown", count(conn, "listing_status_history") == status_before)

    new_unknown = {
        "id": "test-unknown-1",
        "title": "Unknown flags",
        "price": 100,
        "link": "https://example.test/1",
        "location": "Test",
        "reserved": None,
        "shipping_available": None,
        "ready_to_ship": None,
    }
    scan_id, stats = run_import(conn, [new_unknown])
    row = avito_db.get_listing(conn, "test-unknown-1")
    check("G: new unknown reservation is NULL", row["is_reserved"] is None)
    check("G: new unknown shipping is NULL", row["shipping_available"] is None)
    check("G: new unknown ready is NULL", row["ready_to_ship"] is None)
    check(
        "G: new unknown has no status events",
        not status_events(conn, "test-unknown-1", "reservation")
        and not status_events(conn, "test-unknown-1", "shipping_available")
        and not status_events(conn, "test-unknown-1", "ready_to_ship"),
    )

    # Test H — failed scan leaves listings untouched and writes scan_history.
    listings_before = count(conn, "listings")
    failed_scan_id = avito_db.start_scan(conn)
    avito_db.finish_scan(
        conn,
        failed_scan_id,
        status="failed",
        cards_found=0,
        errors=["simulated collection failure"],
    )
    failed_row = conn.execute(
        "SELECT * FROM scan_history WHERE id = ?", (failed_scan_id,)
    ).fetchone()
    check("H: listings unchanged", count(conn, "listings") == listings_before)
    check("H: scan status failed", failed_row["status"] == "failed")
    check(
        "H: error recorded",
        "simulated collection failure" in (failed_row["errors"] or ""),
    )

    # Migration test — old table gets new columns, init is idempotent.
    if MIGRATION_DB.exists():
        MIGRATION_DB.unlink()
    migration_conn = sqlite3.connect(MIGRATION_DB)
    migration_conn.execute(
        "CREATE TABLE listings (avito_id TEXT PRIMARY KEY, title TEXT, price INTEGER)"
    )
    migration_conn.commit()
    avito_db.init_db(migration_conn)
    avito_db.init_db(migration_conn)
    columns = {
        row[1] for row in migration_conn.execute("PRAGMA table_info(listings)")
    }
    required = {
        "is_reserved",
        "reserved_at",
        "reserved_text",
        "shipping_available",
        "ready_to_ship",
        "shipping_text",
        "availability_checked_at",
        "raw_json",
    }
    check("Migration: new columns added", required.issubset(columns), str(sorted(columns)))
    migration_conn.close()

    conn.close()
    if DB_PATH.exists():
        DB_PATH.unlink()
    if MIGRATION_DB.exists():
        MIGRATION_DB.unlink()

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
