"""Gateway health, VRAM status, and aggregated backend diagnostics endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from gateway.core.diagnostics import (
    collect_backend_status,
    default_vram_status,
    read_host_memory_mb,
)

# Re-export for any internal caller/test compatibility
_read_host_memory_mb = read_host_memory_mb

router = APIRouter(prefix="/api", tags=["health"])


class UnloadVramRequest(BaseModel):
    """Request payload for POST /api/vram/unload."""

    model_config = ConfigDict(extra="forbid")

    model_id: str | None = None


@router.get("/health")
async def get_gateway_health(request: Request) -> dict[str, Any]:
    """Return Gateway readiness, DuckDB cache summary, and registered models count."""
    db = request.app.state.db
    reg = request.app.state.models_registry
    summary = await asyncio.to_thread(db.count_ohlcv_summary)
    return {
        "status": "ok",
        "db_ready": True,
        "cached_summary": summary,
        "models_registered": len(reg.models),
    }


@router.get("/vram/status")
async def get_vram_status(request: Request) -> dict[str, Any]:
    """Return single-GPU VRAM Arbiter snapshot, resident LRU models, and eviction history."""
    arbiter = getattr(request.app.state, "vram_arbiter", None)
    if arbiter is None:
        return default_vram_status()
    return arbiter.status()


@router.post("/vram/unload")
async def post_vram_unload(
    request: Request,
    req: UnloadVramRequest | None = None,
) -> dict[str, Any]:
    """Manually unload one or all GPU-resident models from VramArbiter and downstream workers."""
    arbiter = getattr(request.app.state, "vram_arbiter", None)
    if arbiter is None:
        return {
            "status": "noop",
            "unloaded_models": [],
            "freed_vram_mb": 0.0,
            "vram_status": default_vram_status(),
        }
    target_id = req.model_id if req is not None else None
    return await arbiter.unload_resident(model_id=target_id)


@router.get("/backend/status")
async def get_backend_status(request: Request) -> dict[str, Any]:
    """Return aggregated real-time backend status: Gateway, Workers, VRAM, DuckDB & Audit logs."""
    return await collect_backend_status(
        db=request.app.state.db,
        registry=request.app.state.models_registry,
        arbiter=getattr(request.app.state, "vram_arbiter", None),
        http_client=getattr(request.app.state, "http_client", None),
        registry_manager=getattr(request.app.state, "registry_manager", None),
        started_at=getattr(request.app.state, "started_at", None),
    )
