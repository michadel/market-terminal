"""Single-GPU RTX 2060 (6 GB) VRAM Arbiter with exclusive GPU lease mutex, LRU eviction & CPU/remote fallback (D-04, DEPL-02)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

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


class CudaVramProbe:
    _候選庫: tuple[str, ...] = (
        "/usr/local/cuda/lib64/libcudart.so",
        "libcudart.so.13",
        "libcudart.so.12",
        "libcudart.so",
    )

    def __init__(self, device_index: int = 0) -> None:
        self.device_index = int(device_index)
        self._查詢: Callable[[], tuple[int, int]] | None = None

    def _取查詢(self) -> Callable[[], tuple[int, int]]:
        if self._查詢 is not None:
            return self._查詢

        import importlib.util

        錯誤: list[str] = []
        if importlib.util.find_spec("torch") is not None:
            try:
                import torch

                def 查torch(索引: int = self.device_index, 模組=torch) -> tuple[int, int]:
                    可用, 總量 = 模組.cuda.mem_get_info(索引)
                    return int(可用), int(總量)

                查torch()
                self._查詢 = 查torch
                return self._查詢
            except Exception as exc:
                錯誤.append(f"torch.cuda.mem_get_info: {exc}")

        try:
            import ctypes
            import glob

            路徑序 = (
                sorted(glob.glob("/usr/local/cuda*/lib64/libcudart.so*"), reverse=True)
                + sorted(glob.glob("/usr/lib/*/libcudart.so*"), reverse=True)
                + list(self._候選庫)
            )
            for 路徑 in 路徑序:
                try:
                    原生 = ctypes.CDLL(路徑).cudaMemGetInfo

                    def 查ctypes(原生函式=原生) -> tuple[int, int]:
                        可用 = ctypes.c_size_t()
                        總量 = ctypes.c_size_t()
                        碼 = 原生函式(ctypes.byref(可用), ctypes.byref(總量))
                        if 碼 != 0:
                            raise RuntimeError(f"cudaMemGetInfo 回傳碼 {碼}")
                        return int(可用.value), int(總量.value)

                    查ctypes()
                    self._查詢 = 查ctypes
                    return self._查詢
                except Exception as exc:
                    錯誤.append(f"{路徑}: {exc}")
        except Exception as exc:
            錯誤.append(f"ctypes: {exc}")

        raise RuntimeError("CUDA runtime 記憶體查詢不可用；原因：" + "；".join(錯誤[-4:]))

    def snapshot(self) -> VramSnapshot:
        可用, 總量 = self._取查詢()()
        if 總量 <= 0:
            raise RuntimeError(f"CUDA 回報記憶體總量 {總量} 非正數")
        mib = 1048576.0
        總mb = float(總量) / mib
        可用mb = float(可用) / mib
        return VramSnapshot(
            total_mb=round(總mb, 2),
            used_mb=round(總mb - 可用mb, 2),
            free_mb=round(可用mb, 2),
            source="cuda",
        )


class MeminfoVramProbe:
    統一記憶體保留_MB = 1024.0

    def __init__(self, reserve_mb: float | None = None) -> None:
        self.reserve_mb = self.統一記憶體保留_MB if reserve_mb is None else float(reserve_mb)

    def snapshot(self) -> VramSnapshot:
        路徑 = Path("/proc/meminfo")
        if not 路徑.exists():
            raise RuntimeError("/proc/meminfo 不存在，無法以系統可用記憶體估算")
        數值: dict[str, float] = {}
        for 行 in 路徑.read_text(encoding="utf-8").splitlines():
            鍵, 分隔, 餘 = 行.partition(":")
            if not 分隔:
                continue
            欄 = 餘.split()
            if 欄:
                try:
                    數值[鍵.strip()] = float(欄[0])
                except ValueError:
                    continue
        if "MemTotal" not in 數值 or "MemAvailable" not in 數值:
            raise RuntimeError("/proc/meminfo 缺少 MemTotal 或 MemAvailable")
        總mb = 數值["MemTotal"] / 1024.0
        可用mb = max(0.0, (數值["MemAvailable"] / 1024.0) - self.reserve_mb)
        return VramSnapshot(
            total_mb=round(總mb, 2),
            used_mb=round(總mb - 可用mb, 2),
            free_mb=round(可用mb, 2),
            source="meminfo",
        )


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


VRAM_PROBE_MODES: tuple[str, ...] = ("auto", "cuda", "meminfo", "nvml", "mock")


def build_vram_probe(
    mode: str = "auto",
    device_index: int = 0,
    logger: logging.Logger | None = None,
) -> VramProbe:
    記錄 = logger or logging.getLogger("gateway.vram")
    正規 = (mode or "auto").strip().lower()
    if 正規 not in VRAM_PROBE_MODES:
        raise ValueError(f"未知的 VRAM 探測器模式 {mode!r}，可用：{', '.join(VRAM_PROBE_MODES)}")

    if 正規 == "mock":
        記錄.warning(
            "VRAM 探測器 = mock（顯式指定）：total/free 是模擬的 RTX 2060 6144 MB 假數值，"
            "不可用於正式環境的 VRAM 預算判斷。"
        )
        return MockVramProbe()

    候選序 = {
        "cuda": (lambda: CudaVramProbe(device_index=device_index),),
        "meminfo": (lambda: MeminfoVramProbe(),),
        "nvml": (lambda: NvmlVramProbe(device_index=device_index),),
        "auto": (
            lambda: CudaVramProbe(device_index=device_index),
            lambda: MeminfoVramProbe(),
        ),
    }[正規]

    錯誤: list[str] = []
    for 建構 in 候選序:
        類名 = ""
        try:
            探測器 = 建構()
            類名 = type(探測器).__name__
            探測器.snapshot()
            return 探測器
        except Exception as exc:
            錯誤.append(f"{類名 or 'probe'}: {exc}")

    if 正規 != "auto":
        raise RuntimeError(f"指定的 VRAM 探測器 {正規!r} 不可用：{'；'.join(錯誤)}")

    記錄.warning(
        "找不到任何可用的真實 VRAM 探測器（%s），退回 MockVramProbe："
        "total/free 是模擬的 RTX 2060 6144 MB 假數值，會把正式環境的 VRAM 預算判斷全部導向錯誤結論。"
        "請檢查 CUDA 驅動與 /proc/meminfo，或明確設定 QUANTGLASS_VRAM_PROBE=cuda|meminfo|nvml。",
        "；".join(錯誤),
    )
    return MockVramProbe()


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
        self.probe: VramProbe = probe or build_vram_probe()
        self.max_vram_mb = float(max_vram_mb)
        self.safety_margin_mb = float(safety_margin_mb)
        self.request_timeout_sec = float(request_timeout_sec)

        self._gpu_lock = asyncio.Lock()
        self._resident_lru: OrderedDict[str, ResidentWorkerState] = OrderedDict()
        self._active_gpu_leases: int = 0
        self.max_concurrent_gpu_leases: int = 0
        self.eviction_events: list[dict[str, Any]] = []
        self.health_timeout_sec = 5.0
        self._health_ttl_sec = 10.0
        self._health快取: dict[str, tuple[float, dict[str, Any] | None]] = {}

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

    async def _對帳已載入(self, model: ModelEntry) -> None:
        現在 = time.monotonic()
        快取 = self._health快取.get(model.worker_url)
        if 快取 is None or (現在 - 快取[0]) > self._health_ttl_sec:
            資料: dict[str, Any] | None = None
            try:
                resp = await self.http_client.get(
                    f"{model.worker_url.rstrip('/')}/health",
                    timeout=httpx.Timeout(self.health_timeout_sec),
                )
                if resp.status_code == 200:
                    解析 = resp.json()
                    if isinstance(解析, dict):
                        資料 = 解析
            except Exception:
                資料 = None
            快取 = (現在, 資料)
            self._health快取[model.worker_url] = 快取

        資料 = 快取[1]
        if not 資料 or model.model_id not in (資料.get("loaded_models") or []):
            return
        回報 = 資料.get("vram_allocated_mb")
        記帳mb = float(回報) if isinstance(回報, (int, float)) and float(回報) > 0 else float(model.estimated_vram_mb)
        self._resident_lru[model.model_id] = ResidentWorkerState(
            model_id=model.model_id,
            worker_group=model.worker_group,
            worker_url=model.worker_url,
            vram_mb=記帳mb,
        )
        self._resident_lru.move_to_end(model.model_id, last=True)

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
                if model.model_id not in self._resident_lru:
                    await self._對帳已載入(model)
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

                if model.model_id not in self._resident_lru:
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
