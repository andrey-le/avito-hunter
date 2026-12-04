#!/usr/bin/env python3
"""Tests for exact publication time extraction and storage."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import public_search_probe  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
REFERENCE = datetime(2026, 12, 4, 10, 0, tzinfo=timezone(timedelta(hours=5)))


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def parse(text: str):
    return public_search_probe.parse_detail_publication(text, REFERENCE)


def test_parser() -> None:
    cases = [
        (
            "№ 8504730810 · вчера в 15:40 · 76 просмотров (+10 сегодня)",
            "2026-12-03T15:40:00+05:00",
            "вчера в 15:40",
        ),
        (
            "№ 8504730810 · сегодня в 09:05 · 3 просмотра",
            "2026-12-04T09:05:00+05:00",
            "сегодня в 09:05",
        ),
        (
            "№ 8504730810 · 3 декабря в 18:20 · 10 просмотров",
            "2026-12-03T18:20:00+05:00",
            "3 декабря в 18:20",
        ),
        (
            "№ 8504730810 · 03.12.2026, 15:40 · 10 просмотров",
            "2026-12-03T15:40:00+05:00",
            "03.12.2026, 15:40",
        ),
        (
            "№ 8504730810 · 3 дня назад в 15:40 · 10 просмотров",
            "2026-12-01T15:40:00+05:00",
            "3 дня назад в 15:40",
        ),
    ]
    for text, expected_at, expected_text in cases:
        parsed = parse(text)
        check(
            f"parse: {expected_text}",
            parsed is not None
            and parsed["published_at"] == expected_at
            and parsed["published_at_text"] == expected_text
            and parsed["published_at_precision"] == "minute"
            and parsed["published_at_source"] == "item-detail",
            str(parsed),
        )
    check("parse: no footer", parse("обычная страница без строки") is None)
    check(
        "parse: invalid time",
        parse("№ 1 · вчера в 25:99 · 1 просмотр") is None,
    )


def make_db(directory: Path) -> sqlite3.Connection:
    db_path = directory / "detail.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    conn.execute(
        """
        INSERT INTO listings(
            avito_id, title, url, published_at, published_at_text,
            published_at_precision, published_at_source,
            published_at_confidence, first_seen_at, last_seen_at, raw_json
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "8504730810",
            "Маршрутизатор MikroTik SXT Lite5",
            "https://www.avito.ru/onohino/example_8504730810",
            "2026-12-03T00:00:00+05:00",
            "вчера",
            "day",
            "item-date",
            "high",
            "2026-12-04T09:13:47+05:00",
            "2026-12-04T09:13:47+05:00",
            json.dumps(
                {
                    "published_at": "2026-12-03T00:00:00+05:00",
                    "published_at_text": "вчера",
                    "published_at_precision": "day",
                    "date_candidates": [
                        {
                            "published_at": "2026-12-03T00:00:00+05:00",
                            "text": "вчера",
                            "precision": "day",
                            "source": "item-date",
                            "confidence": "high",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        ),
    )
    conn.commit()
    return conn


def test_storage() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = make_db(Path(tmp))
        try:
            updated = avito_db.set_listing_published_at(
                conn,
                "8504730810",
                "2026-12-03T15:40:00+05:00",
                "вчера в 15:40",
            )
            check(
                "storage: exact value",
                updated is not None
                and updated["published_at"] == "2026-12-03T15:40:00+05:00"
                and updated["published_at_precision"] == "minute"
                and updated["published_at_source"] == "item-detail",
                str(updated),
            )
            raw = json.loads(updated["raw_json"])
            check(
                "storage: raw_json updated",
                raw["published_at"] == "2026-12-03T15:40:00+05:00"
                and raw["date_candidates"][0]["precision"] == "minute",
                str(raw.get("date_candidates")),
            )

            existing = conn.execute(
                "SELECT * FROM listings WHERE avito_id = ?", ("8504730810",)
            ).fetchone()
            common = {
                "published_at": "2026-12-03T00:00:00+05:00",
                "published_at_text": "вчера",
                "published_at_precision": "day",
                "published_at_source": "item-date",
                "published_at_confidence": "high",
            }
            kept = avito_db.prefer_published_at(existing, common)
            check(
                "storage: prefer minute over day",
                kept["published_at"] == "2026-12-03T15:40:00+05:00"
                and kept["published_at_precision"] == "minute",
                str(kept),
            )

            conn.execute(
                """
                UPDATE listings
                SET published_at = ?, published_at_text = ?,
                    published_at_precision = ?, published_at_source = ?,
                    published_at_confidence = ?, price = 555
                WHERE avito_id = ?
                """,
                (
                    "2026-12-03T00:00:00+05:00",
                    "вчера",
                    "day",
                    "item-date",
                    "high",
                    "8504730810",
                ),
            )
            conn.commit()
            after = conn.execute(
                "SELECT published_at, published_at_precision, price "
                "FROM listings WHERE avito_id = ?",
                ("8504730810",),
            ).fetchone()
            check(
                "storage: trigger protects minute",
                after["published_at"] == "2026-12-03T15:40:00+05:00"
                and after["published_at_precision"] == "minute"
                and after["price"] == 555,
                str(dict(after)),
            )
        finally:
            conn.close()


def test_cli() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "public_search_probe.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check(
        "cli: --detail-avito-id",
        result.returncode == 0 and "--detail-avito-id" in result.stdout,
        result.stdout[-300:],
    )


def test_json_ld_preference() -> None:
    prefer = public_search_probe.prefer_recent_json_ld_date
    check(
        "json-ld: newer date wins",
        prefer(
            "2026-11-27T00:00:00+05:00",
            "day",
            "2026-12-04T00:00:00+05:00",
            "day",
        )
        == ("2026-12-04T00:00:00+05:00", "day", "json_ld.validFrom"),
    )
    check(
        "json-ld: one day is not enough",
        prefer(
            "2026-12-03T00:00:00+05:00",
            "day",
            "2026-12-04T00:00:00+05:00",
            "day",
        )
        == ("2026-12-03T00:00:00+05:00", "day", None),
    )
    check(
        "json-ld: minute precision kept",
        prefer(
            "2026-12-03T15:40:00+05:00",
            "minute",
            "2026-12-04T00:00:00+05:00",
            "day",
        )
        == ("2026-12-03T15:40:00+05:00", "minute", None),
    )
    check(
        "json-ld: no candidate",
        prefer("2026-11-27T00:00:00+05:00", "day", None, None)
        == ("2026-11-27T00:00:00+05:00", "day", None),
    )


def main() -> int:
    test_parser()
    test_storage()
    test_cli()
    test_json_ld_preference()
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
