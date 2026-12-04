#!/usr/bin/env python3
"""Security tests for NET-1: credentials never reach logs or history."""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import proxy_manager as pm  # noqa: E402
from scheduler import CollectorResult, Scheduler  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def null_logger() -> logging.Logger:
    logger = logging.getLogger("proxy-security-test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def test_sanitize() -> None:
    samples = [
        "http://user:pass@host:8080 failed",
        "socks5://login:secret@10.0.0.5:1080",
        "https://u:p@proxy.example.com:8443",
    ]
    for sample in samples:
        cleaned = pm.sanitize_proxy_text(sample)
        check(
            f"A: sanitized {sample.split('@')[0]}",
            "user:pass" not in cleaned
            and "login:secret" not in cleaned
            and "u:p@" not in cleaned,
            cleaned,
        )


def test_event_storage() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn = avito_db.connect(Path(tmp) / "security.db")
        avito_db.init_db(conn)
        try:
            entry = pm.parse_proxy_line(
                "http://user:pass@proxy.example.com:8080"
            )
            pm.record_proxy_event(
                conn,
                1,
                "search",
                entry,
                "error",
                "http://user:pass@proxy.example.com:8080 failed",
                switched=True,
                next_proxy=pm.parse_proxy_line("http://next:8080"),
                final_result="switched",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM proxy_events").fetchone()
            check(
                "B: proxy without credentials",
                row["proxy"] == "http://proxy.example.com:8080",
                str(dict(row)),
            )
            check(
                "B: error without credentials",
                "user:pass" not in (row["error"] or ""),
                str(dict(row)),
            )
            check(
                "B: next proxy without credentials",
                row["next_proxy"] == "http://next:8080",
                str(dict(row)),
            )
        finally:
            conn.close()


def test_scheduler_error_sanitized() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "security.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        try:
            search_id = avito_db.create_search(
                conn, "security", "https://example.test/1", 60
            )
            avito_db.set_proxy_settings(
                conn,
                list_text="http://user:pass@proxy.example.com:8080",
                mode="manual",
                selected="http://user:pass@proxy.example.com:8080",
            )
            avito_db.set_telegram_settings(
                conn,
                bot_name="bot",
                chat_id="1",
                enabled=True,
                notify_errors=True,
            )
            runner = lambda search_id, db_path, proxy_index=None: (
                CollectorResult(
                    8,
                    {
                        "id": 1,
                        "status": "failed",
                        "cards_found": 0,
                        "new_listings": 0,
                        "errors": "http://user:pass@proxy.example.com:8080 failed",
                    },
                    "http://user:pass@proxy.example.com:8080 failed",
                )
            )
            scheduler = Scheduler(
                db_path, runner=runner, delay_seconds=0, logger=null_logger()
            )
            search = avito_db.get_search(conn, search_id)
            scheduler._run_one_inner(conn, search)
            updated = avito_db.get_search(conn, search_id)
            check(
                "C: search last_error sanitized",
                "user:pass" not in (updated["last_error"] or ""),
                str(updated["last_error"]),
            )
            event = conn.execute(
                "SELECT * FROM proxy_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            check(
                "C: event error sanitized",
                "user:pass" not in (event["error"] or ""),
                str(dict(event)),
            )
            telegram = conn.execute(
                "SELECT payload_json FROM telegram_outbox "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            check(
                "C: telegram payload sanitized",
                telegram is not None
                and "user:pass" not in (telegram["payload_json"] or ""),
                str(dict(telegram) if telegram else None),
            )
        finally:
            conn.close()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    test_sanitize()
    test_event_storage()
    test_scheduler_error_sanitized()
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
