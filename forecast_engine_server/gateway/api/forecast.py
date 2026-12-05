"""Progressive SSE Forecast Stream (/api/forecast/stream) & Multi-Model Comparison (/api/compare) (DEPL-03)."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.db import persist_forecast_responses
from gateway.core.forecast_service import (
    TimeframeLiteral,
    UnknownModelIdsError,
    build_history_and_causal_covariates,
    canonicalize_symbol,
    execute_compare_forecast,
    format_model_error,
    load_or_fetch_forecast_ohlcv,
    select_active_models,
    stream_forecasts_sse,
)

router = APIRouter(prefix="/api", tags=["forecast"])

SSE_KEEPALIVE_INTERVAL_SEC: float = 10.0

# Backward-compatible aliases preserved for unit tests
_format_model_error = format_model_error
_persist_live_predictions_to_duckdb = persist_forecast_responses


class ForecastStreamRequest(BaseModel):
    """Request payload for POST /api/forecast/stream and POST /api/compare."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral = "1h"
    horizon: int = Field(default=6, ge=1, le=256)
    model_ids: list[str] | None = None
    live: bool = False


async def _stream_forecasts_generator(
    request: Request,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    selected_models: list[Any],
    history: list[Any],
    covariates: dict[str, list[float]],
) -> AsyncIterator[str]:
    async for chunk in stream_forecasts_sse(
        arbiter=request.app.state.vram_arbiter,
        db=request.app.state.db,
        is_disconnected=request.is_disconnected,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        selected_models=selected_models,
        history=history,
        covariates=covariates,
        keepalive_interval_sec=SSE_KEEPALIVE_INTERVAL_SEC,
    ):
        yield chunk


@router.get("/forecast/stream")
async def get_forecast_stream(
    request: Request,
    symbol: str = Query("BTC-USDT", min_length=1),
    timeframe: TimeframeLiteral = Query("1h"),
    horizon: int = Query(default=6, ge=1, le=256),
    model_ids: str | None = Query(default=None, description="Comma-separated model_ids"),
    live: bool = Query(default=False, description="Fetch latest live market OHLCV before streaming"),
) -> StreamingResponse:
    """Progressive SSE stream (GET) for browser EventSource connections."""
    parsed_ids = [m.strip() for m in model_ids.split(",") if m.strip()] if model_ids else None
    req = ForecastStreamRequest(symbol=symbol, timeframe=timeframe, horizon=horizon, model_ids=parsed_ids, live=live)
    return await post_forecast_stream(req, request)


@router.post("/forecast/stream")
async def post_forecast_stream(req: ForecastStreamRequest, request: Request) -> StreamingResponse:
    """Progressive SSE stream (POST) emitting fast CPU baselines immediately and GPU models sequentially."""
    db = request.app.state.db
    market_service = request.app.state.market_service
    registry = request.app.state.models_registry

    canonical_sym = canonicalize_symbol(req.symbol)
    try:
        selected_models = select_active_models(registry.models, req.model_ids)
    except UnknownModelIdsError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown model_ids: {exc.unknown_ids}") from exc

    ohlcv_df = await load_or_fetch_forecast_ohlcv(
        db=db,
        market_service=market_service,
        canonical_sym=canonical_sym,
        timeframe=req.timeframe,
        live=req.live,
    )
    history, covariates = await asyncio.to_thread(build_history_and_causal_covariates, ohlcv_df, req.timeframe)

    return StreamingResponse(
        _stream_forecasts_generator(
            request=request,
            symbol=canonical_sym,
            timeframe=req.timeframe,
            horizon=req.horizon,
            selected_models=selected_models,
            history=history,
            covariates=covariates,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/compare")
async def post_compare_models(req: ForecastStreamRequest, request: Request) -> dict[str, Any]:
    """Synchronous multi-model comparison snapshot returning all predictions, EntrySignal, and VRAM status."""
    try:
        return await execute_compare_forecast(
            db=request.app.state.db,
            market_service=request.app.state.market_service,
            registry=request.app.state.models_registry,
            arbiter=request.app.state.vram_arbiter,
            symbol=req.symbol,
            timeframe=req.timeframe,
            horizon=req.horizon,
            model_ids=req.model_ids,
            live=req.live,
        )
    except UnknownModelIdsError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown model_ids: {exc.unknown_ids}") from exc
