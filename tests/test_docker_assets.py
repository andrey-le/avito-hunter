#!/usr/bin/env python3
"""Tests A–G for the Docker assets (Dockerfile, compose, ignore, /health).

The Docker daemon is not required: the checks validate the files and the
health endpoint.  A real image build is documented as a manual step.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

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
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------------
# A — Dockerfile
# ----------------------------------------------------------------------
def test_a_dockerfile() -> None:
    text = read("Dockerfile")
    check("A: Dockerfile exists", bool(text))
    check(
        "A: Debian bookworm base",
        "FROM python:3.12-slim-bookworm" in text,
    )
    check("A: not Alpine", "alpine" not in text.lower())
    check(
        "A: installs requirements",
        "pip install -r requirements.txt" in text,
    )
    check(
        "A: installs matching Chromium",
        "playwright install" in text and "chromium" in text,
    )
    check(
        "A: shared browser path",
        "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright" in text,
    )
    check("A: creates a user", "useradd" in text)
    check("A: runs as non-root", "USER app" in text)
    check("A: no root user", "USER root" not in text)
    check("A: exposes 8000", "EXPOSE 8000" in text)
    check(
        "A: healthcheck uses /health",
        "HEALTHCHECK" in text and "/health" in text,
    )
    check("A: tini entrypoint", "tini" in text)
    check(
        "A: sandbox not disabled by default",
        "--no-sandbox" not in text,
    )
    check(
        "A: data dir default",
        "AVITO_DATA_DIR=/data" in text,
    )


# ----------------------------------------------------------------------
# B — entrypoint
# ----------------------------------------------------------------------
def test_b_entrypoint() -> None:
    text = read("docker-entrypoint.sh")
    check("B: entrypoint exists", bool(text))
    check("B: runs app.py", "python app.py" in text)
    check("B: host default", '--host "${AVITO_HOST:-0.0.0.0}"' in text)
    check(
        "B: data dir default",
        '--data-dir "${AVITO_DATA_DIR:-/data}"' in text,
    )
    check("B: extra args", "AVITO_EXTRA_ARGS" in text)
    check("B: passes arguments", '"$@"' in text)
    check("B: exec", "exec " in text)


# ----------------------------------------------------------------------
# C — docker-compose.yml
# ----------------------------------------------------------------------
def test_c_compose() -> None:
    text = read("docker-compose.yml")
    check("C: compose exists", bool(text))
    check("C: service name", "avito-hunter:" in text)
    check("C: builds locally", "build:" in text and "dockerfile: Dockerfile" in text)
    check("C: port mapping", '"${AVITO_PORT:-8000}:8000"' in text)
    check("C: named volume", "avito-hunter-data:/data" in text)
    check("C: data dir env", "AVITO_DATA_DIR: /data" in text)
    check("C: restart policy", "restart: unless-stopped" in text)
    check("C: healthcheck", "healthcheck:" in text and "/health" in text)
    check("C: stop grace period", "stop_grace_period:" in text)
    check("C: no host network", "network_mode: host" not in text)
    check(
        "C: source not mounted as data",
        ".:/data" not in text and "./:/data" not in text,
    )
    check("C: volume declared", "\nvolumes:\n  avito-hunter-data:" in text)


# ----------------------------------------------------------------------
# D — .dockerignore
# ----------------------------------------------------------------------
def test_d_dockerignore() -> None:
    text = read(".dockerignore")
    lines = {line.strip() for line in text.splitlines() if line.strip()}
    for pattern in (
        ".git",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".tmp",
        "*.db",
        "*.sqlite*",
        "logs",
        "results",
        "diagnostics",
        ".env",
    ):
        check(f"D: ignores {pattern}", pattern in lines, str(sorted(lines)))
    check(
        "D: keeps templates",
        "templates" not in lines and "templates/" not in lines,
    )
    check(
        "D: keeps static",
        "static" not in lines and "static/" not in lines,
    )
    check("D: keeps python sources", "*.py" not in lines)


# ----------------------------------------------------------------------
# E — /health endpoint
# ----------------------------------------------------------------------
def test_e_health() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "health.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        conn.close()
        app = web_app.create_app(db_path, start_scheduler=False, auth_required=False)
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/health")
        check("E: health 200", response.status_code == 200, response.text)
        check(
            "E: health body",
            response.json() == {"status": "ok"},
            response.text,
        )
        # The probe must not depend on the scheduler or external services.
        check(
            "E: health is independent",
            "avito" not in response.text.lower(),
            response.text,
        )


# ----------------------------------------------------------------------
# F — README section
# ----------------------------------------------------------------------
def test_f_readme() -> None:
    text = read("README.md")
    check("F: Docker section", "## Запуск через Docker" in text)
    for command in (
        "docker compose build",
        "docker compose up -d",
        "docker compose logs -f",
        "docker compose down",
        "git pull",
    ):
        check(f"F: {command}", command in text)
    check("F: volume persistence", "не удаляет" in text and "volume" in text)
    check("F: backup described", "резервн" in text.lower())
    check("F: start.sh kept", "./start.sh" in text)


# ----------------------------------------------------------------------
# G — data directories are created by the app
# ----------------------------------------------------------------------
def test_g_data_dirs() -> None:
    import app_paths

    with tempfile.TemporaryDirectory() as tmp:
        paths = app_paths.resolve_paths(data_dir=tmp, env={})
        paths.ensure_directories()
        for directory in (
            paths.backup_dir,
            paths.logs_dir,
            paths.results_dir,
            paths.diagnostics_dir,
        ):
            check(
                f"G: {directory.name} created",
                directory.is_dir(),
                str(directory),
            )
        check(
            "G: db inside data dir",
            paths.db_path.parent == Path(tmp).resolve(),
            str(paths.db_path),
        )


def main() -> int:
    test_a_dockerfile()
    test_b_entrypoint()
    test_c_compose()
    test_d_dockerignore()
    test_e_health()
    test_f_readme()
    test_g_data_dirs()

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
