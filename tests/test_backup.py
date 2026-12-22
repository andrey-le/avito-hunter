#!/usr/bin/env python3
"""Tests A–O for full export/import (BK-1).

The tests use temporary databases and never call Avito, Telegram or an AI
provider.  A real ZIP archive is created and restored.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import backup_service  # noqa: E402
import secret_store  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
PASSWORD = "correct-horse-battery"


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class FakeManager:
    def __init__(self):
        self.stopped = 0
        self.started = 0

    def stop(self, timeout: float = 5.0) -> None:
        self.stopped += 1

    def start(self) -> None:
        self.started += 1


def make_db(path: Path) -> sqlite3.Connection:
    conn = avito_db.connect(path)
    avito_db.init_db(conn)
    return conn


def seed(conn: sqlite3.Connection, avito_id: str = "bk-1") -> int:
    search_id = avito_db.create_search(
        conn, "Backup search", "https://example.test/1", 60
    )
    avito_db.import_announcements(
        conn,
        [
            {
                "id": avito_id,
                "title": f"Listing {avito_id}",
                "price": 100,
                "link": f"https://www.avito.ru/item/{avito_id}",
                "location": "Москва",
                "reserved": False,
                "shipping_available": True,
            }
        ],
        scan_id=1,
        search_id=search_id,
    )
    avito_db.set_ai_settings(
        conn,
        provider_name="Local",
        base_url="http://127.0.0.1:8080/v1",
        model="test-model",
    )
    avito_db.set_telegram_settings(
        conn, bot_name="@test", chat_id="12345", enabled=True
    )
    with conn:
        secret_store.set_secret(
            conn, secret_store.TELEGRAM_TOKEN, "123:telegram-token"
        )
        secret_store.set_secret(conn, secret_store.AI_API_KEY, "sk-test-key")
    return search_id


def export(db_path: Path, backups: Path, password: str | None = PASSWORD) -> Path:
    zip_path = backup_service.export_backup(db_path, backups, password)
    # The service returns a file in its own temporary directory; keep a copy
    # inside the test directory and remove the service work dir.
    target = backups / zip_path.name
    shutil.copyfile(zip_path, target)
    shutil.rmtree(zip_path.parent, ignore_errors=True)
    return target


def rewrite_zip(source: Path, target: Path, replace: dict[str, bytes]) -> None:
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(
        target, "w", zipfile.ZIP_DEFLATED
    ) as dst:
        for info in src.infolist():
            data = replace.get(info.filename)
            if data is None:
                data = src.read(info.filename)
            dst.writestr(info.filename, data)


def manifest_of(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as archive:
        return json.loads(archive.read(backup_service.MANIFEST_NAME))


def test_a_export_empty() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "empty.db"
        conn = make_db(db_path)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        check("A: zip created", zip_path.is_file(), str(zip_path))
        preview = backup_service.inspect_backup(zip_path, PASSWORD)
        check("A: zero searches", preview["search_queries"] == 0, str(preview))
        check("A: zero listings", preview["listings"] == 0, str(preview))
        check("A: encrypted", preview["encrypted_secrets"] is True, str(preview))
        manifest = manifest_of(zip_path)
        check(
            "A: manifest format",
            manifest["format"] == "avito-hunter-backup"
            and manifest["format_version"] == 1,
            str(manifest),
        )
        check(
            "A: manifest files",
            set(manifest["files"])
            == {
                backup_service.DB_NAME,
                backup_service.CONFIG_NAME,
                backup_service.SECRETS_NAME,
            },
            str(manifest["files"]),
        )


def test_b_export_data() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "data.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        preview = backup_service.inspect_backup(zip_path, PASSWORD)
        check("B: one search", preview["search_queries"] == 1, str(preview))
        check("B: one listing", preview["listings"] == 1, str(preview))
        check("B: AI settings", preview["has_ai_settings"] is True, str(preview))
        check(
            "B: Telegram settings",
            preview["has_telegram_settings"] is True,
            str(preview),
        )


def test_c_secrets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "secrets.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        preview = backup_service.inspect_backup(zip_path, PASSWORD)
        check(
            "C: secrets listed",
            "telegram:bot_token" in preview["secrets"]
            and "ai:api_key" in preview["secrets"],
            str(preview["secrets"]),
        )
        try:
            backup_service.inspect_backup(zip_path, "wrong-password")
            check("C: wrong password rejected", False)
        except backup_service.BackupError as exc:
            check(
                "C: wrong password rejected",
                exc.code == "wrong_password",
                str(exc),
            )
        # The database inside the archive must not contain the secret tables.
        with zipfile.ZipFile(zip_path) as archive:
            db_bytes = archive.read(backup_service.DB_NAME)
        extracted = tmp / "extracted.db"
        extracted.write_bytes(db_bytes)
        conn = sqlite3.connect(str(extracted))
        try:
            for table in ("secret_settings", "telegram_secrets", "ai_secrets"):
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
                check(f"C: {table} stripped", count == 0, str(count))
        finally:
            conn.close()


def test_d_import_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source = tmp / "source.db"
        conn = make_db(source)
        seed(conn, "bk-source")
        conn.close()
        zip_path = export(source, tmp / "backups")

        target = tmp / "target.db"
        conn = make_db(target)
        avito_db.create_search(conn, "Old search", "https://old.test/1", 60)
        conn.close()

        manager = FakeManager()
        preview = backup_service.import_backup(
            zip_path, PASSWORD, target, tmp / "backups", manager=manager
        )
        check("D: manager stopped", manager.stopped == 1, str(manager.stopped))
        check("D: manager started", manager.started == 1, str(manager.started))
        check("D: preview listings", preview["listings"] == 1, str(preview))

        conn = avito_db.connect(target)
        try:
            searches = conn.execute(
                "SELECT name FROM search_queries"
            ).fetchall()
            check(
                "D: searches replaced",
                [row["name"] for row in searches] == ["Backup search"],
                str([row["name"] for row in searches]),
            )
            check(
                "D: listing restored",
                conn.execute(
                    "SELECT COUNT(*) FROM listings WHERE avito_id = 'bk-source'"
                ).fetchone()[0]
                == 1,
            )
            check(
                "D: telegram token restored",
                secret_store.get_secret(conn, secret_store.TELEGRAM_TOKEN)
                == "123:telegram-token",
            )
            check(
                "D: ai key restored",
                secret_store.get_secret(conn, secret_store.AI_API_KEY)
                == "sk-test-key",
            )
            check(
                "D: telegram chat restored",
                avito_db.get_telegram_settings(conn)["chat_id"] == "12345",
            )
            check(
                "D: new app password",
                secret_store.get_password(conn) != "",
            )
        finally:
            conn.close()


def test_e_wrong_password_keeps_target() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source = tmp / "source.db"
        conn = make_db(source)
        seed(conn)
        conn.close()
        zip_path = export(source, tmp / "backups")

        target = tmp / "target.db"
        conn = make_db(target)
        avito_db.create_search(conn, "Keep me", "https://keep.test/1", 60)
        conn.close()

        try:
            backup_service.import_backup(
                zip_path, "wrong-password", target, tmp / "backups"
            )
            check("E: wrong password rejected", False)
        except backup_service.BackupError as exc:
            check(
                "E: wrong password rejected",
                exc.code == "wrong_password",
                str(exc),
            )
        conn = avito_db.connect(target)
        try:
            names = [
                row["name"]
                for row in conn.execute("SELECT name FROM search_queries")
            ]
            check("E: target unchanged", names == ["Keep me"], str(names))
        finally:
            conn.close()


def test_f_corrupt_zip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bad = tmp / "bad.zip"
        bad.write_bytes(b"not a zip file")
        try:
            backup_service.inspect_backup(bad, PASSWORD)
            check("F: corrupt zip rejected", False)
        except backup_service.BackupError as exc:
            check("F: corrupt zip rejected", exc.code == "zip", str(exc))


def test_g_checksum_mismatch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "source.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        tampered = tmp / "tampered.zip"
        with zipfile.ZipFile(zip_path) as archive:
            db_bytes = archive.read(backup_service.DB_NAME)
        rewrite_zip(
            zip_path,
            tampered,
            {backup_service.DB_NAME: db_bytes + b"tampered"},
        )
        try:
            backup_service.inspect_backup(tampered, PASSWORD)
            check("G: checksum rejected", False)
        except backup_service.BackupError as exc:
            check("G: checksum rejected", exc.code == "checksum", str(exc))


def test_h_corrupt_database() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "source.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        manifest = manifest_of(zip_path)
        corrupt = b"this is not a sqlite database"
        manifest["files"][backup_service.DB_NAME] = {
            "size": len(corrupt),
            "sha256": __import__("hashlib").sha256(corrupt).hexdigest(),
        }
        tampered = tmp / "corrupt-db.zip"
        rewrite_zip(
            zip_path,
            tampered,
            {
                backup_service.DB_NAME: corrupt,
                backup_service.MANIFEST_NAME: json.dumps(manifest).encode(),
            },
        )
        try:
            backup_service.inspect_backup(tampered, PASSWORD)
            check("H: corrupt db rejected", False)
        except backup_service.BackupError as exc:
            check(
                "H: corrupt db rejected",
                exc.code in ("database_integrity", "database_open", "database_schema"),
                str(exc),
            )


def test_i_incompatible_version() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "source.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        for field, value, code in (
            ("format_version", 99, "format_version"),
            ("app_version", "99.0", "app_version"),
            ("database_schema_version", 99, "schema_version"),
        ):
            manifest = manifest_of(zip_path)
            manifest[field] = value
            tampered = tmp / f"bad-{field}.zip"
            rewrite_zip(
                zip_path,
                tampered,
                {backup_service.MANIFEST_NAME: json.dumps(manifest).encode()},
            )
            try:
                backup_service.inspect_backup(tampered, PASSWORD)
                check(f"I: {field} rejected", False)
            except backup_service.BackupError as exc:
                check(f"I: {field} rejected", exc.code == code, str(exc))


def test_j_rollback_on_restore_error() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source = tmp / "source.db"
        conn = make_db(source)
        seed(conn, "bk-source")
        conn.close()
        zip_path = export(source, tmp / "backups")

        target = tmp / "target.db"
        conn = make_db(target)
        avito_db.create_search(conn, "Keep me", "https://keep.test/1", 60)
        conn.close()

        original = avito_db.init_db
        calls = {"count": 0}

        def flaky(conn):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated restore failure")
            return original(conn)

        with patch.object(avito_db, "init_db", side_effect=flaky):
            try:
                backup_service.import_backup(
                    zip_path, PASSWORD, target, tmp / "backups"
                )
                check("J: restore failed", False)
            except backup_service.BackupError as exc:
                check(
                    "J: restore failed",
                    exc.code == "restore_failed",
                    str(exc),
                )
        conn = avito_db.connect(target)
        try:
            names = [
                row["name"]
                for row in conn.execute("SELECT name FROM search_queries")
            ]
            check("J: target rolled back", names == ["Keep me"], str(names))
        finally:
            conn.close()


def test_k_app_after_import() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source = tmp / "source.db"
        conn = make_db(source)
        seed(conn)
        conn.close()
        zip_path = export(source, tmp / "backups")

        target = tmp / "target.db"
        conn = make_db(target)
        conn.close()
        backup_service.import_backup(
            zip_path, PASSWORD, target, tmp / "backups"
        )
        app = web_app.create_app(target, start_scheduler=False, auth_required=False)
        client = TestClient(app, raise_server_exceptions=False)
        check("K: health 200", client.get("/health").status_code == 200)
        searches = client.get("/api/searches")
        check("K: searches API", searches.status_code == 200, searches.text[:200])
        check(
            "K: restored search visible",
            any(
                item["name"] == "Backup search"
                for item in searches.json()
            ),
            searches.text[:300],
        )


def test_l_wal_snapshot() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "wal.db"
        conn = make_db(db_path)
        seed(conn, "bk-wal")
        # Keep the WAL file populated: do not checkpoint before the export.
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        preview = backup_service.inspect_backup(zip_path, PASSWORD)
        check("L: WAL data exported", preview["listings"] == 1, str(preview))


def test_m_cross_directory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source_dir = tmp / "windows-like"
        source_dir.mkdir()
        source = source_dir / "avito_hunter.db"
        conn = make_db(source)
        seed(conn, "bk-cross")
        conn.close()
        zip_path = export(source, source_dir / "backups")

        target_dir = tmp / "linux-like"
        target_dir.mkdir()
        target = target_dir / "avito_hunter.db"
        conn = make_db(target)
        conn.close()
        backup_service.import_backup(
            zip_path, PASSWORD, target, target_dir / "backups"
        )
        conn = avito_db.connect(target)
        try:
            check(
                "M: cross-directory import",
                conn.execute(
                    "SELECT COUNT(*) FROM listings WHERE avito_id = 'bk-cross'"
                ).fetchone()[0]
                == 1,
            )
        finally:
            conn.close()
        manifest = manifest_of(zip_path)
        check(
            "M: relative archive paths",
            all(
                name.startswith("backup/") and ":" not in name
                for name in manifest["files"]
            ),
            str(list(manifest["files"])),
        )


def test_n_passwordless_export() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "plain.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        zip_path = export(db_path, tmp / "backups", password=None)
        preview = backup_service.inspect_backup(zip_path, None)
        check(
            "N: no encrypted secrets",
            preview["encrypted_secrets"] is False,
            str(preview),
        )
        check("N: no secrets listed", preview["secrets"] == [], str(preview))
        with zipfile.ZipFile(zip_path) as archive:
            check(
                "N: no secrets file",
                backup_service.SECRETS_NAME not in archive.namelist(),
                str(archive.namelist()),
            )


def test_o_backup_events() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "events.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        export(db_path, tmp / "backups")
        conn = avito_db.connect(db_path)
        try:
            events = avito_db.list_backup_events(conn)
            check(
                "O: export event recorded",
                any(
                    item["operation"] == "export"
                    and item["result"] == "success"
                    for item in events
                ),
                str(events),
            )
        finally:
            conn.close()


def test_p_web_endpoints() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "web.db"
        conn = make_db(db_path)
        seed(conn)
        conn.close()
        app = web_app.create_app(db_path, start_scheduler=False, auth_required=False)
        client = TestClient(app, raise_server_exceptions=False)

        exported = client.post(
            "/api/backup/export", json={"password": PASSWORD}
        )
        check("P: export 200", exported.status_code == 200, exported.text[:200])
        check(
            "P: export is zip",
            exported.content[:2] == b"PK",
            str(exported.content[:8]),
        )
        check(
            "P: export filename",
            "avito-hunter-backup-" in exported.headers.get(
                "content-disposition", ""
            ),
            exported.headers.get("content-disposition", ""),
        )
        js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        for endpoint in (
            "/api/backup/export",
            "/api/backup/inspect",
            "/api/backup/import",
        ):
            start = js.find(f'fetch("{endpoint}"')
            block = js[start : start + 260] if start >= 0 else ""
            check(
                f"P: {endpoint} sends csrf",
                start >= 0 and "X-CSRF-Token" in block,
                block[:120],
            )

        inspected = client.post(
            "/api/backup/inspect",
            files={
                "file": (
                    "backup.zip",
                    exported.content,
                    "application/zip",
                )
            },
            data={"password": PASSWORD},
        )
        check("P: inspect 200", inspected.status_code == 200, inspected.text[:200])
        check(
            "P: inspect preview",
            inspected.json().get("listings") == 1,
            inspected.text[:300],
        )

        imported = client.post(
            "/api/backup/import",
            files={
                "file": (
                    "backup.zip",
                    exported.content,
                    "application/zip",
                )
            },
            data={"password": PASSWORD, "confirm": "yes"},
        )
        check("P: import 200", imported.status_code == 200, imported.text[:300])
        check(
            "P: import ok",
            imported.json().get("ok") is True,
            imported.text[:300],
        )
        searches = client.get("/api/searches")
        check(
            "P: restored search",
            any(
                item["name"] == "Backup search"
                for item in searches.json()
            ),
            searches.text[:300],
        )
        events = client.get("/api/backup/events")
        check(
            "P: events endpoint",
            events.status_code == 200
            and any(
                item["operation"] == "import"
                for item in events.json().get("items", [])
            ),
            events.text[:300],
        )


def test_q_proxy_secrets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db_path = tmp / "proxy.db"
        conn = make_db(db_path)
        seed(conn)
        avito_db.set_proxy_settings(
            conn,
            list_text="http://user:pass@proxy.example.com:8080",
            mode="manual",
            selected="http://user:pass@proxy.example.com:8080",
        )
        conn.close()
        zip_path = export(db_path, tmp / "backups")
        with zipfile.ZipFile(zip_path) as archive:
            config = json.loads(
                archive.read(backup_service.CONFIG_NAME)
            )
            db_bytes = archive.read(backup_service.DB_NAME)
        check(
            "Q: config proxy redacted",
            config["settings"]["proxy_list_text"] == ""
            and "user:pass" not in json.dumps(config),
            str(config["settings"].get("proxy_list_text")),
        )
        extracted = tmp / "proxy-extracted.db"
        extracted.write_bytes(db_bytes)
        conn = sqlite3.connect(str(extracted))
        try:
            value = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'proxy_list_text'"
            ).fetchone()[0]
            check("Q: db proxy redacted", value == "", str(value))
        finally:
            conn.close()

        target = tmp / "proxy-target.db"
        conn = make_db(target)
        conn.close()
        backup_service.import_backup(
            zip_path, PASSWORD, target, tmp / "backups"
        )
        conn = avito_db.connect(target)
        try:
            restored = avito_db.get_proxy_settings(conn)["list_text"]
            check(
                "Q: proxy restored",
                restored == "http://user:pass@proxy.example.com:8080",
                restored,
            )
        finally:
            conn.close()


def test_r_telegram_profiles() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        source = tmp / "source.db"
        conn = make_db(source)
        avito_db.set_telegram_settings(
            conn,
            bot_name="@test",
            chat_id="111",
            bot_token="111:legacy",
            enabled=True,
            notify_new=True,
        )
        first = avito_db.list_telegram_profiles(conn)[0]
        avito_db.set_telegram_profile_bot_identity(
            conn, first["id"], 111, "legacy_bot", "Legacy Bot"
        )
        second = avito_db.create_telegram_profile(
            conn,
            "Роутеры",
            "222",
            "222:token",
            bot_id=222,
            bot_username="routers_bot",
            bot_name="Routers Bot",
        )
        search_id = avito_db.create_search(
            conn, "Profiles", "https://example.test/p", 60
        )
        avito_db.set_search_telegram_bindings(
            conn,
            search_id,
            [
                {"profile_id": first["id"]},
                {
                    "profile_id": second["id"],
                    "notify_ai_analyzed": True,
                    "min_ai_score": 70,
                    "notify_price_drop": False,
                },
            ],
        )
        conn.close()

        zip_path = export(source, tmp / "backups")
        preview = backup_service.inspect_backup(zip_path, PASSWORD)
        check(
            "R: preview profiles",
            preview["telegram_profiles"] == 2,
            str(preview),
        )
        check(
            "R: preview schema version",
            preview["database_schema_version"] == avito_db.DB_SCHEMA_VERSION,
            str(preview),
        )
        check(
            "R: preview has telegram",
            preview["has_telegram_settings"] is True,
            str(preview),
        )
        check(
            "R: profile secrets listed",
            "telegram:profile:1:token" in preview["secrets"]
            and "telegram:profile:2:token" in preview["secrets"],
            str(preview["secrets"]),
        )

        target = tmp / "target.db"
        conn = make_db(target)
        conn.close()
        backup_service.import_backup(
            zip_path, PASSWORD, target, tmp / "backups"
        )
        conn = avito_db.connect(target)
        try:
            profiles = avito_db.list_telegram_profiles(conn)
            check(
                "R: profiles restored",
                [(p["name"], p["chat_id"]) for p in profiles]
                == [("Основной", "111"), ("Роутеры", "222")],
                str(profiles),
            )
            check(
                "R: bot identities restored",
                [
                    (p["bot_id"], p["bot_username"], p["bot_name"])
                    for p in profiles
                ]
                == [
                    (111, "legacy_bot", "Legacy Bot"),
                    (222, "routers_bot", "Routers Bot"),
                ],
                str(profiles),
            )
            bindings = avito_db.get_search_telegram_bindings(conn, 1)
            check(
                "R: bindings restored",
                len(bindings) == 2,
                str(bindings),
            )
            check(
                "R: filters restored",
                bindings[1]["notify_ai_analyzed"] == 1
                and bindings[1]["min_ai_score"] == 70
                and bindings[1]["notify_price_drop"] == 0,
                str(bindings[1]),
            )
            check(
                "R: profile 1 token",
                avito_db.get_telegram_profile_token(
                    conn, profiles[0]["id"]
                )
                == "111:legacy",
            )
            check(
                "R: profile 2 token",
                avito_db.get_telegram_profile_token(
                    conn, profiles[1]["id"]
                )
                == "222:token",
            )
        finally:
            conn.close()


def main() -> int:
    test_a_export_empty()
    test_b_export_data()
    test_c_secrets()
    test_d_import_roundtrip()
    test_e_wrong_password_keeps_target()
    test_f_corrupt_zip()
    test_g_checksum_mismatch()
    test_h_corrupt_database()
    test_i_incompatible_version()
    test_j_rollback_on_restore_error()
    test_k_app_after_import()
    test_l_wal_snapshot()
    test_m_cross_directory()
    test_n_passwordless_export()
    test_o_backup_events()
    test_p_web_endpoints()
    test_q_proxy_secrets()
    test_r_telegram_profiles()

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
