#!/usr/bin/env bash
# Launch_SHiFT_Finder.command — Double-click launcher for macOS & Linux
# Opens the modern local web GUI for SHiFT Code Finder inside a clean .venv
# (safe for PEP 668 / Python 3.12+ externally-managed environments).

set -e
cd "$(dirname "$0")"

echo "======================================================="
echo "  SHiFT Code Finder — Launching Local Web GUI"
echo "======================================================="

PYTHON_BIN=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    PYTHON_BIN="$cand"
    break
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo ""
  echo "Python 3.9+ is required. Download it from https://www.python.org/downloads/"
  read -r -p "Press Enter to close..."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "Creating local virtual environment (.venv)..."
  "$PYTHON_BIN" -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

python -c "import requests, bs4, lxml" 2>/dev/null || {
  echo "Installing dependencies (requests, beautifulsoup4, lxml)..."
  pip install -q --upgrade pip
  pip install -q requests beautifulsoup4 lxml
}

python shift_codes.py --gui "$@"
