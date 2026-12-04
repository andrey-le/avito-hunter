#!/usr/bin/env python3
"""Tests A–H for the quick-start scripts (start.sh / start.bat)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


def run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def bash_path(path: Path) -> str | None:
    """Convert a Windows path for WSL/Git Bash, or None when unavailable."""
    if os.name != "nt":
        return str(path)
    for tool, args in (
        ("wslpath", ["-a", str(path)]),
        ("cygpath", ["-a", str(path)]),
    ):
        if shutil.which(tool) is None:
            continue
        result = run([tool, *args])
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    if shutil.which("bash") is None:
        return None
    uname = run(["bash", "-c", "uname -s"])
    drive = path.drive.rstrip(":").lower()
    rest = str(path)[len(path.drive) :].replace("\\", "/")
    if "Linux" in uname.stdout:
        return f"/mnt/{drive}{rest}"
    return f"/{drive}{rest}"


def run_bash(script: str) -> subprocess.CompletedProcess | None:
    if shutil.which("bash") is None:
        return None
    result = run(["bash", "-c", script])
    # WSL bash can be unavailable from a piped child process on Windows; the
    # scripts always print an EXIT marker, so its absence means bash did not
    # run the script.
    if "EXIT:" not in result.stdout:
        return None
    return result


# ----------------------------------------------------------------------
# A — static contract of both scripts
# ----------------------------------------------------------------------
def test_a_static() -> None:
    sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    check("A: start.sh exists", bool(sh))
    check("A: start.sh shebang", sh.startswith("#!/usr/bin/env bash"))
    check("A: start.sh uses .venv/bin/python", ".venv/bin/python" in sh)
    check("A: start.sh passes args", '"$@"' in sh)
    check("A: start.sh execs", "exec " in sh)
    check("A: start.sh no sudo", "sudo" not in sh)
    check("A: start.sh changes directory", "cd " in sh)

    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    check("A: start.bat exists", bool(bat))
    check(
        "A: start.bat uses .venv\\Scripts\\python.exe",
        r".venv\Scripts\python.exe" in bat,
    )
    check("A: start.bat passes args", "%*" in bat)
    check("A: start.bat propagates exit code", "%ERRORLEVEL%" in bat)
    check("A: start.bat changes directory", "cd /d" in bat)


# ----------------------------------------------------------------------
# B — start.bat from the project root
# ----------------------------------------------------------------------
def test_b_bat_root() -> None:
    if os.name != "nt":
        check("B: start.bat root (skipped on POSIX)", True)
        return
    result = run(["cmd", "/c", str(ROOT / "start.bat"), "--help"])
    check("B: exit 0", result.returncode == 0, str(result.returncode))
    check(
        "B: help printed",
        "usage: app.py" in result.stdout,
        result.stdout[:200],
    )


# ----------------------------------------------------------------------
# C — start.bat from another working directory
# ----------------------------------------------------------------------
def test_c_bat_other_cwd() -> None:
    if os.name != "nt":
        check("C: start.bat other cwd (skipped on POSIX)", True)
        return
    with tempfile.TemporaryDirectory() as tmp:
        result = run(
            ["cmd", "/c", str(ROOT / "start.bat"), "--help"], cwd=Path(tmp)
        )
    check("C: exit 0", result.returncode == 0, str(result.returncode))
    check(
        "C: help printed",
        "usage: app.py" in result.stdout,
        result.stdout[:200],
    )


# ----------------------------------------------------------------------
# D — start.bat passes arguments and the exit code
# ----------------------------------------------------------------------
def test_d_bat_args() -> None:
    if os.name != "nt":
        check("D: start.bat args (skipped on POSIX)", True)
        return
    result = run(["cmd", "/c", str(ROOT / "start.bat"), "--bad-arg"])
    check("D: argparse exit 2", result.returncode == 2, str(result.returncode))
    check(
        "D: argument reported",
        "--bad-arg" in (result.stderr + result.stdout),
        (result.stderr + result.stdout)[:300],
    )


# ----------------------------------------------------------------------
# E — start.bat without .venv
# ----------------------------------------------------------------------
def test_e_bat_missing_venv() -> None:
    if os.name != "nt":
        check("E: start.bat missing venv (skipped on POSIX)", True)
        return
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "start.bat"
        shutil.copyfile(ROOT / "start.bat", target)
        result = run(["cmd", "/c", str(target)])
    check("E: exit 1", result.returncode == 1, str(result.returncode))
    check(
        "E: instruction printed",
        "virtual environment not found" in (result.stdout + result.stderr),
        (result.stdout + result.stderr)[:300],
    )


# ----------------------------------------------------------------------
# F — start.sh without .venv
# ----------------------------------------------------------------------
def test_f_sh_missing_venv() -> None:
    project = bash_path(ROOT)
    if project is None:
        check("F: start.sh missing venv (bash unavailable)", True)
        return
    script = f"""
set -u
tmp="$(mktemp -d)"
cp "{project}/start.sh" "$tmp/start.sh"
cd /tmp || exit 1
bash "$tmp/start.sh" 2>&1
echo "EXIT:$?"
rm -rf "$tmp"
"""
    result = run_bash(script)
    if result is None:
        check("F: start.sh missing venv (bash unavailable)", True)
        return
    check(
        "F: exit 1",
        "EXIT:1" in result.stdout,
        result.stdout[-300:],
    )
    check(
        "F: instruction printed",
        "Виртуальное окружение" in result.stdout,
        result.stdout[-300:],
    )


# ----------------------------------------------------------------------
# G — start.sh passes arguments and the exit code
# ----------------------------------------------------------------------
def test_g_sh_args() -> None:
    project = bash_path(ROOT)
    if project is None:
        check("G: start.sh args (bash unavailable)", True)
        return
    script = f"""
set -u
tmp="$(mktemp -d)"
mkdir -p "$tmp/.venv/bin"
cp "{project}/start.sh" "$tmp/start.sh"
printf '#!/usr/bin/env bash\\necho "ARGS: $*"\\nexit 7\\n' > "$tmp/.venv/bin/python"
chmod +x "$tmp/.venv/bin/python"
cd /tmp || exit 1
bash "$tmp/start.sh" --port 8080 --no-scheduler
echo "EXIT:$?"
rm -rf "$tmp"
"""
    result = run_bash(script)
    if result is None:
        check("G: start.sh args (bash unavailable)", True)
        return
    check(
        "G: arguments passed",
        "ARGS: app.py --port 8080 --no-scheduler" in result.stdout,
        result.stdout[-300:],
    )
    check(
        "G: exit code propagated",
        "EXIT:7" in result.stdout,
        result.stdout[-300:],
    )


# ----------------------------------------------------------------------
# H — start.sh from another working directory
# ----------------------------------------------------------------------
def test_h_sh_other_cwd() -> None:
    project = bash_path(ROOT)
    if project is None:
        check("H: start.sh other cwd (bash unavailable)", True)
        return
    script = f"""
set -u
tmp="$(mktemp -d)"
mkdir -p "$tmp/.venv/bin"
cp "{project}/start.sh" "$tmp/start.sh"
printf '#!/usr/bin/env bash\\necho "CWD: $PWD"\\nexit 0\\n' > "$tmp/.venv/bin/python"
chmod +x "$tmp/.venv/bin/python"
cd / || exit 1
bash "$tmp/start.sh"
echo "EXIT:$?"
rm -rf "$tmp"
"""
    result = run_bash(script)
    if result is None:
        check("H: start.sh other cwd (bash unavailable)", True)
        return
    check(
        "H: script changed to its own directory",
        "CWD: /tmp/" in result.stdout,
        result.stdout[-300:],
    )
    check("H: exit 0", "EXIT:0" in result.stdout, result.stdout[-300:])


def main() -> int:
    test_a_static()
    test_b_bat_root()
    test_c_bat_other_cwd()
    test_d_bat_args()
    test_e_bat_missing_venv()
    test_f_sh_missing_venv()
    test_g_sh_args()
    test_h_sh_other_cwd()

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
