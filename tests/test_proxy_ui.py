#!/usr/bin/env python3
"""UI tests for the NET-1 proxy settings block."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

PORT = 8791
SHOTS = ROOT / "results"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def prepare_db(directory: Path) -> Path:
    db_path = directory / "proxy_ui.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    avito_db.set_proxy_settings(
        conn,
        list_text=(
            "# test\n"
            "socks5://192.168.1.10:1080\n"
            "http://user:pass@proxy.example.com:8080\n"
            "http://bad\n"
        ),
        mode="manual",
        selected="http://user:pass@proxy.example.com:8080",
    )
    conn.execute(
        """
        INSERT INTO proxy_events(
            created_at, search_id, search_name, proxy, result, error,
            switched, next_proxy, final_result
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-12-04T12:00:00+00:00",
            1,
            "UI test",
            "http://proxy.example.com:8080",
            "error",
            "HTTP 429",
            1,
            "http://next:8080",
            "switched",
        ),
    )
    # Enough rows to make the log scroll inside its four-row window.
    for index in range(2, 9):
        conn.execute(
            """
            INSERT INTO proxy_events(
                created_at, search_id, search_name, proxy, result, error,
                switched, next_proxy, final_result
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"2026-12-04T12:0{index}:00+00:00",
                1,
                "UI test",
                f"http://proxy{index}.example.com:8080",
                "ok",
                None,
                0,
                None,
                "ok",
            ),
        )
    conn.commit()
    conn.close()
    return db_path


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    SHOTS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        db_path = prepare_db(Path(tmp))
        app = web_app.create_app(db_path, start_scheduler=False, auth_required=False)
        config = uvicorn.Config(
            app, host="127.0.0.1", port=PORT, log_level="warning"
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 15
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        if not server.started:
            print("server did not start")
            return 1
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(
                    f"http://127.0.0.1:{PORT}/settings",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#proxy-list")
                page.wait_for_timeout(800)

                value = page.input_value("#proxy-list")
                check(
                    "A: textarea keeps raw text",
                    "socks5://192.168.1.10:1080" in value
                    and "http://user:pass@proxy.example.com:8080" in value,
                    value,
                )
                check(
                    "A: mode loaded",
                    page.input_value("#proxy-mode") == "manual",
                    page.input_value("#proxy-mode"),
                )
                check(
                    "A: selected proxy",
                    page.input_value("#proxy-selected")
                    == "http://user:pass@proxy.example.com:8080",
                    page.input_value("#proxy-selected"),
                )
                check(
                    "A: buttons",
                    page.locator("#proxy-check-list").count() == 1
                    and page.locator("#proxy-check-one").count() == 1,
                )
                check(
                    "A: events rendered",
                    "HTTP 429" in page.inner_text("#proxy-events"),
                    page.inner_text("#proxy-events")[:300],
                )
                metrics = page.evaluate(
                    """() => {
                      const el = document.querySelector('#proxy-events');
                      const style = getComputedStyle(el);
                      const head = el.querySelector('thead th');
                      return {
                        overflowY: style.overflowY,
                        clientHeight: el.clientHeight,
                        scrollHeight: el.scrollHeight,
                        rows: el.querySelectorAll('tbody tr').length,
                        headerPosition: head
                          ? getComputedStyle(head).position
                          : null,
                      };
                    }"""
                )
                check(
                    "A: log scrolls",
                    metrics["overflowY"] in ("auto", "scroll"),
                    str(metrics),
                )
                check(
                    "A: log limited to four rows",
                    150 <= metrics["clientHeight"] <= 220,
                    str(metrics),
                )
                check(
                    "A: log content overflows",
                    metrics["scrollHeight"] > metrics["clientHeight"],
                    str(metrics),
                )
                check(
                    "A: eight events rendered",
                    metrics["rows"] == 8,
                    str(metrics),
                )
                check(
                    "A: sticky header",
                    metrics["headerPosition"] == "sticky",
                    str(metrics),
                )

                page.select_option("#proxy-mode", "auto")
                check(
                    "B: manual row hidden",
                    page.locator("#proxy-selected-row").is_hidden(),
                )
                check(
                    "B: position shown",
                    "Текущая позиция" in page.inner_text("#proxy-position"),
                    page.inner_text("#proxy-position"),
                )
                page.select_option("#proxy-mode", "manual")
                check(
                    "B: manual row visible",
                    page.locator("#proxy-selected-row").is_visible(),
                )

                page.locator("#settings-experimental").scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.locator("#proxy-settings").screenshot(
                    path=str(SHOTS / "net1_proxy_light.png")
                )
                page.evaluate(
                    "document.documentElement.dataset.theme = 'dark'"
                )
                page.wait_for_timeout(300)
                page.locator("#proxy-settings").screenshot(
                    path=str(SHOTS / "net1_proxy_dark.png")
                )
                check("C: no JS errors", errors == [], str(errors))
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)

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
