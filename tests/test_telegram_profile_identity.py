#!/usr/bin/env python3
"""Tests for Telegram profile bot identity resolution (TG-MULTI-4)."""

from __future__ import annotations

import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import telegram_notifier  # noqa: E402
import web_app  # noqa: E402

TESTS_DIR = Path(__file__).parent
DB_PATH = TESTS_DIR / "_test_telegram_profile_identity.db"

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
    shutil.rmtree(TESTS_DIR / "backups", ignore_errors=True)
    conn = avito_db.connect(DB_PATH)
    try:
        avito_db.init_db(conn)
    finally:
        conn.close()


class DummyTransport:
    def close(self) -> None:
        pass


def identity_result(
    bot_id: int = 111,
    username: str = "avito_hunterrr_bot",
    bot_name: str = "Avito Hunter",
) -> dict:
    return {
        "ok": True,
        "error_type": None,
        "error": None,
        "bot_id": bot_id,
        "bot_name": bot_name,
        "username": username,
        "route": "direct",
        "elapsed_ms": 1,
        "attempts": 1,
        "switched": False,
    }


@contextmanager
def identity_patches(result: dict):
    with patch.object(
        telegram_notifier,
        "build_transport",
        lambda conn, token=None, **kwargs: DummyTransport(),
    ), patch.object(
        telegram_notifier,
        "check_connection",
        lambda token, transport=None, **kwargs: result,
    ):
        yield


def main() -> int:
    fresh_db()
    client = TestClient(web_app.create_app(DB_PATH, auth_required=False))

    # A — create a profile and resolve its bot identity.
    with identity_patches(identity_result()):
        response = client.post(
            "/api/telegram/profiles",
            json={
                "name": "Основной",
                "chat_id": "111",
                "bot_token": "111:token",
                "enabled": True,
            },
        )
    check("A: create 201", response.status_code == 201, response.text)
    first = response.json()
    check(
        "A: identity stored",
        first["bot_id"] == 111
        and first["bot_username"] == "avito_hunterrr_bot"
        and first["bot_name"] == "Avito Hunter",
        str(first),
    )

    # B — the list and available endpoints expose the identity.
    profiles = client.get("/api/telegram/profiles").json()
    check(
        "B: list identity",
        profiles[0]["bot_username"] == "avito_hunterrr_bot",
        str(profiles),
    )
    available = client.get("/api/telegram/profiles/available").json()
    check(
        "B: available identity",
        available[0]["bot_username"] == "avito_hunterrr_bot",
        str(available),
    )

    # C — the same bot and the same chat are rejected.
    with identity_patches(identity_result()):
        response = client.post(
            "/api/telegram/profiles",
            json={
                "name": "Дубль",
                "chat_id": "111",
                "bot_token": "111:token",
                "enabled": True,
            },
        )
    check("C: duplicate 409", response.status_code == 409, response.text)

    # D — the same bot with another chat is allowed.
    with identity_patches(identity_result()):
        response = client.post(
            "/api/telegram/profiles",
            json={
                "name": "Второй получатель",
                "chat_id": "222",
                "bot_token": "111:token",
                "enabled": True,
            },
        )
    check("D: same bot other chat 201", response.status_code == 201, response.text)
    second = response.json()
    check(
        "D: same bot identity",
        second["bot_id"] == 111 and second["bot_username"] == "avito_hunterrr_bot",
        str(second),
    )

    # D2 — changing the chat to an existing recipient is rejected.
    with identity_patches(identity_result()):
        response = client.put(
            f"/api/telegram/profiles/{second['id']}",
            json={"chat_id": "111"},
        )
    check("D2: update conflict 409", response.status_code == 409, response.text)

    # E — an invalid token is rejected and does not create a profile.
    invalid = {
        "ok": False,
        "error_type": "token",
        "error": "Unauthorized",
        "bot_id": None,
        "bot_name": None,
        "username": None,
        "route": "direct",
        "elapsed_ms": 1,
        "attempts": 1,
        "switched": False,
    }
    with identity_patches(invalid):
        response = client.post(
            "/api/telegram/profiles",
            json={
                "name": "Плохой токен",
                "chat_id": "333",
                "bot_token": "333:bad",
                "enabled": True,
            },
        )
    check("E: invalid token 422", response.status_code == 422, response.text)
    check(
        "E: invalid token not saved",
        len(client.get("/api/telegram/profiles").json()) == 2,
    )

    # F — updating the token refreshes the identity.
    with identity_patches(
        identity_result(222, "second_bot", "Second Bot")
    ):
        response = client.put(
            f"/api/telegram/profiles/{second['id']}",
            json={"bot_token": "222:token"},
        )
    check("F: update 200", response.status_code == 200, response.text)
    updated = response.json()
    check(
        "F: identity refreshed",
        updated["bot_id"] == 222
        and updated["bot_username"] == "second_bot"
        and updated["bot_name"] == "Second Bot",
        str(updated),
    )

    # G — the check endpoint persists the identity.
    with identity_patches(
        identity_result(333, "checked_bot", "Checked Bot")
    ):
        response = client.post(
            f"/api/telegram/profiles/{first['id']}/check"
        )
    check("G: check 200", response.status_code == 200, response.text)
    checked = response.json()
    check(
        "G: check identity",
        checked["bot_id"] == 333
        and checked["username"] == "checked_bot"
        and checked["bot_name"] == "Checked Bot",
        str(checked),
    )
    profiles = client.get("/api/telegram/profiles").json()
    first_after = next(item for item in profiles if item["id"] == first["id"])
    check(
        "G: check identity persisted",
        first_after["bot_id"] == 333
        and first_after["bot_username"] == "checked_bot",
        str(first_after),
    )

    # H — a profile without a token is still allowed and has no identity.
    response = client.post(
        "/api/telegram/profiles",
        json={
            "name": "Без токена",
            "chat_id": "444",
            "enabled": True,
        },
    )
    check("H: no token 201", response.status_code == 201, response.text)
    no_token = response.json()
    check(
        "H: no token identity empty",
        no_token["bot_id"] is None
        and no_token["bot_username"] is None
        and no_token["bot_name"] is None,
        str(no_token),
    )

    # I — a failed check keeps the previously resolved identity.
    with identity_patches(invalid):
        response = client.post(
            f"/api/telegram/profiles/{first['id']}/check"
        )
    check("I: failed check 200", response.status_code == 200, response.text)
    check("I: failed check result", response.json()["ok"] is False, response.text)
    profiles = client.get("/api/telegram/profiles").json()
    first_after = next(item for item in profiles if item["id"] == first["id"])
    check(
        "I: identity kept after failure",
        first_after["bot_id"] == 333
        and first_after["bot_username"] == "checked_bot",
        str(first_after),
    )

    remove_db(DB_PATH)
    shutil.rmtree(TESTS_DIR / "backups", ignore_errors=True)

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
