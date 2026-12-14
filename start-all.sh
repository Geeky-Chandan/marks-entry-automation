#!/usr/bin/env bash
# Starts the mock portal, the backend API and the frontend dev server together.
# Usage:  ./start-all.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDS=()

cleanup() {
  echo ""
  echo "Stopping all services…"
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting mock examination portal on http://localhost:9000"
( cd "$ROOT/mock-portal" && python3 -m uvicorn app:app --port 9000 --host 127.0.0.1 ) &
PIDS+=($!)

sleep 2

echo "Starting backend API on http://localhost:8000"
# Open live-run streams (SSE) would otherwise hold a restart until they end.
( cd "$ROOT/backend" && python3 -m uvicorn app.main:app --port 8000 --host 127.0.0.1 \
    --timeout-graceful-shutdown 5 ) &
PIDS+=($!)

sleep 3

echo "Starting frontend on http://localhost:5173"
( cd "$ROOT/frontend" && npm run dev ) &
PIDS+=($!)

echo ""
echo "----------------------------------------------------------"
echo "  App     http://localhost:5173"
echo "  API     http://localhost:8000/docs"
echo "  Portal  http://localhost:9000   (examcell / portal123)"
echo ""
echo "  Sign in as faculty@demo.edu / faculty123"
echo ""
echo "  Chrome extension: chrome://extensions -> Load unpacked -> ./extension"
echo "  Press Ctrl+C to stop everything."
echo "----------------------------------------------------------"

wait
