#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment..."
  PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
  "${PYTHON_BIN}" -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi

PORT="${PORT:-8765}"
echo "Starting WebWuMa local server at http://127.0.0.1:${PORT}"

# Open browser after a short delay on macOS or Linux
if command -v open >/dev/null 2>&1; then
  (sleep 1.2 && open "http://127.0.0.1:${PORT}") &
elif command -v xdg-open >/dev/null 2>&1; then
  (sleep 1.2 && xdg-open "http://127.0.0.1:${PORT}") &
fi

exec .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port "${PORT}"
