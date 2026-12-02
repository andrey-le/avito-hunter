#!/usr/bin/env python3
"""Tests A-O for AI profile storage, versioning and search binding."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_profiles.db"
MIGRATION_DB = TESTS_DIR / "_test_ai_profiles_migration.db"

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


def fresh_db() -> sqlite3.Connection:
    remove_db(DB_PATH)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    return conn


def main() -> int:
    conn = fresh_db()

    # A — create profile.
    profile_id = avito_db.create_ai_profile(
        conn,
        name="Routers",
        description="MediaTek Filogic and OpenWrt",
        prompt="Интересуют роутеры на MediaTek Filogic с поддержкой OpenWrt.",
    )
    profile = avito_db.get_ai_profile(conn, profile_id)
    check("A: profile created", profile is not None)
    check("A: name", profile["name"] == "Routers")
    check("A: description", profile["description"] == "MediaTek Filogic and OpenWrt")
    check("A: prompt", "MediaTek" in profile["prompt"])
    check("A: enabled by default", profile["enabled"] == 1)
    check("A: version 1", profile["version"] == 1)
    check("A: created_at", bool(profile["created_at"]))
    check("A: updated_at", bool(profile["updated_at"]))
    check("A: usage count", profile["usage_count"] == 0)

    # B — list and get.
    profiles = avito_db.list_ai_profiles(conn)
    check("B: one profile", len(profiles) == 1)
    check("B: list name", profiles[0]["name"] == "Routers")
    check("B: get missing", avito_db.get_ai_profile(conn, 9999) is None)

    # C — name/description changes do not bump version.
    updated = avito_db.update_ai_profile(
        conn,
        profile_id,
        name="Routers v2",
        description="Updated description",
    )
    check("C: name updated", updated["name"] == "Routers v2")
    check("C: description updated", updated["description"] == "Updated description")
    check("C: version unchanged", updated["version"] == 1)

    # D — prompt change bumps version.
    updated = avito_db.update_ai_profile(
        conn,
        profile_id,
        prompt="Интересуют роутеры на Qualcomm IPQ с OpenWrt.",
    )
    check("D: prompt updated", "Qualcomm" in updated["prompt"])
    check("D: version bumped", updated["version"] == 2)

    # E — same prompt does not bump version.
    updated = avito_db.update_ai_profile(
        conn,
        profile_id,
        prompt="Интересуют роутеры на Qualcomm IPQ с OpenWrt.",
    )
    check("E: same prompt version", updated["version"] == 2)

    # F — enable/disable.
    check("F: disable", avito_db.set_ai_profile_enabled(conn, profile_id, False))
    check("F: disabled", avito_db.get_ai_profile(conn, profile_id)["enabled"] == 0)
    check("F: enable", avito_db.set_ai_profile_enabled(conn, profile_id, True))
    check("F: enabled", avito_db.get_ai_profile(conn, profile_id)["enabled"] == 1)

    # G — search binding.
    search_id = avito_db.create_search(
        conn,
        "Routers search",
        "https://example.test/routers",
        60,
        ai_profile_id=profile_id,
    )
    search = avito_db.get_search(conn, search_id)
    check("G: search profile id", search["ai_profile_id"] == profile_id)
    check("G: search profile name", search["ai_profile_name"] == "Routers v2")
    listed = avito_db.list_searches(conn)
    check("G: list profile id", listed[0]["ai_profile_id"] == profile_id)
    check("G: list profile name", listed[0]["ai_profile_name"] == "Routers v2")

    # H — set and clear profile.
    second_id = avito_db.create_ai_profile(
        conn, "Second", "", "Second criteria"
    )
    search = avito_db.set_search_ai_profile(conn, search_id, second_id)
    check("H: profile replaced", search["ai_profile_id"] == second_id)
    search = avito_db.set_search_ai_profile(conn, search_id, None)
    check("H: profile cleared", search["ai_profile_id"] is None)
    check("H: profile name cleared", search["ai_profile_name"] is None)

    # I — delete with linked searches.
    avito_db.set_search_ai_profile(conn, search_id, profile_id)
    usage = avito_db.get_ai_profile_usage(conn, profile_id)
    check("I: usage found", len(usage) == 1 and usage[0]["id"] == search_id)
    try:
        avito_db.delete_ai_profile(conn, profile_id)
        check("I: delete blocked", False)
    except RuntimeError as exc:
        check("I: delete blocked", "used by searches" in str(exc), str(exc))
    check("I: profile still exists", avito_db.get_ai_profile(conn, profile_id) is not None)
    check(
        "I: detach delete",
        avito_db.delete_ai_profile(conn, profile_id, detach_searches=True),
    )
    check("I: profile removed", avito_db.get_ai_profile(conn, profile_id) is None)
    check(
        "I: search detached",
        avito_db.get_search(conn, search_id)["ai_profile_id"] is None,
    )

    # J — foreign key integrity.
    check(
        "J: foreign key check",
        conn.execute("PRAGMA foreign_key_check").fetchall() == [],
    )

    # K — invalid profile references.
    try:
        avito_db.create_search(
            conn, "Bad", "https://example.test/bad", 60, ai_profile_id=9999
        )
        check("K: create invalid profile", False)
    except ValueError:
        check("K: create invalid profile", True)
    try:
        avito_db.set_search_ai_profile(conn, search_id, 9999)
        check("K: set invalid profile", False)
    except ValueError:
        check("K: set invalid profile", True)

    # L — delete missing profile.
    check("L: delete missing", avito_db.delete_ai_profile(conn, 9999) is False)

    # M — migration of an old search_queries table.
    remove_db(MIGRATION_DB)
    old = sqlite3.connect(str(MIGRATION_DB))
    old.execute(
        """
        CREATE TABLE search_queries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT 1,
            interval_minutes INTEGER NOT NULL DEFAULT 60,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            last_run_at DATETIME,
            next_run_at DATETIME,
            last_status TEXT,
            last_error TEXT
        )
        """
    )
    old.execute(
        "INSERT INTO search_queries(name, url, created_at, updated_at) "
        "VALUES('old', 'https://example.test/old', '2026-01-01T00:00:00+00:00', "
        "'2026-01-01T00:00:00+00:00')"
    )
    old.commit()
    old.close()
    migration = avito_db.connect(MIGRATION_DB)
    avito_db.init_db(migration)
    avito_db.init_db(migration)
    columns = {
        row[1] for row in migration.execute("PRAGMA table_info(search_queries)")
    }
    tables = {
        row[0]
        for row in migration.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    check("M: ai_profile_id added", "ai_profile_id" in columns)
    check("M: ai_profiles table", "ai_profiles" in tables)
    check(
        "M: old search preserved",
        migration.execute("SELECT COUNT(*) FROM search_queries").fetchone()[0] == 1,
    )
    check(
        "M: old search profile null",
        migration.execute(
            "SELECT ai_profile_id FROM search_queries WHERE name='old'"
        ).fetchone()[0]
        is None,
    )
    check(
        "M: integrity",
        migration.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
    )
    migration.close()

    # N — profile prompt is plain text, not JSON.
    plain_id = avito_db.create_ai_profile(
        conn,
        "Plain",
        "",
        "Хочу устройства с хорошей ремонтопригодностью и полным комплектом.",
    )
    plain = avito_db.get_ai_profile(conn, plain_id)
    check("N: plain prompt stored", "ремонтопригодностью" in plain["prompt"])
    check("N: plain prompt version", plain["version"] == 1)

    # O — multiple independent profiles.
    check("O: multiple profiles", len(avito_db.list_ai_profiles(conn)) >= 2)

    conn.close()
    remove_db(DB_PATH)
    remove_db(MIGRATION_DB)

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
