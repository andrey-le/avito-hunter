#!/usr/bin/env python3
"""Full export and import of an Avito Hunter installation (BK-1).

The archive is a ZIP file with a fixed layout::

    backup/manifest.json
    backup/database/avito_hunter.db
    backup/config/application_config.json
    backup/security/secrets.enc        (optional, password protected)

The database is copied with the SQLite Backup API, so a live WAL database is
captured consistently.  Secret tables are removed from the exported database;
secrets are stored only in ``secrets.enc``, encrypted with the archive password
(AES-256-GCM, PBKDF2-HMAC-SHA256).  On import the secrets are re-encrypted with
a fresh application password of the target installation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import app_paths
import avito_db
import maintenance
import secret_store

FORMAT = "avito-hunter-backup"
FORMAT_VERSION = 1
ARCHIVE_ROOT = "backup"
MANIFEST_NAME = f"{ARCHIVE_ROOT}/manifest.json"
DB_NAME = f"{ARCHIVE_ROOT}/database/avito_hunter.db"
CONFIG_NAME = f"{ARCHIVE_ROOT}/config/application_config.json"
SECRETS_NAME = f"{ARCHIVE_ROOT}/security/secrets.enc"

MAX_ARCHIVE_BYTES = 2 * 1024 ** 3
MAX_UNCOMPRESSED_BYTES = 4 * 1024 ** 3
MAX_COMPRESSION_RATIO = 200

SECRETS_MAGIC = b"AHBK"
SECRETS_VERSION = 1
SECRETS_KDF_ITERATIONS = 300_000
SECRETS_SALT_SIZE = 16
SECRETS_NONCE_SIZE = 12
SECRETS_KEY_SIZE = 32
SECRETS_AAD = b"avito-hunter:backup:secrets:v1"
PROXY_SECRET = "proxy:list_text"
PROXY_SELECTED_SECRET = "proxy:selected"

_REQUIRED_TABLES = {
    "listings",
    "search_queries",
    "app_settings",
    "ai_profiles",
    "ai_analyses",
}


class BackupError(RuntimeError):
    """A safe, user-facing export/import error."""

    def __init__(self, message: str, code: str = "backup_error"):
        super().__init__(message)
        self.code = code


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _version_tuple(value: Any) -> tuple[int, ...]:
    parts: list[int] = []
    for part in str(value or "0").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ----------------------------------------------------------------------
# Archive password encryption
# ----------------------------------------------------------------------
def _derive_archive_key(password: str, salt: bytes, iterations: int) -> bytes:
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=SECRETS_KEY_SIZE,
        salt=salt,
        iterations=int(iterations),
    ).derive(password.encode("utf-8"))


def _encrypt_secrets(payload: dict[str, str], password: str) -> bytes:
    salt = os.urandom(SECRETS_SALT_SIZE)
    nonce = os.urandom(SECRETS_NONCE_SIZE)
    key = _derive_archive_key(password, salt, SECRETS_KDF_ITERATIONS)
    plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, SECRETS_AAD)
    return (
        SECRETS_MAGIC
        + bytes([SECRETS_VERSION])
        + salt
        + int(SECRETS_KDF_ITERATIONS).to_bytes(4, "big")
        + nonce
        + ciphertext
    )


def _decrypt_secrets(blob: bytes, password: str) -> dict[str, str]:
    header = len(SECRETS_MAGIC) + 1
    if not blob.startswith(SECRETS_MAGIC) or len(blob) < header + 4:
        raise BackupError("Файл секретов повреждён", "secrets_format")
    version = blob[len(SECRETS_MAGIC)]
    if version != SECRETS_VERSION:
        raise BackupError(
            f"Неподдерживаемая версия файла секретов: {version}",
            "secrets_version",
        )
    salt_start = header
    salt_end = salt_start + SECRETS_SALT_SIZE
    iterations_end = salt_end + 4
    nonce_end = iterations_end + SECRETS_NONCE_SIZE
    if len(blob) < nonce_end + 16:
        raise BackupError("Файл секретов повреждён", "secrets_format")
    salt = blob[salt_start:salt_end]
    iterations = int.from_bytes(blob[salt_end:iterations_end], "big")
    nonce = blob[iterations_end:nonce_end]
    ciphertext = blob[nonce_end:]
    key = _derive_archive_key(password, salt, iterations)
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, SECRETS_AAD)
    except InvalidTag as exc:
        raise BackupError("Неверный пароль архива", "wrong_password") from exc
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BackupError("Файл секретов повреждён", "secrets_format") from exc
    if not isinstance(data, dict):
        raise BackupError("Файл секретов повреждён", "secrets_format")
    return {str(key): str(value) for key, value in data.items()}


# ----------------------------------------------------------------------
# Database snapshot and validation
# ----------------------------------------------------------------------
def _snapshot_database(db_path: Path, destination: Path) -> None:
    source = sqlite3.connect(str(db_path), timeout=30)
    target = sqlite3.connect(str(destination))
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")
        target.commit()
        check = target.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise BackupError(
                f"Копия базы данных повреждена: {check[0] if check else 'unknown'}",
                "database_integrity",
            )
    finally:
        target.close()
        source.close()


def _check_sqlite(path: Path) -> None:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackupError(
            f"Не удалось открыть базу данных архива: {exc}",
            "database_open",
        ) from exc
    try:
        try:
            check = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise BackupError(
                "База данных архива не является корректной SQLite-базой",
                "database_integrity",
            ) from exc
        if not check or check[0] != "ok":
            raise BackupError(
                "База данных архива не прошла проверку целостности",
                "database_integrity",
            )
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        except sqlite3.DatabaseError as exc:
            raise BackupError(
                "Не удалось прочитать схему базы данных архива",
                "database_schema",
            ) from exc
        missing = _REQUIRED_TABLES - tables
        if missing:
            raise BackupError(
                "В базе данных архива отсутствуют таблицы: "
                + ", ".join(sorted(missing)),
                "database_schema",
            )
    finally:
        conn.close()


def _read_settings(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        str(row["key"]): str(row["value"] or "")
        for row in conn.execute("SELECT key, value FROM app_settings")
    }


def _collect_secrets(conn: sqlite3.Connection) -> dict[str, str]:
    payload: dict[str, str] = {}
    for name in secret_store.list_secrets(conn):
        try:
            value = secret_store.get_secret(conn, name)
        except secret_store.SecretStoreError:
            value = None
        if value:
            payload[name] = value
    # The login password hash travels with the other secrets so the same
    # password keeps working after a restore.  It is never stored in clear.
    try:
        auth_hash = secret_store.get_auth_hash(conn)
    except secret_store.SecretStoreError:
        auth_hash = None
    if auth_hash:
        payload[secret_store.AUTH_PASSWORD_HASH] = auth_hash
    proxy = avito_db.get_app_setting(conn, "proxy_list_text") or ""
    if proxy.strip():
        payload[PROXY_SECRET] = proxy
    selected = avito_db.get_app_setting(conn, "proxy_selected") or ""
    if selected.strip():
        payload[PROXY_SELECTED_SECRET] = selected
    return payload


def _strip_secrets(
    conn: sqlite3.Connection, vacuum_target: Path | None = None
) -> None:
    """Delete stored secrets from the snapshot and rebuild it.

    ``VACUUM INTO`` is used instead of plain ``VACUUM``: the latter needs a
    writable OS temp directory, which is not guaranteed (a locked-down
    ``%TEMP%`` makes it fail with "unable to open database file").  The target
    file is written next to the snapshot and replaces it afterwards.
    """
    with conn:
        conn.execute("DELETE FROM secret_settings")
        conn.execute("DELETE FROM telegram_secrets")
        conn.execute("DELETE FROM ai_secrets")
        # Sessions are host-bound: they must never travel inside an archive.
        conn.execute("DELETE FROM auth_sessions")
        conn.execute("DELETE FROM auth_attempts")
        conn.execute(
            "UPDATE app_settings SET value = '' "
            "WHERE key IN ('proxy_list_text', 'proxy_selected')"
        )
    if vacuum_target is not None:
        conn.execute("VACUUM INTO ?", (str(vacuum_target),))
    else:
        conn.execute("VACUUM")


# ----------------------------------------------------------------------
# Export
# ----------------------------------------------------------------------
def export_backup(
    db_path: str | Path,
    backup_dir: str | Path,
    password: str | None = None,
) -> Path:
    """Create a portable ZIP archive and return its path.

    The caller owns the returned file and its temporary directory.
    """
    db_path = Path(db_path).resolve()
    backup_dir = Path(backup_dir).resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="ah-export-"))
    try:
        snapshot = work / "avito_hunter.db"
        _snapshot_database(db_path, snapshot)

        conn = sqlite3.connect(str(snapshot))
        conn.row_factory = sqlite3.Row
        vacuumed = work / "avito_hunter_vacuumed.db"
        try:
            settings = _read_settings(conn)
            proxy_configured = bool(
                (settings.get("proxy_list_text") or "").strip()
            )
            secrets_payload = _collect_secrets(conn)
            _strip_secrets(conn, vacuumed)
        finally:
            conn.close()
        # Replace the snapshot with the rebuilt copy so deleted secrets do not
        # survive in free pages of the archived database.
        vacuumed.replace(snapshot)

        # Proxy credentials are a secret: they live only in secrets.enc.
        settings["proxy_list_text"] = ""
        settings["proxy_selected"] = ""
        config = {
            "app_version": app_paths.APP_VERSION,
            "database_schema_version": avito_db.DB_SCHEMA_VERSION,
            "settings": settings,
            "proxy_configured": proxy_configured,
        }
        config_path = work / "application_config.json"
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        files: dict[str, Path] = {
            DB_NAME: snapshot,
            CONFIG_NAME: config_path,
        }
        if password:
            secrets_path = work / "secrets.enc"
            secrets_path.write_bytes(
                _encrypt_secrets(secrets_payload, password)
            )
            files[SECRETS_NAME] = secrets_path

        manifest = {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "app_version": app_paths.APP_VERSION,
            "database_schema_version": avito_db.DB_SCHEMA_VERSION,
            "created_at": _utcnow(),
            "sqlite_version": sqlite3.sqlite_version,
            "encrypted_secrets": bool(password),
            "files": {
                name: {
                    "size": path.stat().st_size,
                    "sha256": _sha256_file(path),
                }
                for name, path in files.items()
            },
        }
        manifest_path = work / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
        zip_path = work / f"avito-hunter-backup-{stamp}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(manifest_path, MANIFEST_NAME)
            for name, path in files.items():
                archive.write(path, name)

        with zipfile.ZipFile(zip_path) as archive:
            if MANIFEST_NAME not in archive.namelist():
                raise BackupError(
                    "Созданный архив не содержит manifest.json",
                    "archive_invalid",
                )

        _record_event(
            db_path,
            "export",
            "success",
            archive_size=zip_path.stat().st_size,
        )
        return zip_path
    except Exception as exc:
        shutil.rmtree(work, ignore_errors=True)
        _record_event(db_path, "export", "error", error=str(exc))
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"Не удалось создать архив: {exc}") from exc


# ----------------------------------------------------------------------
# ZIP validation and extraction
# ----------------------------------------------------------------------
def _check_member_name(name: str) -> None:
    if not name.startswith(ARCHIVE_ROOT + "/"):
        raise BackupError(
            f"Недопустимый путь в архиве: {name}", "archive_path"
        )
    if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise BackupError(
            f"Недопустимый путь в архиве: {name}", "archive_path"
        )
    if any(part in ("", ".", "..") for part in name.split("/")):
        raise BackupError(
            f"Недопустимый путь в архиве: {name}", "archive_path"
        )


def _validate_manifest(manifest: Any) -> None:
    if not isinstance(manifest, dict):
        raise BackupError("manifest.json повреждён", "manifest")
    if manifest.get("format") != FORMAT:
        raise BackupError("Неизвестный формат архива", "manifest")
    try:
        format_version = int(manifest.get("format_version", 0))
    except (TypeError, ValueError) as exc:
        raise BackupError("Некорректная версия формата", "manifest") from exc
    if format_version != FORMAT_VERSION:
        raise BackupError(
            f"Неподдерживаемая версия формата архива: {format_version}",
            "format_version",
        )
    if _version_tuple(manifest.get("app_version")) > _version_tuple(
        app_paths.APP_VERSION
    ):
        raise BackupError(
            "Архив создан более новой версией Avito Hunter "
            f"({manifest.get('app_version')}); установите её и повторите импорт",
            "app_version",
        )
    try:
        schema_version = int(manifest.get("database_schema_version", 0))
    except (TypeError, ValueError) as exc:
        raise BackupError("Некорректная версия схемы БД", "manifest") from exc
    if schema_version > avito_db.DB_SCHEMA_VERSION:
        raise BackupError(
            "Схема базы данных архива новее текущей "
            f"({schema_version} > {avito_db.DB_SCHEMA_VERSION})",
            "schema_version",
        )
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise BackupError("manifest.json не содержит файлов", "manifest")
    for name, meta in files.items():
        _check_member_name(str(name))
        if not isinstance(meta, dict):
            raise BackupError("manifest.json повреждён", "manifest")
        size = meta.get("size")
        if not isinstance(size, int) or size < 0:
            raise BackupError("manifest.json повреждён", "manifest")
        sha = str(meta.get("sha256") or "").lower()
        if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha):
            raise BackupError("manifest.json повреждён", "manifest")


def _extract_member(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path
) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(info) as source, target.open("wb") as destination:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UNCOMPRESSED_BYTES:
                raise BackupError(
                    "Архив слишком большой после распаковки", "archive_size"
                )
            digest.update(chunk)
            destination.write(chunk)
    return size, digest.hexdigest()


def _extract_and_validate(
    zip_path: str | Path, password: str | None
) -> tuple[Path, dict[str, Any], dict[str, str]]:
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise BackupError("Файл архива не найден", "archive_missing")
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise BackupError("Архив слишком большой", "archive_size")
    work = Path(tempfile.mkdtemp(prefix="ah-import-"))
    try:
        try:
            archive = zipfile.ZipFile(zip_path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise BackupError("Файл не является корректным ZIP-архивом", "zip") from exc
        with archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise BackupError(
                    "Архив содержит дублирующиеся имена файлов", "archive_duplicate"
                )
            total = 0
            for info in infos:
                _check_member_name(info.filename)
                total += info.file_size
                if total > MAX_UNCOMPRESSED_BYTES:
                    raise BackupError(
                        "Архив слишком большой после распаковки", "archive_size"
                    )
                if info.compress_size and info.file_size:
                    ratio = info.file_size / info.compress_size
                    if ratio > MAX_COMPRESSION_RATIO:
                        raise BackupError(
                            "Подозрительная степень сжатия архива", "zip_bomb"
                        )
            if MANIFEST_NAME not in names:
                raise BackupError(
                    "В архиве отсутствует manifest.json", "manifest"
                )
            try:
                manifest = json.loads(archive.read(MANIFEST_NAME))
            except (ValueError, UnicodeDecodeError) as exc:
                raise BackupError("manifest.json повреждён", "manifest") from exc
            _validate_manifest(manifest)
            expected = set(manifest["files"]) | {MANIFEST_NAME}
            if set(names) != expected:
                raise BackupError(
                    "Состав архива не совпадает с manifest.json", "archive_files"
                )
            for name, meta in manifest["files"].items():
                info = archive.getinfo(name)
                target = work / name.replace("/", os.sep)
                size, sha = _extract_member(archive, info, target)
                if size != meta["size"] or sha != str(meta["sha256"]).lower():
                    raise BackupError(
                        f"Контрольная сумма файла не совпадает: {name}",
                        "checksum",
                    )

        _check_sqlite(work / DB_NAME)
        secrets_payload: dict[str, str] = {}
        if manifest.get("encrypted_secrets"):
            if not password:
                raise BackupError(
                    "Архив защищён паролем: введите пароль", "password_required"
                )
            secrets_payload = _decrypt_secrets(
                (work / SECRETS_NAME).read_bytes(), password
            )
        return work, manifest, secrets_payload
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


# ----------------------------------------------------------------------
# Preview
# ----------------------------------------------------------------------
def _preview(
    work: Path,
    manifest: dict[str, Any],
    secrets_payload: dict[str, str],
    archive_size: int,
) -> dict[str, Any]:
    conn = sqlite3.connect(str(work / DB_NAME))
    conn.row_factory = sqlite3.Row
    try:
        def table_count(table: str) -> int:
            try:
                return int(
                    conn.execute(
                        f"SELECT COUNT(*) FROM {table}"
                    ).fetchone()[0]
                )
            except sqlite3.Error:
                return 0

        counts = {
            table: table_count(table)
            for table in (
                "search_queries",
                "listings",
                "ai_analyses",
                "telegram_profiles",
            )
        }
        settings = _read_settings(conn)
    finally:
        conn.close()
    try:
        config = json.loads((work / CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    return {
        "created_at": manifest.get("created_at"),
        "app_version": manifest.get("app_version"),
        "database_schema_version": manifest.get("database_schema_version"),
        "encrypted_secrets": bool(manifest.get("encrypted_secrets")),
        "archive_size": int(archive_size),
        "search_queries": counts["search_queries"],
        "listings": counts["listings"],
        "ai_analyses": counts["ai_analyses"],
        "telegram_profiles": counts["telegram_profiles"],
        "has_ai_settings": bool(
            settings.get("ai_base_url") and settings.get("ai_model")
        ),
        "has_telegram_settings": bool(
            settings.get("telegram_chat_id")
            or counts["telegram_profiles"]
        ),
        "has_proxy_settings": bool(config.get("proxy_configured")),
        "has_auth_password": bool(
            secrets_payload.get(secret_store.AUTH_PASSWORD_HASH)
        ),
        "secrets": sorted(secrets_payload),
    }


def inspect_backup(
    zip_path: str | Path, password: str | None = None
) -> dict[str, Any]:
    """Validate an archive and return its preview without changing anything."""
    work, manifest, secrets_payload = _extract_and_validate(zip_path, password)
    try:
        return _preview(
            work, manifest, secrets_payload, Path(zip_path).stat().st_size
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ----------------------------------------------------------------------
# Import
# ----------------------------------------------------------------------
def _replace_database(db_path: Path, new_db: Path) -> None:
    staged = db_path.with_name(db_path.name + ".import.tmp")
    shutil.copyfile(new_db, staged)
    os.replace(staged, db_path)


def _restore_database(db_path: Path, backup_path: Path) -> None:
    staged = db_path.with_name(db_path.name + ".restore.tmp")
    shutil.copyfile(backup_path, staged)
    os.replace(staged, db_path)


def _restore_secrets(
    conn: sqlite3.Connection, payload: dict[str, str]
) -> None:
    secret_store.ensure_initialized(conn)
    known = secret_store.list_secrets(conn)
    with conn:
        for name in known:
            value = payload.get(name)
            if value:
                secret_store.set_secret(conn, name, value)
            else:
                secret_store.delete_secret(conn, name)
        # Per-profile tokens are not present in the stripped archive database,
        # so ``known`` cannot discover them.  Restore every valid secret name
        # from the encrypted payload as well.
        for name, value in payload.items():
            if name in (PROXY_SECRET, PROXY_SELECTED_SECRET):
                continue
            if name == secret_store.AUTH_PASSWORD_HASH:
                continue
            if name in known or not value:
                continue
            try:
                secret_store.set_secret(conn, name, value)
            except ValueError:
                continue
        # Restore the login password hash, or clear it for an archive that
        # predates authorization (the user then goes through first-time setup).
        auth_hash = payload.get(secret_store.AUTH_PASSWORD_HASH)
        if auth_hash:
            secret_store.set_auth_hash(conn, auth_hash)
        else:
            secret_store.clear_auth_hash(conn)
        avito_db.delete_all_auth_sessions(conn)
        avito_db.set_app_setting(
            conn, "proxy_list_text", payload.get(PROXY_SECRET, "")
        )
        avito_db.set_app_setting(
            conn, "proxy_selected", payload.get(PROXY_SELECTED_SECRET, "")
        )


def _record_event(
    db_path: Path,
    operation: str,
    result: str,
    archive_size: int | None = None,
    error: str | None = None,
) -> None:
    try:
        conn = avito_db.connect(db_path)
        try:
            avito_db.record_backup_event(
                conn,
                operation,
                result,
                archive_size=archive_size,
                app_version=app_paths.APP_VERSION,
                error=error,
            )
        finally:
            conn.close()
    except Exception:
        pass


def import_backup(
    zip_path: str | Path,
    password: str | None,
    db_path: str | Path,
    backup_dir: str | Path,
    manager: Any | None = None,
) -> dict[str, Any]:
    """Replace the current installation with the archive contents.

    The current database is backed up first.  On any failure the backup is
    restored and the original installation keeps working.
    """
    db_path = Path(db_path).resolve()
    backup_dir = Path(backup_dir).resolve()
    work, manifest, secrets_payload = _extract_and_validate(zip_path, password)
    try:
        preview = _preview(
            work, manifest, secrets_payload, Path(zip_path).stat().st_size
        )
        backup_path = maintenance.create_backup(db_path, backup_dir)
        if manager is not None:
            manager.stop()
        try:
            _replace_database(db_path, work / DB_NAME)
            conn = avito_db.connect(db_path)
            try:
                avito_db.init_db(conn)
                _restore_secrets(conn, secrets_payload)
                avito_db.record_backup_event(
                    conn,
                    "import",
                    "success",
                    archive_size=Path(zip_path).stat().st_size,
                    app_version=app_paths.APP_VERSION,
                )
            finally:
                conn.close()
        except Exception as exc:
            _restore_database(db_path, backup_path)
            conn = avito_db.connect(db_path)
            try:
                avito_db.init_db(conn)
                avito_db.record_backup_event(
                    conn,
                    "import",
                    "error",
                    archive_size=Path(zip_path).stat().st_size,
                    app_version=app_paths.APP_VERSION,
                    error=str(exc),
                )
            finally:
                conn.close()
            if isinstance(exc, BackupError):
                raise
            raise BackupError(
                f"Не удалось восстановить архив: {exc}", "restore_failed"
            ) from exc
        finally:
            if manager is not None:
                manager.start()
        return preview
    finally:
        shutil.rmtree(work, ignore_errors=True)
