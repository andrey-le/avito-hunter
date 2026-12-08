#!/usr/bin/env python3
"""Build, sign and catalog a browser extension package.

The script signs ``extension.json`` and the catalog version entry with the
administrator's Ed25519 private key, builds the ZIP asset and updates
``catalog.json``.  It never prints or copies the private key.

Example::

    python tools/sign_extension.py \
        --source ./my-extension \
        --id example.extension \
        --version 1.0.0 \
        --repository owner/repo \
        --key ../extension-signing-key.pem \
        --out ./dist
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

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
SKIP_DIRS = {"__pycache__", ".git", ".venv", ".tmp", "node_modules"}
SKIP_FILES = {".DS_Store", "Thumbs.db"}
MAX_FILES = 200
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sign(private: Ed25519PrivateKey, payload: bytes) -> str:
    return base64.b64encode(private.sign(payload)).decode("ascii")


def load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("Ключ должен быть Ed25519 (PKCS8 PEM)")
    return key


def version_tuple(value: str) -> tuple[int, ...]:
    match = re.match(r"^(\d+(?:\.\d+)*)", str(value or ""))
    return tuple(int(part) for part in match.group(1).split(".")) if match else (0,)


def collect_files(source: Path, out_dir: Path) -> list[Path]:
    files: list[Path] = []
    for item in sorted(source.rglob("*")):
        if item.is_dir():
            continue
        relative = item.relative_to(source)
        if any(part in SKIP_DIRS for part in relative.parts):
            continue
        if item.name in SKIP_FILES or item.suffix.lower() in {".pyc", ".pyo"}:
            continue
        try:
            item.resolve().relative_to(out_dir.resolve())
            continue
        except ValueError:
            pass
        if item.is_symlink():
            raise SystemExit(f"Символическая ссылка не допускается: {relative}")
        suffix = item.suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES:
            raise SystemExit(f"Запрещённый тип файла: {relative}")
        if suffix and suffix not in ALLOWED_SUFFIXES:
            raise SystemExit(f"Недопустимый тип файла: {relative}")
        if item.stat().st_size > MAX_FILE_BYTES:
            raise SystemExit(f"Файл слишком велик: {relative}")
        files.append(item)
    if len(files) > MAX_FILES:
        raise SystemExit(f"Слишком много файлов: {len(files)}")
    total = sum(item.stat().st_size for item in files)
    if total > MAX_TOTAL_BYTES:
        raise SystemExit("Суммарный размер файлов превышает 50 МБ")
    return files


def build_zip(
    source: Path,
    files: list[Path],
    manifest: dict,
    target: Path,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in files:
            relative = item.relative_to(source).as_posix()
            if relative == "extension.json":
                archive.writestr(
                    relative,
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                )
            else:
                archive.write(item, relative)


def load_catalog(path: Path, repository: str) -> dict:
    if path.exists():
        catalog = json.loads(path.read_text(encoding="utf-8-sig"))
        if int(catalog.get("schema_version") or 0) != 1:
            raise SystemExit("Неподдерживаемая версия каталога")
        return catalog
    return {
        "schema_version": 1,
        "catalog_version": 0,
        "repository": repository,
        "updated_at": None,
        "extensions": [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Подписать расширение и обновить каталог"
    )
    parser.add_argument("--source", required=True, help="Каталог расширения")
    parser.add_argument("--id", required=True, help="extension_id")
    parser.add_argument("--version", required=True, help="Версия SemVer")
    parser.add_argument("--repository", required=True, help="owner/repo")
    parser.add_argument("--key", required=True, help="Путь к приватному ключу")
    parser.add_argument("--out", default="dist", help="Каталог артефактов")
    parser.add_argument(
        "--catalog", default=None, help="Путь к catalog.json"
    )
    parser.add_argument("--release-tag", default=None)
    parser.add_argument("--asset-name", default=None)
    parser.add_argument("--changelog", default="")
    parser.add_argument("--documentation", default="")
    parser.add_argument(
        "--platforms",
        default=None,
        help="Список платформ через запятую (по умолчанию из манифеста)",
    )
    args = parser.parse_args()

    source = Path(args.source).resolve()
    out_dir = Path(args.out).resolve()
    key_path = Path(args.key).resolve()
    catalog_path = (
        Path(args.catalog).resolve()
        if args.catalog
        else out_dir / "catalog.json"
    )
    if not VERSION_RE.match(args.version):
        raise SystemExit("Версия должна быть SemVer, например 1.0.0")
    if not (source / "extension.json").is_file():
        raise SystemExit("В extension.json отсутствует манифест")
    if not key_path.is_file():
        raise SystemExit(f"Приватный ключ не найден: {key_path}")

    manifest = json.loads(
        (source / "extension.json").read_text(encoding="utf-8-sig")
    )
    if manifest.get("extension_id") != args.id:
        raise SystemExit("extension_id в манифесте не совпадает с --id")
    if manifest.get("version") != args.version:
        raise SystemExit("version в манифесте не совпадает с --version")
    entrypoint = str(manifest.get("entrypoint") or "")
    if not entrypoint.endswith(".py") or not (source / entrypoint).is_file():
        raise SystemExit("entrypoint должен существовать и быть .py")
    if manifest.get("dependencies"):
        raise SystemExit("Расширения с Python-зависимостями не поддерживаются")

    private = load_private_key(key_path)
    manifest.pop("signature", None)
    manifest["signature"] = sign(private, canonical(manifest))

    asset_name = args.asset_name or (
        f"{args.id.replace('.', '-')}-{args.version}.zip"
    )
    release_tag = args.release_tag or (
        f"{args.id.replace('.', '-')}-v{args.version}"
    )
    target = out_dir / asset_name
    files = collect_files(source, out_dir)
    build_zip(source, files, manifest, target)

    content = target.read_bytes()
    sha256 = hashlib.sha256(content).hexdigest()
    platforms = (
        [item.strip() for item in args.platforms.split(",") if item.strip()]
        if args.platforms
        else list(manifest.get("platforms") or [])
    )
    if not platforms:
        platforms = ["win_amd64", "linux_x86_64", "linux_aarch64"]

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entry = {
        "version": args.version,
        "release_tag": release_tag,
        "asset_name": asset_name,
        "sha256": sha256,
        "platforms": platforms,
        "python": manifest.get("python"),
        "playwright": manifest.get("playwright"),
        "chromium": manifest.get("chromium"),
        "size": len(content),
        "published_at": now,
        "changelog": args.changelog,
        "documentation": args.documentation,
    }
    entry["signature"] = sign(private, canonical(entry))

    catalog = load_catalog(catalog_path, args.repository)
    catalog["catalog_version"] = int(catalog.get("catalog_version") or 0) + 1
    catalog["repository"] = args.repository
    catalog["updated_at"] = now
    extensions = catalog.setdefault("extensions", [])
    extension = next(
        (item for item in extensions if item.get("id") == args.id), None
    )
    if extension is None:
        extension = {"id": args.id, "versions": []}
        extensions.append(extension)
    extension.update(
        {
            "name": manifest.get("name") or args.id,
            "description": manifest.get("description") or "",
            "author": manifest.get("author") or "",
        }
    )
    versions = [
        item
        for item in extension.get("versions") or []
        if item.get("version") != args.version
    ]
    versions.append(entry)
    versions.sort(key=lambda item: version_tuple(item["version"]))
    extension["versions"] = versions
    extension["latest_version"] = versions[-1]["version"]
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        json.dumps(
            {
                "asset": str(target),
                "sha256": sha256,
                "size": len(content),
                "release_tag": release_tag,
                "catalog": str(catalog_path),
                "extension_id": args.id,
                "version": args.version,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
