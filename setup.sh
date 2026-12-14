#!/usr/bin/env bash
# One-time setup: installs Python and Node dependencies and the Chromium browser.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "==> Backend dependencies"
pip install -r "$ROOT/backend/requirements.txt"

echo "==> Mock portal dependencies"
pip install -r "$ROOT/mock-portal/requirements.txt"

echo "==> Chromium for Playwright"
python3 -m playwright install chromium

echo "==> Frontend dependencies"
( cd "$ROOT/frontend" && npm install )

echo "==> Demo sample data"
python3 "$ROOT/docs/sample-data/generate_samples.py"

echo ""
echo "Setup complete. Run ./start-all.sh to launch everything."
echo "Optional: load ./extension in chrome://extensions (Developer mode -> Load unpacked)."
