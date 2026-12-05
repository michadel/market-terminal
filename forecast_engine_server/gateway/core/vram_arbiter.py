"""Single-GPU RTX 2060 (6 GB) VRAM Arbiter with exclusive GPU lease mutex, LRU eviction & CPU/remote fallback (D-04, DEPL-02)."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from gateway.core.config import ModelEntry
from workers.common.umac_schema import (
    ExecutionModeLiteral,
    HistoryBar,
    PredictRequest,
    PredictResponse,
    TimeframeLiteral,
    UnloadRequest,
    UnloadResponse,
)

MAX_VRAM_MB = 5200.0
DEFAULT_SAFETY_MARGIN_MB = 400.0


@dataclass(frozen=True)
class VramSnapshot:
    """Point-in-time GPU memory telemetry snapshot in MiB."""

    total_mb: float
    used_mb: float
    free_mb: float
    source: str


class VramProbe(Protocol):
    """Protocol for reading GPU memory usage (NVML on live host or MockVramProbe in tests)."""

    def snapshot(self) -> VramSnapshot: ...


class NvmlVramProbe:
    """Official nvidia-ml-py (pynvml namespace) GPU memory probe for RTX 2060 WDDM."""

    def __init__(self, device_index: int = 0) -> None:
        self.device_index = device_index

    def snapshot(self) -> VramSnapshot:
        try:
            import pynvml
        except ImportError as exc:
            raise RuntimeError("nvidia-ml-py (pynvml) is not available") from exc

        try:
            pynvml.nvmlInit()
            handle = pynvml.nvmlDeviceGetHandleByIndex(self.device_index)
            info = pynvml.nvmlDeviceGetMemoryInfo(handle)
            mib = float(1024 * 1024)
            return VramSnapshot(
                total_mb=round(float(info.total) / mib, 2),
                used_mb=round(float(info.used) / mib, 2),
                free_mb=round(float(info.free) / mib, 2),
                source="nvml",
            )
        except Exception as exc:
            raise RuntimeError(f"NVML GPU memory query failed: {exc}") from exc


class MockVramProbe:
    """Deterministic simulated RTX 2060 (6,144 MiB) WDDM memory tracker for testing and CI."""

    def __init__(self, total_mb: float = 6144.0, system_used_mb: float = 200.0) -> None:
        self.total_mb = float(total_mb)
        self.system_used_mb = float(system_used_mb)
        self.allocations: dict[str, float] = {}

    def allocate(self, model_id: str, mb: float) -> None:
        self.allocations[model_id] = max(0.0, float(mb))

    def release(self, model_id: str) -> float:
        return float(self.allocations.pop(model_id, 0.0))

    def snapshot(self) -> VramSnapshot:
        worker_used = float(sum(self.allocations.values()))
        used = min(self.total_mb, self.system_used_mb + worker_used)
        free = max(0.0, self.total_mb - used)
        return VramSnapshot(
            total_mb=round(self.total_mb, 2),
            used_mb=round(used, 2),
            free_mb=round(free, 2),
            source="mock",
        )


class VramBudgetExceededError(RuntimeError):
    """Raised when a model exceeds MAX_VRAM_MB (5200 MB) or available free VRAM and has no remote/CPU fallback."""


@dataclass
class ResidentWorkerState:
    """Tracked state of a GPU-resident model in the LRU eviction queue."""

    model_id: str
    worker_group: str
    worker_url: str
    vram_mb: float


class VramArbiter:
    """Centralized Single-GPU VRAM coordinator enforcing exclusive GPU leasing, LRU unload, and fallback routing."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        probe: VramProbe | None = None,
        max_vram_mb: float = MAX_VRAM_MB,
        safety_margin_mb: float = DEFAULT_SAFETY_MARGIN_MB,
        request_timeout_sec: float = 120.0,
    ) -> None:
        self.http_client = http_client
        self.probe: VramProbe = probe or MockVramProbe()
        self.max_vram_mb = float(max_vram_mb)
        self.safety_margin_mb = float(safety_margin_mb)
        self.request_timeout_sec = float(request_timeout_sec)

        self._gpu_lock = asyncio.Lock()
        self._resident_lru: OrderedDict[str, ResidentWorkerState] = OrderedDict()
        self._active_gpu_leases: int = 0
        self.max_concurrent_gpu_leases: int = 0
        self.eviction_events: list[dict[str, Any]] = []

    def _build_predict_request(
        self,
        model: ModelEntry,
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        execution_mode: ExecutionModeLiteral,
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides: dict[str, Any] | None = None,
    ) -> PredictRequest:
        params = model.params_for(timeframe, horizon)
        if param_overrides:
            params.update(param_overrides)
        params.setdefault("mock_vram_mb", float(model.estimated_vram_mb))
        return PredictRequest(
            model_id=model.model_id,
            symbol=symbol,
            timeframe=timeframe,
            horizon=horizon,
            history=history,
            covariates=covariates,
            future_covariates=future_covariates,
            execution_mode=execution_mode,
            params=params,
        )

    def _compute_predict_timeout(self, req: PredictRequest) -> float:
        params = req.params or {}
        time_limit_raw = params.get("time_limit", 0.0)
        try:
            time_limit_sec = float(time_limit_raw or 0.0)
        except (TypeError, ValueError):
            time_limit_sec = 0.0
        base_timeout = max(self.request_timeout_sec, time_limit_sec + 60.0)

        if "neuralforecast" in req.model_id.lower():
            try:
                max_steps = max(10, min(1000, int(params.get("max_steps", 1000) or 1000)))
            except (TypeError, ValueError):
                max_steps = 1000
            raw_cqr = params.get("use_conformal", True)
            if isinstance(raw_cqr, str):
                use_conformal = raw_cqr.strip().lower() in ("1", "true", "yes", "on")
            else:
                use_conformal = True if raw_cqr is None else bool(raw_cqr)
            model_type = str(params.get("model_type", "xLSTM")).strip().upper()
            arch_base = 180.0 if model_type in ("XLSTM", "TFT", "TIMEXER", "ITRANSFORMER") else 120.0
            cqr_mult = 1.6 if use_conformal else 1.0
            nf_budget = arch_base * cqr_mult * (float(max_steps) / 1000.0)
            return min(300.0, max(base_timeout, nf_budget))

        return base_timeout

    async def _try_cancel_worker(self, base_url: str) -> None:
        try:
            await self.http_client.post(
                f"{base_url.rstrip('/')}/cancel",
                json={},
                timeout=httpx.Timeout(2.0),
            )
        except Exception:
            pass

    async def _post_predict(self, base_url: str, req: PredictRequest) -> PredictResponse:
        url = f"{base_url.rstrip('/')}/predict"
        effective_timeout = self._compute_predict_timeout(req)
        try:
            resp = await self.http_client.post(
                url,
                json=req.model_dump(mode="json"),
                timeout=httpx.Timeout(effective_timeout),
            )
        except httpx.TimeoutException as exc:
            mid_lower = req.model_id.lower()
            if "neuralforecast" in mid_lower or "autogluon" in mid_lower:
                await self._try_cancel_worker(base_url)
            detail = str(exc).strip()
            msg = f"Worker {base_url} timed out after {effective_timeout:.0f}s for {req.model_id}"
            if detail:
                msg = f"{msg} ({detail})"
            raise httpx.ReadTimeout(msg, request=getattr(exc, "request", None)) from exc
        resp.raise_for_status()
        return PredictResponse.model_validate(resp.json())

    async def _evict_oldest_resident(self, incoming_model_id: str) -> ResidentWorkerState:
        oldest_id, resident = self._resident_lru.popitem(last=False)
        unload_url = f"{resident.worker_url.rstrip('/')}/unload"
        unload_req = UnloadRequest(model_id=resident.model_id)
        freed_mb = resident.vram_mb
        try:
            resp = await self.http_client.post(
                unload_url,
                json=unload_req.model_dump(mode="json"),
                timeout=httpx.Timeout(self.request_timeout_sec),
            )
            if resp.status_code == 200:
                parsed = UnloadResponse.model_validate(resp.json())
                freed_mb = parsed.freed_vram_mb
        finally:
            if hasattr(self.probe, "release"):
                getattr(self.probe, "release")(oldest_id)
        remaining_mb = round(float(sum(r.vram_mb for r in self._resident_lru.values())), 2)
        self.eviction_events.append(
            {
                "evicted_model_id": oldest_id,
                "worker_group": resident.worker_group,
                "freed_vram_mb": float(freed_mb),
                "remaining_resident_vram_mb": remaining_mb,
                "triggered_by": incoming_model_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        return resident

    def _fits_budget(self, needed_mb: float) -> bool:
        current_resident_mb = float(sum(r.vram_mb for r in self._resident_lru.values()))
        projected_resident_mb = current_resident_mb + needed_mb
        if projected_resident_mb > self.max_vram_mb:
            return False
        snap = self.probe.snapshot()
        if snap.free_mb < (needed_mb + self.safety_margin_mb):
            return False
        return True

    async def dispatch_fast_lane(
        self,
        model: ModelEntry,
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides: dict[str, Any] | None = None,
    ) -> PredictResponse:
        """Dispatch a CPU or remote model prediction without acquiring the GPU lease."""
        if model.device_preference == "remote" and model.remote_url:
            req = self._build_predict_request(
                model,
                symbol,
                timeframe,
                horizon,
                history,
                "remote",
                covariates,
                future_covariates,
                param_overrides=param_overrides,
            )
            res = await self._post_predict(model.remote_url, req)
            return res.model_copy(update={"device": "remote"})
        req = self._build_predict_request(
            model,
            symbol,
            timeframe,
            horizon,
            history,
            "cpu",
            covariates,
            future_covariates,
            param_overrides=param_overrides,
        )
        return await self._post_predict(model.worker_url, req)

    async def _dispatch_fast_lane(
        self,
        model: ModelEntry,
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides: dict[str, Any] | None = None,
    ) -> PredictResponse:
        return await self.dispatch_fast_lane(
            model,
            symbol,
            timeframe,
            horizon,
            history,
            covariates=covariates,
            future_covariates=future_covariates,
            param_overrides=param_overrides,
        )

    async def dispatch_gpu_leased(
        self,
        model: ModelEntry,
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides: dict[str, Any] | None = None,
    ) -> PredictResponse:
        """Acquire the exclusive GPU lease mutex, enforce VRAM budget with LRU eviction, and run GPU inference."""
        async with self._gpu_lock:
            self._active_gpu_leases += 1
            if self._active_gpu_leases > self.max_concurrent_gpu_leases:
                self.max_concurrent_gpu_leases = self._active_gpu_leases
            try:
                is_already_resident = model.model_id in self._resident_lru
                needed_mb = 0.0 if is_already_resident else float(model.estimated_vram_mb)

                while not self._fits_budget(needed_mb):
                    evictable = [k for k in self._resident_lru.keys() if k != model.model_id]
                    if not evictable:
                        break
                    await self._evict_oldest_resident(incoming_model_id=model.model_id)
                    is_already_resident = model.model_id in self._resident_lru
                    needed_mb = 0.0 if is_already_resident else float(model.estimated_vram_mb)

                if not self._fits_budget(needed_mb):
                    # Single model exceeds budget even after evicting all other resident models
                    if model.remote_url:
                        req_rem = self._build_predict_request(
                            model,
                            symbol,
                            timeframe,
                            horizon,
                            history,
                            "remote",
                            covariates,
                            future_covariates,
                            param_overrides=param_overrides,
                        )
                        res_rem = await self._post_predict(model.remote_url, req_rem)
                        return res_rem.model_copy(update={"device": "remote", "vram_peak_mb": 0.0})
                    if model.allow_cpu_fallback:
                        req_cpu = self._build_predict_request(
                            model,
                            symbol,
                            timeframe,
                            horizon,
                            history,
                            "cpu",
                            covariates,
                            future_covariates,
                            param_overrides=param_overrides,
                        )
                        res_cpu = await self._post_predict(model.worker_url, req_cpu)
                        return res_cpu.model_copy(update={"device": "cpu", "vram_peak_mb": 0.0})
                    raise VramBudgetExceededError(
                        f"Model {model.model_id!r} ({model.estimated_vram_mb} MB) exceeds "
                        f"MAX_VRAM_MB={self.max_vram_mb} MB (free={self.probe.snapshot().free_mb} MB, "
                        f"safety_margin={self.safety_margin_mb} MB) and has neither remote_url nor CPU fallback."
                    )

                req_gpu = self._build_predict_request(
                    model,
                    symbol,
                    timeframe,
                    horizon,
                    history,
                    "cuda",
                    covariates,
                    future_covariates,
                    param_overrides=param_overrides,
                )
                res_gpu = await self._post_predict(model.worker_url, req_gpu)

                self._resident_lru[model.model_id] = ResidentWorkerState(
                    model_id=model.model_id,
                    worker_group=model.worker_group,
                    worker_url=model.worker_url,
                    vram_mb=float(model.estimated_vram_mb),
                )
                self._resident_lru.move_to_end(model.model_id, last=True)
                if hasattr(self.probe, "allocate"):
                    getattr(self.probe, "allocate")(model.model_id, float(model.estimated_vram_mb))

                return res_gpu
            finally:
                self._active_gpu_leases -= 1

    async def _dispatch_gpu_leased(
        self,
        model: ModelEntry,
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides: dict[str, Any] | None = None,
    ) -> PredictResponse:
        return await self.dispatch_gpu_leased(
            model,
            symbol,
            timeframe,
            horizon,
            history,
            covariates=covariates,
            future_covariates=future_covariates,
            param_overrides=param_overrides,
        )

    async def cancel_worker(self, base_url: str) -> None:
        """Best-effort worker cancellation when a streaming client disconnects mid-inference."""
        await self._try_cancel_worker(base_url)

    async def dispatch_batch(
        self,
        models: list[ModelEntry],
        symbol: str,
        timeframe: TimeframeLiteral,
        horizon: int,
        history: list[HistoryBar],
        covariates: dict[str, list[float]] | None = None,
        future_covariates: dict[str, list[float]] | None = None,
        param_overrides_by_model: dict[str, dict[str, Any]] | None = None,
    ) -> list[PredictResponse]:
        """Dispatch CPU/remote models concurrently and local GPU models sequentially in deterministic order."""
        fast_models = [
            m
            for m in models
            if m.device_preference in ("cpu", "remote") or m.estimated_vram_mb <= 0.0
        ]
        gpu_models = sorted(
            [
                m
                for m in models
                if m.device_preference == "cuda" and m.estimated_vram_mb > 0.0
            ],
            key=lambda m: (m.estimated_vram_mb, m.priority, m.model_id),
        )
        overrides_map = param_overrides_by_model or {}

        fast_task = asyncio.gather(
            *(
                self.dispatch_fast_lane(
                    m,
                    symbol,
                    timeframe,
                    horizon,
                    history,
                    covariates,
                    future_covariates,
                    param_overrides=overrides_map.get(m.model_id),
                )
                for m in fast_models
            )
        )

        gpu_results: list[PredictResponse] = []
        for gm in gpu_models:
            res = await self.dispatch_gpu_leased(
                gm,
                symbol,
                timeframe,
                horizon,
                history,
                covariates,
                future_covariates,
                param_overrides=overrides_map.get(gm.model_id),
            )
            gpu_results.append(res)

        fast_results = list(await fast_task)
        return [*fast_results, *gpu_results]

    async def unload_resident(self, model_id: str | None = None) -> dict[str, Any]:
        """Manually unload one or all GPU-resident models and clear arbiter LRU tracking."""
        async with self._gpu_lock:
            if model_id is not None:
                target_ids = [model_id] if model_id in self._resident_lru else []
            else:
                target_ids = list(self._resident_lru.keys())

            unloaded: list[str] = []
            total_freed = 0.0
            for target_id in target_ids:
                resident = self._resident_lru.pop(target_id, None)
                if resident is None:
                    continue
                unload_url = f"{resident.worker_url.rstrip('/')}/unload"
                unload_req = UnloadRequest(model_id=resident.model_id)
                freed_mb = resident.vram_mb
                try:
                    resp = await self.http_client.post(
                        unload_url,
                        json=unload_req.model_dump(mode="json"),
                        timeout=httpx.Timeout(min(self.request_timeout_sec, 10.0)),
                    )
                    if resp.status_code == 200:
                        parsed = UnloadResponse.model_validate(resp.json())
                        freed_mb = parsed.freed_vram_mb or resident.vram_mb
                except Exception:
                    pass
                finally:
                    if hasattr(self.probe, "release"):
                        getattr(self.probe, "release")(target_id)

                unloaded.append(target_id)
                total_freed += float(freed_mb)
                remaining_mb = round(float(sum(r.vram_mb for r in self._resident_lru.values())), 2)
                self.eviction_events.append(
                    {
                        "evicted_model_id": target_id,
                        "worker_group": resident.worker_group,
                        "freed_vram_mb": float(freed_mb),
                        "remaining_resident_vram_mb": remaining_mb,
                        "triggered_by": "manual_operator_unload",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )

            return {
                "status": "unloaded" if unloaded else "noop",
                "unloaded_models": unloaded,
                "freed_vram_mb": round(total_freed, 2),
                "vram_status": self.status(),
            }

    def status(self) -> dict[str, Any]:
        """Return current VRAM snapshot, resident LRU models, and eviction history."""
        snap = self.probe.snapshot()
        resident_mb = round(float(sum(r.vram_mb for r in self._resident_lru.values())), 2)
        return {
            "max_vram_mb": self.max_vram_mb,
            "safety_margin_mb": self.safety_margin_mb,
            "probe": {
                "total_mb": snap.total_mb,
                "used_mb": snap.used_mb,
                "free_mb": snap.free_mb,
                "source": snap.source,
            },
            "resident_models": [
                {
                    "model_id": r.model_id,
                    "worker_group": r.worker_group,
                    "worker_url": r.worker_url,
                    "vram_mb": r.vram_mb,
                }
                for r in self._resident_lru.values()
            ],
            "resident_vram_mb": resident_mb,
            "lease_locked": self._gpu_lock.locked(),
            "max_concurrent_gpu_leases": self.max_concurrent_gpu_leases,
            "recent_evictions": list(self.eviction_events[-20:]),
        }


async def call_fast_lane(arbiter: Any, *args: Any, **kwargs: Any) -> PredictResponse:
    """Call public VramArbiter.dispatch_fast_lane, falling back to legacy mock doubles if absent."""
    fn = getattr(arbiter, "dispatch_fast_lane", None)
    if fn is None:
        fn = getattr(arbiter, "_dispatch_fast_lane")
    return await fn(*args, **kwargs)


async def call_gpu_leased(arbiter: Any, *args: Any, **kwargs: Any) -> PredictResponse:
    """Call public VramArbiter.dispatch_gpu_leased, falling back to legacy mock doubles if absent."""
    fn = getattr(arbiter, "dispatch_gpu_leased", None)
    if fn is None:
        fn = getattr(arbiter, "_dispatch_gpu_leased")
    return await fn(*args, **kwargs)
