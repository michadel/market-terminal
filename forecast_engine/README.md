# Forecast Engine (QuantGlass 4-Model Worker Stack)

Optional AI probabilistic forecasting subsystem for `market-terminal`. Runs a FastAPI control-plane gateway alongside three isolated worker environments serving four bundled models.

## Bundled Models & Port Map

| Service | Environment | Port | Models |
| :--- | :--- | :---: | :--- |
| Gateway Control Plane | `.venv-gateway` | `8800` | Routing, DuckDB cache, VRAM arbiter |
| Trainable Worker | `.venv-trainable` | `8002` | `neuralforecast-nhits`, `darts-conformal` |
| Kronos Worker | `.venv-kronos` | `8004` | `kronos-small` (`NeoQuasar/Kronos-small`) |
| AutoGluon Worker | `.venv-autogluon` | `8006` | `autogluon-tabular` |

## Setup

**Windows (PowerShell):**

```powershell
# CUDA 12.6 (default)
.\scripts\setup_models.ps1

# CPU-only
.\scripts\setup_models.ps1 -CpuOnly
```

**macOS / Linux:**

```bash
# CUDA 12.6 (default on Linux)
chmod +x ./scripts/setup_models.sh
./scripts/setup_models.sh

# CPU-only (recommended for macOS)
./scripts/setup_models.sh --cpu-only
```

Both scripts clone `shiyu-coder/Kronos` into `third_party/Kronos`, provision `.venv-gateway`, `.venv-trainable`, `.venv-kronos`, and `.venv-autogluon` (using `uv` if available, falling back to `python -m venv` + `pip`), and verify imports.

To launch the services from the repository root, use `start_models.bat` (Windows) or `./start_models.sh` (macOS/Linux).

## Documentation

See [docs/forecast-engine.md](../docs/forecast-engine.md) for full architecture, API endpoints, and model parameters.
