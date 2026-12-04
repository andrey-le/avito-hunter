#!/usr/bin/env python3
"""Tests A–H for the removal of detail-page publication fetches.

The collector must never open a listing page to refine ``published_at``: the
date comes from the search page only, and a missing date stays ``NULL``.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import public_search_probe as probe  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def make_db(directory: Path) -> tuple[sqlite3.Connection, int]:
    db_path = directory / "no_detail.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "S", "https://example.test/1", 60
    )
    return conn, search_id


def announcement(avito_id: str, **overrides) -> dict:
    data = {
        "id": avito_id,
        "title": f"Listing {avito_id}",
        "price": 100,
        "link": f"https://www.avito.ru/item/{avito_id}",
        "location": "Москва",
        "reserved": False,
        "shipping_available": True,
        "ready_to_ship": None,
    }
    data.update(overrides)
    return data


def import_one(conn, search_id: int, item: dict) -> None:
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    avito_db.import_announcements(
        conn, [item], scan_id, search_id=search_id
    )
    avito_db.finish_scan(
        conn, scan_id, status="success", cards_found=1, new_listings=1, errors=[]
    )


def test_a_no_queue_rows() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, search_id = make_db(Path(tmp))
        try:
            import_one(
                conn,
                search_id,
                announcement(
                    "nd-1",
                    published_at="2026-12-03T00:00:00+05:00",
                    published_at_text="вчера",
                    published_at_precision="day",
                    published_at_source="item-date",
                    published_at_confidence="high",
                ),
            )
            count = conn.execute(
                "SELECT COUNT(*) FROM publication_queue"
            ).fetchone()[0]
            check("A: no queue rows", count == 0, str(count))
            table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'publication_queue'"
            ).fetchone()
            check(
                "A: legacy table kept",
                table is not None,
                str(table),
            )
        finally:
            conn.close()


def test_b_date_from_search_page() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, search_id = make_db(Path(tmp))
        try:
            import_one(
                conn,
                search_id,
                announcement(
                    "nd-2",
                    published_at="2026-12-03T00:00:00+05:00",
                    published_at_text="вчера",
                    published_at_precision="day",
                    published_at_source="item-date",
                    published_at_confidence="high",
                ),
            )
            row = conn.execute(
                "SELECT published_at, published_at_precision, "
                "published_at_source FROM listings WHERE avito_id = 'nd-2'"
            ).fetchone()
            check(
                "B: date stored",
                row["published_at"] == "2026-12-03T00:00:00+05:00",
                str(dict(row)),
            )
            check(
                "B: precision kept",
                row["published_at_precision"] == "day",
                str(dict(row)),
            )
            check(
                "B: source kept",
                row["published_at_source"] == "item-date",
                str(dict(row)),
            )
        finally:
            conn.close()


def test_c_missing_date_is_null() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, search_id = make_db(Path(tmp))
        try:
            import_one(conn, search_id, announcement("nd-3"))
            row = conn.execute(
                "SELECT published_at, first_seen_at FROM listings "
                "WHERE avito_id = 'nd-3'"
            ).fetchone()
            check(
                "C: published_at is NULL",
                row["published_at"] is None,
                str(dict(row)),
            )
            check(
                "C: first_seen_at is set",
                bool(row["first_seen_at"]),
                str(dict(row)),
            )
            check(
                "C: first_seen_at not used as publication",
                row["published_at"] != row["first_seen_at"],
                str(dict(row)),
            )
        finally:
            conn.close()


def test_d_relative_dates() -> None:
    reference = datetime(2026, 12, 4, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    cases = {
        "сегодня": "2026-12-04T00:00:00+03:00",
        "вчера": "2026-12-03T00:00:00+03:00",
        "3 дня назад": "2026-12-01T00:00:00+03:00",
        "1 декабря": "2026-12-01T00:00:00+03:00",
    }
    for text, expected in cases.items():
        value, precision = probe.parse_published_at(text, reference)
        check(
            f"D: {text}",
            value == expected and precision == "day",
            f"{value} / {precision}",
        )
    value, precision = probe.parse_published_at("нет даты", reference)
    check("D: unknown text is NULL", value is None, str(value))


def test_e_no_detail_code() -> None:
    source = (ROOT / "public_search_probe.py").read_text(encoding="utf-8")
    check(
        "E: no detail CLI",
        "--detail-avito-id" not in source,
    )
    check(
        "E: no detail collector",
        "collect_detail_publication" not in source,
    )
    check(
        "E: no detail parser",
        "parse_detail_publication" not in source,
    )
    check(
        "E: no publication runner module",
        not (ROOT / "publication_runner.py").exists(),
    )
    app_source = (ROOT / "app.py").read_text(encoding="utf-8")
    check(
        "E: app does not start the runner",
        "publication_runner" not in app_source,
    )
    web_source = (ROOT / "web_app.py").read_text(encoding="utf-8")
    check(
        "E: no refresh endpoint",
        "refresh-publication" not in web_source,
    )
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check(
        "E: no refresh button",
        "refresh-publication" not in js,
    )


def test_f_legacy_rows_unchanged() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _ = make_db(Path(tmp))
        try:
            now = avito_db.utcnow()
            with conn:
                conn.execute(
                    "INSERT INTO listings("
                    "avito_id, title, price, url, location, published_at, "
                    "published_at_text, published_at_precision, "
                    "published_at_source, published_at_confidence, "
                    "first_seen_at, last_seen_at, status) VALUES("
                    "'legacy', 'Legacy', 100, 'https://www.avito.ru/item/legacy', "
                    "'Test', '2026-12-03T15:40:00+05:00', 'вчера в 15:40', "
                    "'minute', 'item-detail', 'high', ?, ?, 'active')",
                    (now, now),
                )
            avito_db.init_db(conn)
            row = conn.execute(
                "SELECT published_at, published_at_precision, "
                "published_at_source FROM listings WHERE avito_id = 'legacy'"
            ).fetchone()
            check(
                "F: legacy date unchanged",
                row["published_at"] == "2026-12-03T15:40:00+05:00"
                and row["published_at_precision"] == "minute"
                and row["published_at_source"] == "item-detail",
                str(dict(row)),
            )
        finally:
            conn.close()


def test_g_approximate_marker() -> None:
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check(
        "G: approximate marker",
        'source === "item-detail" ? "" : "~"' in js,
    )
    check(
        "G: marker documented",
        "approximate" in js,
    )


def test_h_import_does_not_touch_network() -> None:
    # The import path is pure SQLite: no Playwright, no HTTP client.
    source = (ROOT / "avito_db.py").read_text(encoding="utf-8")
    check(
        "H: no detail fetch in DB layer",
        "collect_detail_publication" not in source
        and "publication_runner" not in source,
    )
    check(
        "H: no queue writes",
        "_enqueue_publication_row" not in source,
    )


def main() -> int:
    test_a_no_queue_rows()
    test_b_date_from_search_page()
    test_c_missing_date_is_null()
    test_d_relative_dates()
    test_e_no_detail_code()
    test_f_legacy_rows_unchanged()
    test_g_approximate_marker()
    test_h_import_does_not_touch_network()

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
