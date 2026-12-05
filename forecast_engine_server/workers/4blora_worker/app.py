from __future__ import annotations

from workers.common.base_worker import WorkerSpec, create_worker_app
from .engine import blora_live_predictor, unload_blora_models

SPEC = WorkerSpec(
    worker_group="4blora_worker",
    default_adapter_type="kline_foundation",
    default_model_id="4blora",
    default_vram_mb=8280.13,
    supports_cuda=True,
    version="1.0.0",
)

app = create_worker_app(SPEC, live_predictor=blora_live_predictor, unload_hook=unload_blora_models)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("workers.4blora_worker.app:app", host="127.0.0.1", port=8008, reload=False)
