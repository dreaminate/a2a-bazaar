#!/usr/bin/env bash
# Run market + playground together; Ctrl+C stops both.
set -uo pipefail

cd "$(dirname "$0")/.."

pids=()

cleanup() {
  for pid in "${pids[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[dev] market      -> http://127.0.0.1:${MARKET_PORT:-8000}  (docs at /docs)"
echo "[dev] playground  -> http://localhost:${PLAY_PORT:-5173}"
echo "[dev] Ctrl+C stops both. Override ports: make dev MARKET_PORT=8100 PLAY_PORT=5174"

(make dev-market) &
pids+=($!)
(make dev-playground) &
pids+=($!)

wait
