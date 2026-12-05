#!/usr/bin/env python3
"""Tests I-Q for multi-search support in Avito Hunter."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_search.db"
MIGRATION_DB = Path(__file__).parent / "_test_search_migration.db"
UFA_JSON = Path(__file__).parent / "fixtures" / "ufa_40.json"
SEARCH2_JSON = Path(__file__).parent / "fixtures" / "search2_20.json"
PRODUCTION_DB = ROOT / "avito_hunter.db"

UFA_URL = (
    "https://www.avito.ru/ufa/bytovaya_elektronika"
    "?q=ax+%D1%80%D0%BE%D1%83%D1%82%D0%B5%D1%80+%D0%BD%D0%B0+%D0%B7%D0%B0%D0%BF%D1%87%D0%B0%D1%81%D1%82%D0%B8"
)
FED_URL = (
    "https://www.avito.ru/all/tovary_dlya_kompyutera"
    "?q=%D1%80%D0%BE%D1%83%D1%82%D0%B5%D1%80+%D0%BD%D0%B0+%D0%B7%D0%B0%D0%BF%D1%87%D0%B0%D1%81%D1%82%D0%B8"
)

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


def load_json(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["announcements"]


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def run_import(
    conn: sqlite3.Connection, announcements: list[dict], search_id: int
) -> tuple[int, dict]:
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
    return scan_id, stats


def links(conn: sqlite3.Connection, search_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listing_searches WHERE search_id = ? ORDER BY avito_id",
        (search_id,),
    ).fetchall()


def multi_count(conn: sqlite3.Connection) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT avito_id FROM listing_searches "
            "GROUP BY avito_id HAVING COUNT(DISTINCT search_id) > 1)"
        ).fetchone()[0]
    )


def test_synthetic_migration() -> None:
    """A legacy scan_history without search_id is migrated deterministically."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "legacy.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE scan_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, started_at DATETIME, "
            "finished_at DATETIME, status TEXT, cards_found INTEGER, "
            "new_listings INTEGER, updated_listings INTEGER, "
            "price_changes INTEGER, status_changes INTEGER, "
            "duplicates INTEGER, errors TEXT)"
        )
        conn.execute(
            "INSERT INTO scan_history(started_at, status) "
            "VALUES('2026-01-01T00:00:00+00:00', 'success')"
        )
        conn.commit()
        conn.close()
        conn = avito_db.connect(path)
        try:
            avito_db.init_db(conn)
            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(scan_history)")
            }
            check("Q2: search_id added", "search_id" in columns, str(columns))
            check(
                "Q2: legacy row preserved",
                conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0]
                == 1,
            )
        finally:
            conn.close()


def main() -> int:
    test_synthetic_migration()
    conn = fresh_db()
    ufa = load_json(UFA_JSON)
    search2 = load_json(SEARCH2_JSON)
    ufa_ids = {item["id"] for item in ufa}
    search2_ids = {item["id"] for item in search2}
    overlap_ids = ufa_ids & search2_ids
    overlap = len(overlap_ids)
    total_listings = len(ufa) + len(search2) - overlap
    total_links = len(ufa) + len(search2)

    # Test I — create two searches.
    search1_id = avito_db.create_search(
        conn, "Роутер на запчасти (Уфа)", UFA_URL, interval_minutes=45
    )
    search2_id = avito_db.create_search(
        conn, "Роутер на запчасти (все регионы)", FED_URL, interval_minutes=60
    )
    rows = avito_db.list_searches(conn)
    check("I: two searches created", len(rows) == 2)
    check("I: first URL stored fully", rows[0]["url"] == UFA_URL)
    check("I: second URL stored fully", rows[1]["url"] == FED_URL)
    check("I: enabled by default", bool(rows[0]["enabled"]) and bool(rows[1]["enabled"]))
    check("I: intervals stored", rows[0]["interval_minutes"] == 45 and rows[1]["interval_minutes"] == 60)
    check("I: timestamps set", bool(rows[0]["created_at"]) and bool(rows[0]["updated_at"]))

    # Test J — first search imports the whole fixture.
    scan1_id, stats1 = run_import(conn, ufa, search1_id)
    check(
        f"J: {len(ufa)} new listings",
        stats1["new_listings"] == len(ufa),
        str(stats1),
    )
    check(f"J: {len(ufa)} new links", stats1["new_links"] == len(ufa))
    check(f"J: {len(ufa)} listings", count(conn, "listings") == len(ufa))
    check(f"J: {len(ufa)} links", count(conn, "listing_searches") == len(ufa))
    search1 = avito_db.get_search(conn, search1_id)
    check("J: search last_status success", search1["last_status"] == "success")
    check("J: search last_run_at set", search1["last_run_at"] is not None)
    check("J: search next_run_at set", search1["next_run_at"] is not None)
    scan1 = conn.execute("SELECT * FROM scan_history WHERE id = ?", (scan1_id,)).fetchone()
    check("J: scan_history search_id", scan1["search_id"] == search1_id)
    first_link = links(conn, search1_id)[0]
    check("J: first_found_at set", first_link["first_found_at"] is not None)
    check("J: last_found_at set", first_link["last_found_at"] is not None)

    # Test K — second search imports its fixture, with a known overlap.
    scan2_id, stats2 = run_import(conn, search2, search2_id)
    check(
        f"K: {len(search2) - overlap} new listings",
        stats2["new_listings"] == len(search2) - overlap,
        str(stats2),
    )
    check(
        f"K: {overlap} existing listings",
        stats2["updated_listings"] == overlap,
    )
    check(f"K: {len(search2)} new links", stats2["new_links"] == len(search2))
    check(f"K: {total_listings} listings", count(conn, "listings") == total_listings)
    check(f"K: {total_links} links", count(conn, "listing_searches") == total_links)
    check(f"K: {overlap} multi-search listings", multi_count(conn) == overlap)
    check(
        f"K: search2 has {len(search2)} links",
        len(links(conn, search2_id)) == len(search2),
    )
    report = avito_db.get_report(conn)
    check("K: report links", report["listing_search_links"] == total_links)
    check("K: report multi", report["listings_multi_search"] == overlap)
    check("K: report without search", report["listings_without_search"] == 0)

    # Test L — repeat second search.
    before_listings = count(conn, "listings")
    before_links = count(conn, "listing_searches")
    before_prices = count(conn, "price_history")
    before_status = count(conn, "listing_status_history")
    scan2b_id, stats2b = run_import(conn, search2, search2_id)
    check("L: 0 new listings", stats2b["new_listings"] == 0)
    check("L: 20 updated listings", stats2b["updated_listings"] == 20)
    check("L: 0 new links", stats2b["new_links"] == 0)
    check("L: 20 updated links", stats2b["updated_links"] == 20)
    check("L: listings unchanged", count(conn, "listings") == before_listings)
    check("L: links unchanged", count(conn, "listing_searches") == before_links)
    check("L: price history unchanged", count(conn, "price_history") == before_prices)
    check("L: status history unchanged", count(conn, "listing_status_history") == before_status)
    link_after = conn.execute(
        "SELECT * FROM listing_searches WHERE avito_id = ? AND search_id = ?",
        (search2[0]["id"], search2_id),
    ).fetchone()
    check("L: last_found_at updated", link_after["last_found_at"] is not None)

    # Test M — price change for a listing found by both searches.
    target = next(item for item in search2 if item["id"] in overlap_ids)
    old_price = target["price"]
    target["price"] = old_price + 100
    before_prices = count(conn, "price_history")
    scan2c_id, stats2c = run_import(conn, search2, search2_id)
    check("M: one price change", stats2c["price_changes"] == 1, str(stats2c))
    check("M: one new price row", count(conn, "price_history") == before_prices + 1)
    listing = avito_db.get_listing(conn, target["id"])
    check("M: price updated", listing["price"] == old_price + 100)
    target_links = avito_db.get_listing_searches(conn, target["id"])
    check("M: both search links preserved", {link["search_id"] for link in target_links} == {search1_id, search2_id})

    # Test N — disable/enable search 1.
    check("N: disable returns true", avito_db.set_search_enabled(conn, search1_id, False))
    search1 = avito_db.get_search(conn, search1_id)
    check("N: search remains", search1 is not None)
    check("N: search disabled", search1["enabled"] == 0)
    check("N: listings remain", count(conn, "listings") == total_listings)
    check("N: links remain", count(conn, "listing_searches") == total_links)
    check("N: enable returns true", avito_db.set_search_enabled(conn, search1_id, True))
    check("N: search enabled", avito_db.get_search(conn, search1_id)["enabled"] == 1)

    # Test O — running protection and delete search 1.
    running_scan_id = avito_db.start_scan(conn, search_id=search1_id)
    try:
        avito_db.delete_search(conn, search1_id)
        running_blocked = False
    except RuntimeError:
        running_blocked = True
    check("O: running search cannot be deleted", running_blocked)
    avito_db.finish_scan(
        conn,
        running_scan_id,
        status="failed",
        errors=["running test"],
    )
    before_listings = count(conn, "listings")
    before_prices = count(conn, "price_history")
    before_status = count(conn, "listing_status_history")
    before_scans = count(conn, "scan_history")
    check("O: delete returns true", avito_db.delete_search(conn, search1_id))
    check("O: search removed", avito_db.get_search(conn, search1_id) is None)
    check("O: search1 links removed", len(links(conn, search1_id)) == 0)
    check(
        f"O: search2 links remain ({len(search2)})",
        len(links(conn, search2_id)) == len(search2),
    )
    check("O: listings remain", count(conn, "listings") == before_listings)
    check("O: price history remains", count(conn, "price_history") == before_prices)
    check("O: status history remains", count(conn, "listing_status_history") == before_status)
    check("O: scan history remains", count(conn, "scan_history") == before_scans)
    null_scans = conn.execute(
        "SELECT COUNT(*) FROM scan_history WHERE search_id = ?", (search1_id,)
    ).fetchone()[0]
    check("O: scan_history search_id nulled", null_scans == 0)
    report = avito_db.get_report(conn)
    check("O: report searches", report["search_queries_total"] == 1)
    check("O: report links", report["listing_search_links"] == len(search2))
    check("O: report multi", report["listings_multi_search"] == 0)
    check(
        "O: report without search",
        report["listings_without_search"] == total_listings - len(search2),
    )

    # Test P — failed scan and invalid import.
    before_listings = count(conn, "listings")
    before_links = count(conn, "listing_searches")
    failed_scan_id = avito_db.start_scan(conn, search_id=search2_id)
    avito_db.finish_scan(
        conn,
        failed_scan_id,
        status="failed",
        errors=["simulated collection failure"],
    )
    failed_row = conn.execute(
        "SELECT * FROM scan_history WHERE id = ?", (failed_scan_id,)
    ).fetchone()
    check("P: listings unchanged", count(conn, "listings") == before_listings)
    check("P: links unchanged", count(conn, "listing_searches") == before_links)
    check("P: scan failed", failed_row["status"] == "failed")
    check("P: scan search_id", failed_row["search_id"] == search2_id)
    check("P: error recorded", "simulated collection failure" in (failed_row["errors"] or ""))
    try:
        avito_db.import_announcements(
            conn, [], failed_scan_id, search_id=999999
        )
        invalid_raised = False
    except ValueError:
        invalid_raised = True
    check("P: invalid search_id rejected", invalid_raised)
    check("P: no partial listings", count(conn, "listings") == before_listings)
    check("P: no partial links", count(conn, "listing_searches") == before_links)

    # Test Q — migration of a consistent snapshot of the production database.
    # Use the SQLite Backup API instead of copying a live WAL database file.
    # The production database is excluded from Git, so on a clean checkout the
    # check is skipped instead of creating an empty database and failing.
    if not PRODUCTION_DB.exists():
        check("Q: skipped (no production database)", True)
    else:
        if MIGRATION_DB.exists():
            MIGRATION_DB.unlink()
        source = sqlite3.connect(str(PRODUCTION_DB), timeout=30)
        destination = sqlite3.connect(str(MIGRATION_DB))
        try:
            source.backup(destination)
            destination.execute("PRAGMA journal_mode = DELETE")
            destination.commit()
        finally:
            destination.close()
            source.close()

        migration_conn = avito_db.connect(MIGRATION_DB)
        prod_counts = {
            table: count(migration_conn, table)
            for table in (
                "listings",
                "price_history",
                "listing_status_history",
                "scan_history",
                "search_queries",
                "listing_searches",
            )
        }
        prod_report = avito_db.get_report(migration_conn)
        avito_db.init_db(migration_conn)
        avito_db.init_db(migration_conn)
        for table, expected in prod_counts.items():
            check(
                f"Q: {table} preserved",
                count(migration_conn, table) == expected,
                f"expected {expected}",
            )
        scan_columns = {
            row[1]
            for row in migration_conn.execute("PRAGMA table_info(scan_history)")
        }
        check("Q: scan_history.search_id added", "search_id" in scan_columns)
        report = avito_db.get_report(migration_conn)
        check(
            "Q: listings_without_search preserved",
            report["listings_without_search"]
            == prod_report["listings_without_search"],
        )
        check(
            "Q: search distribution preserved",
            report["search_distribution"] == prod_report["search_distribution"],
        )
        old = avito_db.get_listing(migration_conn, "8554036500")
        check(
            "Q: old reservation preserved",
            old["is_reserved"] == 1 and old["reserved_at"] is not None,
        )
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
