"""Trainable deep learning & conformal worker microservice (neuralforecast + darts, 127.0.0.1:8002)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Request

from workers.common.base_worker import WorkerSpec, create_worker_app
from workers.trainable_worker.engine import (
    cancel_active_trainable_run,
    trainable_live_predictor,
    unload_trainable_models,
)

SPEC = WorkerSpec(
    worker_group="trainable_worker",
    default_adapter_type="probabilistic_dl",
    default_model_id="neuralforecast-nhits",
    default_vram_mb=1200.0,
    supports_cuda=True,
    version="1.0.0",
)

app = create_worker_app(SPEC, live_predictor=trainable_live_predictor, unload_hook=unload_trainable_models)


@app.middleware("http")
async def _pre_cancel_on_unload(request: Request, call_next: Any) -> Any:
    """Signal active NeuralForecast training to cancel before /unload waits on predict_lock."""
    if request.method == "POST" and request.url.path.rstrip("/") == "/unload":
        await asyncio.to_thread(cancel_active_trainable_run)
    return await call_next(request)


@app.post("/cancel")
async def post_cancel() -> dict[str, Any]:
    """Signal any in-flight NeuralForecast run to stop without waiting on predict_lock."""
    cancelled = await asyncio.to_thread(cancel_active_trainable_run)
    return {
        "status": "cancelled" if cancelled else "idle",
        "cancelled": bool(cancelled),
    }

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("workers.trainable_worker.app:app", host="127.0.0.1", port=8002, reload=False)
