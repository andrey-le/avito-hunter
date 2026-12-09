#!/usr/bin/env python3
"""Tests A-L for AI provider settings, Web API and UI wiring.

All AI HTTP calls are mocked; no real provider is contacted.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_provider  # noqa: E402
import avito_db  # noqa: E402
import maintenance  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_ai_web.db"
BACKUPS_DIR = TESTS_DIR / "_test_ai_web_backups"
TOKEN = "secret-ai-key-123"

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


def fresh_db() -> None:
    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    avito_db.init_db(conn)
    conn.close()


def payload(**overrides) -> dict:
    values = {
        "provider_name": "Local AI",
        "base_url": "http://127.0.0.1:8080/v1/",
        "model": "llama-3.1",
        "temperature": 0.2,
        "max_tokens": 2048,
        "timeout_seconds": 60,
        "api_key": TOKEN,
        "clear_api_key": False,
    }
    values.update(overrides)
    return values


def main() -> int:
    fresh_db()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — defaults.
    response = client.get("/api/settings/ai")
    check("A: GET 200", response.status_code == 200, response.text)
    data = response.json()
    check("A: default provider", data["provider_name"] == "AI Provider", str(data))
    check("A: default base URL", data["base_url"] == "")
    check("A: default model", data["model"] == "")
    check("A: default temperature", data["temperature"] == 0.1)
    check("A: default max tokens", data["max_tokens"] == 4096)
    check("A: default timeout", data["timeout_seconds"] == 120)
    check("A: no key configured", data["api_key_configured"] is False)
    check("A: no api_key field", "api_key" not in data, str(data))

    # B — save settings and key.
    response = client.put("/api/settings/ai", json=payload())
    check("B: PUT 200", response.status_code == 200, response.text)
    saved = response.json()
    check("B: provider saved", saved["provider_name"] == "Local AI")
    check(
        "B: base URL normalized",
        saved["base_url"] == "http://127.0.0.1:8080/v1",
        saved["base_url"],
    )
    check("B: model saved", saved["model"] == "llama-3.1")
    check("B: temperature saved", saved["temperature"] == 0.2)
    check("B: max tokens saved", saved["max_tokens"] == 2048)
    check("B: timeout saved", saved["timeout_seconds"] == 60)
    check("B: key configured", saved["api_key_configured"] is True)
    check("B: key not in response", TOKEN not in response.text)
    check("B: no api_key field", "api_key" not in saved)

    conn = avito_db.connect(DB_PATH)
    blob = conn.execute(
        "SELECT value FROM ai_secrets WHERE key = 'api_key'"
    ).fetchone()["value"]
    decrypted = avito_db.get_ai_api_key(conn)
    check("B: key not plaintext", TOKEN.encode() not in blob)
    check("B: secret roundtrip", decrypted == TOKEN)
    conn.close()

    # C — persistence after restart.
    client2 = TestClient(web_app.create_app(DB_PATH, auth_required=False))
    persisted = client2.get("/api/settings/ai").json()
    check("C: provider persists", persisted["provider_name"] == "Local AI")
    check("C: model persists", persisted["model"] == "llama-3.1")
    check("C: key persists", persisted["api_key_configured"] is True)

    # D — saving without a key keeps the existing key.
    response = client2.put(
        "/api/settings/ai",
        json=payload(api_key=None, model="llama-3.2"),
    )
    check("D: save without key 200", response.status_code == 200, response.text)
    check("D: key still configured", response.json()["api_key_configured"] is True)
    conn = avito_db.connect(DB_PATH)
    check(
        "D: key unchanged",
        avito_db.get_ai_api_key(conn) == TOKEN,
    )
    conn.close()

    # E — replace key.
    response = client2.put(
        "/api/settings/ai",
        json=payload(api_key="new-secret-key"),
    )
    check("E: replace 200", response.status_code == 200, response.text)
    conn = avito_db.connect(DB_PATH)
    check("E: key replaced", avito_db.get_ai_api_key(conn) == "new-secret-key")
    conn.close()

    # F — clear key.
    response = client2.delete("/api/settings/ai/key")
    check("F: clear 200", response.status_code == 200, response.text)
    check("F: key cleared", response.json()["api_key_configured"] is False)
    conn = avito_db.connect(DB_PATH)
    check(
        "F: no key row",
        conn.execute(
            "SELECT COUNT(*) FROM ai_secrets WHERE key = 'api_key'"
        ).fetchone()[0]
        == 0,
    )
    conn.close()

    # G — local server without a key.
    response = client2.put(
        "/api/settings/ai",
        json=payload(api_key=None, clear_api_key=False),
    )
    check("G: no-key save 200", response.status_code == 200, response.text)
    check("G: no key configured", response.json()["api_key_configured"] is False)

    # H — models endpoint.
    with patch.object(
        ai_provider,
        "models_result",
        return_value={
            "ok": True,
            "models": ["model-a", "model-b"],
            "error_code": None,
            "error": None,
            "status_code": None,
        },
    ):
        response = client2.get("/api/settings/ai/models")
    check("H: models 200", response.status_code == 200, response.text)
    check("H: models list", response.json()["models"] == ["model-a", "model-b"])
    with patch.object(
        ai_provider,
        "models_result",
        return_value={
            "ok": False,
            "models": [],
            "error_code": "unsupported_models",
            "error": "Endpoint /models не поддерживается",
            "status_code": 404,
        },
    ):
        response = client2.get("/api/settings/ai/models")
    check("H: unsupported models", response.json()["ok"] is False)
    check(
        "H: unsupported code",
        response.json()["error_code"] == "unsupported_models",
    )

    # I — check endpoint.
    with patch.object(
        ai_provider,
        "check_connection",
        return_value={
            "ok": True,
            "method": "models",
            "models": ["model-a"],
            "model": "llama-3.1",
            "error_code": None,
            "error": None,
            "status_code": None,
        },
    ):
        response = client2.post("/api/settings/ai/check")
    check("I: check 200", response.status_code == 200, response.text)
    check("I: check ok", response.json()["ok"] is True)
    check("I: check method", response.json()["method"] == "models")
    with patch.object(
        ai_provider,
        "check_connection",
        return_value={
            "ok": False,
            "error_code": "auth_error",
            "error": "Авторизация не пройдена",
            "status_code": 401,
        },
    ):
        response = client2.post("/api/settings/ai/check")
    check("I: auth error", response.json()["ok"] is False)
    check("I: auth code", response.json()["error_code"] == "auth_error")

    # J — key never appears in API responses.
    client2.put("/api/settings/ai", json=payload(api_key=TOKEN))
    for path in ("/api/settings/ai", "/api/settings/ai/models"):
        response = client2.get(path)
        check(f"J: no key in {path}", TOKEN not in response.text)
    response = client2.post("/api/settings/ai/check")
    check("J: no key in check", TOKEN not in response.text)

    # K — cleanup preserves AI settings and the encrypted key.
    result = maintenance.cleanup_database(
        DB_PATH,
        backups_dir=BACKUPS_DIR,
        lock_path=DB_PATH.with_suffix(".lock"),
    )
    check("K: cleanup ok", result["integrity_check"] == "ok", str(result))
    conn = avito_db.connect(DB_PATH)
    settings = avito_db.get_ai_settings(conn)
    check("K: provider preserved", settings["provider_name"] == "Local AI")
    check("K: model preserved", settings["model"] == "llama-3.1")
    check("K: key preserved", settings["api_key_configured"] is True)
    check("K: key decrypts", avito_db.get_ai_api_key(conn) == TOKEN)
    check(
        "K: ai_secrets preserved",
        conn.execute("SELECT COUNT(*) FROM ai_secrets").fetchone()[0] == 1,
    )
    conn.close()

    # L — UI wiring and no secret in static files.
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    check("L: AI panel", 'id="ai-settings"' in html)
    check("L: provider field", 'id="ai-provider-name"' in html)
    check("L: base URL field", 'id="ai-base-url"' in html)
    check("L: API key field", 'id="ai-api-key"' in html)
    check("L: model field", 'id="ai-model"' in html)
    check("L: temperature field", 'id="ai-temperature"' in html)
    check("L: max tokens field", 'id="ai-max-tokens"' in html)
    check("L: timeout field", 'id="ai-timeout"' in html)
    check("L: check button", 'id="ai-check"' in html)
    check("L: models button", 'id="ai-models"' in html)
    check("L: clear key button", 'id="ai-clear-key"' in html)
    check("L: loadAI helper", "async function loadAI" in js)
    check("L: saveAI helper", "async function saveAISettings" in js)
    check("L: checkAI helper", "async function checkAI" in js)
    check("L: models helper", "async function loadAIModels" in js)
    check("L: clear key helper", "async function clearAIKey" in js)
    check("L: no key in HTML", TOKEN not in html)
    check("L: no key in JS", TOKEN not in js)

    remove_db(DB_PATH)
    shutil.rmtree(BACKUPS_DIR, ignore_errors=True)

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
