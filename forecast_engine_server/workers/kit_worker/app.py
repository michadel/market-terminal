from __future__ import annotations

from workers.common.base_worker import WorkerSpec, create_worker_app
from .engine import kit_live_predictor, unload_kit_models

SPEC = WorkerSpec(
    worker_group="kit_worker",
    default_adapter_type="kline_foundation",
    default_model_id="kit",
    default_vram_mb=2800.0,
    supports_cuda=True,
    version="1.0.0",
)

app = create_worker_app(SPEC, live_predictor=kit_live_predictor, unload_hook=unload_kit_models)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("workers.kit_worker.app:app", host="127.0.0.1", port=8010, reload=False)
