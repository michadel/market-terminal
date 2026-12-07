#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${FORECAST_ENGINE_ROOT:-}" ]]; then
  FORECAST_ROOT="$FORECAST_ENGINE_ROOT"
elif [[ -n "${PRICE_PREDICTION_ROOT:-}" ]]; then
  FORECAST_ROOT="$PRICE_PREDICTION_ROOT"
elif [[ -x "$ROOT_DIR/forecast_engine/.venv-gateway/bin/python" ]]; then
  FORECAST_ROOT="$ROOT_DIR/forecast_engine"
elif [[ -x "$(dirname "$ROOT_DIR")/price_prediction/.venv-gateway/bin/python" ]]; then
  FORECAST_ROOT="$(dirname "$ROOT_DIR")/price_prediction"
elif [[ -d "$ROOT_DIR/forecast_engine" ]]; then
  FORECAST_ROOT="$ROOT_DIR/forecast_engine"
else
  FORECAST_ROOT="$(dirname "$ROOT_DIR")/price_prediction"
fi
TIMEOUT_SEC="${TIMEOUT_SEC:-120}"

if [[ ! -d "$FORECAST_ROOT" ]]; then
  echo "[start_models.sh] Cannot find forecast_engine directory at: $FORECAST_ROOT" >&2
  exit 1
fi

SERVICES=(
  "trainable_worker|.venv-trainable|workers.trainable_worker.app:app|8002|/health"
  "kronos_worker|.venv-kronos|workers.kronos_worker.app:app|8004|/health"
  "4blora_worker|.venv-blora|workers.4blora_worker.app:app|8008|/health"
  "kit_worker|.venv-kit|workers.kit_worker.app:app|8010|/health"
  "autogluon_worker|.venv-autogluon|workers.autogluon_worker.app:app|8006|/health"
  "gateway|.venv-gateway|gateway.app:app|8800|/api/health"
)

for entry in "${SERVICES[@]}"; do
  IFS='|' read -r name venv _app _port _path <<< "$entry"
  py_bin="$FORECAST_ROOT/$venv/bin/python"
  if [[ ! -x "$py_bin" ]]; then
    echo "[start_models.sh] Missing interpreter $py_bin for $name. Run forecast_engine/scripts/setup_models.sh first." >&2
    exit 1
  fi
done

PIDS=()
cleanup() {
  if [[ ${#PIDS[@]} -gt 0 ]]; then
    echo ""
    echo "[start_models.sh] Stopping spawned QuantGlass services..."
    for pid in "${PIDS[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
      fi
    done
  fi
}
trap cleanup EXIT INT TERM

export QUANTGLASS_WORKER_MODE="live"
cd "$FORECAST_ROOT"

for entry in "${SERVICES[@]}"; do
  IFS='|' read -r name venv app port health_path <<< "$entry"
  if curl -fsS "http://127.0.0.1:${port}${health_path}" >/dev/null 2>&1; then
    echo "[start_models.sh] Skipping $name — port $port already listening."
    continue
  fi
  py_bin="$FORECAST_ROOT/$venv/bin/python"
  "$py_bin" -m uvicorn "$app" --host 0.0.0.0 --port "$port" >/dev/null 2>&1 &
  pid=$!
  PIDS+=("$pid")
  echo "[start_models.sh] Started $name (PID $pid) on http://0.0.0.0:${port}"
done

deadline=$(( $(date +%s) + TIMEOUT_SEC ))
for entry in "${SERVICES[@]}"; do
  IFS='|' read -r name _venv _app port health_path <<< "$entry"
  url="http://127.0.0.1:${port}${health_path}"
  healthy=0
  while [[ $(date +%s) -lt $deadline ]]; do
    if curl -fsS "$url" >/dev/null 2>&1; then
      healthy=1
      break
    fi
    sleep 0.3
  done
  if [[ "$healthy" -ne 1 ]]; then
    echo "[start_models.sh] Service $name failed health check at $url within ${TIMEOUT_SEC}s." >&2
    exit 1
  fi
  echo "[start_models.sh] HEALTH OK: $name ($url)"
done

echo "[start_models.sh] QuantGlass 6-model stack running (Gateway :8800, Workers :8002/:8004/:8006/:8008/:8010). Press Ctrl+C to stop."
wait
