#!/usr/bin/env python3
"""API tests for NET-1 proxy settings and checks."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "proxy_api.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        avito_db.set_display_timezone(conn, "Asia/Yekaterinburg")
        conn.close()
        client = TestClient(web_app.create_app(db_path, start_scheduler=False, auth_required=False))

        response = client.get("/api/settings/proxy")
        check("A: defaults", response.status_code == 200, response.text[:200])
        data = response.json()
        check(
            "A: direct default",
            data["mode"] == "direct" and data["list_text"] == "",
            str(data),
        )

        text = (
            "socks5://192.168.1.10:1080\n"
            "http://user:pass@proxy.example.com:8080\n"
            "http://bad\n"
        )
        response = client.put(
            "/api/settings/proxy",
            json={
                "list_text": text,
                "mode": "manual",
                "selected": "http://user:pass@proxy.example.com:8080",
            },
        )
        check("B: save manual", response.status_code == 200, response.text[:200])
        response = client.get("/api/settings/proxy")
        data = response.json()
        check(
            "B: selected index",
            data["selected_index"] == 1,
            str(data["selected_index"]),
        )
        check(
            "B: entries parsed",
            len(data["entries"]) == 3
            and data["entries"][2]["valid"] is False,
            str(data["entries"]),
        )

        response = client.put(
            "/api/settings/proxy",
            json={
                "list_text": text,
                "mode": "manual",
                "selected": "http://removed:9",
            },
        )
        check(
            "C: missing selected rejected",
            response.status_code == 422,
            response.text[:200],
        )
        response = client.put(
            "/api/settings/proxy",
            json={"list_text": text, "mode": "unknown"},
        )
        check(
            "C: unknown mode rejected",
            response.status_code == 422,
            response.text[:200],
        )

        response = client.post(
            "/api/settings/proxy/parse", json={"list_text": text}
        )
        check("D: parse", response.status_code == 200, response.text[:200])
        check(
            "D: parse entries",
            len(response.json()["entries"]) == 3,
            response.text[:200],
        )

        response = client.post(
            "/api/settings/proxy/check",
            json={"list_text": "http://127.0.0.1:9", "timeout": 3},
        )
        check("E: check", response.status_code == 200, response.text[:200])
        result = response.json()["results"][0]
        check(
            "E: connection error",
            result["status"] == "connection_error",
            str(result),
        )
        check(
            "E: no credentials in display",
            "user:pass" not in result["display"],
            str(result),
        )

        response = client.post(
            "/api/settings/proxy/check-one",
            json={"list_text": "http://127.0.0.1:9", "index": 0, "timeout": 3},
        )
        check("F: check one", response.status_code == 200, response.text[:200])
        check(
            "F: check one status",
            response.json()["status"] == "connection_error",
            response.text[:200],
        )

        conn = avito_db.connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO proxy_events(
                    created_at, search_id, search_name, proxy, result,
                    error, switched, next_proxy, final_result
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2026-12-04T12:00:00+00:00",
                    1,
                    "API test",
                    "http://proxy.example.com:8080",
                    "error",
                    "HTTP 429",
                    1,
                    "http://next:8080",
                    "switched",
                ),
            )
            conn.commit()
        finally:
            conn.close()
        response = client.get("/api/settings/proxy/events")
        check("G: events", response.status_code == 200, response.text[:200])
        items = response.json()["items"]
        check(
            "G: event without credentials",
            len(items) == 1
            and "user:pass" not in (items[0]["proxy"] or ""),
            str(items),
        )
        check(
            "G: event localized",
            items[0]["created_at"] == "2026-12-04T17:00:00+05:00",
            str(items[0]["created_at"]),
        )
        response = client.get("/api/settings/proxy")
        check(
            "G: settings events localized",
            response.json()["events"][0]["created_at"]
            == "2026-12-04T17:00:00+05:00",
            response.text[:300],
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
