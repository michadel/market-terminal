"""FastAPI endpoints for Short-Term Entry Signal Synthesis and Walk-Forward Evaluation (EVAL-01, EVAL-02)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.evaluation import (
    EntrySignal,
    NoEvaluationBarsError,
    PredictResponse,
    TimeframeLiteral,
    WalkForwardEvaluator,
    run_walk_forward_for_symbol,
    synthesize_entry_for_symbol,
)
from gateway.core.forecast_service import canonicalize_symbol
from gateway.core.inprocess_fallback import (
    run_arch_volatility_forecast,
    run_statsforecast_baseline,
)

router = APIRouter(prefix="/api", tags=["evaluation"])


class SynthesizeEntryRequest(BaseModel):
    """Request payload for POST /api/entry/synthesize."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral = "1h"
    horizon: int = Field(default=6, ge=1, le=64)
    current_price: float | None = None
    predictions: list[PredictResponse] | None = None


class WalkForwardRequest(BaseModel):
    """Request payload for POST /api/evaluation/walk-forward."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral = "1h"
    horizon: int = Field(default=4, ge=1, le=32)
    n_folds: int = Field(default=5, ge=2, le=30)
    stride: int = Field(default=4, ge=1, le=32)
    model_ids: list[str] | None = None


@router.post("/entry/synthesize", response_model=EntrySignal)
async def post_synthesize_entry(req: SynthesizeEntryRequest, request: Request) -> EntrySignal:
    """Synthesize short-term Entry Timing, Entry/Target/Stop zones, RRR, and Consensus from multi-model predictions."""
    try:
        return await synthesize_entry_for_symbol(
            db=request.app.state.db,
            registry=getattr(request.app.state, "models_registry", None),
            symbol=req.symbol,
            timeframe=req.timeframe,
            horizon=req.horizon,
            current_price=req.current_price,
            predictions=req.predictions,
            arch_predictor=run_arch_volatility_forecast,
            statsforecast_predictor=run_statsforecast_baseline,
        )
    except NoEvaluationBarsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/evaluation/walk-forward")
async def post_walk_forward_evaluation(req: WalkForwardRequest, request: Request) -> dict[str, Any]:
    """Run rolling Walk-Forward evaluation against Dual-Layer Baselines and store results in DuckDB."""
    try:
        canonical_sym, metrics = await run_walk_forward_for_symbol(
            db=request.app.state.db,
            registry=getattr(request.app.state, "models_registry", None),
            vram_arbiter=getattr(request.app.state, "vram_arbiter", None),
            symbol=req.symbol,
            timeframe=req.timeframe,
            horizon=req.horizon,
            n_folds=req.n_folds,
            stride=req.stride,
            model_ids=req.model_ids,
        )
    except NoEvaluationBarsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "symbol": canonical_sym,
        "timeframe": req.timeframe,
        "horizon": req.horizon,
        "n_folds": req.n_folds,
        "count_models": len(metrics),
        "metrics": [m.model_dump(mode="json") for m in metrics],
    }


@router.get("/evaluation/leaderboard")
async def get_evaluation_leaderboard(
    request: Request,
    symbol: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """Return latest walk-forward evaluation metrics persisted in DuckDB."""
    db = request.app.state.db
    canonical_sym = canonicalize_symbol(symbol) if symbol is not None and symbol.strip() else None
    evaluator = WalkForwardEvaluator(db=db)
    rows = await asyncio.to_thread(evaluator.query_leaderboard, canonical_sym, limit)
    return {
        "count": len(rows),
        "leaderboard": rows,
    }
