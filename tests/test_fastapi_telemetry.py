#!/usr/bin/env python3
"""Tests A–E for the FastAPI / OpenTelemetry logging compatibility fix.

FastAPI 0.165+ calls ``opentelemetry._logs.get_logger`` with positional
arguments that ``opentelemetry-api`` 1.46 no longer accepts, which turns every
HTTP request into a 500.  Avito Hunter disables only that logs integration.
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


def make_app(directory: Path):
    db_path = directory / "telemetry.db"
    conn = avito_db.connect(db_path)
    avito_db.init_db(conn)
    conn.close()
    return web_app.create_app(db_path, start_scheduler=False, auth_required=False)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app(Path(tmp))

        # A — only the logs integration is disabled.
        config = app._telemetry
        check("A: logs disabled", config["logs"] is False, str(config))
        check("A: tracing kept", config["tracing"] is True, str(config))
        check("A: metrics kept", config["metrics"] is True, str(config))
        check(
            "A: operation spans kept",
            config["operation_spans"] is True,
            str(config),
        )

        # B — a normal request succeeds.
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/api/settings/timezone")
        check("B: request 200", response.status_code == 200, response.text[:300])
        check(
            "B: JSON body",
            response.json().get("timezone") == "Europe/Moscow",
            response.text[:300],
        )

        # C — the incompatible 1.46 signature is never called.
        import fastapi.telemetry._asgi as asgi

        original = asgi._logs.get_logger
        calls: list[str] = []

        def strict_get_logger(
            name,
            *,
            version="",
            logger_provider=None,
            schema_url=None,
            attributes=None,
        ):
            # Mirrors opentelemetry-api 1.46: only the name is positional.
            calls.append(name)
            return original(
                name,
                version=version,
                logger_provider=logger_provider,
                schema_url=schema_url,
                attributes=attributes,
            )

        asgi._logs.get_logger = strict_get_logger
        try:
            response = client.get("/api/settings/timezone")
        finally:
            asgi._logs.get_logger = original
        check(
            "C: request survives 1.46 signature",
            response.status_code == 200,
            response.text[:300],
        )
        check("C: get_logger not called", calls == [], str(calls))

        # D — routing and exception handling are untouched.
        missing = client.get("/api/does-not-exist")
        check("D: unknown API is 404", missing.status_code == 404, str(missing.status_code))
        invalid = client.put("/api/settings/timezone", json={"timezone": "Bad/Zone"})
        check("D: validation is 422", invalid.status_code == 422, invalid.text[:300])

        # E — the helper returns the keyword only when FastAPI supports it.
        kwargs = web_app._fastapi_telemetry_kwargs()
        check(
            "E: telemetry keyword",
            kwargs == {"telemetry": {"logs": False}},
            str(kwargs),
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
