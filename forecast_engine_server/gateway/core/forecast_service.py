"""Application use cases for forecast streaming, multi-model comparison, causal features & Fibonacci entry."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from typing import Any, AsyncIterator, Awaitable, Callable
import uuid

import httpx
import pandas as pd

from gateway.core.config import ModelEntry, ModelsRegistryConfig
from gateway.core.data_feed import (
    MAX_CCXT_FETCH_LIMIT,
    MAX_LOOKBACK_DAYS,
    is_crypto_pair_symbol,
    normalize_ccxt_symbol,
)
from gateway.core.db import persist_forecast_responses
from gateway.core.entry_engine import EntrySignalSynthesizer
from gateway.core.features import INDICATOR_COLUMNS, compute_causal_features
from gateway.core.fib_entry import compute_fib_entry_reference, fetch_analyst_target_price
from gateway.core.inprocess_fallback import run_local_inprocess_engine
from gateway.core.macro_feed import build_causal_macro_covariates
from gateway.core.vram_arbiter import call_fast_lane, call_gpu_leased
from workers.common.umac_schema import HistoryBar, PredictResponse, TimeframeLiteral

_BG_CANCEL_TASKS: set[asyncio.Task[Any]] = set()


class UnknownModelIdsError(KeyError):
    """Raised when a caller requests one or more unregistered model_ids."""

    def __init__(self, unknown_ids: list[str]) -> None:
        super().__init__(f"Unknown model_ids: {unknown_ids}")
        self.unknown_ids = unknown_ids


class NoCachedBarsError(LookupError):
    """Raised when cached OHLCV bars are required but absent."""


def canonicalize_symbol(symbol: str) -> str:
    """Normalize crypto pairs (BTC/USDT -> BTC-USDT) while preserving equity tickers (BRK-B, 2330.TW)."""
    raw = symbol.strip().upper()
    return normalize_ccxt_symbol(raw)[0] if is_crypto_pair_symbol(raw) else raw


def format_sse_event(event: str, data: dict[str, Any]) -> str:
    """Serialize an SSE frame."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def format_model_error(exc: Exception) -> str:
    """Format worker/gateway exceptions with type and timeout context so UI never receives an empty string."""
    if isinstance(exc, httpx.TimeoutException):
        msg = str(exc).strip()
        return f"ReadTimeout: {msg}" if msg else f"{type(exc).__name__}: 模型推論逾時"
    if isinstance(exc, httpx.HTTPStatusError):
        detail = ""
        try:
            body = exc.response.json()
            if isinstance(body, dict) and body.get("detail"):
                detail = str(body["detail"])
        except Exception:
            detail = ""
        if not detail:
            detail = (exc.response.text or "").strip()[:240]
        return f"HTTP {exc.response.status_code}: {detail}" if detail else f"HTTP {exc.response.status_code}"
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def select_active_models(
    all_models: list[ModelEntry],
    requested_ids: list[str] | None,
) -> list[ModelEntry]:
    """Select requested model entries or default to active Champion models."""
    by_id = {m.model_id: m for m in all_models}
    if requested_ids is not None:
        unknown = [mid for mid in requested_ids if mid not in by_id]
        if unknown:
            raise UnknownModelIdsError(unknown)
        return [by_id[mid] for mid in requested_ids]
    return [m for m in all_models if m.role == "champion"]


def build_history_and_causal_covariates(
    ohlcv_df: pd.DataFrame,
    timeframe: str = "1d",
) -> tuple[list[HistoryBar], dict[str, list[float]]]:
    """Convert ordered OHLCV DataFrame into UMAC HistoryBars plus strictly causal technical/macro covariates."""
    ordered = ohlcv_df.sort_values("timestamp").reset_index(drop=True)
    history: list[HistoryBar] = [
        HistoryBar(
            timestamp=pd.to_datetime(row["timestamp"], utc=True).to_pydatetime(),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        for row in ordered.to_dict(orient="records")
    ]
    feat_df = compute_causal_features(ordered)
    covariates: dict[str, list[float]] = {}
    for col in INDICATOR_COLUMNS:
        series = feat_df[col].fillna(0.0).astype("float64")
        covariates[col] = [round(float(v), 6) for v in series.tolist()]
    macro_covs = build_causal_macro_covariates(
        ordered["timestamp"], timeframe=timeframe, symbol=str(ordered["symbol"].iloc[0])
    )
    covariates.update(macro_covs)
    return history, covariates


async def load_or_fetch_forecast_ohlcv(
    db: Any,
    market_service: Any,
    canonical_sym: str,
    timeframe: TimeframeLiteral,
    live: bool,
) -> pd.DataFrame:
    """Resolve full OHLCV history from live upstream or DuckDB cache with deterministic offline auto-seed."""
    if live:
        fetched = await market_service.fetch_and_cache(
            symbol=canonical_sym,
            timeframe=timeframe,
            limit=MAX_CCXT_FETCH_LIMIT,
            lookback_days=MAX_LOOKBACK_DAYS,
            prefer_offline=False,
        )
        full_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
        return full_df if not full_df.empty else fetched["bars"]

    ohlcv_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
    if ohlcv_df.empty:
        fetched = await market_service.fetch_and_cache(
            symbol=canonical_sym, timeframe=timeframe, limit=160, prefer_offline=True
        )
        return fetched["bars"]
    return ohlcv_df


def build_comparison_matrix_rows(
    responses: list[PredictResponse],
    current_price: float,
) -> list[dict[str, Any]]:
    """Compute standardized comparison table rows using unified 1e-6 denominator protection."""
    denom = max(1e-6, float(current_price))
    comparison_rows: list[dict[str, Any]] = []
    for r in responses:
        target_q = r.quantiles[min(2, len(r.quantiles) - 1)]
        width_pct = ((float(target_q.q90) - float(target_q.q10)) / denom) * 100.0
        exp_ret_pct = ((float(target_q.q50) - float(current_price)) / denom) * 100.0
        dir_str = "Bullish" if exp_ret_pct > 0.05 else ("Bearish" if exp_ret_pct < -0.05 else "Neutral")
        comparison_rows.append(
            {
                "model_id": r.model_id,
                "model_version": r.model_version,
                "adapter_type": r.adapter_type,
                "point": float(target_q.point),
                "q10": float(target_q.q10),
                "q25": float(target_q.q25),
                "q50": float(target_q.q50),
                "q75": float(target_q.q75),
                "q90": float(target_q.q90),
                "interval_width_pct": round(width_pct, 4),
                "expected_return_pct": round(exp_ret_pct, 4),
                "direction": dir_str,
                "latency_ms": float(r.latency_ms),
                "vram_peak_mb": float(r.vram_peak_mb),
                "device": r.device,
            }
        )
    return comparison_rows


async def _cancel_worker_best_effort(arbiter: Any, worker_url: str) -> None:
    if hasattr(arbiter, "cancel_worker"):
        await arbiter.cancel_worker(worker_url)
        return
    http_client = getattr(arbiter, "http_client", None)
    if http_client is None:
        return
    try:
        await http_client.post(
            f"{worker_url.rstrip('/')}/cancel",
            json={},
            timeout=httpx.Timeout(2.0),
        )
    except Exception:
        pass


async def stream_forecasts_sse(
    *,
    arbiter: Any,
    db: Any,
    is_disconnected: Callable[[], Awaitable[bool]],
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    selected_models: list[ModelEntry],
    history: list[HistoryBar],
    covariates: dict[str, list[float]],
    keepalive_interval_sec: float = 10.0,
) -> AsyncIterator[str]:
    """Stream CPU/remote and GPU-leased model forecasts as SSE chunks without FastAPI dependencies."""
    run_id = f"stream-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    last_bar = history[-1]
    current_price = float(last_bar.close)

    fast_models = [
        m for m in selected_models if m.device_preference in ("cpu", "remote") or m.estimated_vram_mb <= 0.0
    ]
    gpu_models = sorted(
        [m for m in selected_models if m.device_preference == "cuda" and m.estimated_vram_mb > 0.0],
        key=lambda m: (m.estimated_vram_mb, m.priority, m.model_id),
    )

    yield format_sse_event(
        "stream_init",
        {
            "run_id": run_id,
            "symbol": symbol,
            "timeframe": timeframe,
            "horizon": horizon,
            "current_price": current_price,
            "cpu_models": [m.model_id for m in fast_models],
            "gpu_queue": [
                {"model_id": m.model_id, "estimated_vram_mb": m.estimated_vram_mb, "worker_group": m.worker_group}
                for m in gpu_models
            ],
            "vram_status": arbiter.status(),
        },
    )

    completed_predictions: list[PredictResponse] = []
    event_queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
    pending_cancel_tasks: list[asyncio.Task[Any]] = []

    def _schedule_cancel(worker_url: str) -> None:
        cancel_task = asyncio.create_task(_cancel_worker_best_effort(arbiter, worker_url))
        _BG_CANCEL_TASKS.add(cancel_task)
        cancel_task.add_done_callback(_BG_CANCEL_TASKS.discard)
        pending_cancel_tasks.append(cancel_task)

    async def _run_fast_model(m: ModelEntry) -> None:
        try:
            res: Any = await call_fast_lane(
                arbiter,
                m,
                symbol,
                timeframe,
                horizon,
                history,
                covariates=covariates,
            )
        except asyncio.CancelledError:
            if m.worker_group == "autogluon_worker" and (
                hasattr(arbiter, "cancel_worker") or getattr(arbiter, "http_client", None) is not None
            ):
                _schedule_cancel(m.worker_url)
            raise
        except httpx.ConnectError:
            try:
                res = await asyncio.to_thread(
                    run_local_inprocess_engine,
                    m,
                    symbol,
                    timeframe,
                    horizon,
                    history,
                    covariates,
                )
            except Exception as fallback_exc:
                res = fallback_exc
        except Exception as exc:
            res = exc

        if isinstance(res, Exception):
            await event_queue.put(
                ("model_error", {"model_id": m.model_id, "tier": m.tier, "error": format_model_error(res)})
            )
        else:
            completed_predictions.append(res)
            await event_queue.put(
                (
                    "model_forecast",
                    {
                        "phase": "tier3_cpu_immediate",
                        "tier": m.tier,
                        "prediction": res.model_dump(mode="json"),
                        "vram_status": arbiter.status(),
                    },
                )
            )

    async def _run_gpu_queue() -> None:
        for queue_idx, gm in enumerate(gpu_models, start=1):
            if await is_disconnected():
                break
            evictions_before = len(arbiter.eviction_events)
            await event_queue.put(
                (
                    "gpu_queue_progress",
                    {
                        "queue_position": queue_idx,
                        "queue_total": len(gpu_models),
                        "model_id": gm.model_id,
                        "worker_group": gm.worker_group,
                        "estimated_vram_mb": gm.estimated_vram_mb,
                        "status": "acquiring_gpu_lease",
                        "vram_status": arbiter.status(),
                    },
                )
            )
            try:
                res_gpu = await call_gpu_leased(
                    arbiter,
                    gm,
                    symbol,
                    timeframe,
                    horizon,
                    history,
                    covariates=covariates,
                )
                new_evictions = arbiter.eviction_events[evictions_before:]
                for ev in new_evictions:
                    ev_payload = dict(ev)
                    ev_payload["vram_status"] = {
                        "max_vram_mb": arbiter.max_vram_mb,
                        "resident_vram_mb": float(ev.get("remaining_resident_vram_mb", 0.0)),
                    }
                    await event_queue.put(("vram_eviction", ev_payload))

                completed_predictions.append(res_gpu)
                await event_queue.put(
                    (
                        "model_forecast",
                        {
                            "phase": "gpu_leased_sequential",
                            "tier": gm.tier,
                            "queue_position": queue_idx,
                            "queue_total": len(gpu_models),
                            "prediction": res_gpu.model_dump(mode="json"),
                            "vram_status": arbiter.status(),
                        },
                    )
                )
            except asyncio.CancelledError:
                if gm.worker_group in ("trainable_worker", "autogluon_worker") and (
                    hasattr(arbiter, "cancel_worker") or getattr(arbiter, "http_client", None) is not None
                ):
                    _schedule_cancel(gm.worker_url)
                raise
            except httpx.ConnectError:
                try:
                    res_gpu = await asyncio.to_thread(
                        run_local_inprocess_engine,
                        gm,
                        symbol,
                        timeframe,
                        horizon,
                        history,
                        covariates,
                    )
                    completed_predictions.append(res_gpu)
                    await event_queue.put(
                        (
                            "model_forecast",
                            {
                                "phase": "local_inprocess_fallback",
                                "tier": gm.tier,
                                "queue_position": queue_idx,
                                "queue_total": len(gpu_models),
                                "prediction": res_gpu.model_dump(mode="json"),
                                "vram_status": arbiter.status(),
                            },
                        )
                    )
                except Exception as exc:
                    await event_queue.put(
                        ("model_error", {"model_id": gm.model_id, "tier": gm.tier, "error": format_model_error(exc)})
                    )
            except Exception as exc:
                await event_queue.put(
                    ("model_error", {"model_id": gm.model_id, "tier": gm.tier, "error": format_model_error(exc)})
                )

    worker_tasks: list[asyncio.Task[Any]] = [asyncio.create_task(_run_fast_model(m)) for m in fast_models]
    if gpu_models:
        worker_tasks.append(asyncio.create_task(_run_gpu_queue()))

    async def _coordinate() -> None:
        try:
            if worker_tasks:
                await asyncio.gather(*worker_tasks, return_exceptions=True)
        finally:
            await event_queue.put(None)

    async def _watch_disconnect() -> None:
        try:
            while True:
                if await is_disconnected():
                    for task in worker_tasks:
                        if not task.done():
                            task.cancel()
                    await event_queue.put(None)
                    return
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            return

    coordinator_task = asyncio.create_task(_coordinate())
    disconnect_task = asyncio.create_task(_watch_disconnect())

    try:
        while True:
            try:
                item = await asyncio.wait_for(
                    event_queue.get(),
                    timeout=keepalive_interval_sec,
                )
            except asyncio.TimeoutError:
                if await is_disconnected():
                    break
                yield ": keepalive\n\n"
                continue
            if item is None:
                break
            ev_name, ev_payload = item
            yield format_sse_event(ev_name, ev_payload)
    finally:
        all_bg_tasks = [*worker_tasks, coordinator_task, disconnect_task]
        for task in all_bg_tasks:
            if not task.done():
                task.cancel()
        if all_bg_tasks:
            await asyncio.gather(*all_bg_tasks, return_exceptions=True)
        if pending_cancel_tasks:
            try:
                await asyncio.shield(
                    asyncio.gather(*pending_cancel_tasks, return_exceptions=True)
                )
            except BaseException:
                pass

    if await is_disconnected():
        return

    if completed_predictions:
        await asyncio.to_thread(
            persist_forecast_responses,
            db,
            run_id,
            symbol,
            timeframe,
            last_bar.timestamp,
            completed_predictions,
        )
        entry_sig = EntrySignalSynthesizer().synthesize(
            symbol=symbol,
            timeframe=timeframe,
            current_price=current_price,
            predictions=completed_predictions,
        )
        yield format_sse_event("entry_signal", entry_sig.model_dump(mode="json"))

    yield format_sse_event(
        "stream_complete",
        {
            "run_id": run_id,
            "symbol": symbol,
            "timeframe": timeframe,
            "completed_models": [p.model_id for p in completed_predictions],
            "count_completed": len(completed_predictions),
            "vram_status": arbiter.status(),
        },
    )


async def execute_compare_forecast(
    *,
    db: Any,
    market_service: Any,
    registry: ModelsRegistryConfig,
    arbiter: Any,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    model_ids: list[str] | None,
    live: bool,
) -> dict[str, Any]:
    """Execute synchronous multi-model batch comparison and persist forecasts to DuckDB."""
    canonical_sym = canonicalize_symbol(symbol)
    ohlcv_df = await load_or_fetch_forecast_ohlcv(
        db=db,
        market_service=market_service,
        canonical_sym=canonical_sym,
        timeframe=timeframe,
        live=live,
    )
    selected_models = select_active_models(registry.models, model_ids)
    history, covariates = await asyncio.to_thread(build_history_and_causal_covariates, ohlcv_df, timeframe)

    try:
        responses = await arbiter.dispatch_batch(
            models=selected_models,
            symbol=canonical_sym,
            timeframe=timeframe,
            horizon=horizon,
            history=history,
            covariates=covariates,
        )
    except httpx.ConnectError:
        responses = list(
            await asyncio.gather(
                *(
                    asyncio.to_thread(
                        run_local_inprocess_engine,
                        m,
                        canonical_sym,
                        timeframe,
                        horizon,
                        history,
                        covariates,
                    )
                    for m in selected_models
                )
            )
        )

    current_price = float(history[-1].close)
    run_id = f"cmp-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    await asyncio.to_thread(
        persist_forecast_responses,
        db,
        run_id,
        canonical_sym,
        timeframe,
        history[-1].timestamp,
        responses,
    )
    entry_sig = EntrySignalSynthesizer().synthesize(
        symbol=canonical_sym,
        timeframe=timeframe,
        current_price=current_price,
        predictions=responses,
    )
    comparison_rows = build_comparison_matrix_rows(responses, current_price)

    return {
        "run_id": run_id,
        "symbol": canonical_sym,
        "timeframe": timeframe,
        "horizon": horizon,
        "current_price": current_price,
        "count_models": len(responses),
        "predictions": [r.model_dump(mode="json") for r in responses],
        "comparison_matrix": comparison_rows,
        "entry_signal": entry_sig.model_dump(mode="json"),
        "vram_status": arbiter.status(),
    }


async def get_or_recompute_features(
    *,
    db: Any,
    symbol: str,
    timeframe: TimeframeLiteral,
    limit: int,
    recompute: bool,
) -> tuple[str, bool, pd.DataFrame]:
    """Ensure cached causal feature_matrix is fresh relative to ohlcv_bars and return trailing features."""
    canonical_sym = canonicalize_symbol(symbol)
    ohlcv_count, ohlcv_max_ts = await asyncio.to_thread(
        db.get_table_stats,
        "ohlcv_bars",
        canonical_sym,
        timeframe,
    )
    if ohlcv_count == 0:
        raise NoCachedBarsError(
            f"No cached OHLCV bars found for {canonical_sym} ({timeframe}); fetch or upload bars first."
        )

    feat_count, feat_max_ts = await asyncio.to_thread(
        db.get_table_stats,
        "feature_matrix",
        canonical_sym,
        timeframe,
    )
    is_stale = (
        recompute
        or feat_count == 0
        or feat_count < ohlcv_count
        or feat_max_ts is None
        or (ohlcv_max_ts is not None and feat_max_ts < ohlcv_max_ts)
    )
    if is_stale:
        full_ohlcv = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
        computed = await asyncio.to_thread(compute_causal_features, full_ohlcv)
        await asyncio.to_thread(db.upsert_features, computed)

    feat_df = await asyncio.to_thread(db.query_features, canonical_sym, timeframe, limit)
    return canonical_sym, is_stale, feat_df


async def get_fib_entry_for_symbol(
    *,
    db: Any,
    market_service: Any,
    symbol: str,
    target_price: float | None,
    base_price: float | None,
    analyst_fetcher: Callable[[str], dict[str, Any] | None] = fetch_analyst_target_price,
) -> dict[str, Any]:
    """Fetch 1D bars (with DuckDB cache fallback) and compute Fibonacci retracement entry reference."""
    canonical_sym = canonicalize_symbol(symbol)
    daily_df = pd.DataFrame()
    try:
        fetched = await market_service.fetch_and_cache(
            symbol=canonical_sym,
            timeframe="1d",
            limit=MAX_CCXT_FETCH_LIMIT,
            lookback_days=MAX_LOOKBACK_DAYS,
            prefer_offline=False,
        )
        daily_df = fetched.get("bars", pd.DataFrame())
    except Exception:
        daily_df = pd.DataFrame()

    if daily_df is None or daily_df.empty or len(daily_df) < 30:
        cached_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, "1d", None)
        if cached_df is not None and len(cached_df) > (len(daily_df) if daily_df is not None else 0):
            daily_df = cached_df

    analyst_targets = await asyncio.to_thread(analyst_fetcher, canonical_sym)
    return await asyncio.to_thread(
        compute_fib_entry_reference,
        daily_df,
        canonical_sym,
        target_price,
        base_price,
        analyst_targets,
    )
