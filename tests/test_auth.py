# -*- coding: utf-8 -*-
"""Tests for login authorization (AUTH-1).

Standalone script (not pytest), like the rest of the project's tests.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from starlette.routing import Route  # noqa: E402

import auth  # noqa: E402
import avito_db  # noqa: E402
import backup_service  # noqa: E402
import secret_store  # noqa: E402
import web_app  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "новый длинный пароль 42"


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details if not condition else "")


def make_client(db: Path) -> TestClient:
    app = web_app.create_app(db)
    client = TestClient(app, follow_redirects=False)
    client.__enter__()
    return client


def csrf(client: TestClient) -> str:
    return client.cookies.get(auth.CSRF_COOKIE) or ""


def setup_password(client: TestClient, password: str = PASSWORD) -> None:
    client.get("/setup")
    client.post(
        "/api/auth/setup",
        json={"password": password, "confirm": password},
        headers={auth.CSRF_HEADER: csrf(client)},
    )


def login(client: TestClient, password: str) -> object:
    client.get("/login")
    return client.post(
        "/api/auth/login",
        json={"password": password},
        headers={auth.CSRF_HEADER: csrf(client)},
    )


def clear_attempts(db: Path) -> None:
    """Rate limiting is per database, so tests must not inherit each other."""
    conn = avito_db.connect(db)
    try:
        with conn:
            conn.execute("DELETE FROM auth_attempts")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# A — no password yet
# ----------------------------------------------------------------------
def test_a_no_password(db: Path) -> None:
    client = make_client(db)
    try:
        response = client.get("/")
        check("A: page redirects to setup", response.status_code == 302)
        check("A: setup location", response.headers.get("location") == "/setup")
        response = client.get("/api/searches")
        check("A: api forbidden", response.status_code == 403)
        check(
            "A: api reason",
            response.json().get("detail") == "password_not_set",
            str(response.json()),
        )
        response = client.get("/health")
        check("A: health public", response.status_code == 200)
        check("A: health payload", response.json() == {"status": "ok"})
        response = client.get("/static/css/style.css")
        check("A: static public", response.status_code == 200)
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# B — first-time setup
# ----------------------------------------------------------------------
def test_b_setup(db: Path) -> None:
    client = make_client(db)
    try:
        client.get("/setup")
        response = client.post(
            "/api/auth/setup",
            json={"password": PASSWORD, "confirm": PASSWORD},
        )
        check("B: setup needs csrf", response.status_code == 403)

        response = client.post(
            "/api/auth/setup",
            json={"password": PASSWORD, "confirm": "other"},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("B: mismatch rejected", response.status_code == 422)

        response = client.post(
            "/api/auth/setup",
            json={"password": "short", "confirm": "short"},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("B: short password rejected", response.status_code == 422)

        response = client.post(
            "/api/auth/setup",
            json={"password": PASSWORD, "confirm": PASSWORD},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("B: setup ok", response.status_code == 200, str(response.text))
        check("B: session cookie", bool(client.cookies.get(auth.SESSION_COOKIE)))
        check("B: csrf cookie", bool(client.cookies.get(auth.CSRF_COOKIE)))

        response = client.get("/")
        check("B: app opens after setup", response.status_code == 200)

        response = client.get("/setup")
        check("B: setup closed", response.status_code == 302)
        check("B: setup redirects to login", response.headers.get("location") == "/login")

        response = client.post(
            "/api/auth/setup",
            json={"password": "another password", "confirm": "another password"},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("B: second setup rejected", response.status_code == 409)
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# C — login, cookies, logout
# ----------------------------------------------------------------------
def test_c_login_logout(db: Path) -> None:
    client = make_client(db)
    try:
        response = login(client, "wrong password")
        check("C: wrong password", response.status_code == 401)

        response = login(client, PASSWORD)
        check("C: login ok", response.status_code == 200, str(response.text))
        cookie_header = response.headers.get("set-cookie", "")
        check("C: httponly", "HttpOnly" in cookie_header, cookie_header)
        check("C: samesite", "samesite=lax" in cookie_header.lower(), cookie_header)

        response = client.get("/api/searches")
        check("C: api after login", response.status_code == 200)

        response = client.post(
            "/api/auth/logout", headers={auth.CSRF_HEADER: csrf(client)}
        )
        check("C: logout ok", response.status_code == 200)
        response = client.get("/api/searches")
        check("C: api after logout", response.status_code == 401)
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# D — CSRF on authenticated routes
# ----------------------------------------------------------------------
def test_d_csrf(db: Path) -> None:
    client = make_client(db)
    try:
        login(client, PASSWORD)
        response = client.post("/api/auth/logout")
        check("D: post without csrf", response.status_code == 403)
        check("D: csrf reason", response.json().get("detail") == "csrf_failed")
        response = client.post(
            "/api/auth/logout",
            headers={auth.CSRF_HEADER: "wrong-token"},
        )
        check("D: wrong csrf", response.status_code == 403)
        response = client.get("/api/searches")
        check("D: get needs no csrf", response.status_code == 200)
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# E — change password and logout-all
# ----------------------------------------------------------------------
def test_e_change_password(db: Path) -> None:
    client = make_client(db)
    other = make_client(db)
    try:
        login(client, PASSWORD)
        login(other, PASSWORD)
        check("E: second session works", other.get("/api/searches").status_code == 200)

        response = client.post(
            "/api/auth/change-password",
            json={"current_password": "wrong", "new_password": NEW_PASSWORD},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("E: wrong current rejected", response.status_code == 422)

        response = client.post(
            "/api/auth/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers={auth.CSRF_HEADER: csrf(client)},
        )
        check("E: change ok", response.status_code == 200, str(response.text))
        check("E: current session kept", client.get("/api/searches").status_code == 200)
        check("E: other session revoked", other.get("/api/searches").status_code == 401)

        response = login(client, PASSWORD)
        check("E: old password rejected", response.status_code == 401)
        response = login(client, NEW_PASSWORD)
        check("E: new password accepted", response.status_code == 200)

        response = client.post(
            "/api/auth/logout-all", headers={auth.CSRF_HEADER: csrf(client)}
        )
        check("E: logout-all ok", response.status_code == 200)
        check("E: session revoked", client.get("/api/searches").status_code == 401)
    finally:
        client.__exit__(None, None, None)
        other.__exit__(None, None, None)


# ----------------------------------------------------------------------
# F — rate limiting
# ----------------------------------------------------------------------
def test_f_rate_limit(db: Path) -> None:
    clear_attempts(db)
    client = make_client(db)
    try:
        statuses = []
        for _ in range(6):
            statuses.append(login(client, "wrong password").status_code)
        check("F: first five rejected", statuses[:5] == [401] * 5, str(statuses))
        check("F: sixth throttled", statuses[5] == 429, str(statuses))
        response = login(client, PASSWORD)
        check("F: correct password also throttled", response.status_code == 429)
        check(
            "F: retry-after header",
            response.headers.get("retry-after") is not None,
        )
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# G — every route is protected
# ----------------------------------------------------------------------
def test_g_all_routes(db: Path) -> None:
    client = make_client(db)
    try:
        app = client.app
        public = set(auth.PUBLIC_PATHS) | set(auth.PUBLIC_API)
        checked = 0
        failures: list[str] = []
        for route in app.routes:
            if not isinstance(route, Route):
                continue
            path = route.path
            if path in public or path.startswith("/static/"):
                continue
            if "{" in path:
                path = path.split("{")[0] + "1"
            methods = getattr(route, "methods", set()) or set()
            method = "GET" if "GET" in methods else sorted(methods)[0]
            response = client.request(method, path)
            checked += 1
            expected = 401 if path.startswith("/api/") else 302
            if response.status_code != expected:
                failures.append(f"{method} {path} -> {response.status_code}")
        check("G: routes checked", checked >= 80, str(checked))
        check("G: all protected", not failures, "; ".join(failures[:5]))
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# H — session expiry and sliding renewal
# ----------------------------------------------------------------------
def test_h_session_lifetime(db: Path) -> None:
    clear_attempts(db)
    client = make_client(db)
    try:
        login(client, NEW_PASSWORD)
        token = client.cookies.get(auth.SESSION_COOKIE)
        check("H: session cookie present", bool(token))
        if not token:
            return
        token_hash = auth._token_hash(token)
        conn = avito_db.connect(db)
        try:
            row = avito_db.get_auth_session(conn, token_hash)
            check("H: session stored", row is not None)
            check(
                "H: token not stored in clear",
                token not in json.dumps(dict(row)),
            )
            with conn:
                conn.execute(
                    "UPDATE auth_sessions SET expires_at = ? WHERE id = ?",
                    ("2000-01-01T00:00:00+00:00", row["id"]),
                )
        finally:
            conn.close()
        check("H: expired session rejected", client.get("/api/searches").status_code == 401)

        response = login(client, NEW_PASSWORD)
        check("H: re-login ok", response.status_code == 200, str(response.status_code))
        token = client.cookies.get(auth.SESSION_COOKIE)
        if not token:
            return
        token_hash = auth._token_hash(token)
        conn = avito_db.connect(db)
        try:
            row = avito_db.get_auth_session(conn, token_hash)
            old_seen = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(
                timespec="seconds"
            )
            old_expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(
                timespec="seconds"
            )
            with conn:
                conn.execute(
                    "UPDATE auth_sessions SET last_seen_at = ?, expires_at = ? "
                    "WHERE id = ?",
                    (old_seen, old_expires, row["id"]),
                )
        finally:
            conn.close()
        client.get("/api/searches")
        conn = avito_db.connect(db)
        try:
            row = avito_db.get_auth_session(conn, token_hash)
            renewed = auth._parse(row["expires_at"])
            check(
                "H: sliding renewal",
                renewed > datetime.now(timezone.utc) + timedelta(days=6),
                row["expires_at"],
            )
        finally:
            conn.close()
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# I — password rules and storage
# ----------------------------------------------------------------------
def test_i_password_rules(db: Path) -> None:
    conn = avito_db.connect(db)
    try:
        check("I: 8 chars accepted", bool(auth.validate_password("12345678")))
        try:
            auth.validate_password("1234567")
            check("I: 7 chars rejected", False)
        except ValueError:
            check("I: 7 chars rejected", True)
        long_pass = "длинная парольная фраза без цифр и символов"
        check("I: passphrase accepted", bool(auth.validate_password(long_pass)))
        phc = secret_store.get_auth_hash(conn)
        check("I: hash stored", bool(phc))
        check("I: argon2id", str(phc).startswith("$argon2id$"), str(phc)[:20])
        check("I: plaintext absent", NEW_PASSWORD not in str(phc))
        check("I: verify ok", auth.verify_password(phc, NEW_PASSWORD))
        check("I: verify wrong", not auth.verify_password(phc, "nope"))
    finally:
        conn.close()


# ----------------------------------------------------------------------
# J — encryption key is independent from the login password
# ----------------------------------------------------------------------
def test_j_key_independence(db: Path) -> None:
    conn = avito_db.connect(db)
    try:
        before = secret_store.get_password(conn)
        auth.set_password(conn, "another login password")
        after = secret_store.get_password(conn)
        check("J: app password unchanged", before == after)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# K — the password travels through an export/import
# ----------------------------------------------------------------------
def test_k_backup_transfer(work: Path) -> None:
    source_db = work / "source.db"
    client = make_client(source_db)
    try:
        setup_password(client, PASSWORD)
        login(client, PASSWORD)
        check("K: session before export", client.get("/api/searches").status_code == 200)
    finally:
        client.__exit__(None, None, None)

    archive = backup_service.export_backup(
        source_db, work / "backups", "archive-pass"
    )
    check("K: archive created", archive.exists())

    target_db = work / "target.db"
    backup_service.import_backup(
        archive, "archive-pass", target_db, work / "backups_target"
    )
    conn = avito_db.connect(target_db)
    try:
        check("K: password restored", auth.password_is_set(conn))
        phc = secret_store.get_auth_hash(conn)
        check("K: same password verifies", auth.verify_password(phc, PASSWORD))
        sessions = conn.execute(
            "SELECT COUNT(*) FROM auth_sessions"
        ).fetchone()[0]
        check("K: sessions not transferred", int(sessions) == 0, str(sessions))
    finally:
        conn.close()

    target_client = make_client(target_db)
    try:
        response = login(target_client, PASSWORD)
        check("K: login on target", response.status_code == 200, str(response.status_code))
        check(
            "K: target app opens",
            target_client.get("/api/searches").status_code == 200,
        )
    finally:
        target_client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# L — an archive without authorization falls back to first-time setup
# ----------------------------------------------------------------------
def test_l_old_archive(work: Path) -> None:
    old_db = work / "old.db"
    conn = avito_db.connect(old_db)
    try:
        avito_db.init_db(conn)
    finally:
        conn.close()
    archive = backup_service.export_backup(
        old_db, work / "backups_old", "archive-pass"
    )

    target_db = work / "old_target.db"
    conn = avito_db.connect(target_db)
    try:
        avito_db.init_db(conn)
        auth.set_password(conn, PASSWORD)
    finally:
        conn.close()

    backup_service.import_backup(
        archive, "archive-pass", target_db, work / "backups_old_target"
    )
    conn = avito_db.connect(target_db)
    try:
        check("L: old archive clears password", not auth.password_is_set(conn))
    finally:
        conn.close()

    client = make_client(target_db)
    try:
        response = client.get("/")
        check("L: setup required", response.status_code == 302)
        check("L: setup location", response.headers.get("location") == "/setup")
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------------------
# M — a failed import keeps the current password
# ----------------------------------------------------------------------
def test_m_failed_import(work: Path) -> None:
    db = work / "fail.db"
    conn = avito_db.connect(db)
    try:
        avito_db.init_db(conn)
        auth.set_password(conn, PASSWORD)
    finally:
        conn.close()

    bad = work / "bad.zip"
    bad.write_bytes(b"not a zip archive")
    rejected = False
    try:
        backup_service.import_backup(bad, None, db, work / "backups_fail")
    except Exception:
        rejected = True
    check("M: bad archive rejected", rejected)

    conn = avito_db.connect(db)
    try:
        check("M: password preserved", auth.password_is_set(conn))
        check(
            "M: password still verifies",
            auth.verify_password(secret_store.get_auth_hash(conn), PASSWORD),
        )
    finally:
        conn.close()


# ----------------------------------------------------------------------
# N — the Stealth endpoint reads the newest Super-Debug file
# ----------------------------------------------------------------------
def test_n_stealth_endpoint(work: Path) -> None:
    db = work / "stealth.db"
    client = make_client(db)
    try:
        setup_password(client, PASSWORD)
        login(client, PASSWORD)

        response = client.get("/api/stealth/latest")
        check("N: no diagnostics", response.status_code == 200)
        check("N: not available", response.json().get("available") is False)

        diagnostics = work / "results" / "diagnostics"
        diagnostics.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": "run-1",
            "stealth": {
                "profile": {"id": "avito-hunter-static", "version": "1.0.0"},
                "components": [{"name": "navigator_webdriver", "enabled": True}],
            },
            "stealth_verification": {"status": "verified", "checks": []},
            "environment": {"os": "Windows"},
        }
        (diagnostics / "super_debug_run-1.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        response = client.get("/api/stealth/latest")
        body = response.json()
        check("N: available", body.get("available") is True)
        check("N: run id", body.get("run_id") == "run-1")
        check(
            "N: profile id",
            body["stealth"]["profile"]["id"] == "avito-hunter-static",
        )
        check("N: mtime present", bool(body.get("mtime")))

        old = diagnostics / "super_debug_old.json"
        old.write_text(json.dumps({"run_id": "old"}), encoding="utf-8")
        os.utime(old, None)
        response = client.get("/api/stealth/latest")
        check(
            "N: missing stealth is not success",
            response.json().get("available") is False,
        )
    finally:
        client.__exit__(None, None, None)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="auth_test_"))
    try:
        db = work / "auth.db"
        test_a_no_password(db)
        test_b_setup(db)
        test_c_login_logout(db)
        test_d_csrf(db)
        test_e_change_password(db)
        test_f_rate_limit(db)
        test_g_all_routes(db)
        test_h_session_lifetime(db)
        test_i_password_rules(db)
        test_j_key_independence(db)
        test_k_backup_transfer(work)
        test_l_old_archive(work)
        test_m_failed_import(work)
        test_n_stealth_endpoint(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    failed = [item for item in RESULTS if not item[1]]
    print(f"\nИТОГО: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name, _ok, details in failed:
            print(f"  - {name} {details}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


