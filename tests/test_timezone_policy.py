#!/usr/bin/env python3
"""Tests A–N for the CP-4 timezone policy.

The tests never call Avito, Telegram or an AI provider.  They use temporary
databases, fixed timestamps and explicit timezones, so the result does not
depend on the host timezone.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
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

import app_time  # noqa: E402
import avito_db  # noqa: E402
import public_search_probe as probe  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import telegram_notifier  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

MSK = ZoneInfo("Europe/Moscow")
UTC = ZoneInfo("UTC")
HEL = ZoneInfo("Europe/Helsinki")
NY = ZoneInfo("America/New_York")
YEKB = ZoneInfo("Asia/Yekaterinburg")


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def parse(text: str, reference: datetime):
    return probe.parse_published_at(text, reference)


def fresh_db(directory: Path) -> tuple[object, Path]:
    db_path = directory / "tz.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    return conn, db_path


# ----------------------------------------------------------------------
# A — app_time primitives
# ----------------------------------------------------------------------
def test_a_primitives() -> None:
    check("A: default timezone", app_time.DEFAULT_TIMEZONE == "Europe/Moscow")
    check("A: valid name", app_time.is_valid_timezone("Europe/Helsinki"))
    check("A: invalid name", not app_time.is_valid_timezone("Bad/Zone"))
    check("A: empty name", not app_time.is_valid_timezone(""))
    check(
        "A: load valid",
        app_time.load_timezone("Europe/Helsinki").key == "Europe/Helsinki",
    )
    check(
        "A: load invalid falls back",
        app_time.load_timezone("Bad/Zone").key == "Europe/Moscow",
    )
    check(
        "A: load missing falls back",
        app_time.load_timezone(None).key == "Europe/Moscow",
    )
    check(
        "A: to_app_tz",
        app_time.to_app_tz(
            datetime(2026, 12, 2, 19, 19, 59, tzinfo=timezone.utc), MSK
        ).isoformat()
        == "2026-12-02T22:19:59+03:00",
    )
    check(
        "A: to_utc",
        app_time.to_utc(
            datetime(2026, 12, 2, 22, 19, 59, tzinfo=MSK)
        ).isoformat()
        == "2026-12-02T19:19:59+00:00",
    )
    check(
        "A: naive treated as UTC",
        app_time.to_app_tz(datetime(2026, 12, 2, 19, 0), MSK).isoformat()
        == "2026-12-02T22:00:00+03:00",
    )
    check(
        "A: localize_instant shifts",
        app_time.localize_instant("2026-12-03T00:00:00+05:00", MSK)
        == "2026-12-02T22:00:00+03:00",
    )
    check(
        "A: localize_source keeps wall clock",
        app_time.localize_source("2026-12-03T00:00:00+05:00", MSK)
        == "2026-12-03T00:00:00+03:00",
    )
    check(
        "A: localize_source keeps minute",
        app_time.localize_source("2026-12-03T15:40:00+05:00", MSK)
        == "2026-12-03T15:40:00+03:00",
    )
    check(
        "A: format_datetime",
        app_time.format_datetime("2026-12-02T19:19:59+00:00", MSK)
        == "2026-12-02 22:19",
    )
    check(
        "A: format_datetime invalid",
        app_time.format_datetime("not a date", MSK) == "not a date",
    )


# ----------------------------------------------------------------------
# B — relative dates use the reference timezone, not the host
# ----------------------------------------------------------------------
def test_b_relative_dates() -> None:
    # 23:30 UTC on 31 December is already 1 January in Moscow.
    utc_ref = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    msk_ref = utc_ref.astimezone(MSK)
    check(
        "B: UTC today",
        parse("сегодня", utc_ref) == ("2026-12-31T00:00:00+00:00", "day"),
        str(parse("сегодня", utc_ref)),
    )
    check(
        "B: Moscow today crosses the year",
        parse("сегодня", msk_ref) == ("2027-01-01T00:00:00+03:00", "day"),
        str(parse("сегодня", msk_ref)),
    )
    check(
        "B: Moscow yesterday",
        parse("вчера", msk_ref) == ("2026-12-31T00:00:00+03:00", "day"),
        str(parse("вчера", msk_ref)),
    )
    check(
        "B: Moscow day before yesterday",
        parse("позавчера", msk_ref) == ("2026-12-30T00:00:00+03:00", "day"),
        str(parse("позавчера", msk_ref)),
    )
    # New York is still 31 December when Moscow is already 1 January.
    ny_ref = utc_ref.astimezone(NY)
    check(
        "B: New York today",
        parse("сегодня", ny_ref) == ("2026-12-31T00:00:00-05:00", "day"),
        str(parse("сегодня", ny_ref)),
    )
    # Midnight crossing: 00:30 local means "вчера" is the previous date.
    midnight_ref = datetime(2026, 12, 4, 0, 30, tzinfo=MSK)
    check(
        "B: midnight crossing",
        parse("вчера", midnight_ref) == ("2026-12-03T00:00:00+03:00", "day"),
        str(parse("вчера", midnight_ref)),
    )
    # A date without a year that lies in the future belongs to the last year.
    january_ref = datetime(2026, 1, 5, 12, 0, tzinfo=MSK)
    check(
        "B: date without year rolls back",
        parse("3 декабря", january_ref) == ("2025-12-03T00:00:00+03:00", "day"),
        str(parse("3 декабря", january_ref)),
    )
    # Leap year.
    leap_ref = datetime(2028, 3, 1, 12, 0, tzinfo=MSK)
    check(
        "B: leap day",
        parse("29 февраля", leap_ref) == ("2028-02-29T00:00:00+03:00", "day"),
        str(parse("29 февраля", leap_ref)),
    )
    # Year start.
    new_year_ref = datetime(2027, 1, 1, 10, 0, tzinfo=MSK)
    check(
        "B: year start yesterday",
        parse("вчера", new_year_ref) == ("2026-12-31T00:00:00+03:00", "day"),
        str(parse("вчера", new_year_ref)),
    )


# ----------------------------------------------------------------------
# C — ISO timestamps with an offset keep the absolute moment
# ----------------------------------------------------------------------
def test_c_iso_dates() -> None:
    ref = datetime(2026, 12, 4, 10, 0, tzinfo=MSK)
    check(
        "C: ISO with offset",
        parse("2026-12-04T15:40:00+03:00", ref)
        == ("2026-12-04T15:40:00+03:00", "minute"),
        str(parse("2026-12-04T15:40:00+03:00", ref)),
    )
    check(
        "C: ISO Z converted",
        parse("2026-12-04T12:40:00Z", ref)
        == ("2026-12-04T15:40:00+03:00", "minute"),
        str(parse("2026-12-04T12:40:00Z", ref)),
    )
    check(
        "C: ISO naive uses reference",
        parse("2026-12-04T15:40:00", ref)
        == ("2026-12-04T15:40:00+03:00", "minute"),
        str(parse("2026-12-04T15:40:00", ref)),
    )
    check(
        "C: date only",
        parse("2026-12-04", ref) == ("2026-12-04T00:00:00+03:00", "day"),
        str(parse("2026-12-04", ref)),
    )


# ----------------------------------------------------------------------
# D — DST transitions
# ----------------------------------------------------------------------
def test_d_dst() -> None:
    # Helsinki spring forward: 2026-03-29 03:00 EET -> 04:00 EEST.
    spring = datetime(2026, 3, 29, 5, 0, tzinfo=HEL)
    check(
        "D: Helsinki spring 3h back",
        parse("3 часа назад", spring)
        == ("2026-03-29T01:00:00+02:00", "hour"),
        str(parse("3 часа назад", spring)),
    )
    check(
        "D: Helsinki spring today",
        parse("сегодня", spring) == ("2026-03-29T00:00:00+02:00", "day"),
        str(parse("сегодня", spring)),
    )
    # Helsinki fall back: 2026-10-25 04:00 EEST -> 03:00 EET.
    fall = datetime(2026, 10, 25, 5, 0, tzinfo=HEL)
    check(
        "D: Helsinki fall 3h back",
        parse("3 часа назад", fall)
        == ("2026-10-25T03:00:00+03:00", "hour"),
        str(parse("3 часа назад", fall)),
    )
    check(
        "D: Helsinki fall yesterday",
        parse("вчера", fall) == ("2026-10-24T00:00:00+03:00", "day"),
        str(parse("вчера", fall)),
    )
    # New York spring forward: 2026-03-08 02:00 EST -> 03:00 EDT.
    ny_spring = datetime(2026, 3, 8, 6, 0, tzinfo=NY)
    check(
        "D: New York spring 3h back",
        parse("3 часа назад", ny_spring)
        == ("2026-03-08T03:00:00-04:00", "hour"),
        str(parse("3 часа назад", ny_spring)),
    )
    # New York fall back: 2026-11-01 02:00 EDT -> 01:00 EST.
    ny_fall = datetime(2026, 11, 1, 5, 0, tzinfo=NY)
    check(
        "D: New York fall 3h back",
        parse("3 часа назад", ny_fall)
        == ("2026-11-01T02:00:00-05:00", "hour"),
        str(parse("3 часа назад", ny_fall)),
    )
    # A day-precision date keeps the local calendar date across a transition.
    check(
        "D: day precision across DST",
        parse("вчера", spring) == ("2026-03-28T00:00:00+02:00", "day"),
        str(parse("вчера", spring)),
    )


# ----------------------------------------------------------------------
# E — nonexistent local midnight is documented, not fatal
# ----------------------------------------------------------------------
def test_e_nonexistent_midnight() -> None:
    santiago = ZoneInfo("America/Santiago")
    # Chile starts DST at 00:00 on 2026-09-06: local midnight does not exist.
    value = app_time.start_of_day(date(2026, 9, 6), santiago)
    check(
        "E: nonexistent midnight is a valid instant",
        value.utcoffset() is not None,
        value.isoformat(),
    )
    check(
        "E: nonexistent midnight keeps the date",
        value.date() == date(2026, 9, 6),
        value.isoformat(),
    )
    check(
        "E: nonexistent midnight uses the pre-transition offset",
        value.isoformat() == "2026-09-06T00:00:00-04:00",
        value.isoformat(),
    )


# ----------------------------------------------------------------------
# F — the collector never reads the host timezone
# ----------------------------------------------------------------------
def test_f_no_host_timezone() -> None:
    source = (ROOT / "public_search_probe.py").read_text(encoding="utf-8")
    check(
        "F: no datetime.now().astimezone()",
        "datetime.now().astimezone()" not in source,
    )
    check("F: no date.today()", "date.today()" not in source)
    check(
        "F: collector accepts --timezone",
        '"--timezone"' in source,
    )
    runner = (ROOT / "publication_runner.py").read_text(encoding="utf-8")
    check(
        "F: runner passes timezone_name",
        "timezone_name=timezone_name" in runner,
    )
    scheduler_source = (ROOT / "scheduler.py").read_text(encoding="utf-8")
    check(
        "F: scheduler passes timezone_name",
        "timezone_name=timezone_name" in scheduler_source,
    )


# ----------------------------------------------------------------------
# G — the same input gives the same result under different process TZ
# ----------------------------------------------------------------------
def test_g_process_tz_independence() -> None:
    script = (
        "import sys; sys.path.insert(0, r'%s');"
        "from datetime import datetime;"
        "from zoneinfo import ZoneInfo;"
        "import public_search_probe as p;"
        "ref = datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo('UTC'));"
        "print(p.parse_published_at('сегодня', ref)[0])"
    ) % str(ROOT)
    outputs = []
    for tz_name in ("UTC", "Europe/Moscow", "Europe/Helsinki", "America/New_York"):
        env = dict(os.environ)
        env["TZ"] = tz_name
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
        )
        outputs.append(result.stdout.strip())
    check(
        "G: identical under four TZ values",
        len(set(outputs)) == 1 and outputs[0] == "2026-12-31T00:00:00+00:00",
        str(outputs),
    )


# ----------------------------------------------------------------------
# H — the scheduler passes the current setting to the collector
# ----------------------------------------------------------------------
def test_h_scheduler_command() -> None:
    command = scheduler_module.collector_command(
        7, Path("db.sqlite"), timezone_name="Europe/Helsinki"
    )
    check(
        "H: timezone flag",
        "--timezone" in command
        and command[command.index("--timezone") + 1] == "Europe/Helsinki",
        str(command),
    )
    command = scheduler_module.collector_command(7, Path("db.sqlite"))
    check("H: no flag by default", "--timezone" not in command, str(command))

    with tempfile.TemporaryDirectory() as tmp:
        conn, db_path = fresh_db(Path(tmp))
        try:
            avito_db.set_display_timezone(conn, "Europe/Helsinki")
        finally:
            conn.close()

        captured: list[list[str]] = []

        class FakePopen:
            def __init__(self, command, **kwargs):
                captured.append(list(command))
                self.returncode = 0

            def wait(self, timeout=None):
                return 0

        original = scheduler_module.subprocess.Popen
        scheduler_module.subprocess.Popen = FakePopen
        try:
            scheduler_module._run_collector_impl(
                1,
                db_path,
                timeout_seconds=5,
                collector_log_path=Path(tmp) / "collector.log",
            )
            conn = avito_db.connect(db_path)
            try:
                avito_db.set_display_timezone(conn, "America/New_York")
            finally:
                conn.close()
            scheduler_module._run_collector_impl(
                1,
                db_path,
                timeout_seconds=5,
                collector_log_path=Path(tmp) / "collector.log",
            )
        finally:
            scheduler_module.subprocess.Popen = original

        check("H: two commands", len(captured) == 2, str(len(captured)))
        first = captured[0] if captured else []
        second = captured[1] if len(captured) > 1 else []
        check(
            "H: first uses saved timezone",
            "--timezone" in first
            and first[first.index("--timezone") + 1] == "Europe/Helsinki",
            str(first),
        )
        check(
            "H: change applies without restart",
            "--timezone" in second
            and second[second.index("--timezone") + 1] == "America/New_York",
            str(second),
        )


# ----------------------------------------------------------------------
# I — the publication runner passes the current timezone
# ----------------------------------------------------------------------
def test_i_publication_runner() -> None:
    import publication_runner

    with tempfile.TemporaryDirectory() as tmp:
        conn, db_path = fresh_db(Path(tmp))
        try:
            avito_db.set_display_timezone(conn, "Europe/Helsinki")
            avito_db.import_announcements(
                conn,
                [
                    {
                        "id": "tz-pub",
                        "title": "TZ publication",
                        "price": 100,
                        "link": "https://www.avito.ru/item/tz-pub",
                        "location": "Москва",
                        "published_at": "2026-11-27T00:00:00+05:00",
                        "published_at_text": "7 дней назад",
                        "published_at_precision": "day",
                        "published_at_source": "item-date",
                        "published_at_confidence": "high",
                        "date_candidates": [],
                    }
                ],
                scan_id=1,
            )
        finally:
            conn.close()

        seen: list[dict] = []

        def fetcher(avito_id, db_path, **kwargs):
            seen.append(kwargs)
            return {"ok": True}

        runner = publication_runner.PublicationRunner(db_path, fetcher=fetcher)
        runner.run_cycle()
        check("I: fetcher called", len(seen) == 1, str(seen))
        check(
            "I: timezone passed",
            seen and seen[0].get("timezone_name") == "Europe/Helsinki",
            str(seen),
        )


# ----------------------------------------------------------------------
# J — Telegram error time is localized
# ----------------------------------------------------------------------
def test_j_telegram_time() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _ = fresh_db(Path(tmp))
        try:
            avito_db.set_display_timezone(conn, "Europe/Moscow")
            avito_db.set_telegram_settings(
                conn,
                bot_name="b",
                chat_id="1",
                enabled=True,
                notify_errors=True,
                notify_429=True,
            )
            search = avito_db.create_search(
                conn, "S", "https://example.test/1", 60
            )
            row = avito_db.get_search(conn, search)
            with conn:
                telegram_notifier.enqueue_search_error(
                    conn, row, "boom", 1, "2026-12-02T10:00:00+00:00"
                )
                telegram_notifier.enqueue_http_429(
                    conn, row, "HTTP 429", "2026-12-02T10:00:00+00:00"
                )
            payloads = [
                __import__("json").loads(item["payload_json"])
                for item in conn.execute(
                    "SELECT payload_json FROM telegram_outbox "
                    "WHERE event_type IN ('search_error', 'http_429')"
                )
            ]
            check(
                "J: two events",
                len(payloads) == 2,
                str(payloads),
            )
            check(
                "J: localized time",
                all(item["time"] == "2026-12-02 13:00" for item in payloads),
                str(payloads),
            )
        finally:
            conn.close()


# ----------------------------------------------------------------------
# K — API payloads: instants shift, source dates keep the wall clock
# ----------------------------------------------------------------------
def test_k_localize_payload() -> None:
    payload = {
        "first_seen_at": "2026-12-02T19:19:59+00:00",
        "published_at": "2026-12-03T00:00:00+05:00",
        "published_at_precision": "day",
        "nested": [{"analyzed_at": "2026-12-02T19:19:59+00:00"}],
    }
    localized = avito_db.localize_payload(payload, MSK)
    check(
        "K: instant converted",
        localized["first_seen_at"] == "2026-12-02T22:19:59+03:00",
        localized["first_seen_at"],
    )
    check(
        "K: source date keeps the day",
        localized["published_at"] == "2026-12-03T00:00:00+03:00",
        localized["published_at"],
    )
    check(
        "K: nested instant converted",
        localized["nested"][0]["analyzed_at"] == "2026-12-02T22:19:59+03:00",
        localized["nested"][0]["analyzed_at"],
    )
    check(
        "K: original payload untouched",
        payload["published_at"] == "2026-12-03T00:00:00+05:00",
        payload["published_at"],
    )


# ----------------------------------------------------------------------
# L — published sorting uses the wall clock, not the offset
# ----------------------------------------------------------------------
def test_l_sorting() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, _ = fresh_db(Path(tmp))
        try:
            now = avito_db.utcnow()
            with conn:
                for avito_id, published in (
                    ("sort-a", "2026-12-03T15:00:00+05:00"),
                    ("sort-b", "2026-12-03T14:00:00+03:00"),
                ):
                    conn.execute(
                        "INSERT INTO listings("
                        "avito_id, title, price, url, location, published_at, "
                        "published_at_precision, first_seen_at, last_seen_at, "
                        "status) VALUES(?, ?, 100, ?, 'Test', ?, 'day', ?, ?, "
                        "'active')",
                        (
                            avito_id,
                            avito_id,
                            f"https://www.avito.ru/item/{avito_id}",
                            published,
                            now,
                            now,
                        ),
                    )
            page = avito_db.list_listings(conn, sort="published_desc")
            order = [item["avito_id"] for item in page["items"]]
            check(
                "L: wall-clock order",
                order == ["sort-a", "sort-b"],
                str(order),
            )
        finally:
            conn.close()


# ----------------------------------------------------------------------
# M — invalid or missing setting never crashes and is reported
# ----------------------------------------------------------------------
def test_m_invalid_setting() -> None:
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    app_time.LOGGER.addHandler(handler)
    app_time._WARNED.clear()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            conn, _ = fresh_db(Path(tmp))
            try:
                avito_db.set_app_setting(
                    conn, avito_db.TIMEZONE_SETTING_KEY, "Bad/Zone"
                )
                check(
                    "M: invalid falls back",
                    avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
                )
                check(
                    "M: warning logged",
                    any("Bad/Zone" in record.getMessage() for record in records),
                    str([record.getMessage() for record in records]),
                )
                avito_db.delete_app_setting(conn, avito_db.TIMEZONE_SETTING_KEY)
                check(
                    "M: missing falls back",
                    avito_db.get_display_timezone_name(conn) == "Europe/Moscow",
                )
                check(
                    "M: no crash",
                    avito_db.get_display_timezone(conn).key == "Europe/Moscow",
                )
            finally:
                conn.close()
    finally:
        app_time.LOGGER.removeHandler(handler)


# ----------------------------------------------------------------------
# N — existing SQLite values are not rewritten
# ----------------------------------------------------------------------
def test_n_sqlite_compatibility() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, db_path = fresh_db(Path(tmp))
        try:
            now = avito_db.utcnow()
            with conn:
                conn.execute(
                    "INSERT INTO listings("
                    "avito_id, title, price, url, location, published_at, "
                    "published_at_precision, first_seen_at, last_seen_at, "
                    "status) VALUES('legacy', 'Legacy', 100, "
                    "'https://www.avito.ru/item/legacy', 'Test', "
                    "'2026-12-03T00:00:00+05:00', 'day', ?, ?, 'active')",
                    (now, now),
                )
        finally:
            conn.close()

        conn = avito_db.connect(db_path)
        try:
            avito_db.init_db(conn)
            row = conn.execute(
                "SELECT published_at, first_seen_at FROM listings "
                "WHERE avito_id = 'legacy'"
            ).fetchone()
            check(
                "N: published_at unchanged",
                row["published_at"] == "2026-12-03T00:00:00+05:00",
                str(dict(row)),
            )
            check(
                "N: first_seen_at unchanged",
                row["first_seen_at"] == now,
                str(dict(row)),
            )
        finally:
            conn.close()


def main() -> int:
    test_a_primitives()
    test_b_relative_dates()
    test_c_iso_dates()
    test_d_dst()
    test_e_nonexistent_midnight()
    test_f_no_host_timezone()
    test_g_process_tz_independence()
    test_h_scheduler_command()
    test_i_publication_runner()
    test_j_telegram_time()
    test_k_localize_payload()
    test_l_sorting()
    test_m_invalid_setting()
    test_n_sqlite_compatibility()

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
