from __future__ import annotations

import asyncio
import gc
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
import zlib

from fastapi import HTTPException
import numpy as np
import pandas as pd

from workers.common.base_worker import infer_future_timestamps
from workers.common.umac_schema import (
    DeviceLiteral,
    HistoryBar,
    PredictRequest,
    PredictResponse,
    QuantileStep,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
KIT_REPO_DEFAULT = REPO_ROOT / "third_party" / "KiT"
KIT_MODEL_ROOT_DEFAULT = REPO_ROOT / "models" / "kit"
預設權重變體 = "step_market_284M"
HF_REPO_ID = "Lucifer744/KiT_model"
支援週期 = ("1m", "5m", "15m", "30m", "1h", "2h", "1d")
支援市場 = ("ashare", "us", "crypto")
預設視窗表: dict[str, tuple[int, int]] = {
    "1m": (1200, 120),
    "5m": (960, 96),
    "15m": (800, 64),
    "30m": (640, 40),
    "1h": (400, 20),
    "2h": (360, 20),
    "1d": (250, 20),
}

_MODEL_LOCK = threading.Lock()
_LOADED_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_MASK_PATCHED = False


def _解析程式根目錄() -> Path:
    環境目錄 = os.getenv("KIT_REPO_DIR", "").strip()
    if 環境目錄:
        return Path(環境目錄).expanduser()
    return KIT_REPO_DEFAULT


def _確保套件可匯入() -> dict[str, Any]:
    global _MASK_PATCHED

    程式目錄 = _解析程式根目錄()
    if str(程式目錄) not in sys.path:
        sys.path.insert(0, str(程式目錄))
    try:
        from kit_v1.config import parse_scale_windows
        from kit_v1.data.calendar import bars_per_day
        from kit_v1.data.normalize import load_stats
        from kit_v1.infer import (
            denormalize_paths,
            flow_sample,
            load_model_and_config,
            paths_to_ohlcv,
            prepare_inference_window,
        )
        import kit_v1.model.attention as 注意力模組
    except Exception as exc:
        raise RuntimeError(
            f"無法載入 KiT 推論模組（路徑：{程式目錄}），請先執行 scripts/setup_models.sh --only kit。錯誤：{exc}"
        ) from exc

    with _MODEL_LOCK:
        if not _MASK_PATCHED:
            原密集遮罩 = 注意力模組._dense_attn_mask

            def 密集遮罩(pad_mask: Any, seq_len: int) -> Any:
                if pad_mask is None or bool(pad_mask.all()):
                    return None
                return 原密集遮罩(pad_mask, seq_len)

            注意力模組._dense_attn_mask = 密集遮罩
            _MASK_PATCHED = True

    return {
        "parse_scale_windows": parse_scale_windows,
        "bars_per_day": bars_per_day,
        "load_stats": load_stats,
        "denormalize_paths": denormalize_paths,
        "flow_sample": flow_sample,
        "load_model_and_config": load_model_and_config,
        "paths_to_ohlcv": paths_to_ohlcv,
        "prepare_inference_window": prepare_inference_window,
    }


def _檢查目錄檔組(目錄: Path, model_variant: str) -> tuple[Path, Path, Path] | None:
    if 目錄.is_file() and 目錄.suffix == ".pt":
        上層 = 目錄.parent
        inst = 上層 / "instruments.json"
        stats = 上層 / "stats.json"
        if inst.is_file() and stats.is_file():
            return 目錄, inst, stats
        return None
    if not 目錄.is_dir():
        return None
    ckpt = 目錄 / f"{model_variant}.pt"
    inst = 目錄 / "instruments.json"
    stats = 目錄 / "stats.json"
    if ckpt.is_file() and inst.is_file() and stats.is_file():
        return ckpt, inst, stats
    return None


def _解析權重檔組(
    model_variant: str,
    model_dir_override: str | None,
    auto_download: bool,
) -> tuple[Path, Path, Path]:
    候選: list[Path] = []
    if model_dir_override:
        自訂 = Path(model_dir_override).expanduser()
        候選.extend([自訂, 自訂 / model_variant])
    環境模型 = os.getenv("KIT_MODEL_DIR", "").strip()
    if 環境模型:
        環境根 = Path(環境模型).expanduser()
        候選.extend([環境根 / model_variant, 環境根])
    候選.extend([
        KIT_MODEL_ROOT_DEFAULT / model_variant,
        _解析程式根目錄() / "ckpt" / model_variant,
    ])

    for 目錄 in 候選:
        命中 = _檢查目錄檔組(目錄, model_variant)
        if 命中 is not None:
            return 命中

    if auto_download:
        try:
            from huggingface_hub import snapshot_download
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"找不到 KiT 權重 {model_variant}，且缺少 huggingface_hub 無法自動下載：{exc}",
            ) from exc

        下載根 = Path(環境模型).expanduser() if 環境模型 else KIT_MODEL_ROOT_DEFAULT
        下載根.mkdir(parents=True, exist_ok=True)
        snapshot_download(
            repo_id=HF_REPO_ID,
            allow_patterns=[f"{model_variant}/*", "config.json"],
            local_dir=str(下載根),
        )
        命中 = _檢查目錄檔組(下載根 / model_variant, model_variant)
        if 命中 is not None:
            return 命中

    raise HTTPException(
        status_code=422,
        detail=(
            f"找不到 KiT 權重 {model_variant}（需含 {model_variant}.pt、instruments.json、stats.json）；"
            f"請下載 {HF_REPO_ID} 至 {KIT_MODEL_ROOT_DEFAULT}"
        ),
    )


def _取得模型(
    ckpt_path: Path,
    inst_path: Path,
    stats_path: Path,
    裝置: str,
    種子: int,
    kit_api: dict[str, Any],
) -> dict[str, Any]:
    import torch

    鍵 = (str(ckpt_path), 裝置)
    with _MODEL_LOCK:
        if 鍵 in _LOADED_CACHE:
            return _LOADED_CACHE[鍵]

        if _LOADED_CACHE:
            _LOADED_CACHE.clear()
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

        原載入 = torch.load

        def 延後載入(路徑: Any, **關鍵字: Any) -> Any:
            關鍵字.setdefault("mmap", True)
            return 原載入(路徑, **關鍵字)

        torch.load = 延後載入
        try:
            模型, 設定 = kit_api["load_model_and_config"](str(ckpt_path), "tiny", 種子)
        finally:
            torch.load = 原載入

        模型 = 模型.to(裝置).eval()
        for 參數 in 模型.parameters():
            參數.requires_grad_(False)

        正規 = kit_api["load_stats"](stats_path)
        標的表 = json.loads(inst_path.read_text(encoding="utf-8"))
        視窗字典 = dict(預設視窗表)
        scale_spec = getattr(getattr(設定, "data", None), "scale_windows", "")
        if scale_spec:
            for 週, (lc, lh, _) in kit_api["parse_scale_windows"](scale_spec).items():
                視窗字典[週] = (int(lc), int(lh))

        bundle = {
            "model": 模型,
            "cfg": 設定,
            "stats": 正規,
            "instruments": 標的表,
            "scale_windows": 視窗字典,
        }
        _LOADED_CACHE[鍵] = bundle
        gc.collect()
        return bundle


def unload_kit_models(_model_id: str | None = None) -> None:
    with _MODEL_LOCK:
        _LOADED_CACHE.clear()
    gc.collect()
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        try:
            if torch_mod.cuda.is_available():
                torch_mod.cuda.empty_cache()
        except Exception:
            pass


def _解析週期(req_timeframe: str, override: str | None) -> str:
    if override is not None and str(override).strip():
        目標 = str(override).strip().lower()
        if 目標 not in 支援週期:
            raise HTTPException(
                status_code=422,
                detail=f"KiT 不支援覆寫週期 {override!r}，僅支援 {'/'.join(支援週期)}",
            )
        return 目標
    if req_timeframe not in 支援週期:
        raise HTTPException(
            status_code=422,
            detail=(
                f"KiT 不支援週期 {req_timeframe}，僅支援 {'/'.join(支援週期)}；"
                "若要強制借用請於 params 指定 timescale_override"
            ),
        )
    return req_timeframe


def _推斷預設市場(sym_raw: str) -> str:
    if (
        "USDT" in sym_raw
        or "USDC" in sym_raw
        or sym_raw.endswith("-USD")
        or sym_raw.endswith("/USD")
        or sym_raw.endswith("-BTC")
        or sym_raw.endswith("-ETH")
    ):
        return "crypto"
    if sym_raw.endswith((".SZ", ".SH", ".SS")):
        return "ashare"
    return "us"


def _解析市場與嵌入(
    symbol: str,
    instruments: dict[str, Any],
    market_param: str,
    borrow_instrument: str,
    no_embedding: bool,
) -> tuple[str, int, int]:
    顯式市場 = str(market_param or "auto").strip().lower()
    if 顯式市場 != "auto" and 顯式市場 not in 支援市場:
        raise HTTPException(
            status_code=422,
            detail=f"KiT 不支援市場 {market_param!r}，僅支援 auto/{'/'.join(支援市場)}",
        )

    sym_raw = symbol.strip().upper()
    sym_compact = sym_raw.replace("-", "").replace("/", "")
    候選鍵 = [sym_raw, sym_compact]
    if sym_raw.endswith(".SS"):
        候選鍵.append(sym_raw[:-3] + ".SH")

    for 鍵 in 候選鍵:
        命中 = instruments.get(鍵)
        if isinstance(命中, dict):
            市場 = str(命中["market"]) if 顯式市場 == "auto" else 顯式市場
            if no_embedding:
                return 市場, 0, 0
            return 市場, int(命中["sector"]), int(命中["vocab_index"])

    市場 = _推斷預設市場(sym_raw) if 顯式市場 == "auto" else 顯式市場
    借用字 = str(borrow_instrument or "").strip()
    if no_embedding or 借用字.lower() in ("", "none", "null"):
        return 市場, 0, 0

    借用 = instruments.get(借用字) or instruments.get(借用字.upper())
    if not isinstance(借用, dict):
        raise HTTPException(
            status_code=422,
            detail=f"instruments.json 找不到借用標的 {borrow_instrument!r}；請改用存在標的或開啟 no_embedding",
        )
    return 市場, int(借用["sector"]), int(借用["vocab_index"])


def _轉為標準序列(棒群: list[HistoryBar], tz_convert: str | None) -> pd.DataFrame:
    列群: list[dict[str, Any]] = []
    for 棒 in 棒群:
        ts = pd.Timestamp(棒.timestamp)
        if tz_convert:
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            ts = ts.tz_convert(tz_convert)
        if ts.tzinfo is not None:
            ts = ts.tz_localize(None)
        列群.append({
            "datetime": ts,
            "open": float(棒.open),
            "high": float(棒.high),
            "low": float(棒.low),
            "close": float(棒.close),
            "volume": float(棒.volume),
        })
    return pd.DataFrame(列群)


def _嚴格分位步(
    step_idx: int,
    ts: Any,
    raw_quantiles: list[float],
    anchor_close: float,
) -> QuantileStep:
    q_arr = np.maximum(1e-4, np.asarray(raw_quantiles, dtype="float64"))
    q_sorted = np.sort(q_arr)
    min_step = max(1e-6, abs(anchor_close) * 1e-6)
    if (q_sorted[-1] - q_sorted[0]) <= 2.0 * min_step:
        span = max(1e-3, abs(anchor_close) * 0.001 * math.sqrt(step_idx))
        mid = max(1e-4, float(q_sorted[2]))
        q_sorted = np.array(
            [
                max(1e-4, mid - span),
                max(1e-4, mid - 0.5 * span),
                mid,
                mid + 0.5 * span,
                mid + span,
            ],
            dtype="float64",
        )
    else:
        q_sorted[1] = max(q_sorted[1], q_sorted[0] + min_step)
        q_sorted[2] = max(q_sorted[2], q_sorted[1])
        q_sorted[3] = max(q_sorted[3], q_sorted[2])
        q_sorted[4] = max(q_sorted[4], q_sorted[3] + min_step)

    pt = float(np.clip(q_sorted[2], q_sorted[0], q_sorted[4]))
    return QuantileStep(
        step=step_idx,
        timestamp=ts,
        point=round(pt, 6),
        q10=round(float(q_sorted[0]), 6),
        q25=round(float(q_sorted[1]), 6),
        q50=round(float(q_sorted[2]), 6),
        q75=round(float(q_sorted[3]), 6),
        q90=round(float(q_sorted[4]), 6),
    )


def run_kit_forecast(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    import torch

    if len(req.history) < 2:
        raise HTTPException(
            status_code=422,
            detail="歷史棒數不足，KiT 至少需要 2 根 K 棒才能構成特徵",
        )

    t0 = time.perf_counter()
    merged = dict(runtime_params or {})
    merged.update(req.params)

    kit_api = _確保套件可匯入()

    model_variant = str(merged.get("model_variant", 預設權重變體) or 預設權重變體).strip()
    model_dir_override = merged.get("model_dir")
    auto_download = bool(merged.get("auto_download", False))

    timescale = _解析週期(req.timeframe, merged.get("timescale_override"))
    sample_count = max(4, min(64, int(merged.get("sample_count", 16))))
    steps = max(4, min(64, int(merged.get("steps", 16))))
    solver = str(merged.get("solver", "euler")).strip().lower()
    if solver not in ("euler", "heun"):
        raise HTTPException(status_code=422, detail=f"KiT 不支援解算子 {solver!r}，僅支援 euler/heun")
    precision = str(merged.get("precision", "bf16")).strip().lower()
    if precision not in ("bf16", "fp16", "fp32"):
        raise HTTPException(status_code=422, detail=f"KiT 不支援精度 {precision!r}，僅支援 bf16/fp16/fp32")
    chunk_size = max(1, min(256, int(merged.get("chunk_size", 32))))
    cfg_w = max(0.0, min(5.0, float(merged.get("cfg_w", 1.0))))
    hist_cfg_w = max(0.0, min(5.0, float(merged.get("hist_cfg_w", 1.0))))

    last_ts = req.history[-1].timestamp
    if merged.get("seed") is not None:
        seed = int(merged["seed"])
    else:
        seed_key = f"{req.symbol}|{timescale}|{int(last_ts.timestamp())}|{sample_count}|{steps}".encode("utf-8")
        seed = (zlib.crc32(seed_key) & 0x7FFFFFFF) or 101

    ckpt_path, inst_path, stats_path = _解析權重檔組(
        model_variant=model_variant,
        model_dir_override=str(model_dir_override) if model_dir_override else None,
        auto_download=auto_download,
    )

    use_cuda = req.execution_mode != "cpu" and torch.cuda.is_available()
    target_device: DeviceLiteral = (
        "remote" if req.execution_mode == "remote" else ("cuda" if use_cuda else "cpu")
    )
    torch_dev = "cuda:0" if target_device in ("cuda", "remote") and torch.cuda.is_available() else "cpu"

    try:
        bundle = _取得模型(ckpt_path, inst_path, stats_path, torch_dev, seed, kit_api)
    except torch.cuda.OutOfMemoryError:
        unload_kit_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _取得模型(ckpt_path, inst_path, stats_path, torch_dev, seed, kit_api)

    設定 = bundle["cfg"]
    正規 = bundle["stats"]
    標的表 = bundle["instruments"]
    視窗字典 = bundle["scale_windows"]

    market, sector_id, inst_id = _解析市場與嵌入(
        symbol=req.symbol,
        instruments=標的表,
        market_param=str(merged.get("market", "auto")),
        borrow_instrument=str(merged.get("borrow_instrument", "AAPL")),
        no_embedding=bool(merged.get("no_embedding", False)),
    )
    if inst_id < 0 or inst_id >= int(設定.model.inst_vocab) or sector_id < 0 or sector_id >= int(設定.model.sector_slots):
        raise HTTPException(
            status_code=422,
            detail=(
                f"標的嵌入索引超出權重範圍（sector={sector_id}/{設定.model.sector_slots}, "
                f"inst={inst_id}/{設定.model.inst_vocab}）"
            ),
        )

    std_lc, std_lh = 視窗字典.get(timescale, 預設視窗表[timescale])
    max_context = max(16, min(2048, int(merged.get("max_context", std_lc))))
    fit_ctx = bool(merged.get("fit_context_to_history", True))
    lc = min(max_context, max(len(req.history), 2)) if fit_ctx else max_context
    if merged.get("horizon_window") is not None:
        lh = max(req.horizon, min(256, int(merged["horizon_window"])))
    else:
        lh = max(req.horizon, std_lh)

    tz_convert = str(merged["tz_convert"]).strip() if merged.get("tz_convert") else None
    df = _轉為標準序列(req.history, tz_convert)
    warmup = int(math.ceil(12.0 * float(設定.data.vol_ema_half_life_days) * kit_api["bars_per_day"](market, timescale))) + 8
    歷史切片 = df.iloc[-(lc + warmup):]

    視窗 = kit_api["prepare_inference_window"](
        歷史切片,
        market,
        timescale,
        Lc=lc,
        Lh=lh,
        stats=正規,
        soft_clip_c=float(設定.data.soft_clip_c),
        half_life_days=float(設定.data.vol_ema_half_life_days),
        sector_id=sector_id,
        inst_id=inst_id,
    )

    def _取樣(run_dev: str, bnd: dict[str, Any]) -> Any:
        dev = torch.device(run_dev)
        if run_dev.startswith("cuda"):
            torch.cuda.reset_peak_memory_stats()
        return kit_api["flow_sample"](
            bnd["model"],
            視窗["x_ctx"],
            視窗["cond"],
            Lh=lh,
            steps=steps,
            solver=solver,
            n_paths=sample_count,
            cfg_w=cfg_w,
            hist_cfg_w=hist_cfg_w,
            generator=torch.Generator().manual_seed(seed),
            device=dev,
            chunk_size=chunk_size,
            precision=precision,
        )

    try:
        路徑群 = _取樣(torch_dev, bundle)
    except torch.cuda.OutOfMemoryError:
        unload_kit_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _取得模型(ckpt_path, inst_path, stats_path, torch_dev, seed, kit_api)
        路徑群 = _取樣(torch_dev, bundle)

    vram_mb = (
        round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)
        if torch_dev.startswith("cuda")
        else 0.0
    )

    特徵 = kit_api["denormalize_paths"](
        路徑群, market, timescale, 正規, c=float(設定.data.soft_clip_c)
    )[0]
    預測 = kit_api["paths_to_ohlcv"](
        特徵, 視窗["prev_close"], 視窗["prev_ema"], 視窗["half_life_bars"]
    )
    預收 = np.asarray(預測["close"], dtype="float64")[:, :req.horizon]
    有效列 = np.all(np.isfinite(預收) & (預收 > 0.0), axis=1)
    if not np.any(有效列):
        raise HTTPException(status_code=500, detail="KiT 取樣結果全數非有限值或非正數")
    預收 = 預收[有效列]

    last_close = float(req.history[-1].close)
    future_ts = infer_future_timestamps(req.history, req.timeframe, req.horizon)
    quantiles: list[QuantileStep] = []
    vol_forecast: list[float] = []
    for h in range(1, req.horizon + 1):
        col = 預收[:, h - 1]
        emp_qs = np.quantile(col, [0.10, 0.25, 0.50, 0.75, 0.90]).tolist()
        q_step = _嚴格分位步(h, future_ts[h - 1], emp_qs, last_close)
        quantiles.append(q_step)
        rel_sigma = max(1e-5, (q_step.q90 - q_step.q10) / (2.5631 * max(1e-4, last_close)))
        vol_forecast.append(round(rel_sigma, 6))

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="kline_foundation",
        quantiles=quantiles,
        sample_paths=[[round(float(v), 6) for v in row] for row in 預收.tolist()],
        volatility_forecast=vol_forecast,
        latency_ms=elapsed_ms,
        vram_peak_mb=vram_mb,
        device=target_device,
        is_mock=False,
    )


async def kit_live_predictor(req: PredictRequest, runtime_ctx: dict[str, Any]) -> PredictResponse:
    active_params = dict(runtime_ctx.get("active_params", {}))
    version = str(runtime_ctx.get("active_version", "1.0.0"))
    return await asyncio.to_thread(run_kit_forecast, req, active_params, version)
