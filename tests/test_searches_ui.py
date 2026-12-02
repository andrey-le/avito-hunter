#!/usr/bin/env python3
"""Tests A-D for the searches page layout and long URLs.

The tests use a temporary SQLite database and never call Avito or Telegram.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_searches_ui.db"
LONG_URL = (
    "https://www.avito.ru/ufa/tovary_dlya_kompyutera/setevoe_oborudovanie"
    "?cd=1&q=" + ("router_" * 180) + "&s=104"
)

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


def fresh_db():
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def main() -> int:
    conn = fresh_db()
    search_id = avito_db.create_search(
        conn, "Длинный URL", LONG_URL, 45
    )

    # A — the page still renders and keeps the long URL in the API.
    client = TestClient(web_app.create_app(DB_PATH))
    response = client.get("/searches")
    check("A: searches page 200", response.status_code == 200, response.text)
    html = response.text
    check("A: searches table class", 'class="searches-table"' in html)
    check("A: searches table body", 'id="searches-table"' in html)
    for header in (
        "ID",
        "Название",
        "URL",
        "Интервал",
        "Последний запуск",
        "Следующий запуск",
        "Статус",
        "Ошибка",
        "Действия",
    ):
        check(f"A: header {header}", f"<th>{header}</th>" in html)

    response = client.get("/api/searches")
    check("A: searches API 200", response.status_code == 200)
    searches = response.json()
    check("A: one search", len(searches) == 1, str(searches))
    check("A: long URL preserved", searches[0]["url"] == LONG_URL)
    check("A: long URL length", len(searches[0]["url"]) > 1000)

    # B — CSS constrains the URL column and wraps long strings.
    css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    check("B: searches table rule", ".searches-table" in css)
    check("B: fixed table layout", "table-layout: fixed" in css)
    check("B: bounded table width", "min-width: 1080px" in css)
    check("B: url cell rule", ".url-cell" in css)
    check("B: overflow-wrap", "overflow-wrap: anywhere" in css)
    check("B: word-break", "word-break: break-word" in css)
    check("B: url link max width", "max-width: 100%" in css)
    check("B: table wrapper max width", "max-width: 100%" in css)
    widths = [
        int(value)
        for value in re.findall(
            r"\.searches-table th:nth-child\(\d+\), "
            r"\.searches-table td:nth-child\(\d+\) \{ width: (\d+)%; \}",
            css,
        )
    ]
    check("B: ten column widths", len(widths) == 10, str(widths))
    check("B: column widths sum to 100", sum(widths) == 100, str(widths))
    check("B: URL column bounded", widths[2] <= 30, str(widths[2]))
    check("B: container max width", "max-width: 1500px" in css)

    # C — the rendered link exposes the full URL and safe external attributes.
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("C: url cell in JS", 'class="url-cell"' in js)
    check("C: title attribute", 'title="${escapeHtml(s.url)}"' in js)
    check("C: new tab", 'target="_blank"' in js)
    check("C: noopener noreferrer", 'rel="noopener noreferrer"' in js)

    # D — existing search functionality is not broken.
    response = client.post(
        "/api/searches",
        json={
            "name": "Новый поиск",
            "url": "https://www.avito.ru/test?q=1",
            "interval_minutes": 30,
            "enabled": True,
        },
    )
    check("D: create 201", response.status_code == 201, response.text)
    created = response.json()
    created_id = created["id"]
    response = client.put(
        f"/api/searches/{created_id}",
        json={"name": "Обновлённый поиск", "interval_minutes": 60},
    )
    check("D: update 200", response.status_code == 200, response.text)
    check("D: update name", response.json()["name"] == "Обновлённый поиск")
    check("D: update interval", response.json()["interval_minutes"] == 60)
    response = client.post(f"/api/searches/{created_id}/disable")
    check("D: disable 200", response.status_code == 200)
    check("D: disabled", response.json()["enabled"] == 0)
    response = client.post(f"/api/searches/{created_id}/enable")
    check("D: enable 200", response.status_code == 200)
    check("D: enabled", response.json()["enabled"] == 1)
    response = client.delete(f"/api/searches/{created_id}")
    check("D: delete 200", response.status_code == 200)
    check("D: deleted", response.json()["deleted"] is True)
    response = client.get("/api/searches")
    check("D: original search remains", len(response.json()) == 1)
    check("D: original URL remains", response.json()[0]["url"] == LONG_URL)

    conn.close()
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
