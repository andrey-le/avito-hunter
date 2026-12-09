#!/usr/bin/env python3
"""Tests for the random polling-interval jitter (NET-2)."""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def make_db(directory: Path):
    db_path = directory / "jitter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "jitter", "https://example.test/1", 10
    )
    return conn, db_path, search_id


def test_settings() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _, _ = make_db(Path(tmp))
        try:
            check(
                "A: default zero",
                avito_db.get_schedule_jitter_seconds(conn) == 0,
            )
            check(
                "A: set 30",
                avito_db.set_schedule_jitter_seconds(conn, 30) == 30
                and avito_db.get_schedule_jitter_seconds(conn) == 30,
            )
            for value in (-1, 3601):
                try:
                    avito_db.set_schedule_jitter_seconds(conn, value)
                    check(f"A: reject {value}", False)
                except ValueError:
                    check(f"A: reject {value}", True)
        finally:
            conn.close()


def test_update_search_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _, search_id = make_db(Path(tmp))
        try:
            finished = "2026-12-04T12:00:00+00:00"
            avito_db.set_schedule_jitter_seconds(conn, 0)
            avito_db.update_search_run(
                conn, search_id, "success", finished_at=finished
            )
            row = avito_db.get_search(conn, search_id)
            check(
                "B: zero jitter exact",
                row["next_run_at"] == "2026-12-04T12:10:00+00:00",
                str(row["next_run_at"]),
            )

            avito_db.set_schedule_jitter_seconds(conn, 60)
            with patch.object(avito_db, "_jitter_offset", return_value=30):
                avito_db.update_search_run(
                    conn, search_id, "success", finished_at=finished
                )
            row = avito_db.get_search(conn, search_id)
            check(
                "B: positive offset",
                row["next_run_at"] == "2026-12-04T12:10:30+00:00",
                str(row["next_run_at"]),
            )

            with patch.object(avito_db, "_jitter_offset", return_value=-30):
                avito_db.update_search_run(
                    conn, search_id, "success", finished_at=finished
                )
            row = avito_db.get_search(conn, search_id)
            check(
                "B: negative offset",
                row["next_run_at"] == "2026-12-04T12:09:30+00:00",
                str(row["next_run_at"]),
            )

            avito_db.update_search(conn, search_id, interval_minutes=1)
            with patch.object(avito_db, "_jitter_offset", return_value=-3600):
                avito_db.update_search_run(
                    conn, search_id, "success", finished_at=finished
                )
            row = avito_db.get_search(conn, search_id)
            check(
                "B: floor one second",
                row["next_run_at"] == "2026-12-04T12:00:01+00:00",
                str(row["next_run_at"]),
            )
        finally:
            conn.close()


def test_update_search_interval() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _, search_id = make_db(Path(tmp))
        try:
            avito_db.set_schedule_jitter_seconds(conn, 60)
            with patch.object(avito_db, "_jitter_offset", return_value=30):
                avito_db.update_search(
                    conn, search_id, interval_minutes=5
                )
            row = avito_db.get_search(conn, search_id)
            delta = (
                datetime.fromisoformat(row["next_run_at"])
                - datetime.fromisoformat(row["updated_at"])
            ).total_seconds()
            check(
                "C: interval change jitter",
                delta == 330,
                f"{delta} {row['next_run_at']} {row['updated_at']}",
            )
        finally:
            conn.close()


def test_api() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "jitter_api.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        conn.close()
        client = TestClient(web_app.create_app(db_path, start_scheduler=False, auth_required=False))
        response = client.get("/api/settings/schedule")
        check("D: get default", response.status_code == 200, response.text)
        check(
            "D: default zero",
            response.json()["jitter_seconds"] == 0,
            response.text,
        )
        response = client.put(
            "/api/settings/schedule", json={"jitter_seconds": 45}
        )
        check("D: put", response.status_code == 200, response.text)
        check(
            "D: put value",
            response.json()["jitter_seconds"] == 45,
            response.text,
        )
        response = client.put(
            "/api/settings/schedule", json={"jitter_seconds": 3601}
        )
        check(
            "D: reject too large",
            response.status_code == 422,
            response.text,
        )


def main() -> int:
    test_settings()
    test_update_search_run()
    test_update_search_interval()
    test_api()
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
