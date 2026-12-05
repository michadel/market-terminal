"""Walking Skeleton multi-worker VRAM-arbitrated prediction endpoint (POST /api/skeleton/predict)."""

from __future__ import annotations

import asyncio
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.config import ModelEntry
from gateway.core.data_feed import is_crypto_pair_symbol, normalize_ccxt_symbol
from gateway.core.vram_arbiter import VramBudgetExceededError
from workers.common.umac_schema import HistoryBar, TimeframeLiteral

router = APIRouter(prefix="/api/skeleton", tags=["skeleton"])


class SkeletonPredictRequest(BaseModel):
    """Request payload for POST /api/skeleton/predict."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral = "1h"
    horizon: int = Field(default=6, ge=1, le=64)
    model_ids: list[str] | None = None


@router.post("/predict")
async def post_skeleton_predict(req: SkeletonPredictRequest, request: Request) -> dict[str, Any]:
    """Orchestrate multi-model predictions from cached DuckDB OHLCV bars through VramArbiter."""
    db = request.app.state.db
    registry = request.app.state.models_registry
    arbiter = request.app.state.vram_arbiter

    canonical_sym = (
        normalize_ccxt_symbol(req.symbol)[0]
        if is_crypto_pair_symbol(req.symbol)
        else req.symbol.strip().upper()
    )
    ohlcv_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, req.timeframe, 200)
    if ohlcv_df.empty:
        raise HTTPException(
            status_code=404,
            detail=f"No cached OHLCV bars for {canonical_sym} ({req.timeframe}); upload or fetch bars first.",
        )

    history: list[HistoryBar] = [
        HistoryBar(
            timestamp=pd.to_datetime(row["timestamp"], utc=True).to_pydatetime(),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        for row in ohlcv_df.to_dict(orient="records")
    ]

    by_id: dict[str, ModelEntry] = {m.model_id: m for m in registry.models}
    if req.model_ids is not None:
        unknown = [mid for mid in req.model_ids if mid not in by_id]
        if unknown:
            raise HTTPException(status_code=404, detail=f"Unknown model_ids requested: {unknown}")
        selected_models = [by_id[mid] for mid in req.model_ids]
    else:
        selected_models = [m for m in registry.models if m.role == "champion"]

    try:
        responses = await arbiter.dispatch_batch(
            models=selected_models,
            symbol=canonical_sym,
            timeframe=req.timeframe,
            horizon=req.horizon,
            history=history,
        )
    except VramBudgetExceededError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        "symbol": canonical_sym,
        "timeframe": req.timeframe,
        "horizon": req.horizon,
        "count_models": len(responses),
        "results": [r.model_dump(mode="json") for r in responses],
        "vram_status": arbiter.status(),
    }
