#!/usr/bin/env python3
"""Tests A-F for dashboard scan-event ordering and timezone."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_dashboard_events.db"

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


def add_scan(
    conn,
    started_at: str,
    finished_at: str | None,
    status: str,
    errors: list[str] | None = None,
    cards: int = 0,
    new: int = 0,
) -> int:
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO scan_history(
                started_at, finished_at, status, cards_found, new_listings,
                errors
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                started_at,
                finished_at,
                status,
                cards,
                new,
                json.dumps(errors or [], ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)


def main() -> int:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.set_display_timezone(conn, "Europe/Moscow")

    # id 1 — success at 10:01.
    add_scan(
        conn,
        "2026-12-02T10:00:00+00:00",
        "2026-12-02T10:01:00+00:00",
        "success",
        cards=10,
        new=2,
    )
    # id 2 — error at 11:02.
    add_scan(
        conn,
        "2026-12-02T11:00:00+00:00",
        "2026-12-02T11:02:00+00:00",
        "failed",
        errors=["boom"],
    )
    # id 3 — success at 12:01.
    add_scan(
        conn,
        "2026-12-02T12:00:00+00:00",
        "2026-12-02T12:01:00+00:00",
        "success",
        cards=20,
        new=3,
    )
    # id 4 — error at the same 12:01; id must break the tie.
    add_scan(
        conn,
        "2026-12-02T12:00:00+00:00",
        "2026-12-02T12:01:00+00:00",
        "error",
        errors=["same time"],
    )
    # id 5 — success at 09:01.
    add_scan(
        conn,
        "2026-12-02T09:00:00+00:00",
        "2026-12-02T09:01:00+00:00",
        "success",
        cards=5,
        new=1,
    )
    # id 6 — failed without finished_at; event_at falls back to started_at.
    add_scan(
        conn,
        "2026-12-02T08:00:00+00:00",
        None,
        "failed",
        errors=["no finish"],
    )

    events = avito_db.get_recent_events(conn)
    scan_events = events["scan_events"]
    ids = [item["id"] for item in scan_events]
    check("A: mixed events sorted", ids == [4, 3, 2, 1, 5, 6], str(ids))
    check(
        "A: same time id desc",
        ids.index(4) < ids.index(3),
        str(ids),
    )
    check(
        "A: event kinds",
        [item["event_kind"] for item in scan_events]
        == ["error", "success", "error", "success", "success", "error"],
        str([item["event_kind"] for item in scan_events]),
    )
    check(
        "A: event_at fallback",
        scan_events[-1]["event_at"] == "2026-12-02T08:00:00+00:00",
        str(scan_events[-1]),
    )
    check(
        "A: legacy errors list kept",
        len(events["errors"]) == 3,
        str(len(events["errors"])),
    )
    check(
        "A: legacy completed list kept",
        len(events["completed_scans"]) == 3,
        str(len(events["completed_scans"])),
    )

    # B — API returns the same order and localized event_at.
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.get("/api/stats")
    check("B: stats 200", response.status_code == 200, response.text)
    api_events = response.json()["events"]["scan_events"]
    check(
        "B: API order",
        [item["id"] for item in api_events] == [4, 3, 2, 1, 5, 6],
        str([item["id"] for item in api_events]),
    )
    check(
        "B: Moscow time",
        api_events[0]["event_at"] == "2026-12-02T15:01:00+03:00",
        str(api_events[0]["event_at"]),
    )
    check(
        "B: fallback localized",
        api_events[-1]["event_at"] == "2026-12-02T11:00:00+03:00",
        str(api_events[-1]["event_at"]),
    )

    # C — limit is applied after the combined sort.
    for index in range(12):
        add_scan(
            conn,
            f"2026-12-03T00:{index:02d}:00+00:00",
            f"2026-12-03T00:{index:02d}:30+00:00",
            "success",
            cards=1,
            new=0,
        )
    limited = avito_db.get_recent_events(conn)["scan_events"]
    check("C: limit 10", len(limited) == 10, str(len(limited)))
    check(
        "C: newest first",
        limited[0]["event_at"] == "2026-12-03T00:11:30+00:00",
        str(limited[0]),
    )

    # D — UI uses the combined list and event_at.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("D: combined container", 'id="events-scan-events"' in html)
    check("D: old errors container removed", 'id="events-errors"' not in html)
    check("D: old scans container removed", 'id="events-scans"' not in html)
    check("D: JS uses scan_events", "e.scan_events" in js)
    check("D: JS uses event_at", "fmtDate(x.event_at)" in js)
    check("D: JS uses event_kind", 'x.event_kind === "error"' in js)

    # E — no timezone double conversion.
    check(
        "E: API offset",
        api_events[0]["event_at"].endswith("+03:00"),
        str(api_events[0]["event_at"]),
    )
    check(
        "E: SQLite UTC",
        conn.execute(
            "SELECT finished_at FROM scan_history WHERE id = 4"
        ).fetchone()["finished_at"]
        == "2026-12-02T12:01:00+00:00",
    )

    # F — integrity.
    check(
        "F: integrity",
        conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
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
