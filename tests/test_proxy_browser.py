#!/usr/bin/env python3
"""Integration test: Playwright receives the proxy and classifies its failure.

The proxy points to a closed local port, so no request reaches Avito.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import avito_db  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "proxy_browser.db"
        conn = avito_db.connect(db_path)
        avito_db.init_db(conn)
        avito_db.set_proxy_settings(
            conn,
            list_text="http://127.0.0.1:9",
            mode="manual",
            selected="http://127.0.0.1:9",
        )
        conn.close()
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "public_search_probe.py"),
                "https://example.com/",
                "--db-path",
                str(db_path),
                "--proxy-index",
                "0",
                "--timeout-ms",
                "15000",
                "--wait-ms",
                "1000",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        check(
            "A: proxy failure exit code 8",
            result.returncode == 8,
            f"{result.returncode} {result.stderr[-500:]}",
        )
        check(
            "A: proxy error reported",
            "прокси" in result.stderr.lower()
            or "proxy" in result.stderr.lower(),
            result.stderr[-500:],
        )
        conn = avito_db.connect(db_path)
        try:
            row = conn.execute(
                "SELECT errors FROM scan_history ORDER BY id DESC LIMIT 1"
            ).fetchone()
            errors = (row["errors"] if row else "") or ""
            check(
                "B: scan history mentions proxy",
                "proxy" in errors.lower(),
                errors,
            )
            check(
                "B: no credentials in scan history",
                "user:pass" not in errors,
                errors,
            )
        finally:
            conn.close()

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
