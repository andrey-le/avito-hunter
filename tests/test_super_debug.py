#!/usr/bin/env python3
"""Tests for the Super-Debug browser diagnostics (DBG-1).

A local HTTP server provides mock pages: successful and failing scripts,
dynamically added scripts, console messages, a JavaScript exception, HTTP 403
and 429, and a page without cards.  No request ever reaches Avito.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import browser_diagnostics  # noqa: E402
import browser_fingerprint  # noqa: E402
import log_context  # noqa: E402
import scheduler as scheduler_module  # noqa: E402
import web_app  # noqa: E402

DB_PATH = Path(__file__).parent / "_test_super_debug.db"
PORT = 8796
BASE = f"http://127.0.0.1:{PORT}"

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


OK_PAGE = """<!doctype html>
<html><head><title>Super Debug Page</title>
<link rel="stylesheet" href="/style.css">
<script src="/script-ok.js"></script>
<script src="/script-fail.js"></script>
</head><body>
<div data-marker="item">card one</div>
<div data-marker="item">card two</div>
<img src="/image.png" alt="x">
<script>
  console.log("hello log");
  console.warn("hello warning");
  console.error("hello error");
  setTimeout(function () { throw new Error("boom"); }, 0);
  var s = document.createElement("script");
  s.src = "/dynamic.js";
  document.body.appendChild(s);
</script>
</body></html>"""

NO_CARDS_PAGE = """<!doctype html>
<html><head><title>No cards</title></head><body><p>empty</p></body></html>"""

SCENARIO_A = """<!doctype html><html><head>
<title>Доступ ограничен: проверка безопасности</title></head><body>
<div id="check">Доступ ограничен: проверка безопасности</div>
<script>
setTimeout(function () {
  document.title = "Обычная выдача";
  document.body.innerHTML = Array.from({length: 50}, function (_, i) {
    return '<div data-marker="item">card ' + i + '</div>';
  }).join('');
  fetch('/api/xhr').catch(function () {});
}, 800);
</script></body></html>"""

SCENARIO_B = """<!doctype html><html><head>
<title>Доступ ограничен: проблема с IP</title></head><body>
<p>Доступ ограничен: проблема с IP</p></body></html>"""

SCENARIO_C = """<!doctype html><html><head><title>Выдача</title></head><body>
<div data-marker="item">card one</div>
<div data-marker="item">card two</div></body></html>"""

SCENARIO_D = """<!doctype html><html><head><title>SPA</title></head><body>
<div id="app"></div>
<script>
setTimeout(function () {
  history.pushState({}, "", "/scenario-d/listing");
  document.getElementById("app").innerHTML =
    '<div data-marker="item">card</div>';
}, 800);
</script></body></html>"""

SCENARIO_A_1 = """<!doctype html><html><head>
<title>Доступ ограничен: проверка безопасности</title>
<meta http-equiv="refresh" content="1;url=/scenario-a-2">
</head><body><div>Доступ ограничен: проверка безопасности</div></body></html>"""

SCENARIO_A_2 = (
    """<!doctype html><html><head><title>Обычная выдача</title></head><body>"""
    + "".join(
        f'<div data-marker="item">card {index}</div>' for index in range(50)
    )
    + """<script>fetch('/api/xhr').catch(function () {});</script>
</body></html>"""
)

SCENARIO_B = """<!doctype html><html><head>
<title>Доступ ограничен: проблема с IP</title>
<script src="/captcha.js"></script></head><body>
<p>Доступ ограничен: проблема с IP</p></body></html>"""

SCENARIO_E = """<!doctype html><html><head><title>Main</title></head><body>
<div data-marker="item">card</div>
<iframe src="/iframe-page"></iframe></body></html>"""

IFRAME_PAGE = """<!doctype html><html><head><title>Frame</title></head>
<body>frame</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence the test server
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/ok":
            self._send(200, OK_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/no-cards":
            self._send(200, NO_CARDS_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-a":
            self._send(439, SCENARIO_A.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-b":
            self._send(429, SCENARIO_B.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-c":
            self.send_response(302)
            self.send_header("Location", "/scenario-c-final")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/scenario-c-final":
            self._send(200, SCENARIO_C.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-d":
            self._send(200, SCENARIO_D.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-a-refresh":
            self._send(439, SCENARIO_A_1.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-a-2":
            self._send(200, SCENARIO_A_2.encode(), "text/html; charset=utf-8")
        elif path == "/scenario-e":
            self._send(200, SCENARIO_E.encode(), "text/html; charset=utf-8")
        elif path == "/iframe-page":
            self._send(200, IFRAME_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/captcha.js":
            self._send(200, b"window.captcha = true;", "application/javascript")
        elif path == "/api/xhr":
            self._send(429, b"too many", "text/plain")
        elif path == "/403":
            self._send(403, b"forbidden", "text/plain")
        elif path == "/429":
            self._send(429, b"too many", "text/plain")
        elif path == "/script-ok.js":
            self._send(200, b"window.ok = true;", "application/javascript")
        elif path == "/dynamic.js":
            self._send(200, b"window.dynamic = true;", "application/javascript")
        elif path == "/style.css":
            self._send(200, b"body { color: #000; }", "text/css")
        elif path == "/image.png":
            self._send(200, b"\x89PNG\r\n\x1a\n", "image/png")
        else:
            self._send(404, b"not found", "text/plain")


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def make_session(run_id: str = "run-test") -> tuple[object, Capture]:
    logger = logging.getLogger("super_debug_test")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    capture = Capture()
    logger.addHandler(capture)
    adapter = log_context.context_logger(
        logger, log_context.RunContext(run_id, 1, "manual", "collector")
    )
    session = browser_diagnostics.SuperDebugSession(
        adapter, run_id, 1, "test search", "manual"
    )
    return session, capture


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.2)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                # A — enabled: resources, scripts, console, errors, lifecycle.
                session, capture = make_session()
                context = browser.new_context()
                page = context.new_page()
                session.attach(context, page)
                page.goto(BASE + "/ok", wait_until="load")
                page.wait_for_timeout(600)
                session.snapshot(page, "after_load")
                summary = session.summary()

                types = {item["type"] for item in session.resources}
                check("A: document resource", "document" in types, str(types))
                check("A: script resource", "script" in types, str(types))
                check("A: stylesheet resource", "stylesheet" in types, str(types))
                check("A: image resource", "image" in types, str(types))
                script_urls = [item["url"] for item in session.scripts]
                check(
                    "A: successful script recorded",
                    any("script-ok.js" in url for url in script_urls),
                    str(script_urls),
                )
                check(
                    "A: dynamic script recorded",
                    any("dynamic.js" in url for url in script_urls),
                    str(script_urls),
                )
                failed = [item for item in session.failed_resources]
                check(
                    "A: failed script recorded",
                    any(
                        "script-fail.js" in item["url"]
                        and item["status"] == 404
                        for item in failed
                    ),
                    str(failed),
                )
                console_types = {item["type"] for item in session.console_errors}
                check(
                    "A: console error recorded",
                    "error" in console_types,
                    str(console_types),
                )
                check(
                    "A: console warning recorded",
                    "warning" in console_types,
                    str(console_types),
                )
                check(
                    "A: page error recorded",
                    any("boom" in item["message"] for item in session.page_errors),
                    str(session.page_errors),
                )
                events = {item["event"] for item in session.lifecycle}
                check(
                    "A: lifecycle events",
                    {"page_created", "domcontentloaded", "load"} <= events,
                    str(events),
                )
                check(
                    "A: snapshot recorded",
                    any(item["stage"] == "after_load" for item in session.snapshots),
                    str(session.snapshots),
                )
                check(
                    "A: snapshot has cards",
                    any(item.get("cards") == 2 for item in session.snapshots),
                    str(session.snapshots),
                )
                check(
                    "A: summary counts",
                    summary["requests"] > 0 and summary["scripts"] >= 3,
                    str(summary),
                )
                check(
                    "A: run_id on every record",
                    all(
                        getattr(record, "run_id", None) == "run-test"
                        for record in capture.records
                    ),
                    str(
                        [
                            getattr(record, "run_id", None)
                            for record in capture.records[:5]
                        ]
                    ),
                )
                check(
                    "A: super_debug lines present",
                    any(
                        "super_debug" in record.getMessage()
                        for record in capture.records
                    ),
                )
                context.close()

                # B — disabled: no handlers, no records.
                session, capture = make_session("run-off")
                session.enabled = False
                context = browser.new_context()
                page = context.new_page()
                session.attach(context, page)
                page.goto(BASE + "/ok", wait_until="load")
                page.wait_for_timeout(300)
                session.snapshot(page, "after_load")
                summary = session.summary()
                check("B: disabled summary empty", summary == {}, str(summary))
                check(
                    "B: disabled writes nothing",
                    not any(
                        "super_debug" in record.getMessage()
                        for record in capture.records
                    ),
                )
                context.close()

                # C — HTTP 403 and 429 block kinds.
                for path, expected in (("/403", "http_403"), ("/429", "http_429")):
                    session, capture = make_session(f"run-{expected}")
                    context = browser.new_context()
                    page = context.new_page()
                    session.attach(context, page)
                    response = page.goto(BASE + path, wait_until="load")
                    status = response.status if response else None
                    kind = browser_diagnostics.classify_diagnostic_block(
                        status, [], [], 0
                    )
                    check(
                        f"C: {path} block kind",
                        kind == expected,
                        f"{status} {kind}",
                    )
                    context.close()

                # D — no cards.
                session, capture = make_session("run-no-cards")
                context = browser.new_context()
                page = context.new_page()
                session.attach(context, page)
                page.goto(BASE + "/no-cards", wait_until="load")
                page.wait_for_timeout(200)
                snapshot = session.snapshot(page, "after_load")
                kind = browser_diagnostics.classify_diagnostic_block(
                    200, [], [], snapshot.get("cards") or 0
                )
                check("D: no cards block kind", kind == "no_cards", kind)
                context.close()

                # E — many resources are capped, errors are not lost.
                session, capture = make_session("run-many")
                context = browser.new_context()
                page = context.new_page()
                session.attach(context, page)
                page.goto(BASE + "/ok", wait_until="load")
                page.wait_for_timeout(300)
                for index in range(browser_diagnostics.MAX_RESOURCE_LOGS + 20):
                    session._record_resource(
                        {
                            "url": f"https://example.test/{index}.js",
                            "type": "script",
                            "method": "GET",
                            "status": 200,
                            "duration_ms": 1,
                            "size": 10,
                            "result": "ok",
                        }
                    )
                summary = session.summary()
                check(
                    "E: resource log capped",
                    len(session.resources) <= browser_diagnostics.MAX_RESOURCE_LOGS,
                    str(len(session.resources)),
                )
                check(
                    "E: suppressed counted",
                    summary["suppressed_resources"] > 0,
                    str(summary),
                )
                context.close()

                # J — end-to-end collector run with Super-Debug.
                remove_db(DB_PATH)
                conn = avito_db.connect(DB_PATH)
                avito_db.init_db(conn)
                avito_db.create_search(conn, "super-debug", BASE + "/ok", 60)
                conn.close()
                work = Path(tempfile.mkdtemp(prefix="sd-run-"))
                env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                command = [
                    sys.executable,
                    str(ROOT / "public_search_probe.py"),
                    "--search-id",
                    "1",
                    "--db-path",
                    str(DB_PATH),
                    "--run-id",
                    "sdtest",
                    "--super-debug",
                    "--results-dir",
                    str(work / "results"),
                    "--diagnostics-dir",
                    str(work / "diagnostics"),
                    "--timeout-ms",
                    "15000",
                    "--wait-ms",
                    "300",
                ]
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    env=env,
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                check(
                    "J: collector finished",
                    proc.returncode in (0, 5),
                    f"exit={proc.returncode} {output[-300:]}",
                )
                check(
                    "J: environment logged",
                    "super_debug environment" in output,
                    output[-500:],
                )
                check(
                    "J: resource logged",
                    "super_debug resource" in output,
                    output[-500:],
                )
                check(
                    "J: snapshot logged",
                    "super_debug snapshot" in output,
                    output[-500:],
                )
                check(
                    "J: summary logged",
                    "super_debug summary" in output,
                    output[-500:],
                )
                check(
                    "J: run_id on super_debug lines",
                    "[run=sdtest]" in output,
                    output[-500:],
                )
                diagnostics = list((work / "diagnostics").glob("super_debug_*.json"))
                check(
                    "J: diagnostics file written",
                    len(diagnostics) == 1,
                    str(diagnostics),
                )
                if diagnostics:
                    payload = json.loads(
                        diagnostics[0].read_text(encoding="utf-8")
                    )
                    check(
                        "J: diagnostics payload",
                        payload.get("run_id") == "sdtest"
                        and payload.get("summary", {}).get("requests", 0) > 0,
                        str(payload.get("summary")),
                    )
                    check(
                        "J: navigation sections present",
                        all(
                            key in payload
                            for key in (
                                "navigation_summary",
                                "navigation_history",
                                "document_responses",
                                "page_state_timeline",
                                "security_checks",
                                "http_429_events",
                                "browser_fingerprint",
                            )
                        ),
                        str(sorted(payload)),
                    )
                shutil.rmtree(work, ignore_errors=True)

                # K — the same run without Super-Debug stays quiet.
                remove_db(DB_PATH)
                conn = avito_db.connect(DB_PATH)
                avito_db.init_db(conn)
                avito_db.create_search(conn, "quiet", BASE + "/ok", 60)
                conn.close()
                work = Path(tempfile.mkdtemp(prefix="sd-quiet-"))
                command = [
                    sys.executable,
                    str(ROOT / "public_search_probe.py"),
                    "--search-id",
                    "1",
                    "--db-path",
                    str(DB_PATH),
                    "--results-dir",
                    str(work / "results"),
                    "--diagnostics-dir",
                    str(work / "diagnostics"),
                    "--timeout-ms",
                    "15000",
                    "--wait-ms",
                    "300",
                ]
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    env=env,
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                matches = [
                    line for line in output.splitlines() if "super_debug " in line
                ]
                check(
                    "K: no super_debug lines when off",
                    not matches,
                    str(matches[:3]),
                )
                check(
                    "K: no diagnostics file when off",
                    not list((work / "diagnostics").glob("super_debug_*.json")),
                )
                shutil.rmtree(work, ignore_errors=True)
                remove_db(DB_PATH)

                # L — DBG-2 navigation scenarios.
                def run_scenario(path: str, wait_ms: int = 2500) -> dict:
                    session, _capture = make_session(
                        "run-" + path.strip("/").replace("/", "-")
                    )
                    context = browser.new_context()
                    page = context.new_page()
                    session.attach(context, page)
                    session.log_environment(
                        pw,
                        browser,
                        {"viewport": {"width": 1280, "height": 720}},
                        True,
                        "test-agent",
                    )
                    page.goto(BASE + path, wait_until="load")
                    session.snapshot(page, "after_goto")
                    page.wait_for_timeout(wait_ms)
                    session.snapshot(page, "after_wait")
                    payload = session.diagnostics_payload()
                    context.close()
                    return payload

                a = run_scenario("/scenario-a")
                summary = a["navigation_summary"]
                check(
                    "L-A: initial 439",
                    summary["initial_http_status"] == 439,
                    str(summary),
                )
                check(
                    "L-A: final 439 without a new document",
                    summary["final_http_status"] == 439,
                    str(summary),
                )
                check(
                    "L-A: one main navigation",
                    summary["main_navigation_count"] == 1,
                    str(summary),
                )
                check(
                    "L-A: js_rendered transition",
                    summary["transition_kind"] == "js_rendered",
                    str(summary),
                )
                check(
                    "L-A: 50 cards in the timeline",
                    any(
                        item.get("cards") == 50
                        for item in a["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in a["page_state_timeline"]]),
                )
                check(
                    "L-A: auxiliary 429 recorded",
                    any(
                        item["type"] in ("xhr", "fetch")
                        for item in a["http_429_events"]
                    ),
                    str(a["http_429_events"]),
                )
                check(
                    "L-A: security check recorded",
                    bool(a["security_checks"]),
                    str(a["security_checks"]),
                )
                check(
                    "L-A: document responses recorded",
                    len(a["document_responses"]) >= 1,
                    str(a["document_responses"]),
                )

                b = run_scenario("/scenario-b")
                summary = b["navigation_summary"]
                check(
                    "L-B: initial 429",
                    summary["initial_http_status"] == 429,
                    str(summary),
                )
                check(
                    "L-B: final 429",
                    summary["final_http_status"] == 429,
                    str(summary),
                )
                check(
                    "L-B: no cards",
                    all(
                        (item.get("cards") or 0) == 0
                        for item in b["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in b["page_state_timeline"]]),
                )
                check(
                    "L-B: security check recorded",
                    bool(b["security_checks"]),
                    str(b["security_checks"]),
                )

                c = run_scenario("/scenario-c")
                summary = c["navigation_summary"]
                check(
                    "L-C: redirect counted",
                    summary["redirect_count"] >= 1,
                    str(summary),
                )
                check(
                    "L-C: http_redirect transition",
                    summary["transition_kind"] == "http_redirect",
                    str(summary),
                )
                check(
                    "L-C: final 200",
                    summary["final_http_status"] == 200,
                    str(summary),
                )
                check(
                    "L-C: two document responses",
                    len(c["document_responses"]) >= 2,
                    str(c["document_responses"]),
                )
                check(
                    "L-C: cards 2",
                    any(
                        item.get("cards") == 2
                        for item in c["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in c["page_state_timeline"]]),
                )

                d = run_scenario("/scenario-d")
                summary = d["navigation_summary"]
                check(
                    "L-D: history_api transition",
                    summary["transition_kind"] == "history_api",
                    str(summary),
                )
                check(
                    "L-D: same-document navigation",
                    any(
                        item["kind"] == "same_document"
                        for item in d["navigation_history"]
                    ),
                    str(d["navigation_history"]),
                )
                check(
                    "L-D: cards 1",
                    any(
                        item.get("cards") == 1
                        for item in d["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in d["page_state_timeline"]]),
                )

                # M — DBG-2 extended scenarios and counters.
                a = run_scenario("/scenario-a-refresh", wait_ms=3500)
                summary = a["navigation_summary"]
                check(
                    "M-A: two main documents",
                    len(a["document_responses"]) == 2,
                    str(a["document_responses"]),
                )
                check(
                    "M-A: statuses 439 then 200",
                    [item["status"] for item in a["document_responses"]]
                    == [439, 200],
                    str([item["status"] for item in a["document_responses"]]),
                )
                check(
                    "M-A: initial 439",
                    summary["initial_http_status"] == 439,
                    str(summary),
                )
                check(
                    "M-A: final 200",
                    summary["final_http_status"] == 200,
                    str(summary),
                )
                check(
                    "M-A: two navigations",
                    summary["main_navigation_count"] == 2,
                    str(summary),
                )
                check(
                    "M-A: document_navigation",
                    summary["transition_kind"] == "document_navigation",
                    str(summary),
                )
                check(
                    "M-A: 50 cards in timeline",
                    any(
                        item.get("cards") == 50
                        for item in a["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in a["page_state_timeline"]]),
                )
                check(
                    "M-A: auxiliary 429",
                    any(
                        item["type"] in ("xhr", "fetch")
                        for item in a["http_429_events"]
                    ),
                    str(a["http_429_events"]),
                )
                check(
                    "M-A: environment present",
                    bool(a.get("environment"))
                    and bool(a["environment"].get("python")),
                    str(a.get("environment")),
                )
                check(
                    "M-A: network events present",
                    len(a["network_events"]["items"]) > 0,
                    str(a["network_events"].get("dropped")),
                )
                check(
                    "M-A: counters consistent",
                    a["summary"]["resources"]
                    == a["summary"]["responses"]
                    + a["summary"]["request_failed"],
                    str(a["summary"]),
                )
                if a["cdp"]["available"]:
                    check(
                        "M-A: cdp initiator recorded",
                        any(
                            item.get("initiator")
                            for item in a["network_events"]["items"]
                        ),
                        str(a["cdp"]["events"][:2]),
                    )
                else:
                    check(
                        "M-A: cdp unavailable recorded",
                        a["cdp"]["error"] is not None,
                        str(a["cdp"]),
                    )

                b = run_scenario("/scenario-b")
                check(
                    "M-B: single main document",
                    len(b["document_responses"]) == 1,
                    str(b["document_responses"]),
                )
                check(
                    "M-B: 429",
                    b["navigation_summary"]["initial_http_status"] == 429,
                    str(b["navigation_summary"]),
                )
                check(
                    "M-B: no cards",
                    all(
                        (item.get("cards") or 0) == 0
                        for item in b["page_state_timeline"]
                    ),
                    str([item.get("cards") for item in b["page_state_timeline"]]),
                )
                check(
                    "M-B: security script recorded",
                    bool(b["security_checks"])
                    and any(
                        "captcha.js" in url
                        for url in b["security_checks"][0]["scripts"]
                    ),
                    str(b["security_checks"]),
                )

                c = run_scenario("/scenario-c")
                check(
                    "M-C: redirect chain",
                    bool(c["navigation_summary"]["redirect_chain"]),
                    str(c["navigation_summary"]),
                )
                check(
                    "M-C: one navigation",
                    c["navigation_summary"]["main_navigation_count"] == 1,
                    str(c["navigation_summary"]),
                )
                check(
                    "M-C: redirect count",
                    c["navigation_summary"]["redirect_count"] == 1,
                    str(c["navigation_summary"]),
                )

                d = run_scenario("/scenario-d")
                check(
                    "M-D: history_api",
                    d["navigation_summary"]["transition_kind"] == "history_api",
                    str(d["navigation_summary"]),
                )
                check(
                    "M-D: one main document",
                    len(d["document_responses"]) == 1,
                    str(d["document_responses"]),
                )

                e = run_scenario("/scenario-e")
                check(
                    "M-E: one main navigation",
                    e["navigation_summary"]["main_navigation_count"] == 1,
                    str(e["navigation_summary"]),
                )
                check(
                    "M-E: subframe document recorded",
                    len(e["subframe_documents"]) == 1,
                    str(e["subframe_documents"]),
                )
                check(
                    "M-E: by_type document counts iframe",
                    e["summary"]["by_type"].get("document") == 2,
                    str(e["summary"]["by_type"]),
                )
                check(
                    "M-E: document_responses main only",
                    len(e["document_responses"]) == 1,
                    str(e["document_responses"]),
                )

                # WebSocket: open/close and frame counts, no content.
                class FakeWebSocket:
                    def __init__(self, url):
                        self.url = url
                        self.handlers = {}

                    def on(self, event, handler):
                        self.handlers[event] = handler

                session, _capture = make_session("run-ws")
                ws = FakeWebSocket("wss://example.test/socket?token=secret")
                session._on_websocket(ws)
                ws.handlers["framesent"]("x")
                ws.handlers["framereceived"]("y")
                ws.handlers["close"](ws)
                record = session.websockets[0]
                check(
                    "M-WS: frame counts",
                    record["frames_sent"] == 1
                    and record["frames_received"] == 1,
                    str(record),
                )
                check(
                    "M-WS: closed",
                    record["closed_ms"] is not None,
                    str(record),
                )
                check(
                    "M-WS: token masked",
                    "secret" not in record["url"],
                    record["url"],
                )

                # Network history: first and last events survive the limit.
                session, _capture = make_session("run-bound")
                for index in range(1200):
                    session._append_network_event(
                        {"seq": index, "url": f"https://example.test/{index}"}
                    )
                bounded = session._bounded_network_events()
                check(
                    "M-bound: 1000 items",
                    len(bounded["items"]) == 1000,
                    str(len(bounded["items"])),
                )
                check(
                    "M-bound: dropped counted",
                    bounded["dropped"] == 200,
                    str(bounded["dropped"]),
                )
                check(
                    "M-bound: first kept",
                    bounded["items"][0]["seq"] == 0,
                    str(bounded["items"][0]),
                )
                check(
                    "M-bound: last kept",
                    bounded["items"][-1]["seq"] == 1199,
                    str(bounded["items"][-1]),
                )

                # A full document load wins over a same-document navigation.
                session, _capture = make_session("run-kind")
                session._main_navigation_count = 2
                session._same_document_navigations = 1
                check(
                    "M-kind: document wins over history_api",
                    session._transition_kind() == "document_navigation",
                    session._transition_kind(),
                )

                # N — DBG-2A browser fingerprint.
                n = run_scenario("/ok")
                fingerprint = n.get("browser_fingerprint") or {}
                check(
                    "N: fingerprint collected",
                    bool(fingerprint.get("collected_at"))
                    and fingerprint.get("collection_stage") == "after_goto",
                    str(fingerprint.get("collection_stage")),
                )
                check(
                    "N: measurement method",
                    bool(fingerprint.get("measurement_method")),
                    str(fingerprint.get("measurement_method")),
                )
                navigator = fingerprint.get("navigator") or {}
                check(
                    "N: navigator userAgent",
                    bool(navigator.get("userAgent")),
                    str(navigator.get("userAgent")),
                )
                check(
                    "N: navigator platform",
                    bool(navigator.get("platform")),
                    str(navigator.get("platform")),
                )
                check(
                    "N: navigator languages",
                    isinstance(navigator.get("languages"), list),
                    str(navigator.get("languages")),
                )
                check(
                    "N: navigator webdriver is bool",
                    isinstance(navigator.get("webdriver"), bool),
                    str(navigator.get("webdriver")),
                )
                screen = fingerprint.get("screen") or {}
                check(
                    "N: screen size",
                    (screen.get("width") or 0) > 0
                    and (screen.get("height") or 0) > 0,
                    str(screen),
                )
                check(
                    "N: devicePixelRatio",
                    (screen.get("devicePixelRatio") or 0) > 0,
                    str(screen.get("devicePixelRatio")),
                )
                locale = fingerprint.get("locale") or {}
                check(
                    "N: locale timezone",
                    bool(locale.get("timeZone")),
                    str(locale),
                )
                webgl = fingerprint.get("webgl") or {}
                check(
                    "N: webgl available",
                    webgl.get("available") is True,
                    str(webgl.get("available")),
                )
                check(
                    "N: webgl renderer",
                    bool(webgl.get("renderer")),
                    str(webgl.get("renderer")),
                )
                check(
                    "N: webgl extensions",
                    isinstance(webgl.get("extensions"), list),
                    str(type(webgl.get("extensions"))),
                )
                check(
                    "N: webgl max texture size",
                    (webgl.get("maxTextureSize") or 0) > 0,
                    str(webgl.get("maxTextureSize")),
                )
                canvas = fingerprint.get("canvas") or {}
                check(
                    "N: canvas available",
                    canvas.get("available") is True
                    and canvas.get("toDataURL") is True,
                    str(canvas),
                )
                check(
                    "N: canvas measurement hash",
                    (canvas.get("measurement") or {}).get("status") == "ok"
                    and bool((canvas.get("measurement") or {}).get("hash")),
                    str(canvas.get("measurement")),
                )
                audio = fingerprint.get("audio") or {}
                check(
                    "N: audio context available",
                    audio.get("audioContext") is True,
                    str(audio.get("audioContext")),
                )
                check(
                    "N: audio measurement checksum",
                    (audio.get("measurement") or {}).get("status") == "ok"
                    and (audio.get("measurement") or {}).get("checksum")
                    is not None,
                    str(audio.get("measurement")),
                )
                fonts = fingerprint.get("fonts") or {}
                check(
                    "N: fonts detected list",
                    isinstance(fonts.get("detected"), list),
                    str(fonts.get("detected")),
                )
                capabilities = fingerprint.get("api_capabilities") or {}
                check(
                    "N: api capabilities",
                    bool(capabilities)
                    and all(
                        value in ("available", "unavailable", "error")
                        for value in capabilities.values()
                    ),
                    str(capabilities),
                )
                headers = fingerprint.get("http_headers") or {}
                check(
                    "N: safe headers present",
                    bool(headers)
                    and set(headers).issubset(
                        set(browser_fingerprint.SAFE_HEADERS)
                    ),
                    str(sorted(headers)),
                )
                check(
                    "N: no cookie or authorization headers",
                    "cookie" not in headers and "authorization" not in headers,
                    str(sorted(headers)),
                )
                check(
                    "N: tls status recorded",
                    (fingerprint.get("tls") or {}).get("status")
                    in ("ok", "unsupported"),
                    str(fingerprint.get("tls")),
                )
                check(
                    "N: tls fingerprint unsupported",
                    (fingerprint.get("tls_fingerprint") or {}).get("status")
                    == "unsupported",
                    str(fingerprint.get("tls_fingerprint")),
                )
                check(
                    "N: tcp unsupported",
                    (fingerprint.get("tcp") or {}).get("status")
                    == "unsupported",
                    str(fingerprint.get("tcp")),
                )
                environment = n.get("environment") or {}
                check(
                    "N: environment gpu",
                    isinstance(environment.get("gpu"), dict),
                    str(environment.get("gpu")),
                )
                check(
                    "N: environment launch args",
                    isinstance(environment.get("launch_args"), list),
                    str(environment.get("launch_args")),
                )

                # Disabled mode collects nothing.
                session, _capture = make_session("run-fp-off")
                session.enabled = False
                context = browser.new_context()
                page = context.new_page()
                session.attach(context, page)
                page.goto(BASE + "/ok", wait_until="load")
                page.wait_for_timeout(200)
                session.snapshot(page, "after_goto")
                payload = session.diagnostics_payload()
                check(
                    "N: disabled fingerprint empty",
                    payload.get("browser_fingerprint") == {},
                    str(payload.get("browser_fingerprint")),
                )
                context.close()

                # A failed measurement is recorded, not raised.
                context = browser.new_context()
                page = context.new_page()
                page.goto(BASE + "/ok", wait_until="load")
                page.close()
                broken = browser_fingerprint.collect(page, "after_close")
                check(
                    "N: measurement error recorded",
                    bool(broken.get("collection_errors")),
                    str(broken.get("collection_errors")),
                )
                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    # F — URL sanitizing.
    masked = browser_diagnostics.sanitize_url(
        "https://user:pass@example.test/path?token=secret&q=router&session=abc"
    )
    check("F: userinfo removed", "user:pass@" not in masked, masked)
    check("F: token masked", "token=REDACTED" in masked, masked)
    check("F: session masked", "session=REDACTED" in masked, masked)
    check("F: normal param kept", "q=router" in masked, masked)

    # G — settings API and persistence.
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    defaults = avito_db.get_browser_settings(conn)
    check(
        "G: default off",
        defaults["super_debug_enabled"] is False,
        str(defaults),
    )
    client = TestClient(web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False))
    response = client.put(
        "/api/settings/browser", json={"super_debug_enabled": True}
    )
    check("G: save 200", response.status_code == 200, response.text)
    check(
        "G: saved",
        response.json()["super_debug_enabled"] is True,
        response.text,
    )
    check(
        "G: persisted",
        avito_db.get_browser_settings(conn)["super_debug_enabled"] is True,
    )
    response = client.put(
        "/api/settings/browser", json={"captcha_pause_minutes": 30}
    )
    check(
        "G: partial save keeps flag",
        response.json()["super_debug_enabled"] is True,
        response.text,
    )
    conn.close()
    remove_db(DB_PATH)

    # H — the scheduler forwards the flag to the collector.
    command = scheduler_module.collector_command(
        1, DB_PATH, super_debug=True
    )
    check("H: --super-debug forwarded", "--super-debug" in command, str(command))
    command = scheduler_module.collector_command(1, DB_PATH)
    check(
        "H: flag absent by default",
        "--super-debug" not in command,
        str(command),
    )

    # I — the UI exposes the toggle.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("I: toggle in template", 'id="browser-super-debug"' in html)
    check(
        "I: description in template",
        "расширенная диагностика браузера" in html,
    )
    check("I: JS loads the flag", "super_debug_enabled" in js)
    check("I: JS saves the flag", "browser-super-debug" in js)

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
