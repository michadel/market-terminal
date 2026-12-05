"""FastAPI endpoints for real-market symbol search and persisted watchlist management."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.data_feed import is_crypto_pair_symbol, normalize_ccxt_symbol, search_market_symbols

router = APIRouter(prefix="/api", tags=["workflow"])


class WatchlistItemRequest(BaseModel):
    """Request payload for POST /api/watchlist."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=32)
    display_name: str = Field(default="", max_length=80)
    asset_class: str = Field(default="市場標的", max_length=40)
    default_timeframe: str = Field(default="1h", max_length=10)


@router.get("/symbols/search")
async def get_symbols_search(
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=8, ge=1, le=20),
) -> dict[str, Any]:
    """Search global equities, ETFs, Taiwan stocks (.TW), and crypto pairs."""
    items = await search_market_symbols(query=q, limit=limit)
    return {
        "query": q,
        "count": len(items),
        "items": items,
    }


@router.get("/watchlist")
async def get_watchlist(request: Request) -> dict[str, Any]:
    """Return user's persisted watchlist items from DuckDB."""
    db = request.app.state.db
    items = await asyncio.to_thread(db.list_watchlist, True)
    return {
        "count": len(items),
        "items": items,
    }


@router.post("/watchlist")
async def post_watchlist_item(req: WatchlistItemRequest, request: Request) -> dict[str, Any]:
    """Add or update a ticker in DuckDB watchlist."""
    db = request.app.state.db
    raw_sym = req.symbol.strip().upper()
    canonical_sym = normalize_ccxt_symbol(raw_sym)[0] if is_crypto_pair_symbol(raw_sym) else raw_sym
    saved = await asyncio.to_thread(
        db.upsert_watchlist_item,
        canonical_sym,
        req.display_name or canonical_sym,
        req.asset_class,
        req.default_timeframe,
    )
    items = await asyncio.to_thread(db.list_watchlist, False)
    return {
        "saved": saved,
        "items": items,
    }


@router.delete("/watchlist/{symbol}")
async def delete_watchlist_item(symbol: str, request: Request) -> dict[str, Any]:
    """Remove a ticker from DuckDB watchlist."""
    db = request.app.state.db
    raw_sym = symbol.strip().upper()
    canonical_sym = normalize_ccxt_symbol(raw_sym)[0] if is_crypto_pair_symbol(raw_sym) else raw_sym
    removed = await asyncio.to_thread(db.remove_watchlist_item, canonical_sym)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Watchlist item {canonical_sym!r} not found")
    items = await asyncio.to_thread(db.list_watchlist, False)
    return {
        "removed": canonical_sym,
        "items": items,
    }
