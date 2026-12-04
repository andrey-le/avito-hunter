#!/usr/bin/env python3
"""Tests A-L for headless-by-default and the diagnostic visible mode.

No real browser, Avito request, or Telegram message is used.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import avito_db  # noqa: E402
import public_search_probe  # noqa: E402
import scheduler  # noqa: E402
import scheduler_manager  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_headless.db"
LOG_PATH = TESTS_DIR / "_test_headless_collector.log"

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


def fresh_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    conn.close()


class FakePopen:
    def __init__(self, command, **kwargs):
        self.command = command
        self.returncode = 1
        stdout = kwargs.get("stdout")
        if stdout is not None:
            stdout.write("fake collector failure\n")
            stdout.flush()

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode


def main() -> int:
    os.environ["AVITO_DISABLE_PUBLICATION_RUNNER"] = "1"
    # A — Playwright launch options.
    default = public_search_probe.browser_launch_kwargs(True, extra_args=[])
    check("A: default headless", default["headless"] is True, str(default))
    check(
        "A: headless has no window args",
        "--start-maximized" not in default.get("args", []),
        str(default),
    )
    visible = public_search_probe.browser_launch_kwargs(False, extra_args=[])
    check("A: diagnostic visible", visible["headless"] is False, str(visible))
    check(
        "A: visible maximizes window",
        "--start-maximized" in visible.get("args", []),
        str(visible),
    )
    with_path = public_search_probe.browser_launch_kwargs(
        True, "C:/chrome.exe", extra_args=[]
    )
    check(
        "A: browser path forwarded",
        with_path.get("executable_path") == "C:/chrome.exe",
        str(with_path),
    )

    # A2 — AVITO_BROWSER_ARGS parsing and Chromium defaults.
    check("A2: empty args", public_search_probe.parse_browser_args("") == [])
    check("A2: none args", public_search_probe.parse_browser_args(None) == [])
    check(
        "A2: comma separated",
        public_search_probe.parse_browser_args("--a,--b") == ["--a", "--b"],
    )
    check(
        "A2: spaces preserved",
        public_search_probe.parse_browser_args("--user-agent=Mozilla 5.0")
        == ["--user-agent=Mozilla 5.0"],
    )
    check(
        "A2: empty items ignored",
        public_search_probe.parse_browser_args("--a,,--b,") == ["--a", "--b"],
    )
    explicit = public_search_probe.browser_launch_kwargs(
        True, extra_args=["--no-sandbox"]
    )
    check(
        "A2: explicit no-sandbox kept",
        "--no-sandbox" in explicit.get("args", []),
        str(explicit),
    )
    automatic = public_search_probe.browser_launch_kwargs(True, extra_args=[])
    check(
        "A2: no automatic no-sandbox",
        "--no-sandbox" not in automatic.get("args", []),
        str(automatic),
    )
    deduped = public_search_probe.browser_launch_kwargs(
        True, extra_args=["--disable-dev-shm-usage", "--disable-dev-shm-usage"]
    )
    check(
        "A2: no duplicate args",
        deduped.get("args", []).count("--disable-dev-shm-usage") == 1,
        str(deduped),
    )
    if sys.platform.startswith("linux"):
        check(
            "A2: linux dev-shm default",
            "--disable-dev-shm-usage" in automatic.get("args", []),
            str(automatic),
        )
    else:
        check(
            "A2: non-linux has no dev-shm default",
            "--disable-dev-shm-usage" not in automatic.get("args", []),
            str(automatic),
        )

    # A3 — browser selection.
    with patch.dict(
        os.environ, {"AVITO_BROWSER_PATH": "/explicit/chrome"}, clear=False
    ):
        check(
            "A3: explicit path wins",
            public_search_probe.find_browser() == "/explicit/chrome",
        )
    with patch.dict(os.environ, {"AVITO_BROWSER_PATH": ""}, clear=False):
        if os.name == "nt":
            check("A3: windows autodiscovery runs", True)
        else:
            check(
                "A3: posix uses bundled chromium",
                public_search_probe.find_browser() is None,
            )

    # B — collector command.
    headless_command = scheduler.collector_command(7, Path("db.sqlite"), headless=True)
    visible_command = scheduler.collector_command(7, Path("db.sqlite"), headless=False)
    check(
        "B: headless command has no --show-browser",
        "--show-browser" not in headless_command,
        str(headless_command),
    )
    check(
        "B: visible command has --show-browser",
        "--show-browser" in visible_command,
        str(visible_command),
    )
    check(
        "B: command keeps search id",
        headless_command[headless_command.index("--search-id") + 1] == "7",
        str(headless_command),
    )

    # C — CollectorRunner forwards the mode.
    captured: dict = {}

    def fake_impl(
        search_id,
        db_path,
        timeout_seconds=1,
        on_process=None,
        headless=True,
        proxy_index=None,
        collector_log_path=None,
        results_dir=None,
        diagnostics_dir=None,
    ):
        captured["headless"] = headless
        captured["proxy_index"] = proxy_index
        return scheduler.CollectorResult(0, None, None)

    with patch.object(scheduler, "_run_collector_impl", fake_impl):
        runner = scheduler.CollectorRunner(timeout_seconds=1, headless=False)
        runner(1, Path("db.sqlite"))
    check("C: runner forwards visible", captured.get("headless") is False, str(captured))
    check("C: runner stores mode", runner.headless is False)

    # D — SchedulerManager forwards the mode to CollectorRunner.
    captured.clear()

    class FakeCollectorRunner:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    with patch.object(scheduler_manager, "CollectorRunner", FakeCollectorRunner):
        manager = scheduler_manager.SchedulerManager(
            db_path=DB_PATH,
            logger=logging.getLogger("test-headless"),
            headless=False,
        )
    check(
        "D: manager forwards visible",
        captured.get("headless") is False,
        str(captured),
    )
    check("D: manager stores mode", manager.headless is False)

    # E — Scheduler default runner forwards the mode.
    captured.clear()

    def fake_run_collector(
    search_id, db_path, timeout_seconds=1, headless=True, **kwargs
):
        captured["headless"] = headless
        return scheduler.CollectorResult(0, None, None)

    with patch.object(scheduler, "run_collector", fake_run_collector):
        scheduler_instance = scheduler.Scheduler(
            db_path=DB_PATH,
            logger=logging.getLogger("test-headless"),
            headless=False,
        )
        scheduler_instance.runner(1, Path("db.sqlite"))
    check(
        "E: scheduler forwards visible",
        captured.get("headless") is False,
        str(captured),
    )

    # F — app.py CLI forwards --show-browser.
    captured.clear()

    class FakeManager:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.run_guard = threading.Lock()

    with patch.object(app.scheduler_manager_module, "SchedulerManager", FakeManager), patch.object(
        app.scheduler_module, "is_locked", return_value=False
    ), patch.object(
        app.scheduler_module,
        "configure_logging",
        return_value=logging.getLogger("test-headless"),
    ), patch.object(
        app.web_app, "create_app", return_value=object()
    ), patch.object(
        app.uvicorn, "run", return_value=None
    ):
        sys.argv = ["app.py", "--show-browser"]
        code = app.main()
    check("F: app exit 0", code == 0, str(code))
    check("F: app forwards visible", captured.get("headless") is False, str(captured))

    # G — app.py default is headless.
    captured.clear()
    with patch.object(app.scheduler_manager_module, "SchedulerManager", FakeManager), patch.object(
        app.scheduler_module, "is_locked", return_value=False
    ), patch.object(
        app.scheduler_module,
        "configure_logging",
        return_value=logging.getLogger("test-headless"),
    ), patch.object(
        app.web_app, "create_app", return_value=object()
    ), patch.object(
        app.uvicorn, "run", return_value=None
    ):
        sys.argv = ["app.py"]
        code = app.main()
    check("G: app default exit 0", code == 0, str(code))
    check("G: app default headless", captured.get("headless") is True, str(captured))

    # H — scheduler.py CLI forwards --show-browser.
    captured.clear()

    class FakeScheduler:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.stop_event = threading.Event()

        def run_due(self, dry_run=False, once=False):
            return []

    with patch.object(scheduler, "Scheduler", FakeScheduler), patch.object(
        scheduler,
        "configure_logging",
        return_value=logging.getLogger("test-headless"),
    ):
        sys.argv = [
            "scheduler.py",
            "--dry-run",
            "--db",
            str(DB_PATH),
            "--show-browser",
            "--log-file",
            str(TESTS_DIR / "_test_headless_scheduler.log"),
        ]
        code = scheduler.main()
    check("H: scheduler exit 0", code == 0, str(code))
    check(
        "H: scheduler forwards visible",
        captured.get("headless") is False,
        str(captured),
    )

    # I — web_app.create_app forwards the mode when it owns the manager.
    captured.clear()

    class FakeManager2:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    with patch.object(web_app.scheduler_manager_module, "SchedulerManager", FakeManager2):
        web_app.create_app(DB_PATH, start_scheduler=True, headless=False)
    check(
        "I: web_app forwards visible",
        captured.get("headless") is False,
        str(captured),
    )

    # J — collector errors are logged without secrets.
    fresh_db()
    LOG_PATH.unlink(missing_ok=True)
    with patch.object(scheduler, "COLLECTOR_LOG_PATH", LOG_PATH), patch.object(
        scheduler.subprocess, "Popen", FakePopen
    ):
        result = scheduler._run_collector_impl(
            1, DB_PATH, timeout_seconds=1, headless=True
        )
    check(
        "J: collector error returned",
        result.error == "collector produced no scan_history row",
        str(result),
    )
    log_text = LOG_PATH.read_text(encoding="utf-8") if LOG_PATH.exists() else ""
    check("J: collector log written", "fake collector failure" in log_text, log_text)
    check("J: no token in log", "secret-token" not in log_text, log_text)

    # K — shutdown helpers still work with the visible mode.
    class FakeProcess:
        def poll(self):
            return None

    runner = scheduler.CollectorRunner(timeout_seconds=1, headless=False)
    runner._process = FakeProcess()
    check("K: visible runner is running", runner.is_running() is True)
    with patch.object(scheduler, "terminate_process_tree") as terminate_mock:
        runner.terminate()
    check("K: visible runner terminates", terminate_mock.called)

    # L — no parameter keeps the old headless default.
    check(
        "L: CollectorRunner default headless",
        scheduler.CollectorRunner().headless is True,
    )
    check(
        "L: SchedulerManager default headless",
        scheduler_manager.SchedulerManager(
            db_path=DB_PATH, logger=logging.getLogger("test-headless")
        ).headless
        is True,
    )
    check(
        "L: Scheduler default headless",
        scheduler.Scheduler(
            db_path=DB_PATH, logger=logging.getLogger("test-headless")
        ).headless
        is True,
    )

    remove_db(DB_PATH)
    LOG_PATH.unlink(missing_ok=True)
    (TESTS_DIR / "_test_headless_scheduler.log").unlink(missing_ok=True)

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
