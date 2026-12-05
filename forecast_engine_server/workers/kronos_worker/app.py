"""Kronos K-line foundation model worker microservice (shiyu-coder/Kronos, 127.0.0.1:8004)."""

from __future__ import annotations

from workers.common.base_worker import WorkerSpec, create_worker_app
from workers.kronos_worker.engine import kronos_live_predictor, unload_kronos_models

SPEC = WorkerSpec(
    worker_group="kronos_worker",
    default_adapter_type="kline_foundation",
    default_model_id="kronos-small",
    default_vram_mb=1500.0,
    supports_cuda=True,
    version="1.0.0",
)

app = create_worker_app(SPEC, live_predictor=kronos_live_predictor, unload_hook=unload_kronos_models)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("workers.kronos_worker.app:app", host="127.0.0.1", port=8004, reload=False)
