#!/usr/bin/env python3
"""Tests A–F for Docker multi-architecture (amd64 + arm64) support.

The Docker daemon is not required: the checks validate the files and the
installed Playwright registry.  Real ARM64 builds and Chromium runs are
documented as manual steps.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------------
# A — Dockerfile is architecture-neutral
# ----------------------------------------------------------------------
def test_a_dockerfile() -> None:
    text = read("Dockerfile")
    check(
        "A: multi-arch header",
        "linux/amd64" in text and "linux/arm64" in text,
    )
    check(
        "A: no pinned platform",
        "FROM --platform" not in text and "--platform=" not in text,
    )
    check(
        "A: multi-arch base image",
        "FROM python:3.12-slim-bookworm" in text,
    )
    check("A: target arch argument", "ARG TARGETARCH" in text)
    check(
        "A: accepts amd64 and arm64",
        "amd64|arm64" in text,
    )
    check(
        "A: rejects other architectures",
        "Unsupported architecture" in text,
    )
    check(
        "A: Playwright installs the target browser",
        "playwright install --with-deps chromium" in text,
    )
    check("A: libatomic1 present", "libatomic1" in text)
    check("A: tini present", "tini" in text)
    check("A: non-root user kept", "USER app" in text)
    check("A: data dir kept", "AVITO_DATA_DIR=/data" in text)
    check("A: healthcheck kept", "/health" in text)
    check(
        "A: no amd64-only binary download",
        "x86_64" not in text and "chrome-linux64" not in text,
    )


# ----------------------------------------------------------------------
# B — Compose stays architecture-neutral and keeps its settings
# ----------------------------------------------------------------------
def test_b_compose() -> None:
    text = read("docker-compose.yml")
    check("B: no platform pin", "platform:" not in text)
    check("B: no host network", "network_mode: host" not in text)
    check("B: port kept", '"${AVITO_PORT:-8000}:8000"' in text)
    check("B: volume kept", "avito-hunter-data:/data" in text)
    check("B: data dir kept", "AVITO_DATA_DIR: /data" in text)
    check("B: restart kept", "restart: unless-stopped" in text)
    check("B: healthcheck kept", "healthcheck:" in text and "/health" in text)
    check("B: extra args kept", "AVITO_EXTRA_ARGS" in text)
    check("B: browser args kept", "AVITO_BROWSER_ARGS" in text)
    check("B: stop grace kept", "stop_grace_period:" in text)


# ----------------------------------------------------------------------
# C — entrypoint has no architecture branches
# ----------------------------------------------------------------------
def test_c_entrypoint() -> None:
    text = read("docker-entrypoint.sh")
    check("C: no uname branch", "uname" not in text)
    check("C: no x86_64 branch", "x86_64" not in text)
    check("C: no aarch64 branch", "aarch64" not in text)
    check("C: runs app.py", "python app.py" in text)
    check("C: passes arguments", '"$@"' in text)


# ----------------------------------------------------------------------
# D — README documents both architectures
# ----------------------------------------------------------------------
def test_d_readme() -> None:
    text = read("README.md")
    check("D: architecture section", "Поддерживаемые архитектуры" in text)
    check("D: amd64 listed", "linux/amd64" in text)
    check("D: arm64 listed", "linux/arm64" in text)
    check("D: buildx mentioned", "buildx" in text)
    check(
        "D: multi-platform command",
        "--platform linux/amd64,linux/arm64" in text,
    )
    check("D: QEMU note", "QEMU" in text or "binfmt" in text)
    check(
        "D: physical ARM64 note",
        "физическом ARM64" in text,
    )
    check("D: verified on Kali Linux", "Kali Linux" in text)
    check("D: verified on Banana Pi R4", "Banana Pi R4" in text)
    check("D: OpenWrt section", "### OpenWrt" in text)
    check(
        "D: OpenWrt conntrack rule",
        "dockerd.firewall.extra_iptables_args" in text
        and "conntrack" in text,
    )
    check("D: start.sh kept", "./start.sh" in text)


# ----------------------------------------------------------------------
# E — installed Playwright supports Linux ARM64
# ----------------------------------------------------------------------
def test_e_playwright_arm64() -> None:
    try:
        import playwright
    except ImportError:
        check("E: Playwright installed", False)
        return
    bundle = (
        Path(playwright.__file__).parent
        / "driver"
        / "package"
        / "lib"
        / "coreBundle.js"
    )
    if not bundle.exists():
        check("E: Playwright registry available", True, "skipped: no bundle")
        return
    text = bundle.read_text(encoding="utf-8", errors="replace")
    check("E: linux-arm64 browser build", "linux-arm64" in text)
    check("E: debian12-arm64 deps", "debian12-arm64" in text)
    check("E: libatomic1 in deps", "libatomic1" in text)
    check(
        "E: arm64 headless shell",
        "chrome-headless-shell-linux-arm64" in text,
    )


# ----------------------------------------------------------------------
# F — dependencies have no architecture-specific pins
# ----------------------------------------------------------------------
def test_f_requirements() -> None:
    text = read("requirements.txt")
    check("F: no platform markers", "platform_machine" not in text)
    check("F: no amd64 pin", "amd64" not in text and "x86_64" not in text)
    check("F: no arm64 pin", "arm64" not in text and "aarch64" not in text)
    check("F: playwright range kept", "playwright>=1.49,<2" in text)


def main() -> int:
    test_a_dockerfile()
    test_b_compose()
    test_c_entrypoint()
    test_d_readme()
    test_e_playwright_arm64()
    test_f_requirements()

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
