#!/usr/bin/env python3
"""Tests A–N for PL-1 diagnostic logging.

The tests use temporary databases, fake subprocesses and fake pages.  No real
Avito, Telegram or AI requests are made.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import log_context  # noqa: E402
import public_search_probe as probe  # noqa: E402
import scheduler as scheduler_module  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def capture_logger(name: str) -> tuple[logging.Logger, Capture]:
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    handler = Capture()
    handler.setFormatter(log_context.DiagnosticFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger, handler


def messages(handler: Capture) -> list[str]:
    return [record.getMessage() for record in handler.records]


def make_db(directory: Path) -> Path:
    db_path = directory / "diag.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    conn.close()
    return db_path


# ----------------------------------------------------------------------
# A — run id
# ----------------------------------------------------------------------
def test_a_run_id() -> None:
    ids = {log_context.new_run_id() for _ in range(50)}
    check("A: length", all(len(value) == 8 for value in ids), str(ids))
    check(
        "A: hex",
        all(re.fullmatch(r"[0-9a-f]{8}", value) for value in ids),
        str(ids),
    )
    check("A: unique", len(ids) == 50, str(len(ids)))


# ----------------------------------------------------------------------
# B — formatter fields
# ----------------------------------------------------------------------
def test_b_formatter() -> None:
    logger, handler = capture_logger("test_formatter")
    logger.info("plain message")
    adapter = log_context.context_logger(
        logger, log_context.RunContext("abc12345", 7, "manual", "collector")
    )
    adapter.info("with context")
    plain = handler.format(handler.records[0])
    formatted = handler.format(handler.records[1])
    check("B: plain readable", "plain message" in plain, plain)
    check("B: component", "[collector]" in formatted, formatted)
    check("B: run", "[run=abc12345]" in formatted, formatted)
    check("B: search", "[search=7]" in formatted, formatted)
    check("B: source", "[source=manual]" in formatted, formatted)
    check(
        "B: offset",
        re.search(r"\d{2}:\d{2}:\d{2}[+-]\d{4}", formatted) is not None,
        formatted,
    )


# ----------------------------------------------------------------------
# C — scheduler selection, schedule and summary
# ----------------------------------------------------------------------
def test_c_scheduler_summary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = make_db(Path(tmp))
        conn = avito_db.connect(db_path)
        search_id = avito_db.create_search(
            conn, "Diag search", "https://example.test/1", 60
        )
        avito_db.schedule_search_now(conn, search_id)
        conn.close()

        logger, handler = capture_logger("avito_scheduler")

        def runner(sid, path):
            return scheduler_module.CollectorResult(
                returncode=0,
                scan_row={
                    "id": 1,
                    "status": "success",
                    "cards_found": 10,
                    "new_listings": 1,
                    "errors": "[]",
                },
                pid=4242,
                browser_mode="headless",
            )

        sched = scheduler_module.Scheduler(
            db_path=db_path, runner=runner, logger=logger
        )
        sched.run_due(once=True)
        text = "\n".join(messages(handler))
        check("C: selected", "selected search" in text, text)
        check("C: schedule", "schedule search_id=" in text, text)
        check("C: summary", "run summary" in text, text)
        check("C: pid", "pid=4242" in text, text)
        check("C: exit", "exit=0" in text, text)
        check("C: scan history", "scan_history=yes" in text, text)
        check(
            "C: run id on run records",
            all(
                getattr(record, "run_id", None)
                for record in handler.records
                if "selected search" in record.getMessage()
                or "run summary" in record.getMessage()
            ),
            text,
        )
        check(
            "C: source",
            any(
                getattr(record, "source", None) == "scheduler"
                for record in handler.records
            ),
            text,
        )


# ----------------------------------------------------------------------
# D — skip reasons
# ----------------------------------------------------------------------
def test_d_skip_reasons() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = make_db(Path(tmp))
        conn = avito_db.connect(db_path)
        search_id = avito_db.create_search(
            conn, "Disabled", "https://example.test/1", 60
        )
        with conn:
            conn.execute(
                "UPDATE search_queries SET enabled = 0 WHERE id = ?",
                (search_id,),
            )
        conn.close()

        logger, handler = capture_logger("avito_scheduler")
        sched = scheduler_module.Scheduler(
            db_path=db_path, runner=lambda *a: None, logger=logger
        )
        sched.due_searches = lambda conn, now=None: [
            dict(row)
            for row in conn.execute("SELECT * FROM search_queries")
        ]
        sched.run_due(once=True)
        text = "\n".join(messages(handler))
        check("D: disabled reason", "disabled" in text, text)


# ----------------------------------------------------------------------
# E — subprocess spawn error keeps the original cause
# ----------------------------------------------------------------------
def test_e_spawn_error() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_path = make_db(tmp_path)
        logger, handler = capture_logger("avito_scheduler")
        with patch.object(
            scheduler_module.subprocess,
            "Popen",
            side_effect=OSError("python not found"),
        ):
            result = scheduler_module._run_collector_impl(
                1,
                db_path,
                collector_log_path=tmp_path / "collector.log",
                logger=logger,
                run_id="spawnerr",
                source="scheduler",
            )
        text = "\n".join(messages(handler))
        check(
            "E: original error kept",
            "collector spawn failed" in (result.error or "")
            and "python not found" in (result.error or ""),
            str(result.error),
        )
        check("E: exception type", "type=OSError" in text, text)
        check("E: traceback", "Traceback" in text, text)
        check("E: stage", "stage=spawn" in text, text)


# ----------------------------------------------------------------------
# F — exit 0 with a scan_history row
# ----------------------------------------------------------------------
def test_f_exit_zero_with_row() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_path = make_db(tmp_path)
        logger, handler = capture_logger("avito_scheduler")

        class FakePopen:
            pid = 4243

            def __init__(self, command, **kwargs):
                conn = avito_db.connect(db_path)
                try:
                    with conn:
                        conn.execute(
                            "INSERT INTO scan_history("
                            "started_at, status, search_id, cards_found, "
                            "new_listings, errors) VALUES(?, 'success', 1, "
                            "10, 1, '[]')",
                            (avito_db.utcnow(),),
                        )
                finally:
                    conn.close()

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return 0

        with patch.object(scheduler_module.subprocess, "Popen", FakePopen):
            result = scheduler_module._run_collector_impl(
                1,
                db_path,
                collector_log_path=tmp_path / "collector.log",
                logger=logger,
                run_id="exit0",
                source="scheduler",
            )
        text = "\n".join(messages(handler))
        check("F: scan row found", result.scan_row is not None, str(result))
        check("F: pid", result.pid == 4243, str(result.pid))
        check("F: scan_history log", "scan_history found" in text, text)
        check("F: exit log", "exit=0" in text, text)


# ----------------------------------------------------------------------
# G — non-zero exit without a scan_history row
# ----------------------------------------------------------------------
def test_g_nonzero_without_row() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_path = make_db(tmp_path)
        logger, handler = capture_logger("avito_scheduler")

        class FakePopen:
            pid = 4244

            def __init__(self, command, **kwargs):
                pass

            def wait(self, timeout=None):
                return 1

            def poll(self):
                return 1

        with patch.object(scheduler_module.subprocess, "Popen", FakePopen):
            result = scheduler_module._run_collector_impl(
                1,
                db_path,
                collector_log_path=tmp_path / "collector.log",
                logger=logger,
                run_id="exit1",
                source="scheduler",
            )
        text = "\n".join(messages(handler))
        check(
            "G: exit code in error",
            "exited with code 1" in (result.error or ""),
            str(result.error),
        )
        check(
            "G: no scan_history in error",
            "before writing scan_history" in (result.error or ""),
            str(result.error),
        )
        check("G: diagnostic log", "before writing scan_history" in text, text)


# ----------------------------------------------------------------------
# H — timeout
# ----------------------------------------------------------------------
def test_h_timeout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_path = make_db(tmp_path)
        logger, handler = capture_logger("avito_scheduler")

        class FakePopen:
            pid = 4245

            def __init__(self, command, **kwargs):
                self.calls = 0

            def wait(self, timeout=None):
                self.calls += 1
                if self.calls == 1:
                    raise subprocess.TimeoutExpired("cmd", timeout)
                return -1

            def poll(self):
                return None

        with patch.object(scheduler_module.subprocess, "Popen", FakePopen):
            with patch.object(
                scheduler_module, "terminate_process_tree", lambda process: None
            ):
                result = scheduler_module._run_collector_impl(
                    1,
                    db_path,
                    collector_log_path=tmp_path / "collector.log",
                    logger=logger,
                    run_id="timeout",
                    source="scheduler",
                )
        text = "\n".join(messages(handler))
        check("H: timed out", result.timed_out is True, str(result))
        check("H: killed", result.killed is True, str(result))
        check("H: timeout error", "timeout" in (result.error or ""), str(result.error))
        check("H: timeout log", "collector timeout" in text, text)


# ----------------------------------------------------------------------
# I — bounded collector output forwarding
# ----------------------------------------------------------------------
def test_i_tail_bounded() -> None:
    logger, handler = capture_logger("avito_scheduler")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "collector.log"
        path.write_text(
            "\n".join(f"line {index}" for index in range(200)),
            encoding="utf-8",
        )
        scheduler_module._forward_collector_tail(
            logger, path, 1, max_lines=10, max_chars=200
        )
    message = handler.records[-1].getMessage()
    check("I: bounded lines", message.count("\n") <= 10, str(message.count("\n")))
    check("I: last line", "line 199" in message, message[-100:])
    check("I: bounded chars", len(message) <= 260, str(len(message)))


# ----------------------------------------------------------------------
# J — no secrets in the scheduler log
# ----------------------------------------------------------------------
def test_j_no_secrets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = make_db(Path(tmp))
        conn = avito_db.connect(db_path)
        search_id = avito_db.create_search(
            conn, "Secret search", "https://example.test/1", 60
        )
        avito_db.set_telegram_settings(
            conn,
            bot_name="@bot",
            chat_id="1",
            bot_token="123456:super-secret-token",
            enabled=True,
        )
        avito_db.schedule_search_now(conn, search_id)
        conn.close()

        logger, handler = capture_logger("avito_scheduler")

        def runner(sid, path):
            return scheduler_module.CollectorResult(
                returncode=0,
                scan_row={
                    "id": 1,
                    "status": "success",
                    "cards_found": 1,
                    "new_listings": 0,
                    "errors": "[]",
                },
            )

        sched = scheduler_module.Scheduler(
            db_path=db_path, runner=runner, logger=logger
        )
        sched.run_due(once=True)
        text = "\n".join(messages(handler))
        check(
            "J: token absent",
            "super-secret-token" not in text,
            text[:300],
        )


# ----------------------------------------------------------------------
# K — manual source marker
# ----------------------------------------------------------------------
def test_k_manual_source() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = make_db(Path(tmp))
        conn = avito_db.connect(db_path)
        search_id = avito_db.create_search(
            conn, "Manual", "https://example.test/1", 60
        )
        avito_db.set_scheduler_state(
            conn, "manual_search_id", str(search_id)
        )
        sched = scheduler_module.Scheduler(
            db_path=db_path, runner=lambda *a: None
        )
        first = sched._run_source(conn, search_id)
        second = sched._run_source(conn, search_id)
        conn.close()
        check("K: manual", first == "manual", first)
        check("K: marker cleared", second == "scheduler", second)


# ----------------------------------------------------------------------
# L — collector stage and Playwright traceback
# ----------------------------------------------------------------------
def test_l_collector_stage() -> None:
    logger, handler = capture_logger("avito_collector")

    class FakePage:
        url = "https://example.test/1"

        def on(self, *args, **kwargs):
            pass

        def remove_listener(self, *args, **kwargs):
            pass

        def goto(self, *args, **kwargs):
            raise PlaywrightError("simulated navigation failure")

    probe.collect_page(
        FakePage(),
        1,
        "https://example.test/1",
        Path("."),
        1000,
        10,
        logger=logger,
    )
    text = "\n".join(messages(handler))
    check("L: stage", "stage=collect_page playwright" in text, text)
    check("L: type", "type=Error" in text, text)
    check("L: traceback", "Traceback" in text, text)
    check("L: url", "https://example.test/1" in text, text)


# ----------------------------------------------------------------------
# M — HTTP 403/429 and no cards are distinct
# ----------------------------------------------------------------------
def test_m_http_diagnosis() -> None:
    logger, handler = capture_logger("avito_collector")
    probe._log_page_diagnosis(logger, "u", 403, "HTTP 403", 0)
    probe._log_page_diagnosis(logger, "u", 429, "HTTP 429", 0)
    probe._log_page_diagnosis(logger, "u", 200, None, 0)
    text = "\n".join(messages(handler))
    check("M: 403", "status=403" in text, text)
    check("M: 429", "status=429" in text, text)
    check("M: no cards", "stage=no_cards" in text, text)


# ----------------------------------------------------------------------
# N — run id and source reach the collector command
# ----------------------------------------------------------------------
def test_n_command() -> None:
    command = scheduler_module.collector_command(
        5, Path("db.sqlite"), run_id="abc12345", source="manual"
    )
    check(
        "N: run id",
        "--run-id" in command
        and command[command.index("--run-id") + 1] == "abc12345",
        str(command),
    )
    check(
        "N: source",
        "--source" in command
        and command[command.index("--source") + 1] == "manual",
        str(command),
    )


def main() -> int:
    test_a_run_id()
    test_b_formatter()
    test_c_scheduler_summary()
    test_d_skip_reasons()
    test_e_spawn_error()
    test_f_exit_zero_with_row()
    test_g_nonzero_without_row()
    test_h_timeout()
    test_i_tail_bounded()
    test_j_no_secrets()
    test_k_manual_source()
    test_l_collector_stage()
    test_m_http_diagnosis()
    test_n_command()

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
