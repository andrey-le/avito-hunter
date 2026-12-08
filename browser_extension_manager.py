#!/usr/bin/env python3
"""Browser Extension manager: catalog, verification, installation, versions.

The manager is separate from the collector.  It downloads signed ZIP packages
from GitHub Releases, verifies Ed25519 signatures and SHA-256, validates the
archive, installs versions under ``<data-dir>/extensions`` and records metadata
in SQLite.  The collector only loads already installed, enabled and verified
components through :mod:`browser_extensions`.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

import avito_db
import browser_extensions

DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/andrey-le/avito-hunter-extensions/"
    "main/catalog/catalog.json"
)
DEFAULT_REPOSITORY = "andrey-le/avito-hunter-extensions"
DEFAULT_CHECK_INTERVAL_MINUTES = 360

# Demo trusted key for the first release.  Replace it with the administrator's
# public key before publishing a real catalog.  The matching private key must
# never be stored in this repository.
TRUSTED_PUBLIC_KEYS = [
    "UkfdYkI7gfflbj7oZ+Y09J9P62iulh2tDaNqmZDXfmg=",
]

MAX_CATALOG_BYTES = 2 * 1024 * 1024
MAX_PACKAGE_BYTES = 20 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_FILES = 200
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
ALLOWED_SUFFIXES = {
    ".py",
    ".json",
    ".md",
    ".txt",
    ".lock",
    ".toml",
    ".yaml",
    ".yml",
    ".css",
    ".js",
    ".html",
    ".png",
    ".svg",
}
FORBIDDEN_SUFFIXES = {
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bat",
    ".cmd",
    ".ps1",
    ".sh",
    ".bin",
    ".msi",
    ".com",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
# Fields added by ``catalog_view`` after the signed payload is verified.
_CATALOG_COMPUTED_KEYS = frozenset(
    {"signature", "compatibility", "signature_valid"}
)

# One process-wide lock for catalog downloads: the UI, the background watcher
# and the API must never hit GitHub at the same time.
_CATALOG_SYNC_LOCK = threading.Lock()
CATALOG_SYNC_TIMEOUT = 30.0
_OPERATION_LOCKS: dict[str, threading.RLock] = {}
_OPERATION_LOCKS_GUARD = threading.Lock()
_OPERATION_SOURCES = frozenset({"ui", "api", "background", "system"})


def _normalize_source(source: str | None) -> str:
    value = str(source or "api").strip().lower()
    return value if value in _OPERATION_SOURCES else "api"


def _extension_lock(extension_id: str) -> threading.RLock:
    """Return the per-extension lock used to serialize manager operations."""
    with _OPERATION_LOCKS_GUARD:
        lock = _OPERATION_LOCKS.get(extension_id)
        if lock is None:
            lock = threading.RLock()
            _OPERATION_LOCKS[extension_id] = lock
        return lock


def _hash_tree(root: Path) -> dict[str, str]:
    """Return ``relative path -> sha256`` for every file under ``root``."""
    result: dict[str, str] = {}
    if not root.is_dir():
        return result
    for item in sorted(root.rglob("*")):
        if item.is_file():
            result[item.relative_to(root).as_posix()] = _sha256_file(item)
    return result


class ExtensionManagerError(RuntimeError):
    def __init__(self, message: str, code: str = "extension_error"):
        super().__init__(message)
        self.code = code


class CatalogError(ExtensionManagerError):
    pass


class SignatureError(ExtensionManagerError):
    pass


class PackageError(ExtensionManagerError):
    pass


class CompatibilityError(ExtensionManagerError):
    pass


class IntegrityError(ExtensionManagerError):
    pass


@dataclass
class Compatibility:
    compatible: bool
    reasons: list[str]
    platform: str
    python: str
    playwright: str
    chromium: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "compatible": self.compatible,
            "reasons": list(self.reasons),
            "platform": self.platform,
            "python": self.python,
            "playwright": self.playwright,
            "chromium": self.chromium,
        }


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _version_tuple(value: str) -> tuple[int, ...]:
    match = re.match(r"^(\d+(?:\.\d+)*)", str(value or ""))
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _compare(left: str, right: str) -> int:
    a = _version_tuple(left)
    b = _version_tuple(right)
    length = max(len(a), len(b))
    a = a + (0,) * (length - len(a))
    b = b + (0,) * (length - len(b))
    return (a > b) - (a < b)


def _check_constraint(value: str, constraint: str | None) -> bool:
    if not constraint:
        return True
    for part in str(constraint).split(","):
        part = part.strip()
        if not part:
            continue
        match = re.match(r"^(>=|<=|==|!=|>|<)\s*(.+)$", part)
        if not match:
            return False
        operator, target = match.groups()
        comparison = _compare(value, target.strip())
        if operator == ">=" and comparison < 0:
            return False
        if operator == "<=" and comparison > 0:
            return False
        if operator == ">" and comparison <= 0:
            return False
        if operator == "<" and comparison >= 0:
            return False
        if operator == "==" and comparison != 0:
            return False
        if operator == "!=" and comparison == 0:
            return False
    return True


def platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "win_arm64" if machine in ("arm64", "aarch64") else "win_amd64"
    if system == "darwin":
        return "macos_arm64" if machine in ("arm64", "aarch64") else "macos_x86_64"
    if machine in ("aarch64", "arm64"):
        return "linux_aarch64"
    return "linux_x86_64"


def playwright_version() -> str:
    try:
        return importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


def python_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def verify_signature(
    public_key_b64: str, payload: bytes, signature_b64: str
) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key_b64)
        )
        key.verify(base64.b64decode(signature_b64), payload)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify_any_signature(
    payload: bytes, signature_b64: str, keys: Iterable[str]
) -> bool:
    return any(
        verify_signature(key, payload, signature_b64) for key in keys
    )


def sign_payload(private_key_pem: bytes, payload: bytes) -> str:
    """Helper for the documented manual publishing process."""
    key = Ed25519PrivateKey.from_private_bytes(
        _private_key_raw(private_key_pem)
    )
    return base64.b64encode(key.sign(payload)).decode("ascii")


def _private_key_raw(pem: bytes) -> bytes:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(pem, password=None)
    return key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )


def _safe_text(value: Any, limit: int = 500) -> str:
    text = str(value or "")
    text = re.sub(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b", "***", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "***", text)
    text = re.sub(
        r"(?i)\b(password|passwd|token|secret|api[_-]?key)\s*[=:]\s*\S+",
        r"\1=***",
        text,
    )
    return text[:limit]


class ExtensionManager:
    def __init__(
        self,
        db_path: str | Path,
        data_dir: str | Path | None = None,
        http_client: httpx.Client | None = None,
        trusted_keys: Iterable[str] | None = None,
        logger: logging.Logger | None = None,
    ):
        self.db_path = Path(db_path).resolve()
        self.data_dir = (
            Path(data_dir).resolve()
            if data_dir is not None
            else self.db_path.parent
        )
        self.extensions_dir = self.data_dir / "extensions"
        self.downloads_dir = self.extensions_dir / "downloads"
        self.installed_dir = self.extensions_dir / "installed"
        self.active_dir = self.extensions_dir / "active"
        self.cache_dir = self.extensions_dir / "cache"
        self.metadata_dir = self.extensions_dir / "metadata"
        for directory in (
            self.downloads_dir,
            self.installed_dir,
            self.active_dir,
            self.cache_dir,
            self.metadata_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.http_client = http_client
        self.trusted_keys = list(trusted_keys or TRUSTED_PUBLIC_KEYS)
        self.logger = logger or logging.getLogger("avito_extensions")
        self.last_load_errors: list[dict[str, Any]] = []

    # -- operation history ---------------------------------------------
    def _start_operation(
        self,
        extension_id: str | None,
        operation: str,
        source: str,
        source_version: str | None = None,
        target_version: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> int:
        conn = avito_db.connect(self.db_path)
        try:
            return avito_db.record_browser_extension_operation(
                conn,
                extension_id,
                operation,
                "running",
                source_version=source_version,
                target_version=target_version,
                source=_normalize_source(source),
                details=details,
            )
        finally:
            conn.close()

    def _finish_operation(
        self,
        operation_id: int,
        status: str = "completed",
        error: str | None = None,
        details: dict[str, Any] | None = None,
        target_version: str | None = None,
    ) -> None:
        conn = avito_db.connect(self.db_path)
        try:
            avito_db.update_browser_extension_operation(
                conn,
                operation_id,
                status,
                error=error,
                details=details,
                target_version=target_version,
            )
        finally:
            conn.close()

    # -- settings ------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        conn = avito_db.connect(self.db_path)
        try:
            repo = avito_db.get_browser_extension_repository_settings(conn)
            if not repo.get("catalog_url"):
                repo["catalog_url"] = DEFAULT_CATALOG_URL
            if not repo.get("repository"):
                repo["repository"] = DEFAULT_REPOSITORY
            repo["installed"] = len(
                avito_db.list_browser_extension_installations(conn)
            )
            repo["catalog_cached"] = self.catalog_path.exists()
            return repo
        finally:
            conn.close()

    def update_settings(
        self,
        catalog_url: str | None = None,
        repository: str | None = None,
        check_interval_minutes: int | None = None,
    ) -> dict[str, Any]:
        conn = avito_db.connect(self.db_path)
        try:
            avito_db.set_browser_extension_repository_settings(
                conn,
                catalog_url=catalog_url,
                repository=repository,
                check_interval_minutes=check_interval_minutes,
            )
        finally:
            conn.close()
        return self.settings()

    @property
    def catalog_path(self) -> Path:
        return self.cache_dir / "catalog.json"

    # -- catalog -------------------------------------------------------
    def _client(self) -> httpx.Client:
        if self.http_client is not None:
            return self.http_client
        return httpx.Client(
            timeout=20.0, follow_redirects=True, headers={"User-Agent": "AvitoHunter"}
        )

    def _get_bytes(self, url: str, limit: int) -> bytes:
        client = self._client()
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = client.get(url)
                if response.status_code in (403, 429):
                    retry_after = response.headers.get("Retry-After")
                    delay = int(retry_after) if retry_after and retry_after.isdigit() else 2 ** attempt
                    time.sleep(min(delay, 10))
                    last_error = CatalogError(
                        f"GitHub rate limit ({response.status_code})",
                        "rate_limit",
                    )
                    continue
                if response.status_code == 404:
                    raise CatalogError(
                        f"Ресурс не найден: {url}", "not_found"
                    )
                response.raise_for_status()
                content = response.content
                if len(content) > limit:
                    raise CatalogError("Ответ превышает лимит", "too_large")
                return content
            except (httpx.HTTPError, OSError) as exc:
                last_error = exc
                time.sleep(min(2 ** attempt, 5))
        raise CatalogError(
            f"Не удалось получить {url}: {_safe_text(last_error)}",
            "network",
        )

    def _load_cached_catalog(self) -> dict[str, Any] | None:
        if not self.catalog_path.exists():
            return None
        try:
            return json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save_catalog(self, data: dict[str, Any]) -> None:
        temp = self.catalog_path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, self.catalog_path)

    def _validate_catalog(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise CatalogError("Каталог должен быть JSON-объектом", "catalog")
        if int(data.get("schema_version") or 0) != 1:
            raise CatalogError("Неподдерживаемая версия каталога", "catalog")
        extensions = data.get("extensions")
        if not isinstance(extensions, list):
            raise CatalogError("В каталоге нет списка extensions", "catalog")
        seen: set[str] = set()
        normalized: list[dict[str, Any]] = []
        for item in extensions:
            if not isinstance(item, dict):
                raise CatalogError("Некорректная запись каталога", "catalog")
            extension_id = str(item.get("id") or "").strip()
            if not extension_id or extension_id in seen:
                raise CatalogError(
                    f"Некорректный или повторный ID: {extension_id}",
                    "catalog",
                )
            seen.add(extension_id)
            versions = item.get("versions")
            if not isinstance(versions, list) or not versions:
                raise CatalogError(
                    f"У расширения {extension_id} нет версий", "catalog"
                )
            normalized_versions = []
            for version in versions:
                if not isinstance(version, dict):
                    raise CatalogError("Некорректная версия", "catalog")
                value = str(version.get("version") or "").strip()
                if not _VERSION_RE.match(value):
                    raise CatalogError(
                        f"Некорректная версия {value}", "catalog"
                    )
                sha = str(version.get("sha256") or "").lower()
                if not _SHA256_RE.match(sha):
                    raise CatalogError(
                        f"Некорректный SHA-256 для {extension_id} {value}",
                        "catalog",
                    )
                normalized_versions.append(
                    {
                        **version,
                        "version": value,
                        "sha256": sha,
                        "signature": str(version.get("signature") or ""),
                        "release_tag": str(version.get("release_tag") or ""),
                        "asset_name": str(version.get("asset_name") or ""),
                        "platforms": list(version.get("platforms") or []),
                        "python": version.get("python"),
                        "playwright": version.get("playwright"),
                        "chromium": version.get("chromium"),
                        "size": int(version.get("size") or 0),
                        "published_at": version.get("published_at"),
                        "changelog": version.get("changelog"),
                        "documentation": version.get("documentation"),
                    }
                )
            latest = str(item.get("latest_version") or "")
            if latest not in {v["version"] for v in normalized_versions}:
                raise CatalogError(
                    f"latest_version {latest} отсутствует у {extension_id}",
                    "catalog",
                )
            normalized.append(
                {
                    **item,
                    "id": extension_id,
                    "name": str(item.get("name") or extension_id),
                    "description": str(item.get("description") or ""),
                    "author": str(item.get("author") or ""),
                    "latest_version": latest,
                    "versions": normalized_versions,
                }
            )
        return {
            "schema_version": 1,
            "catalog_version": int(data.get("catalog_version") or 1),
            "repository": str(data.get("repository") or ""),
            "updated_at": data.get("updated_at"),
            "extensions": normalized,
        }

    def _catalog_signature_valid(self, version: dict[str, Any]) -> bool:
        signature = str(version.get("signature") or "")
        if not signature:
            return False
        payload = _canonical_json(
            {
                key: value
                for key, value in version.items()
                if key not in _CATALOG_COMPUTED_KEYS
            }
        )
        return verify_any_signature(payload, signature, self.trusted_keys)

    def refresh_catalog(
        self, force: bool = True, source: str = "api"
    ) -> dict[str, Any]:
        if not _CATALOG_SYNC_LOCK.acquire(timeout=CATALOG_SYNC_TIMEOUT):
            raise CatalogError(
                "Синхронизация каталога уже выполняется", "busy"
            )
        try:
            return self._refresh_catalog_locked(source)
        finally:
            _CATALOG_SYNC_LOCK.release()

    def _refresh_catalog_locked(self, source: str) -> dict[str, Any]:
        operation_id = self._start_operation(
            None, "catalog_refresh", source
        )
        settings = self.settings()
        url = settings["catalog_url"] or DEFAULT_CATALOG_URL
        conn = avito_db.connect(self.db_path)
        try:
            try:
                raw = self._get_bytes(url, MAX_CATALOG_BYTES)
                data = self._validate_catalog(json.loads(raw.decode("utf-8")))
                self._save_catalog(data)
                avito_db.set_browser_extension_repository_settings(
                    conn,
                    last_sync_at=_utcnow(),
                    last_sync_error="",
                )
                data["stale"] = False
                self._finish_operation(
                    operation_id,
                    "completed",
                    details={
                        "catalog_version": data.get("catalog_version"),
                        "extensions": len(data.get("extensions") or []),
                        "stale": False,
                    },
                    target_version=str(data.get("catalog_version") or ""),
                )
                return data
            except Exception as exc:
                cached = self._load_cached_catalog()
                avito_db.set_browser_extension_repository_settings(
                    conn,
                    last_sync_error=_safe_text(exc),
                )
                self._finish_operation(
                    operation_id,
                    "failed",
                    error=_safe_text(exc),
                    details={"stale": cached is not None},
                )
                if cached is not None:
                    cached["stale"] = True
                    cached["sync_error"] = _safe_text(exc)
                    return cached
                raise CatalogError(
                    f"Каталог недоступен: {_safe_text(exc)}", "catalog"
                ) from exc
        finally:
            conn.close()

    def catalog_due(self) -> bool:
        """Return True when the configured interval has elapsed."""
        settings = self.settings()
        interval = int(settings.get("check_interval_minutes") or 0)
        if interval <= 0:
            return False
        last = settings.get("last_sync_at")
        if not last:
            # Never synced: the first refresh is always manual.
            return False
        try:
            last_dt = datetime.fromisoformat(str(last))
        except ValueError:
            return True
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
        return elapsed >= interval * 60

    def refresh_catalog_if_due(
        self, source: str = "background"
    ) -> dict[str, Any] | None:
        """Refresh the catalog when due; never runs in parallel."""
        if not self.catalog_due():
            return None
        if not _CATALOG_SYNC_LOCK.acquire(blocking=False):
            return None
        try:
            if not self.catalog_due():
                return None
            return self._refresh_catalog_locked(source)
        finally:
            _CATALOG_SYNC_LOCK.release()

    def get_catalog(
        self, refresh: bool = False, source: str = "api"
    ) -> dict[str, Any]:
        if refresh:
            return self.refresh_catalog(force=True, source=source)
        cached = self._load_cached_catalog()
        if cached is not None:
            cached["stale"] = False
            return cached
        return self.refresh_catalog(force=True, source=source)

    def catalog_view(
        self, refresh: bool = False, source: str = "api"
    ) -> dict[str, Any]:
        catalog = self.get_catalog(refresh=refresh, source=source)
        for extension in catalog.get("extensions") or []:
            for version in extension.get("versions") or []:
                # Verify before adding computed fields: the signature covers
                # the catalog entry exactly as published.
                signature_valid = self._catalog_signature_valid(version)
                version["compatibility"] = self.compatibility(version).to_dict()
                version["signature_valid"] = signature_valid
        return catalog

    def _find_version(
        self, catalog: dict[str, Any], extension_id: str, version: str | None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        for extension in catalog.get("extensions") or []:
            if extension["id"] != extension_id:
                continue
            target = version or extension["latest_version"]
            for item in extension["versions"]:
                if item["version"] == target:
                    return extension, item
            raise CatalogError(
                f"Версия {target} не найдена у {extension_id}", "not_found"
            )
        raise CatalogError(f"Расширение {extension_id} не найдено", "not_found")

    # -- compatibility -------------------------------------------------
    def compatibility(self, version: dict[str, Any]) -> Compatibility:
        reasons: list[str] = []
        current_platform = platform_key()
        platforms = [str(item) for item in version.get("platforms") or []]
        if platforms and current_platform not in platforms:
            reasons.append(f"platform {current_platform} not in {platforms}")
        current_python = python_version()
        if not _check_constraint(current_python, version.get("python")):
            reasons.append(
                f"python {current_python} does not satisfy {version.get('python')}"
            )
        current_playwright = playwright_version()
        if not _check_constraint(
            current_playwright, version.get("playwright")
        ):
            reasons.append(
                f"playwright {current_playwright} does not satisfy "
                f"{version.get('playwright')}"
            )
        return Compatibility(
            compatible=not reasons,
            reasons=reasons,
            platform=current_platform,
            python=current_python,
            playwright=current_playwright,
            chromium=version.get("chromium"),
        )

    # -- package validation --------------------------------------------
    def _validate_zip(self, path: Path) -> list[str]:
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise PackageError("Повреждённый ZIP", "zip") from exc
        names: list[str] = []
        total = 0
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise PackageError("Слишком много файлов в ZIP", "zip")
            for info in infos:
                name = info.filename
                if not name or name.endswith("/"):
                    continue
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts:
                    raise PackageError(
                        f"Небезопасный путь в ZIP: {name}", "zip"
                    )
                if "\\" in name:
                    raise PackageError(
                        f"Обратные слэши в ZIP: {name}", "zip"
                    )
                if name in names:
                    raise PackageError(f"Дублирующийся путь: {name}", "zip")
                names.append(name)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise PackageError(
                        f"Символическая ссылка в ZIP: {name}", "zip"
                    )
                if info.flag_bits & 0x1:
                    raise PackageError(f"Зашифрованный файл: {name}", "zip")
                suffix = pure.suffix.lower()
                if suffix in FORBIDDEN_SUFFIXES:
                    raise PackageError(
                        f"Запрещённый тип файла: {name}", "zip"
                    )
                if suffix and suffix not in ALLOWED_SUFFIXES:
                    raise PackageError(
                        f"Неожиданный тип файла: {name}", "zip"
                    )
                if info.file_size > MAX_FILE_BYTES:
                    raise PackageError(f"Файл слишком велик: {name}", "zip")
                total += int(info.file_size)
                if total > MAX_UNCOMPRESSED_BYTES:
                    raise PackageError("ZIP превышает лимит распаковки", "zip")
                if info.compress_size > 0 and (
                    info.file_size / info.compress_size > MAX_COMPRESSION_RATIO
                ):
                    raise PackageError(
                        f"Подозрительная компрессия: {name}", "zip"
                    )
        return names

    def _extract_zip(self, path: Path, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.filename.endswith("/"):
                    continue
                destination = target / PurePosixPath(info.filename)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, destination.open(
                    "wb"
                ) as output:
                    shutil.copyfileobj(source, output)

    def _verify_manifest_signature(self, manifest: dict[str, Any]) -> None:
        signature = str(manifest.get("signature") or "")
        if not signature:
            raise SignatureError("Манифест не подписан", "signature")
        payload = _canonical_json(
            {key: value for key, value in manifest.items() if key != "signature"}
        )
        if not verify_any_signature(payload, signature, self.trusted_keys):
            raise SignatureError("Неверная подпись манифеста", "signature")

    def _verify_manifest(
        self,
        manifest: dict[str, Any],
        extension: dict[str, Any],
        version: dict[str, Any],
    ) -> None:
        required = (
            "extension_id",
            "name",
            "version",
            "entrypoint",
            "package_format_version",
        )
        for key in required:
            if key not in manifest:
                raise PackageError(f"В манифесте нет {key}", "manifest")
        if manifest["extension_id"] != extension["id"]:
            raise PackageError("extension_id не совпадает", "manifest")
        if manifest["version"] != version["version"]:
            raise PackageError("version не совпадает", "manifest")
        if int(manifest.get("package_format_version") or 0) != 1:
            raise PackageError("Неподдерживаемый package_format_version", "manifest")
        entrypoint = PurePosixPath(str(manifest["entrypoint"]))
        if entrypoint.is_absolute() or ".." in entrypoint.parts:
            raise PackageError("Небезопасный entrypoint", "manifest")
        if entrypoint.suffix.lower() != ".py":
            raise PackageError("entrypoint должен быть .py", "manifest")
        dependencies = manifest.get("dependencies") or []
        if dependencies:
            raise PackageError(
                "Расширения с Python-зависимостями пока не поддерживаются",
                "dependencies",
            )
        self._verify_manifest_signature(manifest)

    # -- install -------------------------------------------------------
    def _download_package(
        self, repository: str, version: dict[str, Any]
    ) -> Path:
        tag = version["release_tag"]
        asset = version["asset_name"]
        if not tag or not asset:
            raise PackageError("Не указан release_tag/asset_name", "asset")
        url = (
            f"https://github.com/{repository}/releases/download/"
            f"{tag}/{asset}"
        )
        target = self.downloads_dir / f"{uuid.uuid4().hex}-{asset}"
        content = self._get_bytes(url, MAX_PACKAGE_BYTES)
        target.write_bytes(content)
        actual = _sha256_file(target)
        if actual != version["sha256"]:
            target.unlink(missing_ok=True)
            raise SignatureError("SHA-256 не совпадает", "sha256")
        return target

    def _install_version(
        self,
        extension: dict[str, Any],
        version: dict[str, Any],
        repository: str,
    ) -> dict[str, Any]:
        if not self._catalog_signature_valid(version):
            raise SignatureError("Неверная подпись метаданных версии", "signature")
        compatibility = self.compatibility(version)
        if not compatibility.compatible:
            raise CompatibilityError(
                "; ".join(compatibility.reasons), "compatibility"
            )
        required = max(int(version.get("size") or 0), 1) + MAX_UNCOMPRESSED_BYTES
        free = shutil.disk_usage(self.data_dir).free
        if free < required + 10 * 1024 * 1024:
            raise PackageError(
                "Недостаточно свободного места для установки", "disk_space"
            )
        package = self._download_package(repository, version)
        try:
            names = self._validate_zip(package)
            if "extension.json" not in names:
                raise PackageError("В ZIP нет extension.json", "manifest")
            temp_dir = self.installed_dir / extension["id"] / (
                f".tmp-{uuid.uuid4().hex}"
            )
            temp_dir.mkdir(parents=True, exist_ok=True)
            try:
                self._extract_zip(package, temp_dir)
                manifest_path = temp_dir / "extension.json"
                manifest = json.loads(
                    manifest_path.read_text(encoding="utf-8")
                )
                self._verify_manifest(manifest, extension, version)
                entrypoint = temp_dir / PurePosixPath(manifest["entrypoint"])
                if not entrypoint.is_file():
                    raise PackageError("entrypoint не найден", "manifest")
                files = _hash_tree(temp_dir)
                target = self.installed_dir / extension["id"] / version["version"]
                target.parent.mkdir(parents=True, exist_ok=True)
                backup = None
                if target.exists():
                    backup = target.with_name(
                        f".old-{uuid.uuid4().hex}"
                    )
                    os.replace(target, backup)
                try:
                    os.replace(temp_dir, target)
                except Exception:
                    if backup is not None and not target.exists():
                        os.replace(backup, target)
                    raise
                try:
                    conn = avito_db.connect(self.db_path)
                    try:
                        current = avito_db.get_browser_extension_installation(
                            conn, extension["id"]
                        )
                        avito_db.upsert_browser_extension_installation(
                            conn,
                            extension["id"],
                            version["version"],
                            str(target),
                            json.dumps(manifest, ensure_ascii=False),
                            sha256=version["sha256"],
                            signature_status="verified",
                            source=repository,
                            active=(
                                current is None
                                or current["version"] == version["version"]
                            ),
                            enabled=(
                                bool(current["enabled"])
                                if current is not None
                                and current["version"] == version["version"]
                                else False
                            ),
                            files_json=json.dumps(
                                files, ensure_ascii=False, sort_keys=True
                            ),
                        )
                    finally:
                        conn.close()
                except Exception:
                    # Keep the filesystem consistent with SQLite: a failed
                    # metadata write must not leave a half-installed version.
                    shutil.rmtree(target, ignore_errors=True)
                    if backup is not None and backup.exists():
                        os.replace(backup, target)
                    raise
                if backup is not None:
                    shutil.rmtree(backup, ignore_errors=True)
                return {
                    "extension_id": extension["id"],
                    "version": version["version"],
                    "path": str(target),
                    "manifest": manifest,
                    "compatibility": compatibility.to_dict(),
                }
            finally:
                if temp_dir.exists():
                    shutil.rmtree(temp_dir, ignore_errors=True)
        finally:
            package.unlink(missing_ok=True)

    def install(
        self,
        extension_id: str,
        version: str | None = None,
        source: str = "api",
    ) -> dict[str, Any]:
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            operation_id = self._start_operation(
                extension_id,
                "install",
                source,
                target_version=version,
            )
            try:
                catalog = self.get_catalog()
                extension, item = self._find_version(
                    catalog, extension_id, version
                )
                result = self._install_version(
                    extension,
                    item,
                    catalog.get("repository")
                    or self.settings()["repository"]
                    or DEFAULT_REPOSITORY,
                )
                self._finish_operation(
                    operation_id,
                    "completed",
                    details=result,
                    target_version=item["version"],
                )
                return {
                    "operation_id": operation_id,
                    "status": "completed",
                    **result,
                }
            except Exception as exc:
                self._finish_operation(
                    operation_id, "failed", error=_safe_text(exc)
                )
                if isinstance(exc, ExtensionManagerError):
                    raise
                raise ExtensionManagerError(
                    f"Ошибка установки: {_safe_text(exc)}", "install"
                ) from exc
        finally:
            lock.release()

    # -- lifecycle -----------------------------------------------------
    def list_installed(self) -> list[dict[str, Any]]:
        conn = avito_db.connect(self.db_path)
        try:
            rows = avito_db.list_browser_extension_installations(conn)
        finally:
            conn.close()
        catalog = self._load_cached_catalog() or {}
        latest = {
            item["id"]: item.get("latest_version")
            for item in catalog.get("extensions") or []
        }
        result = []
        for row in rows:
            item = dict(row)
            item["manifest"] = json.loads(item.get("manifest_json") or "{}")
            item["compatibility"] = self.compatibility(
                item["manifest"]
            ).to_dict()
            item["update_available"] = bool(
                item["active"]
                and latest.get(item["extension_id"])
                and _compare(
                    latest[item["extension_id"]], item["version"]
                )
                > 0
            )
            result.append(item)
        return result

    def set_enabled(
        self,
        extension_id: str,
        enabled: bool,
        source: str = "api",
    ) -> dict[str, Any]:
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            conn = avito_db.connect(self.db_path)
            try:
                installation = avito_db.get_browser_extension_installation(
                    conn, extension_id
                )
            finally:
                conn.close()
            if installation is None:
                raise ExtensionManagerError(
                    "Расширение не установлено", "not_installed"
                )
            operation_id = self._start_operation(
                extension_id,
                "enable" if enabled else "disable",
                source,
                source_version=installation["version"],
                target_version=installation["version"],
            )
            try:
                if enabled:
                    manifest = json.loads(
                        installation.get("manifest_json") or "{}"
                    )
                    compatibility = self.compatibility(manifest)
                    if not compatibility.compatible:
                        raise CompatibilityError(
                            "; ".join(compatibility.reasons),
                            "compatibility",
                        )
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.set_browser_extension_enabled(
                        conn, extension_id, enabled
                    )
                    result = avito_db.get_browser_extension_installation(
                        conn, extension_id
                    ) or {}
                finally:
                    conn.close()
                self._finish_operation(
                    operation_id,
                    "completed",
                    details={"enabled": bool(enabled)},
                )
                return result
            except Exception as exc:
                self._finish_operation(
                    operation_id, "failed", error=_safe_text(exc)
                )
                raise
        finally:
            lock.release()

    def update(
        self, extension_id: str, source: str = "api"
    ) -> dict[str, Any]:
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            conn = avito_db.connect(self.db_path)
            try:
                current = avito_db.get_browser_extension_installation(
                    conn, extension_id
                )
            finally:
                conn.close()
            if current is None:
                raise ExtensionManagerError(
                    "Расширение не установлено", "not_installed"
                )
            operation_id = self._start_operation(
                extension_id,
                "update",
                source,
                source_version=current["version"],
            )
            try:
                catalog = self.get_catalog()
                extension, item = self._find_version(
                    catalog, extension_id, None
                )
                if item["version"] == current["version"]:
                    self._finish_operation(
                        operation_id,
                        "completed",
                        details={"status": "up_to_date"},
                        target_version=current["version"],
                    )
                    return {
                        "status": "up_to_date",
                        "extension_id": extension_id,
                        "version": current["version"],
                    }
                result = self._install_version(
                    extension,
                    item,
                    catalog.get("repository")
                    or self.settings()["repository"]
                    or DEFAULT_REPOSITORY,
                )
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.set_browser_extension_active(
                        conn, extension_id, item["version"]
                    )
                    avito_db.set_browser_extension_enabled(
                        conn, extension_id, bool(current["enabled"])
                    )
                finally:
                    conn.close()
                self._finish_operation(
                    operation_id,
                    "completed",
                    details=result,
                    target_version=item["version"],
                )
                return {
                    **result,
                    "status": "updated",
                    "previous": current["version"],
                }
            except Exception as exc:
                self._finish_operation(
                    operation_id, "failed", error=_safe_text(exc)
                )
                if isinstance(exc, ExtensionManagerError):
                    raise
                raise ExtensionManagerError(
                    f"Ошибка обновления: {_safe_text(exc)}", "update"
                ) from exc
        finally:
            lock.release()

    def rollback(
        self,
        extension_id: str,
        version: str | None = None,
        source: str = "api",
    ) -> dict[str, Any]:
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            conn = avito_db.connect(self.db_path)
            try:
                current = avito_db.get_browser_extension_installation(
                    conn, extension_id
                )
                rows = [
                    row
                    for row in avito_db.list_browser_extension_installations(
                        conn
                    )
                    if row["extension_id"] == extension_id
                ]
            finally:
                conn.close()
            if current is None:
                raise ExtensionManagerError(
                    "Расширение не установлено", "not_installed"
                )
            operation_id = self._start_operation(
                extension_id,
                "rollback",
                source,
                source_version=current["version"],
                target_version=version,
            )
            try:
                if version is None:
                    candidates = [
                        row
                        for row in rows
                        if _compare(row["version"], current["version"]) < 0
                    ]
                else:
                    candidates = [
                        row for row in rows if row["version"] == version
                    ]
                if not candidates:
                    raise ExtensionManagerError(
                        "Нет предыдущей версии для отката", "no_rollback"
                    )
                target = max(
                    candidates,
                    key=lambda row: _version_tuple(row["version"]),
                )
                manifest = json.loads(target.get("manifest_json") or "{}")
                self._verify_manifest_signature(manifest)
                compatibility = self.compatibility(manifest)
                if not compatibility.compatible:
                    raise CompatibilityError(
                        "; ".join(compatibility.reasons), "compatibility"
                    )
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.set_browser_extension_active(
                        conn, extension_id, target["version"]
                    )
                    avito_db.set_browser_extension_enabled(
                        conn, extension_id, bool(current["enabled"])
                    )
                finally:
                    conn.close()
                self._finish_operation(
                    operation_id,
                    "completed",
                    details={"previous": current["version"]},
                    target_version=target["version"],
                )
                return {
                    "status": "rolled_back",
                    "extension_id": extension_id,
                    "version": target["version"],
                    "previous": current["version"],
                }
            except Exception as exc:
                self._finish_operation(
                    operation_id, "failed", error=_safe_text(exc)
                )
                raise
        finally:
            lock.release()

    def delete(
        self,
        extension_id: str,
        version: str | None = None,
        source: str = "api",
    ) -> dict[str, Any]:
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            conn = avito_db.connect(self.db_path)
            try:
                current = avito_db.get_browser_extension_installation(
                    conn, extension_id
                )
            finally:
                conn.close()
            if current is None:
                raise ExtensionManagerError(
                    "Расширение не установлено", "not_installed"
                )
            operation = "uninstall" if version is None else "remove_version"
            operation_id = self._start_operation(
                extension_id,
                operation,
                source,
                source_version=current["version"],
                target_version=version,
            )
            try:
                if version is None:
                    if current["enabled"]:
                        raise ExtensionManagerError(
                            "Сначала отключите расширение", "enabled"
                        )
                    conn = avito_db.connect(self.db_path)
                    try:
                        avito_db.delete_browser_extension_all(
                            conn, extension_id
                        )
                    finally:
                        conn.close()
                    shutil.rmtree(
                        self.installed_dir / extension_id,
                        ignore_errors=True,
                    )
                    self._finish_operation(
                        operation_id,
                        "completed",
                        details={"removed": "all"},
                    )
                    return {
                        "status": "deleted",
                        "extension_id": extension_id,
                    }
                if version == current["version"]:
                    raise ExtensionManagerError(
                        "Нельзя удалить активную версию", "active"
                    )
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.delete_browser_extension_installation(
                        conn, extension_id, version
                    )
                finally:
                    conn.close()
                shutil.rmtree(
                    self.installed_dir / extension_id / version,
                    ignore_errors=True,
                )
                self._finish_operation(
                    operation_id,
                    "completed",
                    details={"removed": version},
                )
                return {
                    "status": "deleted",
                    "extension_id": extension_id,
                    "version": version,
                }
            except Exception as exc:
                self._finish_operation(
                    operation_id, "failed", error=_safe_text(exc)
                )
                raise
        finally:
            lock.release()

    def diagnostics(self, extension_id: str) -> dict[str, Any]:
        conn = avito_db.connect(self.db_path)
        try:
            current = avito_db.get_browser_extension_installation(
                conn, extension_id
            )
            operations = [
                row
                for row in avito_db.list_browser_extension_operations(conn)
                if row.get("extension_id") == extension_id
            ]
        finally:
            conn.close()
        if current is None:
            raise ExtensionManagerError(
                "Расширение не установлено", "not_installed"
            )
        manifest = json.loads(current.get("manifest_json") or "{}")
        return {
            "extension_id": extension_id,
            "version": current["version"],
            "enabled": bool(current["enabled"]),
            "active": bool(current["active"]),
            "signature_status": current.get("signature_status"),
            "sha256": current.get("sha256"),
            "compatibility": self.compatibility(manifest).to_dict(),
            "last_run_at": current.get("last_run_at"),
            "last_run_status": current.get("last_run_status"),
            "last_run_error": current.get("last_run_error"),
            "last_error": current.get("last_error"),
            "operations": operations[:20],
        }

    def operations(self, limit: int = 50) -> list[dict[str, Any]]:
        conn = avito_db.connect(self.db_path)
        try:
            return avito_db.list_browser_extension_operations(conn, limit)
        finally:
            conn.close()

    # -- integrity -----------------------------------------------------
    def _verify_installed_files(self, row: dict[str, Any]) -> None:
        """Compare installed files with the hashes recorded at install time."""
        expected_raw = row.get("files_json")
        if not expected_raw:
            raise IntegrityError(
                "Нет метаданных целостности установленной версии",
                "integrity",
            )
        try:
            expected = json.loads(expected_raw)
        except ValueError as exc:
            raise IntegrityError(
                "Повреждённые метаданные целостности", "integrity"
            ) from exc
        if not isinstance(expected, dict) or not expected:
            raise IntegrityError(
                "Пустые метаданные целостности", "integrity"
            )
        base = Path(row["path"])
        if not base.is_dir():
            raise IntegrityError(
                "Каталог установленной версии не найден", "integrity"
            )
        actual = _hash_tree(base)
        missing = sorted(set(expected) - set(actual))
        added = sorted(set(actual) - set(expected))
        modified = sorted(
            name
            for name in set(expected) & set(actual)
            if expected[name] != actual[name]
        )
        if missing or added or modified:
            parts = []
            if missing:
                parts.append("удалены: " + ", ".join(missing[:5]))
            if added:
                parts.append("добавлены: " + ", ".join(added[:5]))
            if modified:
                parts.append("изменены: " + ", ".join(modified[:5]))
            raise IntegrityError(
                "Файлы расширения не совпадают с метаданными ("
                + "; ".join(parts)
                + ")",
                "integrity",
            )

    # -- recovery ------------------------------------------------------
    def recover_interrupted_operations(self) -> dict[str, Any]:
        """Close interrupted operations and clean half-installed versions."""
        conn = avito_db.connect(self.db_path)
        try:
            interrupted = (
                avito_db.interrupt_running_browser_extension_operations(conn)
            )
            rows = avito_db.list_browser_extension_installations(conn)
        finally:
            conn.close()
        removed_temp: list[str] = []
        removed_orphans: list[str] = []
        known = {(row["extension_id"], row["version"]) for row in rows}
        if self.installed_dir.is_dir():
            for extension_dir in sorted(self.installed_dir.iterdir()):
                if not extension_dir.is_dir():
                    continue
                for child in sorted(extension_dir.iterdir()):
                    if not child.is_dir():
                        continue
                    if child.name.startswith((".tmp-", ".old-")):
                        shutil.rmtree(child, ignore_errors=True)
                        removed_temp.append(str(child))
                    elif (extension_dir.name, child.name) not in known:
                        shutil.rmtree(child, ignore_errors=True)
                        removed_orphans.append(str(child))
        missing_active: list[str] = []
        for row in rows:
            if row["active"] and not Path(row["path"]).is_dir():
                missing_active.append(row["extension_id"])
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.set_browser_extension_last_error(
                        conn,
                        row["extension_id"],
                        "Каталог активной версии не найден",
                    )
                finally:
                    conn.close()
        return {
            "interrupted": interrupted,
            "removed_temp": removed_temp,
            "removed_orphans": removed_orphans,
            "missing_active": missing_active,
        }

    # -- collector integration ----------------------------------------
    def load_enabled_extensions(self) -> list[Any]:
        self.last_load_errors = []
        conn = avito_db.connect(self.db_path)
        try:
            rows = [
                row
                for row in avito_db.list_browser_extension_installations(conn)
                if row["active"] and row["enabled"]
            ]
        finally:
            conn.close()
        loaded = []
        for row in rows:
            try:
                manifest = json.loads(row.get("manifest_json") or "{}")
                self._verify_manifest_signature(manifest)
                self._verify_installed_files(row)
                extension = self._load_extension(row)
                loaded.append(extension)
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.update_browser_extension_run_state(
                        conn, row["extension_id"], "loaded"
                    )
                finally:
                    conn.close()
            except Exception as exc:
                message = _safe_text(exc)
                self.last_load_errors.append(
                    {
                        "extension_id": row["extension_id"],
                        "version": row["version"],
                        "stage": (
                            "integrity"
                            if isinstance(exc, IntegrityError)
                            else "load"
                        ),
                        "type": type(exc).__name__,
                        "message": message,
                    }
                )
                self.logger.warning(
                    "browser extension load failed id=%s: %s",
                    row["extension_id"],
                    message,
                )
                conn = avito_db.connect(self.db_path)
                try:
                    avito_db.update_browser_extension_run_state(
                        conn,
                        row["extension_id"],
                        "error",
                        message,
                    )
                finally:
                    conn.close()
        return loaded

    def check_runtime_compatibility(
        self, extension_id: str, version: str | None = None
    ) -> dict[str, Any]:
        """Run an isolated Playwright check on a local fixture."""
        lock = _extension_lock(extension_id)
        if not lock.acquire(timeout=60):
            raise ExtensionManagerError(
                "Операция с расширением уже выполняется", "busy"
            )
        try:
            conn = avito_db.connect(self.db_path)
            try:
                row = avito_db.get_browser_extension_installation(
                    conn, extension_id, version
                )
            finally:
                conn.close()
            if row is None:
                raise ExtensionManagerError(
                    "Расширение не установлено", "not_installed"
                )
            manifest = json.loads(row.get("manifest_json") or "{}")
            self._verify_manifest_signature(manifest)
            self._verify_installed_files(row)
            extension = self._load_extension(row)
            import extension_runtime_check

            result = extension_runtime_check.run_runtime_check(
                extension,
                manifest,
                _check_constraint,
                self.logger,
            )
            result["extension_id"] = extension_id
            result["version"] = row["version"]
            return result
        finally:
            lock.release()

    def _load_extension(self, row: dict[str, Any]) -> Any:
        manifest = json.loads(row.get("manifest_json") or "{}")
        base = Path(row["path"]).resolve()
        entrypoint = (base / PurePosixPath(manifest["entrypoint"])).resolve()
        if base not in entrypoint.parents:
            raise PackageError("entrypoint вне каталога установки", "manifest")
        module_name = (
            f"avito_extension_{row['extension_id'].replace('.', '_')}_"
            f"{row['version'].replace('.', '_')}"
        )
        sys.path.insert(0, str(base))
        previous_bytecode = sys.dont_write_bytecode
        # Importing the entrypoint must not create ``__pycache__`` inside the
        # installed version: the integrity check treats any new file as
        # tampering.
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location(
                module_name, entrypoint
            )
            if spec is None or spec.loader is None:
                raise PackageError("Не удалось загрузить entrypoint", "load")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous_bytecode
            try:
                sys.path.remove(str(base))
            except ValueError:
                pass
        extension = getattr(module, "EXTENSION", None)
        if extension is None and callable(getattr(module, "create_extension", None)):
            extension = module.create_extension()
        if extension is None:
            raise PackageError("Модуль не экспортирует EXTENSION", "load")
        if str(getattr(extension, "extension_id", "")) != row["extension_id"]:
            raise PackageError("extension_id модуля не совпадает", "load")
        if str(getattr(extension, "version", "")) != row["version"]:
            raise PackageError("version модуля не совпадает", "load")
        return extension


class CatalogWatcher:
    """Background catalog refresh driven by ``check_interval_minutes``.

    The watcher never installs updates: it only refreshes the cached catalog
    when the configured interval has elapsed.  A process-wide lock in
    :meth:`ExtensionManager.refresh_catalog_if_due` guarantees that the UI,
    the API and this thread never download the catalog at the same time.
    """

    def __init__(
        self,
        db_path: str | Path,
        data_dir: str | Path | None = None,
        logger: logging.Logger | None = None,
        poll_seconds: float = 60.0,
        initial_delay: float = 5.0,
        http_client: httpx.Client | None = None,
    ):
        self.db_path = Path(db_path)
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.logger = logger or logging.getLogger("avito_extensions")
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.initial_delay = max(0.0, float(initial_delay))
        self.http_client = http_client
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="avito-extension-catalog",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        self._thread = None

    def _run(self) -> None:
        if self._stop.wait(self.initial_delay):
            return
        while not self._stop.is_set():
            try:
                manager = ExtensionManager(
                    self.db_path,
                    self.data_dir,
                    http_client=self.http_client,
                    logger=self.logger,
                )
                manager.refresh_catalog_if_due(source="background")
            except Exception as exc:
                self.logger.warning(
                    "catalog watcher failed: %s", _safe_text(exc)
                )
            if self._stop.wait(self.poll_seconds):
                return
