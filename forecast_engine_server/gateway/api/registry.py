"""FastAPI Endpoints for Calibration Telemetry & Zero-Downtime Hot-Upgrade Registry (EVAL-03, DEPL-04)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.evaluation import (
    EmptyModelIdsError,
    TimeframeLiteral,
    UnknownTelemetryModelsError,
    run_telemetry_summary,
)
from gateway.core.registry import RollbackEmptyError, SmokeValidationError

router = APIRouter(prefix="/api", tags=["telemetry-registry"])


class ReloadParamsRequest(BaseModel):
    """Request payload for POST /api/registry/reload-params."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    role: Literal["champion", "challenger", "shadow", "retired"] | None = None
    reason: str = "Live hyperparameter adjustment"


class HotUpgradeRequest(BaseModel):
    """Request payload for POST /api/registry/hot-upgrade."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1)
    candidate_version: str = Field(min_length=1)
    candidate_params: dict[str, Any] = Field(default_factory=dict)
    candidate_worker_url: str | None = None
    candidate_role: Literal["champion", "challenger", "shadow"] = "champion"
    reason: str = "Challenger promotion"
    injected_raw_payload: dict[str, Any] | None = None


class RollbackRequest(BaseModel):
    """Request payload for POST /api/registry/rollback."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1)
    reason: str = "Operator atomic rollback"


@router.get("/telemetry/summary")
async def get_telemetry_summary(
    request: Request,
    symbol: str = Query("BTC-USDT", min_length=1),
    timeframe: TimeframeLiteral = Query("1h"),
    horizon: int = Query(default=4, ge=1, le=24),
    n_folds: int = Query(default=4, ge=2, le=20),
    stride: int = Query(default=4, ge=1, le=24),
    model_ids: str | None = Query(default=None, description="Comma-separated model_ids"),
    fast_eval: bool = Query(
        default=True,
        description="Apply fast walk-forward overrides for heavy AutoGluon and NeuralForecast models",
    ),
) -> dict[str, Any]:
    """Return Empirical Coverage Calibration curves, drift alerts, Regime Leaderboards & Dual-Layer Baselines (EVAL-03)."""
    try:
        return await run_telemetry_summary(
            db=request.app.state.db,
            market_service=request.app.state.market_service,
            registry=request.app.state.models_registry,
            vram_arbiter=getattr(request.app.state, "vram_arbiter", None),
            symbol=symbol,
            timeframe=timeframe,
            horizon=horizon,
            n_folds=n_folds,
            stride=stride,
            model_ids=model_ids,
            fast_eval=fast_eval,
        )
    except UnknownTelemetryModelsError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown model_ids: {exc.unknown_ids}") from exc
    except (EmptyModelIdsError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/registry/models")
async def get_registry_models(
    request: Request,
    timeframe: TimeframeLiteral = "1h",
    horizon: int = Query(6, ge=1, le=256),
) -> dict[str, Any]:
    """List active registered models, parameters, Challenger drafts, and Rollback depth."""
    mgr = request.app.state.registry_manager
    return mgr.list_models_for_context(timeframe=timeframe, horizon=horizon)


@router.post("/registry/reload-params")
async def post_reload_params(req: ReloadParamsRequest, request: Request) -> dict[str, Any]:
    """Hot-reload hyperparameters on an active model without Gateway downtime."""
    mgr = request.app.state.registry_manager
    try:
        updated = await mgr.reload_params(
            model_id=req.model_id,
            params=req.params,
            role=req.role,
            reason=req.reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "status": "reloaded",
        "model": updated.model_dump(mode="json"),
    }


@router.post("/registry/reset-params")
async def post_reset_params(request: Request, model_id: str | None = Query(default=None)) -> dict[str, Any]:
    """Reset one or all models' parameters back to YAML defaults."""
    mgr = request.app.state.registry_manager
    try:
        reset_entries = await mgr.reset_params_to_defaults(model_id=model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    reset_models = [entry.model_dump(mode="json") for entry in reset_entries]
    return {
        "status": "reset",
        "count": len(reset_models),
        "models": reset_models,
    }


@router.post("/registry/hot-upgrade")
async def post_hot_upgrade(req: HotUpgradeRequest, request: Request) -> dict[str, Any]:
    """Validate candidate via 64-bar Smoke Gate and atomically promote to Champion or register Challenger/Shadow."""
    mgr = request.app.state.registry_manager
    try:
        updated, smoke = await mgr.hot_upgrade(
            model_id=req.model_id,
            candidate_version=req.candidate_version,
            candidate_params=req.candidate_params,
            candidate_worker_url=req.candidate_worker_url,
            candidate_role=req.candidate_role,
            reason=req.reason,
            injected_raw_payload=req.injected_raw_payload,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SmokeValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"message": exc.reason, "smoke_details": exc.details},
        ) from exc

    return {
        "status": "promoted" if req.candidate_role == "champion" else f"registered_{req.candidate_role}",
        "model": updated.model_dump(mode="json"),
        "smoke_check": smoke.model_dump(mode="json"),
        "rollback_depth": len(mgr.rollback_stack.get(req.model_id, [])),
    }


@router.post("/registry/rollback")
async def post_rollback(req: RollbackRequest, request: Request) -> dict[str, Any]:
    """Atomically roll back a promoted model to its previous Champion snapshot."""
    mgr = request.app.state.registry_manager
    try:
        restored, restored_ver = await mgr.rollback(model_id=req.model_id, reason=req.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RollbackEmptyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "status": "rolled_back",
        "model_id": req.model_id,
        "restored_version": restored_ver,
        "model": restored.model_dump(mode="json"),
        "rollback_depth": len(mgr.rollback_stack.get(req.model_id, [])),
    }


@router.get("/registry/audit")
async def get_registry_audit(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Query DuckDB registry_audit history."""
    mgr = request.app.state.registry_manager
    rows = await asyncio.to_thread(mgr.query_audit, limit)
    return {
        "count": len(rows),
        "audit_logs": rows,
    }
