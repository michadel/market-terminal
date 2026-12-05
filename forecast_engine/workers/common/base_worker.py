"""Reusable FastAPI UMAC worker factory supporting mock and live inference modes (D-03, DEPL-01, DEPL-02)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import gc
import inspect
import os
import sys
import time
from typing import Any, Awaitable, Callable, Literal, Sequence

from fastapi import FastAPI, HTTPException

from workers.common.umac_schema import (
    AdapterTypeLiteral,
    ApiVersionLiteral,
    DeviceLiteral,
    HealthResponse,
    HistoryBar,
    PredictRequest,
    PredictResponse,
    QuantileStep,
    ReloadRequest,
    ReloadResponse,
    TimeframeLiteral,
    UnloadRequest,
    UnloadResponse,
    WorkerModeLiteral,
)

TIMEFRAME_DELTAS: dict[TimeframeLiteral, timedelta] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}


@dataclass(frozen=True)
class WorkerSpec:
    """Configuration descriptor for an isolated UMAC model worker microservice."""

    worker_group: str
    default_adapter_type: AdapterTypeLiteral
    default_model_id: str
    default_vram_mb: float
    supports_cuda: bool
    version: str = "0.1.0"


LivePredictorFn = Callable[[PredictRequest, dict[str, Any]], Awaitable[PredictResponse] | PredictResponse]
UnloadHookFn = Callable[[str | None], Awaitable[None] | None]


def _probe_live_cuda(supports_cuda: bool = True) -> bool:
    if not supports_cuda:
        return False
    torch_mod = sys.modules.get("torch")
    if torch_mod is None:
        try:
            import torch as torch_mod  # type: ignore[no-redef]
        except Exception:
            return False
    try:
        return bool(torch_mod.cuda.is_available())
    except Exception:
        return False


def _api_version(mode: WorkerModeLiteral) -> ApiVersionLiteral:
    """Tag the API version so callers can tell live inference from mock simulation."""
    return "v1" if mode == "live" else "v1mock"


def infer_future_timestamps(
    bars: Sequence[HistoryBar],
    timeframe: TimeframeLiteral,
    horizon: int,
) -> list[datetime]:
    """Infer session-aware future timestamps when history exhibits weekday-only trading sessions."""
    if horizon <= 0 or not bars:
        return []
    delta = TIMEFRAME_DELTAS[timeframe]
    last_ts = bars[-1].timestamp
    default = [last_ts + delta * h for h in range(1, horizon + 1)]

    if len(bars) < 8 or any(b.timestamp.weekday() >= 5 for b in bars):
        return default

    max_gap = max(bars[i].timestamp - bars[i - 1].timestamp for i in range(1, len(bars)))

    if timeframe == "1d":
        if max_gap >= timedelta(days=2):
            out: list[datetime] = []
            cur = last_ts
            max_iters = max(100, horizon * 3 + 30)
            for _ in range(max_iters):
                cur = cur + timedelta(days=1)
                if cur.weekday() < 5:
                    out.append(cur)
                    if len(out) == horizon:
                        return out
            return default
        return default

    if timeframe in ("1m", "5m", "15m", "1h", "4h") and max_gap >= 4 * delta:
        slot_mins = {b.timestamp.hour * 60 + b.timestamp.minute for b in bars}
        if slot_mins and (max(slot_mins) - min(slot_mins)) < 20 * 60:
            min_slot = min(slot_mins)
            max_slot = max(slot_mins)
            n_cycle = max(1, int(timedelta(days=1) // delta))
            cycle_slots = {
                ((last_ts + delta * k).hour * 60 + (last_ts + delta * k).minute)
                for k in range(1, n_cycle + 1)
            }
            if cycle_slots & slot_mins:
                in_session = lambda slot: slot in slot_mins
            elif any(min_slot <= slot <= max_slot for slot in cycle_slots):
                in_session = lambda slot: min_slot <= slot <= max_slot
            else:
                return default

            out = []
            cur = last_ts
            max_iters = max(1000, horizon * n_cycle * 4 + 100)
            for _ in range(max_iters):
                cur = cur + delta
                slot = cur.hour * 60 + cur.minute
                if cur.weekday() < 5 and in_session(slot):
                    out.append(cur)
                    if len(out) == horizon:
                        return out
            return default

    return default


def _generate_mock_quantiles(req: PredictRequest) -> list[QuantileStep]:
    last_bar = req.history[-1]
    base_price = float(last_bar.close)
    delta = TIMEFRAME_DELTAS[req.timeframe]
    # Small deterministic model-specific drift so distinct models produce distinct curves
    seed_offset = (sum(ord(ch) for ch in req.model_id) % 17 - 8) * 0.00025
    steps: list[QuantileStep] = []
    for step_idx in range(1, req.horizon + 1):
        ts = last_bar.timestamp + delta * step_idx
        point = round(max(0.01, base_price * (1.0 + seed_offset * step_idx)), 6)
        half_band_90 = max(0.001, base_price * 0.006 * (step_idx ** 0.5))
        half_band_75 = half_band_90 * 0.52
        q10 = round(max(0.0001, point - half_band_90), 6)
        q25 = round(max(q10, point - half_band_75), 6)
        q50 = round(max(q25, point), 6)
        q75 = round(max(q50, point + half_band_75), 6)
        q90 = round(max(q75, point + half_band_90), 6)
        steps.append(
            QuantileStep(
                step=step_idx,
                timestamp=ts,
                point=q50,
                q10=q10,
                q25=q25,
                q50=q50,
                q75=q75,
                q90=q90,
            )
        )
    return steps


def create_worker_app(
    spec: WorkerSpec,
    live_predictor: LivePredictorFn | None = None,
    unload_hook: UnloadHookFn | None = None,
) -> FastAPI:
    """Create a FastAPI worker microservice exposing /health, /predict, /unload, and /reload under UMAC."""
    app = FastAPI(title=f"QuantGlass {spec.worker_group}", version=spec.version)
    state_lock = asyncio.Lock()
    predict_lock = asyncio.Lock()
    loaded_models: dict[str, float] = {}
    active_params: dict[str, dict[str, Any]] = {}
    active_versions: dict[str, str] = {}

    def _current_mode() -> WorkerModeLiteral:
        raw = os.getenv("QUANTGLASS_WORKER_MODE", "mock").strip().lower()
        return "live" if raw == "live" else "mock"

    def _device_available(mode: WorkerModeLiteral) -> DeviceLiteral:
        if not spec.supports_cuda:
            return "cpu"
        if mode == "mock":
            return "cuda"
        return "cuda" if _probe_live_cuda(spec.supports_cuda) else "cpu"

    @app.get("/health", response_model=HealthResponse)
    async def get_health() -> HealthResponse:
        async with state_lock:
            mode = _current_mode()
            dev: Literal["cuda", "cpu"] = "cuda" if _device_available(mode) == "cuda" else "cpu"
            vram_mb = float(sum(loaded_models.values()))
            return HealthResponse(
                status="ok",
                worker_group=spec.worker_group,
                mode=mode,
                device_available=dev,
                vram_allocated_mb=vram_mb,
                loaded_models=sorted(loaded_models.keys()),
                version=spec.version,
                api_version=_api_version(mode),
            )

    @app.post("/predict", response_model=PredictResponse)
    async def post_predict(req: PredictRequest) -> PredictResponse:
        t0 = time.perf_counter()
        mode = _current_mode()

        if mode == "live":
            if live_predictor is None:
                raise HTTPException(
                    status_code=501,
                    detail=f"Live predictor not registered for {spec.worker_group} ({req.model_id})",
                )
            async with state_lock:
                runtime_ctx = {
                    "active_params": dict(active_params.get(req.model_id, {})),
                    "active_version": active_versions.get(req.model_id, spec.version),
                }
            async with predict_lock:
                if inspect.iscoroutinefunction(live_predictor):
                    resp = await live_predictor(req, runtime_ctx)
                else:
                    res = await asyncio.to_thread(live_predictor, req, runtime_ctx)
                    resp = await res if inspect.iscoroutine(res) else res  # type: ignore[assignment]
            resp = resp.model_copy(update={"api_version": _api_version(mode)})
            async with state_lock:
                loaded_models[req.model_id] = float(resp.vram_peak_mb)
            return resp

        # Mock mode: deterministic UMAC response + simulated per-model VRAM tracking
        async with state_lock:
            if req.execution_mode == "cpu" or not spec.supports_cuda:
                target_device: DeviceLiteral = "cpu"
                allocated_mb = 0.0
            elif req.execution_mode == "remote":
                target_device = "remote"
                allocated_mb = 0.0
            else:
                target_device = "cuda"
                allocated_mb = float(req.params.get("mock_vram_mb", spec.default_vram_mb))

            loaded_models[req.model_id] = allocated_mb
            total_vram_mb = float(sum(loaded_models.values()))
            model_ver = active_versions.get(req.model_id, spec.version)

        quantiles = _generate_mock_quantiles(req)
        sample_paths: list[list[float]] | None = None
        volatility_forecast: list[float] | None = None
        if spec.default_adapter_type == "kline_foundation":
            sample_paths = [
                [q.q25 for q in quantiles],
                [q.q50 for q in quantiles],
                [q.q75 for q in quantiles],
            ]
        elif spec.default_adapter_type == "econometric":
            volatility_forecast = [round((q.q90 - q.q10) / max(1.0, q.q50), 6) for q in quantiles]

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return PredictResponse(
            model_id=req.model_id,
            model_version=model_ver,
            adapter_type=spec.default_adapter_type,
            quantiles=quantiles,
            sample_paths=sample_paths,
            volatility_forecast=volatility_forecast,
            latency_ms=elapsed_ms,
            vram_peak_mb=total_vram_mb if target_device == "cuda" else 0.0,
            device=target_device,
            is_mock=True,
            api_version=_api_version(mode),
        )

    @app.post("/unload", response_model=UnloadResponse)
    async def post_unload(req: UnloadRequest | None = None) -> UnloadResponse:
        async with predict_lock:
            async with state_lock:
                before_mb = float(sum(loaded_models.values()))
                unloaded: list[str] = []
                if req is not None and req.model_id is not None:
                    if req.model_id in loaded_models:
                        loaded_models.pop(req.model_id, None)
                        unloaded.append(req.model_id)
                    if unload_hook is not None:
                        hook_res = unload_hook(req.model_id)
                        if asyncio.iscoroutine(hook_res):
                            await hook_res
                else:
                    unloaded = sorted(loaded_models.keys())
                    loaded_models.clear()
                    if unload_hook is not None:
                        hook_res = unload_hook(None)
                        if asyncio.iscoroutine(hook_res):
                            await hook_res

                gc.collect()
                torch_mod = sys.modules.get("torch")
                if torch_mod is not None:
                    try:
                        if torch_mod.cuda.is_available():
                            torch_mod.cuda.empty_cache()
                    except Exception:
                        pass

                after_mb = float(sum(loaded_models.values()))
                freed_mb = max(0.0, round(before_mb - after_mb, 3))
                return UnloadResponse(
                    status="unloaded" if unloaded else "noop",
                    unloaded_models=unloaded,
                    freed_vram_mb=freed_mb,
                    remaining_vram_mb=round(after_mb, 3),
                )

    @app.post("/reload", response_model=ReloadResponse)
    async def post_reload(req: ReloadRequest) -> ReloadResponse:
        async with state_lock:
            if req.replace:
                active_params[req.model_id] = dict(req.params)
            else:
                merged = dict(active_params.get(req.model_id, {}))
                merged.update(req.params)
                active_params[req.model_id] = merged
            new_ver = req.model_version or active_versions.get(req.model_id, spec.version)
            active_versions[req.model_id] = new_ver
            if req.device == "cpu" and req.model_id in loaded_models:
                loaded_models[req.model_id] = 0.0
            current_vram = float(sum(loaded_models.values()))
            return ReloadResponse(
                status="reloaded",
                model_id=req.model_id,
                model_version=new_ver,
                vram_allocated_mb=current_vram,
                message="ok",
            )

    return app
