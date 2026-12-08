#!/usr/bin/env python3
"""Tests for the Browser Extension manager (BEXT-4)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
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
import browser_extension_manager as manager_module  # noqa: E402
import web_app  # noqa: E402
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


def extension_source(version: str) -> bytes:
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
        self.initialized = True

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


def make_manager(tmp: Path, private, public_b64, catalog, assets):
    db_path = tmp / "avito_hunter.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    conn.close()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/catalog.json"):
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
    return manager, db_path


def main() -> int:
    tmp = temp_dir("bext_manager_")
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
    manager, db_path = make_manager(
        tmp, private, public_b64, catalog, assets
    )

    # A — catalog and install.
    loaded = manager.refresh_catalog()
    check("A: catalog loaded", len(loaded["extensions"]) == 1, str(loaded))
    result = manager.install("example.extension", "1.0.0")
    check("A: install completed", result["status"] == "completed", str(result))
    installed = manager.list_installed()
    check(
        "A: installed active",
        len(installed) == 1 and installed[0]["active"],
        str(installed),
    )
    check("A: installed disabled", installed[0]["enabled"] == 0)
    check(
        "A: signature verified",
        installed[0]["signature_status"] == "verified",
        str(installed[0]),
    )

    # B — enable and load.
    manager.set_enabled("example.extension", True)
    loaded_extensions = manager.load_enabled_extensions()
    check("B: one loaded", len(loaded_extensions) == 1, str(loaded_extensions))
    check(
        "B: loaded id",
        loaded_extensions[0].extension_id == "example.extension",
    )
    check("B: loaded version", loaded_extensions[0].version == "1.0.0")

    # C — update and rollback.
    updated = manager.update("example.extension")
    check("C: updated", updated["status"] == "updated", str(updated))
    active = manager.list_installed()
    active_row = next(item for item in active if item["active"])
    check("C: active 1.1.0", active_row["version"] == "1.1.0", str(active_row))
    check("C: enabled preserved", active_row["enabled"] == 1)
    check(
        "C: previous kept",
        any(item["version"] == "1.0.0" for item in active),
        str(active),
    )
    rolled = manager.rollback("example.extension")
    check("C: rolled back", rolled["version"] == "1.0.0", str(rolled))
    active_row = next(
        item for item in manager.list_installed() if item["active"]
    )
    check("C: active 1.0.0", active_row["version"] == "1.0.0")

    # D — delete rules.
    manager.delete("example.extension", "1.1.0")
    check(
        "D: inactive version deleted",
        not any(
            item["version"] == "1.1.0"
            for item in manager.list_installed()
        ),
    )
    try:
        manager.delete("example.extension")
        check("D: active delete blocked", False)
    except manager_module.ExtensionManagerError as exc:
        check("D: active delete blocked", exc.code == "enabled", str(exc))
    manager.set_enabled("example.extension", False)
    manager.delete("example.extension")
    check("D: full delete", manager.list_installed() == [])

    # E — cache fallback.
    manager.install("example.extension", "1.0.0")
    manager.refresh_catalog()
    broken = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, content=b"down")
        )
    )
    manager.http_client = broken
    cached = manager.refresh_catalog()
    check("E: cache stale", cached.get("stale") is True, str(cached))
    check("E: cache has extension", len(cached["extensions"]) == 1)

    # F — invalid signature.
    bad_version = dict(version_100)
    bad_version["signature"] = "AAAA"
    bad_catalog = make_catalog(private, [bad_version])
    bad_manager, _ = make_manager(
        temp_dir("bext_bad_sig_"),
        private,
        public_b64,
        bad_catalog,
        assets,
    )
    try:
        bad_manager.install("example.extension", "1.0.0")
        check("F: bad signature blocked", False)
    except manager_module.SignatureError as exc:
        check("F: bad signature blocked", exc.code == "signature", str(exc))

    # G — SHA mismatch.
    bad_sha = dict(version_100)
    bad_sha["sha256"] = "0" * 64
    bad_sha["signature"] = sign(
        private, canonical({k: v for k, v in bad_sha.items() if k != "signature"})
    )
    sha_catalog = make_catalog(private, [bad_sha])
    sha_manager, _ = make_manager(
        temp_dir("bext_bad_sha_"),
        private,
        public_b64,
        sha_catalog,
        assets,
    )
    try:
        sha_manager.install("example.extension", "1.0.0")
        check("G: sha mismatch blocked", False)
    except manager_module.SignatureError as exc:
        check("G: sha mismatch blocked", exc.code == "sha256", str(exc))

    # H — path traversal.
    traversal_zip = make_zip(
        {
            "extension.json": json.dumps(
                make_manifest(private, "1.0.0")
            ).encode("utf-8"),
            "extension.py": extension_source("1.0.0"),
            "../evil.py": b"bad",
        }
    )
    traversal_version = make_version(
        private, "1.0.0", traversal_zip
    )
    traversal_catalog = make_catalog(private, [traversal_version])
    traversal_manager, _ = make_manager(
        temp_dir("bext_traversal_"),
        private,
        public_b64,
        traversal_catalog,
        {"example-extension-1.0.0.zip": traversal_zip},
    )
    try:
        traversal_manager.install("example.extension", "1.0.0")
        check("H: traversal blocked", False)
    except manager_module.PackageError as exc:
        check("H: traversal blocked", exc.code == "zip", str(exc))

    # I — incompatible platform.
    incompatible_version = make_version(
        private,
        "1.0.0",
        zip_100,
        platforms=["linux_aarch64"],
    )
    incompatible_catalog = make_catalog(private, [incompatible_version])
    incompatible_manager, _ = make_manager(
        temp_dir("bext_incompatible_"),
        private,
        public_b64,
        incompatible_catalog,
        assets,
    )
    try:
        incompatible_manager.install("example.extension", "1.0.0")
        check("I: incompatible blocked", False)
    except manager_module.CompatibilityError as exc:
        check("I: incompatible blocked", exc.code == "compatibility", str(exc))

    # J — unsigned manifest.
    unsigned_manifest = make_manifest(private, "1.0.0")
    unsigned_manifest.pop("signature")
    unsigned_zip = make_zip(
        {
            "extension.json": json.dumps(unsigned_manifest).encode("utf-8"),
            "extension.py": extension_source("1.0.0"),
        }
    )
    unsigned_version = make_version(private, "1.0.0", unsigned_zip)
    unsigned_catalog = make_catalog(private, [unsigned_version])
    unsigned_manager, _ = make_manager(
        temp_dir("bext_unsigned_"),
        private,
        public_b64,
        unsigned_catalog,
        {"example-extension-1.0.0.zip": unsigned_zip},
    )
    try:
        unsigned_manager.install("example.extension", "1.0.0")
        check("J: unsigned blocked", False)
    except manager_module.SignatureError as exc:
        check("J: unsigned blocked", exc.code == "signature", str(exc))

    # K — unknown key.
    other_private, other_public = make_key()
    unknown_manager, _ = make_manager(
        temp_dir("bext_unknown_key_"),
        private,
        other_public,
        catalog,
        assets,
    )
    try:
        unknown_manager.install("example.extension", "1.0.0")
        check("K: unknown key blocked", False)
    except manager_module.SignatureError as exc:
        check("K: unknown key blocked", exc.code == "signature", str(exc))

    # L — missing asset.
    missing_manager, _ = make_manager(
        temp_dir("bext_missing_asset_"),
        private,
        public_b64,
        catalog,
        {},
    )
    try:
        missing_manager.install("example.extension", "1.0.0")
        check("L: missing asset blocked", False)
    except manager_module.ExtensionManagerError as exc:
        check("L: missing asset blocked", exc.code == "not_found", str(exc))

    # N — rollback never upgrades to a newer installed version.
    rollback_manager, _ = make_manager(
        temp_dir("bext_rollback_"),
        private,
        public_b64,
        catalog,
        assets,
    )
    rollback_manager.refresh_catalog()
    rollback_manager.install("example.extension", "1.0.0")
    rollback_manager.install("example.extension", "1.1.0")
    try:
        rollback_manager.rollback("example.extension")
        check("N: rollback does not upgrade", False)
    except manager_module.ExtensionManagerError as exc:
        check(
            "N: rollback does not upgrade",
            exc.code == "no_rollback",
            str(exc),
        )

    # M — API.
    api_manager, api_db = make_manager(
        temp_dir("bext_api_"),
        private,
        public_b64,
        catalog,
        assets,
    )
    with patch.object(
        manager_module, "ExtensionManager", lambda *a, **k: api_manager
    ):
        client = TestClient(web_app.create_app(api_db, start_scheduler=False))
        response = client.get("/api/browser/extensions/catalog")
        check("M: catalog API", response.status_code == 200, response.text)
        catalog_payload = response.json()
        check(
            "M: catalog signature valid",
            bool(catalog_payload.get("extensions"))
            and all(
                version.get("signature_valid")
                for extension in catalog_payload["extensions"]
                for version in extension.get("versions") or []
            ),
            response.text,
        )
        response = client.post(
            "/api/browser/extensions/example.extension/install",
            json={"version": "1.0.0"},
        )
        check("M: install API", response.status_code == 200, response.text)
        response = client.put(
            "/api/browser/extensions/example.extension/enabled",
            json={"enabled": True},
        )
        check("M: enabled API", response.status_code == 200, response.text)
        response = client.get("/api/browser/extensions")
        check("M: state API", response.status_code == 200, response.text)
        response = client.get(
            "/api/browser/extensions/example.extension/diagnostics"
        )
        check("M: diagnostics API", response.status_code == 200, response.text)
        response = client.get("/api/browser/extensions/operations")
        check("M: operations API", response.status_code == 200, response.text)
        response = client.get("/api/browser/extensions/settings")
        check("M: settings API", response.status_code == 200, response.text)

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
