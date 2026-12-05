"""FastAPI endpoints for manual Li Yongnian (leon888-pangan) AI trading advisory."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.advisor import (
    AdvisorBackendUnavailableError,
    AdvisorExecutionError,
    get_advisor_status,
    run_pangan_advisor,
)
from gateway.core.data_feed import is_crypto_pair_symbol, normalize_ccxt_symbol
from gateway.core.macro_feed import get_latest_macro_snapshot

router = APIRouter(prefix="/api/advisor", tags=["advisor"])


class AdvisorPredictionSummary(BaseModel):
    """Compact model forecast summary sent from the workbench when the user submits a query."""

    model_config = ConfigDict(extra="allow")

    model_id: str = Field(min_length=1)
    name: str | None = None
    q10: float | None = None
    q25: float | None = None
    q50: float | None = None
    q75: float | None = None
    q90: float | None = None
    exp_ret_pct: float | None = None
    width_pct: float | None = None
    direction: str | None = None


class AdvisorAnalyzeRequest(BaseModel):
    """Request payload for POST /api/advisor/analyze (strictly manual user-triggered)."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    backend: Literal["agy", "gemini"] = "agy"
    model: str | None = Field(default=None, max_length=80)
    include_web_search: bool = True
    symbol: str = Field(default="BTC-USDT", min_length=1, max_length=32)
    asset_name: str = Field(default="", max_length=80)
    asset_class: str = Field(default="", max_length=40)
    timeframe: str = Field(default="1h", max_length=10)
    horizon: int = Field(default=6, ge=1, le=256)
    spot_price: float | None = None
    predictions: list[AdvisorPredictionSummary] = Field(default_factory=list)
    macro_vs_tech: dict[str, Any] | None = None


@router.get("/status")
async def get_advisor_backend_status() -> dict[str, Any]:
    """Return available CLI backends (`agy`, `gemini`) and `leon888-pangan` skill availability."""
    return await asyncio.to_thread(get_advisor_status)


@router.post("/analyze")
async def post_advisor_analyze(req: AdvisorAnalyzeRequest) -> dict[str, Any]:
    """Run manual-triggered Li Yongnian (`leon888-pangan`) analysis with predictions & FRED macro context."""
    raw_sym = req.symbol.strip().upper()
    canonical_sym = normalize_ccxt_symbol(raw_sym)[0] if is_crypto_pair_symbol(raw_sym) else raw_sym
    macro_snapshot = await asyncio.to_thread(get_latest_macro_snapshot, canonical_sym)

    try:
        result = await run_pangan_advisor(
            question=req.question,
            symbol=canonical_sym,
            asset_name=req.asset_name,
            asset_class=req.asset_class,
            timeframe=req.timeframe,
            horizon=req.horizon,
            spot_price=req.spot_price,
            predictions=[p.model_dump() for p in req.predictions],
            macro_vs_tech=req.macro_vs_tech,
            macro_snapshot=macro_snapshot,
            backend=req.backend,
            model=req.model,
            include_web_search=req.include_web_search,
        )
    except AdvisorBackendUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except AdvisorExecutionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    result["macro_snapshot"] = macro_snapshot
    result["attached_models_count"] = len(req.predictions)
    return result
