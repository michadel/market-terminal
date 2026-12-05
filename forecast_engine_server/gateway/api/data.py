"""Market OHLCV and causal feature endpoints for QuantGlass Gateway (DATA-01, DATA-02)."""

from __future__ import annotations

import asyncio
import math
from typing import Any

import pandas as pd
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.data_feed import (
    MAX_CCXT_FETCH_LIMIT,
    MAX_LOOKBACK_DAYS,
    MAX_OHLCV_LIMIT,
    DataFeedError,
    PayloadTooLargeError,
)
from gateway.core.features import CALENDAR_COLUMNS, FEATURE_VERSION, INDICATOR_COLUMNS
from gateway.core.fib_entry import fetch_analyst_target_price
from gateway.core.forecast_service import (
    NoCachedBarsError,
    TimeframeLiteral,
    canonicalize_symbol,
    get_fib_entry_for_symbol,
    get_or_recompute_features,
)
from gateway.core.macro_feed import get_latest_macro_snapshot

router = APIRouter(prefix="/api", tags=["data"])


class FetchOhlcvRequest(BaseModel):
    """Request payload for POST /api/ohlcv/fetch."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral = "1h"
    limit: int = Field(default=MAX_CCXT_FETCH_LIMIT, ge=1, le=MAX_OHLCV_LIMIT)
    lookback_days: int = Field(default=MAX_LOOKBACK_DAYS, ge=1, le=MAX_LOOKBACK_DAYS)
    prefer_offline: bool = False


def _serialize_ohlcv_df(df: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if df is None or df.empty:
        return records
    for row in df.to_dict(orient="records"):
        ts = pd.to_datetime(row["timestamp"], utc=True).isoformat()
        records.append(
            {
                "symbol": str(row["symbol"]),
                "timeframe": str(row["timeframe"]),
                "timestamp": ts,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
                "source": str(row["source"]),
            }
        )
    return records


def _serialize_feature_df(df: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if df is None or df.empty:
        return records
    for row in df.to_dict(orient="records"):
        ts = pd.to_datetime(row["timestamp"], utc=True).isoformat()
        item: dict[str, Any] = {
            "symbol": str(row["symbol"]),
            "timeframe": str(row["timeframe"]),
            "timestamp": ts,
            "feature_version": str(row.get("feature_version", FEATURE_VERSION)),
        }
        for col in INDICATOR_COLUMNS:
            val = row.get(col)
            if val is None or pd.isna(val) or not math.isfinite(float(val)):
                item[col] = None
            else:
                item[col] = float(val)
        for col in CALENDAR_COLUMNS:
            val = row.get(col)
            if col == "is_weekend":
                item[col] = bool(val)
            else:
                item[col] = float(val) if (val is not None and not pd.isna(val)) else 0.0
        records.append(item)
    return records


@router.post("/ohlcv/fetch")
async def fetch_ohlcv_bars(req: FetchOhlcvRequest, request: Request) -> dict[str, Any]:
    """Fetch OHLCV bars from yfinance/ccxt (or offline fallback) and cache in DuckDB."""
    service = request.app.state.market_service
    try:
        res = await service.fetch_and_cache(
            symbol=req.symbol,
            timeframe=req.timeframe,
            limit=req.limit,
            lookback_days=req.lookback_days,
            prefer_offline=req.prefer_offline,
        )
    except DataFeedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = {
        "symbol": res["symbol"],
        "timeframe": res["timeframe"],
        "source": res["source"],
        "stale": res["stale"],
        "rows_upserted": res["rows_upserted"],
        "count": len(res["bars"]),
        "bars": _serialize_ohlcv_df(res["bars"]),
    }
    if res.get("fetch_error"):
        payload["fetch_error"] = res["fetch_error"]
    return payload


@router.post("/ohlcv/upload")
async def upload_ohlcv_csv(
    request: Request,
    file: UploadFile = File(...),
    symbol: str = Form(...),
    timeframe: TimeframeLiteral = Form("1h"),
) -> dict[str, Any]:
    """Upload, filter by (symbol, timeframe), normalize, and cache OHLCV CSV into DuckDB."""
    raw_bytes = await file.read()
    service = request.app.state.market_service
    try:
        res = await service.ingest_csv_upload(raw_bytes=raw_bytes, symbol=symbol, timeframe=timeframe)
    except PayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except DataFeedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = {
        "symbol": res["symbol"],
        "timeframe": res["timeframe"],
        "source": res["source"],
        "stale": res["stale"],
        "rows_upserted": res["rows_upserted"],
        "count": len(res["bars"]),
        "bars": _serialize_ohlcv_df(res["bars"]),
    }
    if res.get("fetch_error"):
        payload["fetch_error"] = res["fetch_error"]
    return payload


@router.get("/ohlcv")
async def get_ohlcv_bars(
    request: Request,
    symbol: str = Query(..., min_length=1),
    timeframe: TimeframeLiteral = Query("1h"),
    limit: int = Query(default=MAX_CCXT_FETCH_LIMIT, ge=1, le=MAX_OHLCV_LIMIT),
) -> dict[str, Any]:
    """Query cached OHLCV bars from DuckDB sorted ascending in UTC."""
    db = request.app.state.db
    canonical_sym = canonicalize_symbol(symbol)
    df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, limit)
    return {
        "symbol": canonical_sym,
        "timeframe": timeframe,
        "count": len(df),
        "bars": _serialize_ohlcv_df(df),
    }


@router.get("/features")
async def get_causal_features(
    request: Request,
    symbol: str = Query(..., min_length=1),
    timeframe: TimeframeLiteral = Query("1h"),
    limit: int = Query(default=MAX_CCXT_FETCH_LIMIT, ge=1, le=MAX_OHLCV_LIMIT),
    recompute: bool = Query(default=False),
) -> dict[str, Any]:
    """Compute or query strictly causal technical indicators and calendar flags from DuckDB feature_matrix."""
    try:
        canonical_sym, is_stale, feat_df = await get_or_recompute_features(
            db=request.app.state.db,
            symbol=symbol,
            timeframe=timeframe,
            limit=limit,
            recompute=recompute,
        )
    except NoCachedBarsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "symbol": canonical_sym,
        "timeframe": timeframe,
        "feature_version": FEATURE_VERSION,
        "recomputed": is_stale,
        "count": len(feat_df),
        "features": _serialize_feature_df(feat_df),
    }


@router.get("/macro/snapshot")
async def get_macro_snapshot(
    symbol: str | None = Query(default=None, max_length=32),
) -> dict[str, Any]:
    """Return latest strictly causal macro, cross-asset, and FRED credit-risk readings."""
    canonical_sym = canonicalize_symbol(symbol) if symbol and symbol.strip() else None
    return await asyncio.to_thread(get_latest_macro_snapshot, canonical_sym)


@router.get("/fib-entry")
async def get_fib_entry_reference(
    request: Request,
    symbol: str = Query(..., min_length=1, max_length=32),
    target_price: float | None = Query(default=None, gt=0.0),
    base_price: float | None = Query(default=None, gt=0.0),
) -> dict[str, Any]:
    """Compute Fibonacci retracement reference entry price from 1Y base, target price, and half-year band."""
    return await get_fib_entry_for_symbol(
        db=request.app.state.db,
        market_service=request.app.state.market_service,
        symbol=symbol,
        target_price=target_price,
        base_price=base_price,
        analyst_fetcher=fetch_analyst_target_price,
    )
