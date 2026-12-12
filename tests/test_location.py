#!/usr/bin/env python3
"""Tests A–F for nominative city names in listings.location.

All tests use temporary databases.  The production database is never touched.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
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
import public_search_probe  # noqa: E402
import web_app  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def temp_db() -> Path:
    directory = temp_dir("cp_loc_")
    return directory / "avito_hunter.db"


# ----------------------------------------------------------------------
# A — known prepositional forms become nominative
# ----------------------------------------------------------------------
def test_a_mapping() -> None:
    cases = {
        "Москве": "Москва",
        "Санкт-Петербурге": "Санкт-Петербург",
        "Нижнем Новгороде": "Нижний Новгород",
        "Нижнем Тагиле": "Нижний Тагил",
        "Екатеринбурге": "Екатеринбург",
        "Челябинске": "Челябинск",
        "Новосибирске": "Новосибирск",
        "Красноярске": "Красноярск",
        "Владимире": "Владимир",
        "Подольске": "Подольск",
        "Иркутске": "Иркутск",
        "Анапе": "Анапа",
        "Хабаровске": "Хабаровск",
        "Томске": "Томск",
        "Ставрополе": "Ставрополь",
        "Мурманске": "Мурманск",
        "Махачкале": "Махачкала",
        "Петрозаводске": "Петрозаводск",
        "Талинке": "Талинка",
        "Новом Уренгое": "Новый Уренгой",
        "Краснодаре": "Краснодар",
        "Казани": "Казань",
        "Самаре": "Самара",
        "Омске": "Омск",
        "Ростове-на-Дону": "Ростов-на-Дону",
        "Уфе": "Уфа",
        "Перми": "Пермь",
        "Воронеже": "Воронеж",
        "Волгограде": "Волгоград",
        "Саратове": "Саратов",
        "Тюмени": "Тюмень",
        "Барнауле": "Барнаул",
        "Твери": "Тверь",
        "Туле": "Тула",
        "Ярославле": "Ярославль",
        "Рязани": "Рязань",
        "Липецке": "Липецк",
        "Пензе": "Пенза",
        "Кирове": "Киров",
        "Чебоксарах": "Чебоксары",
        "Брянске": "Брянск",
        "Курске": "Курск",
        "Орле": "Орёл",
        "Симферополе": "Симферополь",
        "Севастополе": "Севастополь",
        "Минске": "Минск",
        "Киеве": "Киев",
        "Ереване": "Ереван",
        "Ташкенте": "Ташкент",
        "Бишкеке": "Бишкек",
        "Королёве": "Королёв",
        "Мытищах": "Мытищи",
        "Химках": "Химки",
        "Балашихе": "Балашиха",
        "Люберцах": "Люберцы",
        "Красногорске": "Красногорск",
        "Жуковском": "Жуковский",
        "Раменском": "Раменское",
        "Сергиевом Посаде": "Сергиев Посад",
        # The reported case and other cities from stored data.
        "Новокузнецке": "Новокузнецк",
        "Калининграде": "Калининград",
        "Калуге": "Калуга",
        "Костроме": "Кострома",
        "Ульяновске": "Ульяновск",
        "Ханты-Мансийске": "Ханты-Мансийск",
        "Шуе": "Шуя",
        "Щербинке": "Щербинка",
        "Электростали": "Электросталь",
        "Энгельсе": "Энгельс",
        # Compound, hyphenated and non-standard names.
        "Набережных Челнах": "Набережные Челны",
        "Великом Новгороде": "Великий Новгород",
        "Горячем Ключе": "Горячий Ключ",
        "Анжеро-Судженске": "Анжеро-Судженск",
        "Верх-Туле": "Верх-Тула",
        "Павловском Посаде": "Павловский Посад",
    }
    for source, expected in cases.items():
        actual = avito_db.normalize_location(source)
        check(f"A: {source} -> {expected}", actual == expected, repr(actual))


# ----------------------------------------------------------------------
# B — nominative, unknown and empty values are unchanged
# ----------------------------------------------------------------------
def test_b_unchanged() -> None:
    for value in (
        "Москва",
        "Санкт-Петербург",
        "Иваново",
        "Тольятти",
        "Сочи",
        "Краснодарский край, Краснодар",
        "Московская обл., Одинцовский г.о., Одинцово",
        "Неизвестныйгород",
        # Ambiguous forms are intentionally not guessed.
        "Пушкине",
        "Пригородном",
        "Новопетровском",
        "Волжском",
        "Междуреченском",
    ):
        check(f"B: {value} unchanged", avito_db.normalize_location(value) == value)
    check("B: None", avito_db.normalize_location(None) is None)
    check("B: empty", avito_db.normalize_location("") == "")
    check("B: spaces", avito_db.normalize_location("  Москве  ") == "Москва")


# ----------------------------------------------------------------------
# C — normalize_announcements applies the mapping
# ----------------------------------------------------------------------
def test_c_announcements() -> None:
    raw = [
        {
            "id": "loc-1",
            "title": "Роутер",
            "location": "Москве",
            "link": "https://www.avito.ru/item/loc-1",
        },
        {
            "id": "loc-2",
            "title": "Роутер",
            "location": "Москва",
            "link": "https://www.avito.ru/item/loc-2",
        },
        {
            "id": "loc-3",
            "title": "Роутер",
            "location": "Краснодарский край, Краснодар",
            "link": "https://www.avito.ru/item/loc-3",
        },
    ]
    normalized = public_search_probe.normalize_announcements(
        raw, datetime.now(timezone.utc)
    )
    by_id = {item["id"]: item for item in normalized}
    check("C: prepositional normalized", by_id["loc-1"]["location"] == "Москва")
    check("C: nominative kept", by_id["loc-2"]["location"] == "Москва")
    check(
        "C: region kept",
        by_id["loc-3"]["location"] == "Краснодарский край, Краснодар",
    )


# ----------------------------------------------------------------------
# D — CLI normalize-locations
# ----------------------------------------------------------------------
def test_d_cli() -> None:
    db_path = temp_db()
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        with conn:
            for index, location in enumerate(
                ["Москве", "Санкт-Петербурге", "Москва", "Краснодарский край, Краснодар"]
            ):
                conn.execute(
                    "INSERT INTO listings(avito_id, title, location, "
                    "first_seen_at, last_seen_at, status) "
                    "VALUES(?, ?, ?, ?, ?, 'active')",
                    (
                        f"loc-{index}",
                        f"T{index}",
                        location,
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )
    finally:
        conn.close()

    dry = subprocess.run(
        [
            sys.executable,
            str(ROOT / "avito_db.py"),
            "--db",
            str(db_path),
            "normalize-locations",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check("D: dry-run exit 0", dry.returncode == 0, dry.stderr)
    check("D: dry-run reports 2", "2" in dry.stdout, dry.stdout)
    conn = avito_db.connect(db_path)
    try:
        unchanged = conn.execute(
            "SELECT location FROM listings WHERE avito_id = 'loc-0'"
        ).fetchone()["location"]
        check("D: dry-run does not write", unchanged == "Москве", unchanged)
    finally:
        conn.close()

    applied = subprocess.run(
        [
            sys.executable,
            str(ROOT / "avito_db.py"),
            "--db",
            str(db_path),
            "normalize-locations",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check("D: apply exit 0", applied.returncode == 0, applied.stderr)
    conn = avito_db.connect(db_path)
    try:
        values = {
            row["avito_id"]: row["location"]
            for row in conn.execute("SELECT avito_id, location FROM listings")
        }
        check("D: moscow", values["loc-0"] == "Москва", str(values))
        check("D: spb", values["loc-1"] == "Санкт-Петербург", str(values))
        check("D: nominative kept", values["loc-2"] == "Москва", str(values))
        check(
            "D: region kept",
            values["loc-3"] == "Краснодарский край, Краснодар",
            str(values),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# E — the collector prefers the nominative image alt
# ----------------------------------------------------------------------
def test_e_extract_order() -> None:
    source = (ROOT / "public_search_probe.py").read_text(encoding="utf-8")
    start = source.index("EXTRACT_JS = r")
    end = source.index('"""', source.index('"""', start) + 3)
    extract = source[start:end]
    img_pos = extract.find("img[alt]")
    location_pos = extract.find("locationEl?.textContent")
    title_pos = extract.find("titleEl.getAttribute('title')")
    check("E: img alt present", img_pos >= 0, str(img_pos))
    check("E: location fallback present", location_pos >= 0, str(location_pos))
    check("E: title fallback present", title_pos >= 0, str(title_pos))
    check(
        "E: img alt before visible location",
        img_pos < location_pos,
        f"img={img_pos} location={location_pos}",
    )
    check(
        "E: img alt before title",
        img_pos < title_pos,
        f"img={img_pos} title={title_pos}",
    )


# ----------------------------------------------------------------------
# F — import stores the normalized value
# ----------------------------------------------------------------------
def test_f_import() -> None:
    db_path = temp_db()
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "Loc", "https://example.test/loc", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "loc-import-1",
                    "title": "Роутер",
                    "location": "Москве",
                    "link": "https://www.avito.ru/item/loc-import-1",
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn, scan_id, status="success", cards_found=1, new_listings=1, errors=[]
        )
        row = avito_db.get_listing(conn, "loc-import-1")
        check("F: stored normalized", row["location"] == "Москва", row["location"])
        check(
            "F: normalize is idempotent",
            avito_db.normalize_location(row["location"]) == "Москва",
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# G — the parser prefers the nominative image alt over the visible location
# ----------------------------------------------------------------------
def test_g_parser_extraction() -> None:
    html = """
    <!doctype html><html><body>
    <div data-marker="item" data-item-id="8427943303">
      <a data-marker="item-title"
         href="/novokuznetsk/audio_i_video/usilitel_amfiton_a1-01-1_8427943303"
         title="Усилитель Амфитон А1-01-1 в Новокузнецке">Усилитель Амфитон А1-01-1</a>
      <img alt="Усилитель Амфитон А1-01-1, Новокузнецк">
      <div data-marker="item-location">Новокузнецке</div>
      <div data-marker="item-price">
        <meta itemprop="price" content="7100">
        <meta itemprop="priceCurrency" content="RUB">
        <span data-marker="item-price-value">7 100 ₽</span>
      </div>
    </div>
    <div data-marker="item" data-item-id="2">
      <a data-marker="item-title" href="/item/2" title="Роутер в Москве">Роутер</a>
      <div data-marker="item-location">Москве</div>
    </div>
    </body></html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            items = page.evaluate(f"({public_search_probe.EXTRACT_JS})()")
        finally:
            browser.close()
    by_id = {item["id"]: item for item in items}
    check(
        "G: image alt wins over prepositional location",
        by_id["8427943303"]["location"] == "Новокузнецк",
        str(by_id["8427943303"]["location"]),
    )
    check(
        "G: visible location is the fallback",
        by_id["2"]["location"] == "Москве",
        str(by_id["2"]["location"]),
    )
    check(
        "G: fallback is normalized on import",
        avito_db.normalize_location(by_id["2"]["location"]) == "Москва",
    )


# ----------------------------------------------------------------------
# H — the CLI creates a backup and an audit report before writing
# ----------------------------------------------------------------------
def test_h_cli_backup() -> None:
    db_path = temp_db()
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        with conn:
            for index, location in enumerate(["Новокузнецке", "Москва"]):
                conn.execute(
                    "INSERT INTO listings(avito_id, title, location, "
                    "first_seen_at, last_seen_at, status) "
                    "VALUES(?, ?, ?, ?, ?, 'active')",
                    (
                        f"backup-{index}",
                        f"T{index}",
                        location,
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )
    finally:
        conn.close()

    applied = subprocess.run(
        [
            sys.executable,
            str(ROOT / "avito_db.py"),
            "--db",
            str(db_path),
            "normalize-locations",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    check("H: apply exit 0", applied.returncode == 0, applied.stderr)
    backups = list(
        (db_path.parent / "backups").glob("*_normalize_locations.db")
    )
    check("H: backup created", len(backups) == 1, str(backups))
    reports = list(
        (db_path.parent / "backups").glob("*_normalize_locations.json")
    )
    check("H: report created", len(reports) == 1, str(reports))
    if reports:
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        check("H: report has one change", len(report) == 1, str(report))
        check(
            "H: report old value",
            report[0]["old"] == "Новокузнецке",
            str(report),
        )
        check(
            "H: report new value",
            report[0]["new"] == "Новокузнецк",
            str(report),
        )
    conn = avito_db.connect(db_path)
    try:
        values = {
            row["avito_id"]: row["location"]
            for row in conn.execute("SELECT avito_id, location FROM listings")
        }
        check(
            "H: stored normalized",
            values["backup-0"] == "Новокузнецк",
            str(values),
        )
        check(
            "H: correct value kept",
            values["backup-1"] == "Москва",
            str(values),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# I — the API used by the UI returns the nominative city
# ----------------------------------------------------------------------
def test_i_api_display() -> None:
    db_path = temp_db()
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        search_id = avito_db.create_search(
            conn, "Loc API", "https://example.test/loc-api", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "api-loc-1",
                    "title": "Усилитель",
                    "price": 7100,
                    "location": "Новокузнецке",
                    "link": "https://www.avito.ru/item/api-loc-1",
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=1,
            errors=[],
        )
    finally:
        conn.close()

    client = TestClient(web_app.create_app(db_path, start_scheduler=False, auth_required=False))
    listings = client.get("/api/listings", params={"page_size": 10}).json()
    check(
        "I: listings API shows nominative",
        listings["items"][0]["location"] == "Новокузнецк",
        str(listings["items"][0].get("location")),
    )
    detail = client.get("/api/listings/api-loc-1").json()
    check(
        "I: detail API shows nominative",
        detail["listing"]["location"] == "Новокузнецк",
        str(detail["listing"].get("location")),
    )
    stats = client.get("/api/stats").json()
    check(
        "I: dashboard API shows nominative",
        stats["events"]["new_listings"][0]["location"] == "Новокузнецк",
        str(stats["events"]["new_listings"][0].get("location")),
    )


# ----------------------------------------------------------------------
# J — Telegram payload uses the normalized city
# ----------------------------------------------------------------------
def test_j_telegram_payload() -> None:
    db_path = temp_db()
    conn = avito_db.connect(db_path)
    try:
        avito_db.init_db(conn)
        avito_db.set_telegram_settings(
            conn,
            bot_name="bot",
            chat_id="1",
            bot_token=None,
            enabled=True,
            notify_new=True,
        )
        search_id = avito_db.create_search(
            conn, "Loc TG", "https://example.test/loc-tg", 60
        )
        scan_id = avito_db.start_scan(conn, search_id=search_id)
        avito_db.import_announcements(
            conn,
            [
                {
                    "id": "tg-loc-1",
                    "title": "Усилитель",
                    "price": 7100,
                    "location": "Новокузнецке",
                    "link": "https://www.avito.ru/item/tg-loc-1",
                }
            ],
            scan_id,
            search_id=search_id,
        )
        avito_db.finish_scan(
            conn,
            scan_id,
            status="success",
            cards_found=1,
            new_listings=1,
            errors=[],
        )
        row = conn.execute(
            "SELECT payload_json FROM telegram_outbox WHERE event_key = ?",
            ("new_listing:tg-loc-1",),
        ).fetchone()
        check("J: Telegram event created", row is not None)
        payload = json.loads(row["payload_json"])
        check(
            "J: Telegram payload normalized",
            payload.get("location") == "Новокузнецк",
            str(payload.get("location")),
        )
        check(
            "J: Telegram text normalized",
            "Новокузнецк" in payload.get("text", "")
            and "Новокузнецке" not in payload.get("text", ""),
            payload.get("text", ""),
        )
    finally:
        conn.close()


def main() -> int:
    test_a_mapping()
    test_b_unchanged()
    test_c_announcements()
    test_d_cli()
    test_e_extract_order()
    test_f_import()
    test_g_parser_extraction()
    test_h_cli_backup()
    test_i_api_display()
    test_j_telegram_payload()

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
