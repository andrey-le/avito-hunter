#!/usr/bin/env python3
"""Tests A-C for the compact scheduler status cards."""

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
DB_PATH = TESTS_DIR / "_test_scheduler_ui.db"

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


def main() -> int:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    conn.close()

    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — the scheduler page uses the compact stats grid.
    response = client.get("/scheduler")
    check("A: scheduler page 200", response.status_code == 200, response.text)
    html = response.text
    check("A: scheduler status grid", 'id="scheduler-status"' in html)
    check(
        "A: compact stats class",
        'class="stats-grid scheduler-stats"' in html,
    )

    # B — the status endpoint still works.
    response = client.get("/api/scheduler/status")
    check("B: status API 200", response.status_code == 200, response.text)
    check("B: status running false", response.json()["running"] is False)

    # C — CSS keeps dashboard numbers large but scheduler values compact.
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    check("C: compact value rule", ".scheduler-stats .stat .value" in css)
    check("C: compact font size", "font-size: 16px" in css)
    check("C: compact font weight", "font-weight: 600" in css)
    check("C: compact wrapping", "overflow-wrap: anywhere" in css)
    check(
        "C: dashboard value size preserved",
        ".stat .value { font-size: 26px" in css,
    )
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("C: scheduler uses statCard", 'statCard("Работает"' in js)
    check("C: scheduler status target", '$("#scheduler-status")' in js)
    check(
        "C: scheduler error timestamps",
        "fmtDate(e.finished_at || e.started_at)" in js,
    )

    # D — warning-only scan rows are not shown as scheduler errors.
    conn = avito_db.connect(DB_PATH)
    try:
        with conn:
            conn.executemany(
                "INSERT INTO scan_history("
                "started_at, finished_at, status, errors"
                ") VALUES(?, ?, ?, ?)",
                [
                    (
                        "2026-12-23T08:00:00+00:00",
                        "2026-12-23T08:01:00+00:00",
                        "success",
                        json.dumps(["networkidle timeout"]),
                    ),
                    (
                        "2026-12-23T08:02:00+00:00",
                        "2026-12-23T08:03:00+00:00",
                        "success",
                        json.dumps(["warning: networkidle timeout"]),
                    ),
                    (
                        "2026-12-23T08:04:00+00:00",
                        "2026-12-23T08:05:00+00:00",
                        "failed",
                        json.dumps(["networkidle timeout", "boom"]),
                    ),
                    (
                        "2026-12-23T08:06:00+00:00",
                        "2026-12-23T08:07:00+00:00",
                        "failed",
                        json.dumps(["boom"]),
                    ),
                ],
            )
    finally:
        conn.close()
    response = client.get("/api/scheduler/status")
    errors = response.json()["last_errors"]
    check("D: warning-only hidden", len(errors) == 2, str(errors))
    check(
        "D: real errors kept",
        all("boom" in str(item.get("errors")) for item in errors),
        str(errors),
    )
    check(
        "D: warning stripped from mixed row",
        all("networkidle" not in str(item.get("errors")) for item in errors),
        str(errors),
    )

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
