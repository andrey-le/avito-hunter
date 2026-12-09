#!/usr/bin/env python3
"""Tests A-C for Avito links on the dashboard.

The tests use a temporary SQLite database and never call Avito or Telegram.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
FIXTURE = TESTS_DIR / "fixtures" / "listings_40.json"
DB_PATH = TESTS_DIR / "_test_dashboard.db"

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


def import_batch(conn, announcements, search_id, observed_at=None):
    scan_id = avito_db.start_scan(conn, search_id=search_id)
    stats = avito_db.import_announcements(
        conn,
        announcements,
        scan_id,
        search_id=search_id,
        observed_at=observed_at,
    )
    avito_db.finish_scan(
        conn,
        scan_id,
        status="success",
        cards_found=len(announcements),
        new_listings=stats["new_listings"],
        updated_listings=stats["updated_listings"],
        price_changes=stats["price_changes"],
        status_changes=stats["status_changes"],
        errors=stats["errors"],
    )
    return stats


def main() -> int:
    conn = fresh_db()
    search_id = avito_db.create_search(
        conn, "Dashboard test", "https://www.avito.ru/test?q=router", 60
    )
    announcements = json.loads(FIXTURE.read_text(encoding="utf-8"))["announcements"]
    import_batch(conn, announcements, search_id)

    # A listing without a URL must be handled without constructing one.
    no_url = {
        "id": "no-url-1",
        "title": "Объявление без ссылки",
        "price": 123,
        "location": "Тест",
        "reserved": None,
        "shipping_available": None,
        "ready_to_ship": None,
    }
    import_batch(
        conn,
        [no_url],
        search_id,
        observed_at="2099-01-01T00:00:00+00:00",
    )

    # A — recent events expose the stored URL for both dashboard sections.
    events = avito_db.get_recent_events(conn)
    check(
        "A: new listings include url field",
        all("url" in item for item in events["new_listings"]),
    )
    check(
        "A: price changes include url field",
        all("url" in item for item in events["price_changes"]),
    )
    check(
        "A: missing URL stays NULL in new listings",
        events["new_listings"][0]["url"] is None,
        str(events["new_listings"][0]),
    )
    check(
        "A: missing URL stays NULL in price changes",
        events["price_changes"][0]["url"] is None,
        str(events["price_changes"][0]),
    )
    check(
        "A: existing URL is absolute",
        events["new_listings"][1]["url"].startswith("https://www.avito.ru/"),
        str(events["new_listings"][1]["url"]),
    )
    check(
        "A: price change URL is absolute",
        events["price_changes"][1]["url"].startswith("https://www.avito.ru/"),
        str(events["price_changes"][1]["url"]),
    )

    # B — the dashboard API returns the same URL fields.
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    response = client.get("/api/stats")
    check("B: stats 200", response.status_code == 200, response.text)
    data = response.json()["events"]
    check(
        "B: API new listings include url",
        all("url" in item for item in data["new_listings"]),
    )
    check(
        "B: API price changes include url",
        all("url" in item for item in data["price_changes"]),
    )
    check(
        "B: API missing URL is NULL",
        data["new_listings"][0]["url"] is None,
        str(data["new_listings"][0]),
    )

    # C — the UI renders safe external links and guards missing URLs.
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    check("C: avitoLink helper exists", "function avitoLink" in js)
    check("C: link opens a new tab", 'target="_blank"' in js)
    check(
        "C: link has noopener noreferrer",
        'rel="noopener noreferrer"' in js,
    )
    check(
        "C: new listings use avitoLink",
        "avitoLink(x.url)" in js,
    )
    check(
        "C: price changes use avitoLink",
        js.count("avitoLink(x.url)") >= 2,
        str(js.count("avitoLink(x.url)")),
    )
    check(
        "C: missing URL guard",
        'if (!/^https?:\\/\\//i.test(value)) return "";' in js,
    )
    check("C: link label", "Открыть на Avito" in js)
    check("C: dashboard new section", 'id="events-new"' in html)
    check("C: dashboard events section", 'id="events-scan-events"' in html)

    # D — the dashboard shows the publication date, not the discovery date.
    check(
        "D: new listings include published_at",
        all("published_at" in item for item in events["new_listings"]),
    )
    check(
        "D: new listings include published_at_text",
        all("published_at_text" in item for item in events["new_listings"]),
    )
    check(
        "D: missing publication stays NULL",
        events["new_listings"][0]["published_at"] is None,
        str(events["new_listings"][0]),
    )
    stored_publication = conn.execute(
        "SELECT published_at FROM listings "
        "WHERE published_at IS NOT NULL AND published_at != '' LIMIT 1"
    ).fetchone()
    check(
        "D: stored publication exposed",
        stored_publication is not None,
        str(stored_publication),
    )
    check(
        "D: API new listings include published_at",
        all("published_at" in item for item in data["new_listings"]),
    )
    listing_page = client.get(
        "/api/listings", params={"page_size": 100}
    ).json()
    api_publication = next(
        (
            item["published_at"]
            for item in listing_page["items"]
            if item.get("published_at")
        ),
        None,
    )
    check(
        "D: API publication is localized",
        bool(api_publication) and str(api_publication).endswith("+03:00"),
        str(api_publication),
    )
    check("D: publishedDate helper exists", "function publishedDate" in js)
    check(
        "D: dashboard uses publishedDate",
        "publishedDate(x)" in js,
    )
    check(
        "D: dashboard uses discovery date",
        "fmtDateMinute(x.first_seen_at)" in js,
    )
    check(
        "D: publishedDate falls back to visible text",
        "item.published_at_text" in js,
    )
    page = client.get("/")
    check("D: dashboard page 200", page.status_code == 200, page.text[:200])
    check(
        "D: app.js cache-busted",
        "app.js?v=" in page.text,
        page.text[:500],
    )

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
