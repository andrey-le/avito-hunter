#!/usr/bin/env python3
"""Tests for BEXT-4.1 hardening: history, integrity, auto-check, runtime."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

import avito_db  # noqa: E402
import browser_extension_manager as manager_module  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def make_key():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return private, base64.b64encode(public).decode("ascii")


def sign(private, payload: bytes) -> str:
    return base64.b64encode(private.sign(payload)).decode("ascii")


def make_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def extension_source(version: str, fail_initialize: bool = False) -> bytes:
    body = (
        '        raise RuntimeError("initialize boom")\n'
        if fail_initialize
        else "        self.initialized = True\n"
    )
    return f'''
import browser_extensions

class ExampleExtension:
    extension_id = "example.extension"
    version = "{version}"

    def is_available(self):
        return True

    def check_compatibility(self):
        return browser_extensions.CompatibilityResult(True)

    def initialize(self, runtime):
{body}
    def diagnostics(self):
        return {{"ok": True, "version": "{version}"}}

EXTENSION = ExampleExtension()
'''.encode("utf-8")


def make_manifest(private, version: str, **overrides) -> dict:
    manifest = {
        "extension_id": "example.extension",
        "name": "Example Extension",
        "version": version,
        "description": "Example",
        "author": "Test",
        "license": "MIT",
        "package_format_version": 1,
        "entrypoint": "extension.py",
        "python": ">=3.12",
        "playwright": ">=1.0,<2.0",
        "chromium": ">=100",
        "platforms": [manager_module.platform_key()],
        "dependencies": [],
    }
    manifest.update(overrides)
    manifest["signature"] = sign(private, canonical(manifest))
    return manifest


def make_version(private, version: str, zip_bytes: bytes, **overrides) -> dict:
    entry = {
        "version": version,
        "release_tag": f"example-extension-v{version}",
        "asset_name": f"example-extension-{version}.zip",
        "sha256": hashlib.sha256(zip_bytes).hexdigest(),
        "platforms": [manager_module.platform_key()],
        "python": ">=3.12",
        "playwright": ">=1.0,<2.0",
        "chromium": ">=100",
        "size": len(zip_bytes),
        "published_at": "2026-12-08T00:00:00+00:00",
        "changelog": "test",
        "documentation": "https://example.test/docs",
    }
    entry.update(overrides)
    entry["signature"] = sign(private, canonical(entry))
    return entry


def make_catalog(private, versions: list[dict], **overrides) -> dict:
    catalog = {
        "schema_version": 1,
        "catalog_version": 1,
        "repository": "owner/repo",
        "updated_at": "2026-12-08T00:00:00+00:00",
        "extensions": [
            {
                "id": "example.extension",
                "name": "Example Extension",
                "description": "Example",
                "author": "Test",
                "latest_version": versions[-1]["version"],
                "versions": versions,
            }
        ],
    }
    catalog.update(overrides)
    return catalog


def make_manager(
    tmp: Path,
    private,
    public_b64,
    catalog,
    assets,
    calls: list[str] | None = None,
    fail_catalog: bool = False,
):
    db_path = tmp / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    conn.close()
    calls = calls if calls is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url.endswith("/catalog.json"):
            if fail_catalog:
                return httpx.Response(500, content=b"down")
            return httpx.Response(
                200, content=json.dumps(catalog).encode("utf-8")
            )
        for name, content in assets.items():
            if url.endswith("/" + name):
                return httpx.Response(200, content=content)
        return httpx.Response(404, content=b"not found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    manager = manager_module.ExtensionManager(
        db_path,
        data_dir=tmp,
        http_client=client,
        trusted_keys=[public_b64],
    )
    manager.update_settings(
        catalog_url="https://example.test/catalog.json",
        repository="owner/repo",
    )
    return manager, db_path, calls


def reopen(manager, tmp: Path, public_b64):
    """Simulate an application restart with the same data directory."""
    return manager_module.ExtensionManager(
        manager.db_path,
        data_dir=tmp,
        http_client=manager.http_client,
        trusted_keys=[public_b64],
    )


def operations(manager) -> list[dict]:
    return manager.operations(200)


def main() -> int:
    private, public_b64 = make_key()
    zip_100 = make_zip(
        {
            "extension.json": json.dumps(
                make_manifest(private, "1.0.0")
            ).encode("utf-8"),
            "extension.py": extension_source("1.0.0"),
            "README.md": b"# Example",
        }
    )
    zip_110 = make_zip(
        {
            "extension.json": json.dumps(
                make_manifest(private, "1.1.0")
            ).encode("utf-8"),
            "extension.py": extension_source("1.1.0"),
            "README.md": b"# Example 1.1",
        }
    )
    version_100 = make_version(private, "1.0.0", zip_100)
    version_110 = make_version(private, "1.1.0", zip_110)
    catalog = make_catalog(private, [version_100, version_110])
    assets = {
        "example-extension-1.0.0.zip": zip_100,
        "example-extension-1.1.0.zip": zip_110,
    }

    # A — full operation history.
    tmp = temp_dir("bext41_history_")
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets
    )
    manager.refresh_catalog(source="ui")
    manager.install("example.extension", "1.0.0", source="ui")
    manager.set_enabled("example.extension", True, source="ui")
    manager.set_enabled("example.extension", False, source="ui")
    manager.update("example.extension", source="ui")
    manager.rollback("example.extension", source="ui")
    manager.delete("example.extension", "1.1.0", source="ui")
    manager.delete("example.extension", source="ui")
    history = operations(manager)
    kinds = {item["operation"] for item in history}
    expected = {
        "catalog_refresh",
        "install",
        "enable",
        "disable",
        "update",
        "rollback",
        "remove_version",
        "uninstall",
    }
    check("A: all operation kinds", expected <= kinds, str(sorted(kinds)))
    check(
        "A: source recorded",
        all(item["source"] == "ui" for item in history),
        str([item["source"] for item in history]),
    )
    check(
        "A: duration recorded",
        all(
            item["duration_ms"] is not None and item["duration_ms"] >= 0
            for item in history
        ),
        str([item["duration_ms"] for item in history]),
    )
    update_row = next(
        item for item in history if item["operation"] == "update"
    )
    check(
        "A: update versions",
        update_row["source_version"] == "1.0.0"
        and update_row["target_version"] == "1.1.0",
        str(update_row),
    )
    rollback_row = next(
        item for item in history if item["operation"] == "rollback"
    )
    check(
        "A: rollback versions",
        rollback_row["source_version"] == "1.1.0"
        and rollback_row["target_version"] == "1.0.0",
        str(rollback_row),
    )
    check(
        "A: finished timestamps",
        all(item["finished_at"] for item in history),
        str([item["finished_at"] for item in history]),
    )

    # A2 — failed operation is recorded with an error.
    tmp = temp_dir("bext41_failed_")
    bad_version = make_version(
        private, "1.0.0", zip_100, platforms=["linux_aarch64"]
    )
    bad_catalog = make_catalog(private, [bad_version])
    bad_manager, _, _ = make_manager(
        tmp, private, public_b64, bad_catalog, assets
    )
    try:
        bad_manager.install("example.extension", "1.0.0")
        check("A2: incompatible blocked", False)
    except manager_module.CompatibilityError:
        check("A2: incompatible blocked", True)
    failed = [
        item
        for item in operations(bad_manager)
        if item["operation"] == "install"
    ]
    check(
        "A2: failed operation recorded",
        len(failed) == 1
        and failed[0]["status"] == "failed"
        and bool(failed[0]["error"]),
        str(failed),
    )

    # B — integrity of installed files.
    tmp = temp_dir("bext41_integrity_")
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets
    )
    manager.refresh_catalog()
    manager.install("example.extension", "1.0.0")
    manager.set_enabled("example.extension", True)
    check(
        "B: clean load",
        len(manager.load_enabled_extensions()) == 1,
        str(manager.last_load_errors),
    )
    base = manager.installed_dir / "example.extension" / "1.0.0"
    original_py = (base / "extension.py").read_bytes()
    (base / "extension.py").write_bytes(original_py + b"\n# tampered\n")
    restarted = reopen(manager, tmp, public_b64)
    check(
        "B: modified file blocked",
        len(restarted.load_enabled_extensions()) == 0,
        str(restarted.last_load_errors),
    )
    check(
        "B: modified error stage",
        restarted.last_load_errors
        and restarted.last_load_errors[0]["stage"] == "integrity"
        and "изменены" in restarted.last_load_errors[0]["message"],
        str(restarted.last_load_errors),
    )
    (base / "extension.py").write_bytes(original_py)
    check(
        "B: restored file loads",
        len(reopen(manager, tmp, public_b64).load_enabled_extensions()) == 1,
    )
    (base / "extra.py").write_bytes(b"print('extra')\n")
    restarted = reopen(manager, tmp, public_b64)
    restarted.load_enabled_extensions()
    check(
        "B: added file blocked",
        restarted.last_load_errors
        and "добавлены" in restarted.last_load_errors[0]["message"],
        str(restarted.last_load_errors),
    )
    (base / "extra.py").unlink()
    (base / "README.md").unlink()
    restarted = reopen(manager, tmp, public_b64)
    restarted.load_enabled_extensions()
    check(
        "B: removed file blocked",
        restarted.last_load_errors
        and "удалены" in restarted.last_load_errors[0]["message"],
        str(restarted.last_load_errors),
    )
    (base / "README.md").write_bytes(b"# Example")
    manifest_path = base / "extension.json"
    original_manifest = manifest_path.read_bytes()
    manifest_path.write_bytes(original_manifest.replace(b"Example", b"Evil"))
    restarted = reopen(manager, tmp, public_b64)
    restarted.load_enabled_extensions()
    check(
        "B: changed manifest blocked",
        len(restarted.last_load_errors) == 1,
        str(restarted.last_load_errors),
    )
    manifest_path.write_bytes(original_manifest)
    conn = avito_db.connect(db_path)
    try:
        with conn:
            conn.execute(
                "UPDATE browser_extension_installations SET files_json = NULL"
            )
    finally:
        conn.close()
    restarted = reopen(manager, tmp, public_b64)
    restarted.load_enabled_extensions()
    check(
        "B: missing metadata blocked",
        restarted.last_load_errors
        and "метаданных целостности"
        in restarted.last_load_errors[0]["message"],
        str(restarted.last_load_errors),
    )

    # C — automatic catalog check.
    tmp = temp_dir("bext41_auto_")
    calls: list[str] = []
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets, calls=calls
    )
    check("C: fresh install not due", manager.catalog_due() is False)
    check(
        "C: fresh install no request",
        manager.refresh_catalog_if_due() is None and not calls,
        str(calls),
    )
    conn = avito_db.connect(db_path)
    try:
        avito_db.set_browser_extension_repository_settings(
            conn,
            check_interval_minutes=1,
            last_sync_at="2020-01-01T00:00:00+00:00",
        )
    finally:
        conn.close()
    check("C: old sync is due", manager.catalog_due() is True)
    result = manager.refresh_catalog_if_due()
    check(
        "C: auto refresh performed",
        result is not None and len(calls) == 1,
        str(calls),
    )
    auto_rows = [
        item
        for item in operations(manager)
        if item["operation"] == "catalog_refresh"
    ]
    check(
        "C: auto refresh source",
        auto_rows and auto_rows[0]["source"] == "background",
        str(auto_rows),
    )
    check(
        "C: no auto install",
        manager.list_installed() == [],
        str(manager.list_installed()),
    )
    conn = avito_db.connect(db_path)
    try:
        avito_db.set_browser_extension_repository_settings(
            conn, check_interval_minutes=0
        )
    finally:
        conn.close()
    check("C: zero interval disables", manager.catalog_due() is False)
    conn = avito_db.connect(db_path)
    try:
        avito_db.set_browser_extension_repository_settings(
            conn,
            check_interval_minutes=1,
            last_sync_at="2020-01-01T00:00:00+00:00",
        )
    finally:
        conn.close()
    manager.install("example.extension", "1.0.0")
    manager.http_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, content=b"down")
        )
    )
    cached = manager.refresh_catalog_if_due()
    check(
        "C: error keeps cache",
        cached is not None and cached.get("stale") is True,
        str(cached),
    )
    check(
        "C: installed survives error",
        len(manager.list_installed()) == 1,
        str(manager.list_installed()),
    )
    manager_module._CATALOG_SYNC_LOCK.acquire()
    try:
        check(
            "C: single-flight skip",
            manager.refresh_catalog_if_due() is None,
        )
        old_timeout = manager_module.CATALOG_SYNC_TIMEOUT
        manager_module.CATALOG_SYNC_TIMEOUT = 0.05
        try:
            try:
                manager.refresh_catalog()
                check("C: manual busy", False)
            except manager_module.CatalogError as exc:
                check("C: manual busy", exc.code == "busy", str(exc))
        finally:
            manager_module.CATALOG_SYNC_TIMEOUT = old_timeout
    finally:
        manager_module._CATALOG_SYNC_LOCK.release()

    # C2 — the background watcher performs the due check.
    tmp = temp_dir("bext41_watcher_")
    watcher_calls: list[str] = []
    watcher_manager, watcher_db, _ = make_manager(
        tmp,
        private,
        public_b64,
        catalog,
        assets,
        calls=watcher_calls,
    )
    conn = avito_db.connect(watcher_db)
    try:
        avito_db.set_browser_extension_repository_settings(
            conn,
            check_interval_minutes=1,
            last_sync_at="2020-01-01T00:00:00+00:00",
        )
    finally:
        conn.close()
    watcher = manager_module.CatalogWatcher(
        watcher_db,
        data_dir=tmp,
        poll_seconds=0.05,
        initial_delay=0.0,
        http_client=watcher_manager.http_client,
    )
    watcher.start()
    deadline = time.time() + 5
    while time.time() < deadline and not watcher_calls:
        time.sleep(0.02)
    watcher.stop()
    check("C2: watcher refreshed", bool(watcher_calls), str(watcher_calls))
    check("C2: watcher stopped", watcher._thread is None)

    # D — runtime compatibility on the local fixture.
    tmp = temp_dir("bext41_runtime_")
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets
    )
    manager.refresh_catalog()
    manager.install("example.extension", "1.0.0")
    report = manager.check_runtime_compatibility("example.extension")
    check(
        "D: runtime compatible",
        report["compatible"] is True,
        str(report),
    )
    check(
        "D: chromium version",
        bool(report["chromium"]),
        str(report["chromium"]),
    )
    check(
        "D: api surface",
        report["api"] and all(report["api"].values()),
        str(report["api"]),
    )
    check("D: initialized", report["initialized"] is True, str(report))
    check(
        "D: duration",
        report["duration_ms"] >= 0,
        str(report["duration_ms"]),
    )
    strict_manifest = make_manifest(private, "1.0.0", chromium=">=999")
    strict_zip = make_zip(
        {
            "extension.json": json.dumps(strict_manifest).encode("utf-8"),
            "extension.py": extension_source("1.0.0"),
        }
    )
    strict_version = make_version(private, "1.0.0", strict_zip)
    strict_catalog = make_catalog(private, [strict_version])
    tmp = temp_dir("bext41_runtime_strict_")
    strict_manager, _, _ = make_manager(
        tmp,
        private,
        public_b64,
        strict_catalog,
        {"example-extension-1.0.0.zip": strict_zip},
    )
    strict_manager.refresh_catalog()
    strict_manager.install("example.extension", "1.0.0")
    strict_report = strict_manager.check_runtime_compatibility(
        "example.extension"
    )
    check(
        "D: chromium constraint checked",
        strict_report["compatible"] is False
        and any("chromium" in reason for reason in strict_report["reasons"]),
        str(strict_report),
    )
    broken_zip = make_zip(
        {
            "extension.json": json.dumps(
                make_manifest(private, "1.0.0")
            ).encode("utf-8"),
            "extension.py": extension_source("1.0.0", fail_initialize=True),
        }
    )
    broken_version = make_version(private, "1.0.0", broken_zip)
    broken_catalog = make_catalog(private, [broken_version])
    tmp = temp_dir("bext41_runtime_broken_")
    broken_manager, _, _ = make_manager(
        tmp,
        private,
        public_b64,
        broken_catalog,
        {"example-extension-1.0.0.zip": broken_zip},
    )
    broken_manager.refresh_catalog()
    broken_manager.install("example.extension", "1.0.0")
    broken_report = broken_manager.check_runtime_compatibility(
        "example.extension"
    )
    check(
        "D: initialize failure reported",
        broken_report["compatible"] is False
        and broken_report["initialized"] is False,
        str(broken_report),
    )

    # E — concurrency and recovery.
    tmp = temp_dir("bext41_concurrency_")
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets
    )
    manager.refresh_catalog()
    errors: list[str] = []

    def install_worker() -> None:
        try:
            manager.install("example.extension", "1.0.0")
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(str(exc))

    threads = [threading.Thread(target=install_worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    active = [row for row in manager.list_installed() if row["active"]]
    check(
        "E: concurrent installs",
        not errors and len(active) == 1,
        f"{errors} {active}",
    )
    manager.set_enabled("example.extension", True)
    update_errors: list[str] = []

    def update_worker() -> None:
        try:
            manager.update("example.extension")
        except Exception as exc:  # pragma: no cover - failure path
            update_errors.append(str(exc))

    threads = [threading.Thread(target=update_worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    active = [row for row in manager.list_installed() if row["active"]]
    check(
        "E: concurrent updates",
        not update_errors
        and len(active) == 1
        and active[0]["version"] == "1.1.0",
        f"{update_errors} {active}",
    )
    conn = avito_db.connect(db_path)
    try:
        operation_id = avito_db.record_browser_extension_operation(
            conn, "example.extension", "install", "running"
        )
    finally:
        conn.close()
    temp_dir_path = (
        manager.installed_dir / "example.extension" / ".tmp-interrupted"
    )
    temp_dir_path.mkdir(parents=True, exist_ok=True)
    (temp_dir_path / "extension.py").write_text("x", encoding="utf-8")
    old_dir = manager.installed_dir / "example.extension" / ".old-crash"
    old_dir.mkdir(parents=True, exist_ok=True)
    orphan = manager.installed_dir / "example.extension" / "9.9.9"
    orphan.mkdir(parents=True, exist_ok=True)
    recovery = manager.recover_interrupted_operations()
    check(
        "E: interrupted operation closed",
        recovery["interrupted"] == 1,
        str(recovery),
    )
    conn = avito_db.connect(db_path)
    try:
        row = conn.execute(
            "SELECT status, error FROM browser_extension_operations "
            "WHERE id = ?",
            (operation_id,),
        ).fetchone()
    finally:
        conn.close()
    check(
        "E: interrupted status",
        row is not None
        and row["status"] == "interrupted"
        and bool(row["error"]),
        str(dict(row) if row else None),
    )
    check(
        "E: temp dirs removed",
        not temp_dir_path.exists() and not old_dir.exists(),
        str(recovery),
    )
    check(
        "E: orphan removed",
        not orphan.exists(),
        str(recovery),
    )
    active_row = next(
        row for row in manager.list_installed() if row["active"]
    )
    active_path = Path(active_row["path"])
    shutil.rmtree(active_path)
    recovery = manager.recover_interrupted_operations()
    check(
        "E: missing active detected",
        "example.extension" in recovery["missing_active"],
        str(recovery),
    )
    check(
        "E: missing active error stored",
        any(
            row["last_error"] == "Каталог активной версии не найден"
            for row in manager.list_installed()
        ),
        str(manager.list_installed()),
    )

    # E2 — update/delete while a loaded component is in use.
    tmp = temp_dir("bext41_inuse_")
    manager, db_path, _ = make_manager(
        tmp, private, public_b64, catalog, assets
    )
    manager.refresh_catalog()
    manager.install("example.extension", "1.0.0")
    manager.set_enabled("example.extension", True)
    loaded = manager.load_enabled_extensions()
    manager.update("example.extension")
    check(
        "E2: loaded survives update",
        loaded and loaded[0].diagnostics()["version"] == "1.0.0",
        str(loaded),
    )
    manager.set_enabled("example.extension", False)
    manager.delete("example.extension")
    check(
        "E2: loaded survives delete",
        loaded and loaded[0].diagnostics()["ok"] is True,
        str(loaded),
    )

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
