#!/usr/bin/env bash
# Quick start for Avito Hunter on Linux and macOS.
#
# The script only runs the existing virtual environment: it never creates or
# modifies .venv, the database, settings or data directories.

set -u

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

PYTHON="$SCRIPT_DIR/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    cat >&2 <<'EOF'
Виртуальное окружение не найдено: .venv/bin/python

Создайте его и установите зависимости:
  python3 -m venv .venv
  source .venv/bin/activate
  python -m pip install -r requirements.txt
  python -m playwright install --with-deps chromium

Затем повторите запуск: ./start.sh
EOF
    exit 1
fi

exec "$PYTHON" app.py "$@"
