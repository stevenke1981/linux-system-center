#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"

if [[ -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
elif [[ -x "${PROJECT_ROOT}/.venv/Scripts/python.exe" ]]; then
  PYTHON_BIN="${PROJECT_ROOT}/.venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python)"
else
  echo "Python interpreter not found. Create .venv or install Python 3.11+ first." >&2
  exit 1
fi

export PYTHONPATH="${PROJECT_ROOT}/backend"
export PROVIDER_MODE="mock"
export CONTROL_MODE="mock"
export TERMINAL_MODE="mock"
export FILE_MANAGER_MODE="mock"
export API_TOKEN="${API_TOKEN:-dev-token-123}"
export ALLOWED_ORIGINS="${ALLOWED_ORIGINS:-http://localhost:${PORT},http://127.0.0.1:${PORT}}"

echo "============================================================"
echo " Web Linux System Center v2.0 - Local Mock Preview"
echo "============================================================"
echo " Python : ${PYTHON_BIN}"
echo " URL    : http://${HOST}:${PORT}"
echo " Modes  : PROVIDER=mock CONTROL=mock TERMINAL=mock FILE_MANAGER=mock"
echo " Token  : ${API_TOKEN}"
echo " Origins: ${ALLOWED_ORIGINS}"
echo "============================================================"

exec "${PYTHON_BIN}" -m uvicorn app.main:app --host "${HOST}" --port "${PORT}" "$@"
