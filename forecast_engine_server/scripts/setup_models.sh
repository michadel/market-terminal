#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ENGINE_ROOT"

CPU_ONLY=0
FORCE=0
ONLY_RAW=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cpu-only)
      CPU_ONLY=1
      shift
      ;;
    --force)
      FORCE=1
      shift
      ;;
    --only)
      ONLY_RAW="${2:-}"
      shift 2
      ;;
    --only=*)
      ONLY_RAW="${1#*=}"
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--cpu-only] [--force] [--only gateway,trainable,kronos,autogluon,blora,kit]"
      exit 0
      ;;
    *)
      echo "[setup_models] Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

CANONICAL_ORDER=("gateway" "trainable" "kronos" "autogluon" "blora" "kit")
TARGET_ENVS=()

if [[ -n "$ONLY_RAW" ]]; then
  IFS=',' read -ra REQUESTED <<< "$ONLY_RAW"
  for item in "${REQUESTED[@]}"; do
    trimmed="$(echo "$item" | tr '[:upper:]' '[:lower:]' | xargs)"
    [[ -z "$trimmed" ]] && continue
    valid=0
    for c in "${CANONICAL_ORDER[@]}"; do
      if [[ "$c" == "$trimmed" ]]; then
        valid=1
        break
      fi
    done
    if [[ "$valid" -eq 0 ]]; then
      echo "[setup_models] Unknown environment '$trimmed'. Valid: ${CANONICAL_ORDER[*]}" >&2
      exit 1
    fi
  done
  for c in "${CANONICAL_ORDER[@]}"; do
    for item in "${REQUESTED[@]}"; do
      trimmed="$(echo "$item" | tr '[:upper:]' '[:lower:]' | xargs)"
      if [[ "$c" == "$trimmed" ]]; then
        TARGET_ENVS+=("$c")
        break
      fi
    done
  done
else
  TARGET_ENVS=("${CANONICAL_ORDER[@]}")
fi

if [[ "$(uname -s)" == "Darwin" ]]; then
  CPU_ONLY=1
  echo "[setup_models] macOS detected; using the CPU PyTorch backend."
fi

if command -v uv >/dev/null 2>&1; then
  HAS_UV=1
  echo "[setup_models] Using uv for environment provisioning."
else
  HAS_UV=0
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[setup_models] Neither 'uv' nor 'python3' was found in PATH." >&2
    exit 1
  fi
  echo "[setup_models] 'uv' not found; falling back to 'python3 -m venv' + 'pip'."
fi

# Clone shiyu-coder/Kronos into third_party/Kronos if needed
mkdir -p "./third_party"
if [[ ! -f "./third_party/Kronos/model/kronos.py" ]]; then
  echo "[setup_models] Cloning shiyu-coder/Kronos into third_party/Kronos..."
  git clone --depth 1 https://github.com/shiyu-coder/Kronos.git ./third_party/Kronos
fi
if [[ ! -f "./third_party/KiT/kit_v1/infer/sampler.py" ]]; then
  echo "[setup_models] Cloning Luciferbobo/KiT into third_party/KiT..."
  git clone https://github.com/Luciferbobo/KiT.git ./third_party/KiT
  git -C ./third_party/KiT checkout a9bf4a30e37076c4fb59a1461a5d5dfbd51a3294
fi

HAS_COMMON=0
[[ -f "./workers/common/pyproject.toml" ]] && HAS_COMMON=1

smoke_mods_for() {
  local env_name="$1"
  local include_common="$2"
  local mods=""
  case "$env_name" in
    gateway)   mods="fastapi, duckdb, pytz, yaml, yfinance, ccxt, ta, pynvml, httpx, pydantic" ;;
    trainable) mods="fastapi, pydantic, httpx, numpy, torch, neuralforecast, darts" ;;
    kronos)    mods="fastapi, pydantic, httpx, numpy, torch, einops, safetensors, huggingface_hub" ;;
    autogluon) mods="fastapi, pydantic, httpx, numpy, pandas, scipy, lightgbm, catboost, xgboost, autogluon.tabular" ;;
    blora)     mods="fastapi, pydantic, httpx, numpy, torch, transformers, peft, accelerate, safetensors, huggingface_hub" ;;
    kit)       mods="fastapi, pydantic, httpx, numpy, pandas, pyarrow, yaml, torch, huggingface_hub" ;;
    *)         mods="fastapi, pydantic, httpx, numpy" ;;
  esac
  if [[ "$include_common" -eq 1 ]]; then
    mods="$mods, workers.common.umac_schema"
  fi
  echo "$mods"
}

is_gpu_env() {
  [[ "$1" == "trainable" || "$1" == "kronos" || "$1" == "blora" || "$1" == "kit" ]]
}

install_requirements() {
  local venv_py="$1"
  local env_name="$2"
  local manifest="$3"
  if [[ "$HAS_UV" -eq 1 ]]; then
    if is_gpu_env "$env_name"; then
      local backend="cu130"
      [[ "$CPU_ONLY" -eq 1 ]] && backend="cpu"
      uv pip install --python "$venv_py" --torch-backend="$backend" -r "$manifest"
    else
      uv pip install --python "$venv_py" -r "$manifest"
    fi
  else
    "$venv_py" -m pip install --upgrade pip
    if is_gpu_env "$env_name" && [[ "$CPU_ONLY" -eq 1 ]]; then
      local tmp_req
      tmp_req="$(mktemp)"
      grep -v "download\.pytorch\.org/whl/cu130" "$manifest" > "$tmp_req"
      if [[ "$(uname -s)" == "Darwin" ]]; then
        "$venv_py" -m pip install -r "$tmp_req"
      else
        "$venv_py" -m pip install --extra-index-url https://download.pytorch.org/whl/cpu -r "$tmp_req"
      fi
      rm -f "$tmp_req"
    else
      "$venv_py" -m pip install -r "$manifest"
    fi
  fi
}

install_common() {
  local venv_py="$1"
  if [[ "$HAS_UV" -eq 1 ]]; then
    uv pip install --python "$venv_py" -e ./workers/common
  else
    "$venv_py" -m pip install --no-build-isolation -e ./workers/common
  fi
}

for env_name in "${TARGET_ENVS[@]}"; do
  venv_dir=".venv-$env_name"
  venv_py="$venv_dir/bin/python"
  manifest="envs/$env_name.requirements.txt"
  smoke_mods="$(smoke_mods_for "$env_name" "$HAS_COMMON")"

  if [[ "$FORCE" -eq 1 && -d "$venv_dir" ]]; then
    echo "[setup_models] --force specified: removing existing $venv_dir..."
    rm -rf "$venv_dir"
  fi

  if [[ "$FORCE" -eq 0 && -x "$venv_py" ]]; then
    base_mods="$(smoke_mods_for "$env_name" 0)"
    if "$venv_py" -c "import $base_mods" >/dev/null 2>&1; then
      if [[ "$HAS_COMMON" -eq 1 ]] && ! "$venv_py" -c "import workers.common.umac_schema" >/dev/null 2>&1; then
        echo "[setup_models] Installing editable ./workers/common into existing $venv_dir..."
        install_common "$venv_py"
      fi
      if "$venv_py" -c "import $smoke_mods" >/dev/null 2>&1; then
        echo "[setup_models] Reusing valid $venv_dir"
        continue
      fi
    fi
  fi

  echo "[setup_models] Provisioning $venv_dir (CPU_ONLY=$CPU_ONLY)..."
  if [[ "$HAS_UV" -eq 1 ]]; then
    uv venv "$venv_dir" --allow-existing --python 3.12
  else
    python3 -m venv "$venv_dir"
  fi

  install_requirements "$venv_py" "$env_name" "$manifest"
  if [[ "$HAS_COMMON" -eq 1 ]]; then
    install_common "$venv_py"
  fi

  "$venv_py" -c "import $smoke_mods; print('[setup_models] Verified imports for $venv_dir')"
done

echo "[setup_models] Completed successfully for: ${TARGET_ENVS[*]}"
