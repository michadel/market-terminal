#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-4173}"
TIMEOUT_SEC="${TIMEOUT_SEC:-20}"
NO_BROWSER="${NO_BROWSER:-0}"
NO_MODELS="${NO_MODELS:-0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      PORT="$2"
      shift 2
      ;;
    --no-browser)
      NO_BROWSER=1
      shift
      ;;
    --no-models)
      NO_MODELS=1
      shift
      ;;
    *)
      echo "[start.sh] Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || command -v python || true)}"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "[start.sh] python3 not found in PATH." >&2
  exit 1
fi

SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    echo ""
    echo "[start.sh] Stopping server.py (PID $SERVER_PID)..."
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  for p in "$PORT" 8800 8002 8004 8006; do
    if command -v lsof >/dev/null 2>&1; then
      pids="$(lsof -tiTCP:"$p" -sTCP:LISTEN 2>/dev/null || true)"
      if [[ -n "$pids" ]]; then
        kill $pids 2>/dev/null || true
      fi
    fi
  done
}
trap cleanup EXIT INT TERM

export PYTHONUTF8=1
export PYTHONUNBUFFERED=1

cd "$ROOT_DIR"
SERVER_ARGS=(--port "$PORT")
if [[ "$NO_MODELS" == "1" ]]; then
  SERVER_ARGS+=(--no-models)
fi
"$PYTHON_BIN" "$ROOT_DIR/server.py" "${SERVER_ARGS[@]}" &
SERVER_PID=$!
echo "[start.sh] Starting server.py (PID $SERVER_PID) on port $PORT..."

ready=0
deadline=$(( $(date +%s) + TIMEOUT_SEC ))
while [[ $(date +%s) -lt $deadline ]]; do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "[start.sh] server.py exited unexpectedly." >&2
    exit 1
  fi
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.25
done

if [[ "$ready" -ne 1 ]]; then
  echo "[start.sh] server.py failed health check within ${TIMEOUT_SEC}s." >&2
  exit 1
fi

URL="http://localhost:${PORT}"
echo "[start.sh] Market Terminal ready: $URL"

if [[ "$NO_BROWSER" != "1" ]]; then
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi

if [[ "$NO_MODELS" != "1" ]]; then
  if [[ -n "${FORECAST_ENGINE_ROOT:-}" ]]; then
    FORECAST_ROOT="$FORECAST_ENGINE_ROOT"
  elif [[ -n "${PRICE_PREDICTION_ROOT:-}" ]]; then
    FORECAST_ROOT="$PRICE_PREDICTION_ROOT"
  elif [[ -x "$ROOT_DIR/forecast_engine/.venv-gateway/bin/python" ]]; then
    FORECAST_ROOT="$ROOT_DIR/forecast_engine"
  else
    FORECAST_ROOT="$(dirname "$ROOT_DIR")/price_prediction"
  fi
  if [[ -x "$FORECAST_ROOT/.venv-gateway/bin/python" ]]; then
    curl -fsS -X POST "http://127.0.0.1:${PORT}/api/qg/start" >/dev/null 2>&1 && \
      echo "[start.sh] QuantGlass 4-model warmup triggered." || true
  fi
fi

echo "[start.sh] Press Ctrl+C to stop Market Terminal."
wait "$SERVER_PID"
