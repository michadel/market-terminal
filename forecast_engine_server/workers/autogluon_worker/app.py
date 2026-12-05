"""CPU-only AutoGluon Tabular quantile forecasting worker microservice (127.0.0.1:8006)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Request

from workers.autogluon_worker.engine import (
    _sweep_stale_autogluon_temp_dirs,
    autogluon_live_predictor,
    cancel_active_autogluon_run,
    clear_autogluon_cache,
)
from workers.common.base_worker import WorkerSpec, create_worker_app

SPEC = WorkerSpec(
    worker_group="autogluon_worker",
    default_adapter_type="tabular_ml",
    default_model_id="autogluon-tabular",
    default_vram_mb=0.0,
    supports_cuda=False,
    version="1.0.0",
)

_sweep_stale_autogluon_temp_dirs()

app = create_worker_app(
    SPEC,
    live_predictor=autogluon_live_predictor,
    unload_hook=clear_autogluon_cache,
)


@app.middleware("http")
async def _pre_cancel_on_unload(request: Request, call_next: Any) -> Any:
    """Terminate active child training before /unload waits on predict_lock."""
    if request.method == "POST" and request.url.path.rstrip("/") == "/unload":
        await asyncio.to_thread(cancel_active_autogluon_run)
    return await call_next(request)


@app.post("/cancel")
async def post_cancel() -> dict[str, Any]:
    """Immediately cancel any in-flight AutoGluon child training process without waiting on predict_lock."""
    cancelled = await asyncio.to_thread(cancel_active_autogluon_run)
    return {
        "status": "cancelled" if cancelled else "idle",
        "cancelled": bool(cancelled),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("workers.autogluon_worker.app:app", host="127.0.0.1", port=8006, reload=False)
