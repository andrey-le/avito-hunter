#!/usr/bin/env python3
"""Tests A-F for compact icon actions on the searches page."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import uvicorn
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
import web_app  # noqa: E402

DB_PATH = ROOT / "tests" / "_test_searches_actions_ui.db"
PORT = 8779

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


def prepare_db() -> None:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    avito_db.create_search(
        conn, "Icon actions", "https://example.test/icons", 60
    )
    conn.close()


def main() -> int:
    prepare_db()
    started: list[tuple] = []

    class FakeProcess:
        pass

    def fake_start(db_path, once=False):
        started.append((db_path, once))
        return FakeProcess()

    with patch.object(web_app, "start_scheduler_process", side_effect=fake_start):
        app = web_app.create_app(DB_PATH, start_scheduler=False, auth_required=False)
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
                page.goto(
                    f"http://127.0.0.1:{PORT}/searches",
                    wait_until="networkidle",
                )
                page.wait_for_selector("#searches-table tr")

                # A — four compact icon buttons with tooltips and aria labels.
                buttons = page.locator("#searches-table .icon-btn")
                check("A: four buttons", buttons.count() == 4, str(buttons.count()))
                check(
                    "A: four svg icons",
                    page.locator("#searches-table .icon-btn svg").count() == 4,
                )
                expected = {
                    "edit": "Изменить",
                    "toggle": "Отключить",
                    "run": "Запустить",
                    "delete": "Удалить",
                }
                for action, label in expected.items():
                    button = page.locator(
                        f'#searches-table button[data-action="{action}"]'
                    )
                    check(
                        f"A: {action} aria-label",
                        button.get_attribute("aria-label") == label,
                        str(button.get_attribute("aria-label")),
                    )
                    check(
                        f"A: {action} title",
                        button.get_attribute("title") == label,
                        str(button.get_attribute("title")),
                    )
                sizes = page.evaluate(
                    """() => Array.from(document.querySelectorAll('#searches-table .icon-btn')).map((b) => {
                      const r = b.getBoundingClientRect();
                      return [r.width, r.height];
                    })"""
                )
                check(
                    "A: equal button size",
                    all(abs(w - 30) < 1 and abs(h - 30) < 1 for w, h in sizes),
                    str(sizes),
                )
                icon_sizes = page.evaluate(
                    """() => Array.from(document.querySelectorAll('#searches-table .icon-btn svg')).map((s) => {
                      const r = s.getBoundingClientRect();
                      return [r.width, r.height];
                    })"""
                )
                check(
                    "A: equal icon size",
                    all(abs(w - 16) < 1 and abs(h - 16) < 1 for w, h in icon_sizes),
                    str(icon_sizes),
                )

                # B — compact group does not widen the table.
                for width in (1440, 1024, 768):
                    page.set_viewport_size({"width": width, "height": 1000})
                    page.reload(wait_until="networkidle")
                    page.wait_for_selector("#searches-table tr")
                    metrics = page.evaluate(
                        """() => {
                          const table = document.querySelector('.searches-table');
                          const wrap = table.closest('.table-wrap');
                          return {
                            tableWidth: table.getBoundingClientRect().width,
                            tableScrollWidth: table.scrollWidth,
                            wrapWidth: wrap.getBoundingClientRect().width,
                            wrapScrollWidth: wrap.scrollWidth,
                            pageScrollWidth: document.documentElement.scrollWidth,
                            viewportWidth: window.innerWidth,
                          };
                        }"""
                    )
                    check(
                        f"B: no table overflow at {width}",
                        metrics["tableScrollWidth"] <= metrics["tableWidth"] + 1,
                        str(metrics),
                    )
                    check(
                        f"B: no page overflow at {width}",
                        metrics["pageScrollWidth"] <= metrics["viewportWidth"] + 1,
                        str(metrics),
                    )

                # B2 — mobile card cells use the full row width.
                for width in (768, 390):
                    page.set_viewport_size({"width": width, "height": 1000})
                    page.reload(wait_until="networkidle")
                    page.wait_for_selector("#searches-table tr")
                    metrics = page.evaluate(
                        """() => {
                          const table = document.querySelector('.searches-table');
                          const td = table.querySelector('tbody td');
                          return {
                            tableWidth: table.getBoundingClientRect().width,
                            cellWidth: td.getBoundingClientRect().width,
                            cellHeight: td.getBoundingClientRect().height,
                          };
                        }"""
                    )
                    check(
                        f"B2: full-width cell at {width}",
                        metrics["cellWidth"] >= metrics["tableWidth"] * 0.8,
                        str(metrics),
                    )
                    check(
                        f"B2: no vertical text at {width}",
                        metrics["cellHeight"] < 200,
                        str(metrics),
                    )

                # C — keyboard focus and activation.
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.reload(wait_until="networkidle")
                page.wait_for_selector("#searches-table tr")
                edit = page.locator('#searches-table button[data-action="edit"]')
                edit.focus()
                check(
                    "C: edit focused",
                    page.evaluate(
                        "document.activeElement?.dataset?.action === 'edit'"
                    ),
                )
                page.keyboard.press("Enter")
                page.wait_for_selector("#search-modal:not(.hidden)")
                check("C: keyboard opens edit", True)
                page.click("#search-cancel")

                # D — toggle action.
                page.click('#searches-table button[data-action="toggle"]')
                page.wait_for_function(
                    "document.querySelector('#searches-table').textContent.includes('выкл')"
                )
                check("D: disabled", True)
                page.click('#searches-table button[data-action="toggle"]')
                page.wait_for_function(
                    "document.querySelector('#searches-table').textContent.includes('вкл')"
                )
                check("D: enabled", True)

                # E — run action uses the existing handler and fake scheduler.
                page.click('#searches-table button[data-action="run"]')
                page.wait_for_function(
                    "document.querySelector('#toast').textContent.includes('Запуск планировщика')"
                )
                check("E: run toast", True)
                check("E: fake scheduler called", len(started) == 1, str(started))

                # F — delete confirmation and deletion.
                dialogs: list[str] = []

                def on_dialog(dialog):
                    dialogs.append(dialog.message)
                    dialog.accept()

                page.on("dialog", on_dialog)
                page.click('#searches-table button[data-action="delete"]')
                page.wait_for_function(
                    "document.querySelector('#searches-table').textContent.includes('Поисков пока нет')"
                )
                check("F: delete confirmation", len(dialogs) == 1, str(dialogs))
                check(
                    "F: confirmation text",
                    "Удалить поиск" in dialogs[0],
                    str(dialogs),
                )
                check("F: deleted", True)

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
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
