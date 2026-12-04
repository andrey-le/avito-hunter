#!/usr/bin/env python3
"""Tests for NET-1 proxy selection and switching in the scheduler."""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
from scheduler import CollectorResult, Scheduler  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def null_logger() -> logging.Logger:
    logger = logging.getLogger("proxy-switch-test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


def success() -> CollectorResult:
    return CollectorResult(
        0,
        {
            "id": 1,
            "status": "success",
            "cards_found": 10,
            "new_listings": 1,
            "errors": "[]",
        },
        None,
    )


def failure(code: int, error: str) -> CollectorResult:
    return CollectorResult(
        code,
        {
            "id": 2,
            "status": "failed",
            "cards_found": 0,
            "new_listings": 0,
            "errors": error,
        },
        error,
    )


class FakeRunner:
    def __init__(self, results: list[CollectorResult]):
        self.results = results
        self.calls: list[int | None] = []

    def __call__(self, search_id, db_path, proxy_index=None):
        self.calls.append(proxy_index)
        index = len(self.calls) - 1
        if index < len(self.results):
            return self.results[index]
        return self.results[-1]


def make_db(directory: Path):
    db_path = directory / "proxy.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    search_id = avito_db.create_search(
        conn, "proxy test", "https://example.test/1", 60
    )
    return conn, db_path, search_id


def run_case(
    directory: Path,
    list_text: str,
    mode: str,
    results: list[CollectorResult],
    selected: str = "",
    position: int = 0,
):
    conn, db_path, search_id = make_db(directory)
    avito_db.set_proxy_settings(
        conn,
        list_text=list_text,
        mode=mode,
        selected=selected,
        position=position,
    )
    runner = FakeRunner(results)
    scheduler = Scheduler(
        db_path, runner=runner, delay_seconds=0, logger=null_logger()
    )
    search = avito_db.get_search(conn, search_id)
    result = scheduler._run_one_inner(conn, search)
    events = [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM proxy_events ORDER BY id"
        ).fetchall()
    ]
    settings = avito_db.get_proxy_settings(conn)
    conn.close()
    return result, runner.calls, events, settings


def test_auto_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2\nhttp://p3:3",
            "auto",
            [failure(8, "proxy failed"), success()],
        )
        check("A: calls", calls == [0, 1], str(calls))
        check("A: success", result.status == "success", str(result))
        check("A: two events", len(events) == 2, str(events))
        check(
            "A: first switched",
            events[0]["switched"] == 1
            and events[0]["next_proxy"] == "http://p2:2",
            str(events[0]),
        )
        check(
            "A: second success",
            events[1]["result"] == "success",
            str(events[1]),
        )
        check("A: position advanced", settings["position"] == 1, str(settings))


def test_auto_exhausted() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2\nhttp://p3:3",
            "auto",
            [failure(8, "p1"), failure(8, "p2"), failure(8, "p3")],
        )
        check("B: one attempt per proxy", calls == [0, 1, 2], str(calls))
        check("B: error", result.status == "error", str(result))
        check("B: three events", len(events) == 3, str(events))
        check("B: no infinite loop", len(calls) == 3, str(calls))
        check("B: position advanced", settings["position"] == 1, str(settings))


def test_direct() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2",
            "direct",
            [success()],
        )
        check("C: direct call", calls == [None], str(calls))
        check("C: success", result.status == "success", str(result))
        check(
            "C: direct event",
            len(events) == 1 and events[0]["proxy"] == "direct",
            str(events),
        )
        check("C: position unchanged", settings["position"] == 0, str(settings))


def test_manual() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2\nhttp://p3:3",
            "manual",
            [success()],
            selected="http://p2:2",
        )
        check("D: manual call", calls == [1], str(calls))
        check("D: success", result.status == "success", str(result))
        check(
            "D: manual event",
            len(events) == 1 and events[0]["proxy"] == "http://p2:2",
            str(events),
        )


def test_manual_missing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2",
            "manual",
            [success()],
            selected="http://removed:9",
        )
        check("E: no call", calls == [], str(calls))
        check("E: error", result.status == "error", str(result))
        check(
            "E: error event",
            len(events) == 1 and events[0]["result"] == "error",
            str(events),
        )


def test_auto_wrap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2\nhttp://p3:3",
            "auto_wrap",
            [failure(8, "p3"), success()],
            position=2,
        )
        check("F: wrap calls", calls == [2, 0], str(calls))
        check("F: success", result.status == "success", str(result))
        check("F: position wrapped", settings["position"] == 0, str(settings))


def test_avito_429_switches() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2",
            "auto",
            [failure(2, "HTTP 429 — доступ ограничен"), success()],
        )
        check("G: 429 switches", calls == [0, 1], str(calls))
        check("G: success", result.status == "success", str(result))
        check(
            "G: switched event",
            events[0]["switched"] == 1,
            str(events[0]),
        )


def test_no_cards_does_not_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result, calls, events, settings = run_case(
            Path(tmp),
            "http://p1:1\nhttp://p2:2",
            "auto",
            [failure(5, "cards did not appear")],
        )
        check("H: no switch", calls == [0], str(calls))
        check("H: error", result.status == "error", str(result))
        check(
            "H: not switched",
            events[0]["switched"] == 0,
            str(events[0]),
        )


def test_list_changed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        conn, db_path, search_id = make_db(Path(tmp))
        avito_db.set_proxy_settings(
            conn,
            list_text="http://p1:1\nhttp://p2:2\nhttp://p3:3",
            mode="auto",
            position=2,
        )
        avito_db.set_proxy_settings(
            conn,
            list_text="http://p1:1\nhttp://p2:2",
        )
        runner = FakeRunner([success()])
        scheduler = Scheduler(
            db_path, runner=runner, delay_seconds=0, logger=null_logger()
        )
        search = avito_db.get_search(conn, search_id)
        scheduler._run_one_inner(conn, search)
        check(
            "I: changed list clamps position",
            runner.calls == [0],
            str(runner.calls),
        )
        conn.close()


def test_avito_403_captcha_switches() -> None:
    for error in ("HTTP 403 — доступ ограничен", "CAPTCHA"):
        with tempfile.TemporaryDirectory() as tmp:
            result, calls, events, settings = run_case(
                Path(tmp),
                "http://p1:1\nhttp://p2:2",
                "auto",
                [failure(2, error), success()],
            )
            check(
                f"J: {error} switches",
                calls == [0, 1] and result.status == "success",
                str(calls),
            )


def main() -> int:
    test_auto_switch()
    test_auto_exhausted()
    test_direct()
    test_manual()
    test_manual_missing()
    test_auto_wrap()
    test_avito_429_switches()
    test_no_cards_does_not_switch()
    test_list_changed()
    test_avito_403_captcha_switches()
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
