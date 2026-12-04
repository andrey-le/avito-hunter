#!/usr/bin/env python3
"""Tests for the automatic publication-time queue and runner."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import publication_runner  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def make_db(directory: Path) -> sqlite3.Connection:
    db_path = directory / "publication.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    return conn


def announcement(avito_id: str, precision: str = "day") -> dict:
    return {
        "id": avito_id,
        "title": f"Listing {avito_id}",
        "price": 100,
        "link": f"https://www.avito.ru/item/{avito_id}",
        "location": "Москва",
        "published_at": "2026-11-27T00:00:00+05:00",
        "published_at_text": "7 дней назад",
        "published_at_precision": precision,
        "published_at_source": "item-date",
        "published_at_confidence": "high",
        "date_candidates": [],
    }


def queue_row(conn: sqlite3.Connection, avito_id: str):
    return conn.execute(
        "SELECT * FROM publication_queue WHERE avito_id = ?", (avito_id,)
    ).fetchone()


def test_enqueue_on_import() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = make_db(Path(tmp))
        try:
            stats = avito_db.import_announcements(
                conn, [announcement("q-1")], scan_id=1
            )
            check("A: new listing", stats["new_listings"] == 1, str(stats))
            row = queue_row(conn, "q-1")
            check("A: queued", row is not None, str(dict(row) if row else None))
            check(
                "A: pending",
                row is not None and row["status"] == "pending",
                str(dict(row) if row else None),
            )
            check(
                "A: candidate listed",
                len(avito_db.list_publication_candidates(conn)) == 1,
            )
        finally:
            conn.close()


def test_runner_success() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "publication.db"
        conn = make_db(Path(tmp))
        try:
            avito_db.import_announcements(
                conn, [announcement("q-ok")], scan_id=1
            )
        finally:
            conn.close()

        calls: list[str] = []

        def fetcher(avito_id, db_path, **kwargs):
            calls.append(avito_id)
            return {"ok": True, "listing": {"avito_id": avito_id}}

        runner = publication_runner.PublicationRunner(
            db_path, fetcher=fetcher
        )
        summary = runner.run_cycle()
        check("B: processed", summary["processed"] == 1, str(summary))
        check("B: ok", summary["ok"] == 1, str(summary))
        check("B: fetcher called", calls == ["q-ok"], str(calls))
        conn = avito_db.connect(db_path)
        try:
            row = queue_row(conn, "q-ok")
            check(
                "B: done",
                row is not None and row["status"] == "done",
                str(dict(row) if row else None),
            )
        finally:
            conn.close()


def test_runner_blocked() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "publication.db"
        conn = make_db(Path(tmp))
        try:
            avito_db.import_announcements(
                conn, [announcement("q-blocked")], scan_id=1
            )
        finally:
            conn.close()

        def fetcher(avito_id, db_path, **kwargs):
            return {
                "ok": False,
                "error_code": "http_blocked",
                "error": "HTTP 439",
            }

        runner = publication_runner.PublicationRunner(
            db_path, fetcher=fetcher
        )
        summary = runner.run_cycle()
        check("C: blocked", summary["blocked"] == 1, str(summary))
        conn = avito_db.connect(db_path)
        try:
            row = queue_row(conn, "q-blocked")
            check(
                "C: status blocked",
                row is not None and row["status"] == "blocked",
                str(dict(row) if row else None),
            )
            check(
                "C: attempts",
                row is not None and row["attempts"] == 1,
                str(dict(row) if row else None),
            )
            check(
                "C: retry scheduled",
                row is not None and bool(row["next_attempt_at"]),
                str(dict(row) if row else None),
            )
            check(
                "C: not a candidate yet",
                len(avito_db.list_publication_candidates(conn)) == 0,
            )
        finally:
            conn.close()


def test_runner_not_found_and_missing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "publication.db"
        conn = make_db(Path(tmp))
        try:
            avito_db.import_announcements(
                conn,
                [announcement("q-nf"), announcement("q-missing")],
                scan_id=1,
            )
        finally:
            conn.close()

        def fetcher(avito_id, db_path, **kwargs):
            if avito_id == "q-nf":
                return {
                    "ok": False,
                    "error_code": "publication_not_found",
                    "error": "not found",
                }
            return {
                "ok": False,
                "error_code": "listing_not_found",
                "error": "missing",
            }

        runner = publication_runner.PublicationRunner(
            db_path, fetcher=fetcher
        )
        summary = runner.run_cycle()
        check("D: processed two", summary["processed"] == 2, str(summary))
        conn = avito_db.connect(db_path)
        try:
            nf = queue_row(conn, "q-nf")
            missing = queue_row(conn, "q-missing")
            check(
                "D: not found blocked",
                nf is not None and nf["status"] == "blocked",
                str(dict(nf) if nf else None),
            )
            check(
                "D: missing failed",
                missing is not None and missing["status"] == "failed",
                str(dict(missing) if missing else None),
            )
        finally:
            conn.close()


def test_runner_skips_when_collector_busy() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "publication.db"
        conn = make_db(Path(tmp))
        try:
            avito_db.import_announcements(
                conn, [announcement("q-busy")], scan_id=1
            )
        finally:
            conn.close()

        import threading

        guard = threading.Lock()
        guard.acquire()
        calls: list[str] = []

        def fetcher(avito_id, db_path, **kwargs):
            calls.append(avito_id)
            return {"ok": True}

        runner = publication_runner.PublicationRunner(
            db_path, fetcher=fetcher, run_guard=guard
        )
        summary = runner.run_cycle()
        check("E: skipped", summary["skipped"] == 1, str(summary))
        check("E: fetcher not called", calls == [], str(calls))
        guard.release()


def main() -> int:
    test_enqueue_on_import()
    test_runner_success()
    test_runner_blocked()
    test_runner_not_found_and_missing()
    test_runner_skips_when_collector_busy()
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
