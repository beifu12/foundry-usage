#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_PATH="${1:-}"

if [[ -z "$CONFIG_PATH" ]]; then
  echo "Usage: ./run-audit.sh <config.json> [additional options]" >&2
  exit 2
fi

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "Configuration file not found: $CONFIG_PATH" >&2
  exit 2
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="$SCRIPT_DIR/.venv"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "python3 is required. Install Python 3.10 or later." >&2
  exit 2
fi

if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
  echo "Python 3.10 or later is required." >&2
  exit 2
fi

if [[ -x "$VENV_DIR/bin/python" ]] && \
   ! "$VENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
  echo "The existing .venv is incomplete. Delete $VENV_DIR, install python3-venv, and run again." >&2
  exit 2
fi

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  if ! "$PYTHON_BIN" -c "import ensurepip" >/dev/null 2>&1; then
    echo "Python venv support is missing. Install it first:" >&2
    echo "  sudo apt-get update && sudo apt-get install -y python3-venv" >&2
    exit 2
  fi
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/python" -m pip install \
  --disable-pip-version-check \
  --quiet \
  --requirement "$SCRIPT_DIR/requirements.txt"

shift
exec "$VENV_DIR/bin/python" \
  "$SCRIPT_DIR/azure_foundry_metrics_audit.py" \
  --config "$CONFIG_PATH" \
  "$@"
