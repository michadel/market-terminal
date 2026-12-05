"""Real Kronos K-line Foundation Model engine (shiyu-coder/Kronos via HuggingFace NeoQuasar/Kronos-small/mini)."""

from __future__ import annotations

from datetime import timedelta
import gc
from pathlib import Path
import sys
import threading
import time
from typing import Any
import zlib

import numpy as np
import pandas as pd

from workers.common.base_worker import infer_future_timestamps
from workers.common.umac_schema import (
    DeviceLiteral,
    PredictRequest,
    PredictResponse,
    QuantileStep,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
KRONOS_REPO_DIR = REPO_ROOT / "third_party" / "Kronos"

_MODEL_LOCK = threading.Lock()
_LOADED_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _enforce_sorted_quantiles(
    step_idx: int,
    ts: Any,
    point: float,
    raw_quantiles: list[float],
) -> QuantileStep:
    q_arr = np.maximum(1e-4, np.asarray(raw_quantiles, dtype="float64"))
    q_sorted = np.maximum.accumulate(np.sort(q_arr))
    if q_sorted[-1] - q_sorted[0] < 1e-5:
        eps = max(1e-4, float(q_sorted[2]) * 0.0015 * (step_idx ** 0.5))
        q_sorted = np.array(
            [
                max(1e-4, q_sorted[2] - eps),
                max(1e-4, q_sorted[2] - 0.5 * eps),
                q_sorted[2],
                q_sorted[2] + 0.5 * eps,
                q_sorted[2] + eps,
            ],
            dtype="float64",
        )
    pt = float(np.clip(point, q_sorted[0], q_sorted[-1]))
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


def _ensure_kronos_importable() -> tuple[Any, Any, Any, Any]:
    if str(KRONOS_REPO_DIR) not in sys.path:
        sys.path.insert(0, str(KRONOS_REPO_DIR))
    try:
        from model import Kronos, KronosTokenizer  # type: ignore[import-not-found]
        from model.kronos import calc_time_stamps, sample_from_logits  # type: ignore[import-not-found]
    except Exception as exc:
        raise RuntimeError(
            f"Kronos upstream package unavailable under {KRONOS_REPO_DIR}. "
            f"Run scripts/setup_envs.ps1 -Only kronos. Error: {exc}"
        ) from exc
    return Kronos, KronosTokenizer, calc_time_stamps, sample_from_logits


def _resolve_tokenizer_repo(model_variant: str) -> str:
    if "mini" in model_variant.lower():
        return "NeoQuasar/Kronos-Tokenizer-2k"
    return "NeoQuasar/Kronos-Tokenizer-base"


def _get_kronos_bundle(model_variant: str, target_device: str) -> dict[str, Any]:
    import torch

    Kronos, KronosTokenizer, calc_time_stamps, sample_from_logits = _ensure_kronos_importable()
    cache_key = (model_variant, target_device)
    with _MODEL_LOCK:
        if cache_key in _LOADED_CACHE:
            return _LOADED_CACHE[cache_key]

        # Evict any other cached variant/device to stay strictly within single-GPU VRAM budget
        if _LOADED_CACHE:
            _LOADED_CACHE.clear()
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

        tok_repo = _resolve_tokenizer_repo(model_variant)
        tokenizer = KronosTokenizer.from_pretrained(tok_repo)
        model = Kronos.from_pretrained(model_variant)
        tokenizer = tokenizer.to(target_device).eval()
        model = model.to(target_device).eval()

        bundle = {
            "tokenizer": tokenizer,
            "model": model,
            "calc_time_stamps": calc_time_stamps,
            "sample_from_logits": sample_from_logits,
            "model_max_context": 2048 if "mini" in model_variant.lower() else 512,
        }
        _LOADED_CACHE[cache_key] = bundle
        return bundle


def unload_kronos_models(_model_id: str | None = None) -> None:
    """Release cached Kronos model & tokenizer tensors directly without copying weights back to CPU RAM."""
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


def run_kronos_forecast(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    """Run real shiyu-coder/Kronos Transformer autoregressive sampling returning raw sample_paths and quantiles."""
    import torch

    t0 = time.perf_counter()
    merged = dict(runtime_params or {})
    merged.update(req.params)

    model_variant = str(merged.get("model_variant", "NeoQuasar/Kronos-small")).strip()
    if model_variant not in ("NeoQuasar/Kronos-small", "NeoQuasar/Kronos-mini", "NeoQuasar/Kronos-base"):
        model_variant = "NeoQuasar/Kronos-small"

    sample_count = max(4, min(64, int(merged.get("sample_count", 32))))
    temperature = max(0.2, min(2.0, float(merged.get("temperature", merged.get("T", 1.1)))))
    top_p = max(0.5, min(1.0, float(merged.get("top_p", 0.98))))
    top_k = max(0, min(100, int(merged.get("top_k", 0))))
    req_context = max(32, min(2048, int(merged.get("max_context", 128))))
    clip_val = max(2.0, min(10.0, float(merged.get("clip", 5.0))))

    use_cuda = req.execution_mode != "cpu" and torch.cuda.is_available()
    target_device: DeviceLiteral = (
        "remote" if req.execution_mode == "remote" else ("cuda" if use_cuda else "cpu")
    )
    torch_dev = "cuda:0" if target_device == "cuda" else "cpu"

    try:
        bundle = _get_kronos_bundle(model_variant, torch_dev)
    except torch.cuda.OutOfMemoryError:
        unload_kronos_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _get_kronos_bundle(model_variant, torch_dev)

    tokenizer = bundle["tokenizer"]
    model = bundle["model"]
    calc_time_stamps = bundle["calc_time_stamps"]
    sample_from_logits = bundle["sample_from_logits"]
    arch_max_context = int(bundle["model_max_context"])
    eff_context = min(req_context, arch_max_context)

    bars = req.history[-eff_context:]
    last_ts = bars[-1].timestamp
    last_close = float(bars[-1].close)
    future_ts = infer_future_timestamps(bars, req.timeframe, req.horizon)

    x_ts = pd.Series([pd.Timestamp(b.timestamp).tz_localize(None) if pd.Timestamp(b.timestamp).tzinfo else pd.Timestamp(b.timestamp) for b in bars])
    y_ts = pd.Series([pd.Timestamp(ts).tz_localize(None) if pd.Timestamp(ts).tzinfo else pd.Timestamp(ts) for ts in future_ts])

    ohlcv_arr = np.array(
        [
            [
                float(b.open),
                float(b.high),
                float(b.low),
                float(b.close),
                float(b.volume),
                float(b.volume) * 0.25 * (float(b.open) + float(b.high) + float(b.low) + float(b.close)),
            ]
            for b in bars
        ],
        dtype="float32",
    )
    x_mean = np.mean(ohlcv_arr, axis=0)
    x_std = np.std(ohlcv_arr, axis=0)
    x_norm = np.clip((ohlcv_arr - x_mean) / (x_std + 1e-5), -clip_val, clip_val)

    x_stamp = calc_time_stamps(x_ts).to_numpy(dtype="float32")
    y_stamp = calc_time_stamps(y_ts).to_numpy(dtype="float32")

    seed_key = f"{req.symbol}|{req.timeframe}|{int(last_ts.timestamp())}|{sample_count}".encode("utf-8")
    seed_val = (zlib.crc32(seed_key) & 0x7FFFFFFF) or 101

    if target_device == "cuda":
        torch.cuda.reset_peak_memory_stats()

    sample_batch_size = max(1, min(8, int(merged.get("sample_batch_size", 4))))

    def _run_autoregressive(run_dev: str, bnd: dict[str, Any], path_count: int, path_offset: int) -> np.ndarray:
        tok = bnd["tokenizer"]
        mdl = bnd["model"]
        sfw = bnd["sample_from_logits"]
        max_ctx = int(bnd["model_max_context"])

        torch.manual_seed(seed_val + path_offset)
        if run_dev.startswith("cuda"):
            torch.cuda.manual_seed_all(seed_val + path_offset)

        with torch.no_grad():
            x_t = torch.from_numpy(x_norm).unsqueeze(0).repeat(path_count, 1, 1).to(run_dev)
            xs_t = torch.from_numpy(x_stamp).unsqueeze(0).repeat(path_count, 1, 1).to(run_dev)
            ys_t = torch.from_numpy(y_stamp).unsqueeze(0).repeat(path_count, 1, 1).to(run_dev)

            x_token = tok.encode(x_t, half=True)
            initial_seq_len = x_t.size(1)
            batch_size = x_token[0].size(0)
            total_seq_len = initial_seq_len + req.horizon
            full_stamp = torch.cat([xs_t, ys_t], dim=1)

            generated_pre = x_token[0].new_empty(batch_size, req.horizon)
            generated_post = x_token[1].new_empty(batch_size, req.horizon)

            pre_buffer = x_token[0].new_zeros(batch_size, max_ctx)
            post_buffer = x_token[1].new_zeros(batch_size, max_ctx)
            buffer_len = min(initial_seq_len, max_ctx)
            if buffer_len > 0:
                start_idx = max(0, initial_seq_len - max_ctx)
                pre_buffer[:, :buffer_len] = x_token[0][:, start_idx : start_idx + buffer_len]
                post_buffer[:, :buffer_len] = x_token[1][:, start_idx : start_idx + buffer_len]

            for step_i in range(req.horizon):
                current_seq_len = initial_seq_len + step_i
                window_len = min(current_seq_len, max_ctx)
                if current_seq_len <= max_ctx:
                    input_tokens = [pre_buffer[:, :window_len], post_buffer[:, :window_len]]
                else:
                    input_tokens = [pre_buffer, post_buffer]

                context_end = current_seq_len
                context_start = max(0, context_end - max_ctx)
                current_stamp = full_stamp[:, context_start:context_end, :].contiguous()

                s1_logits, context = mdl.decode_s1(input_tokens[0], input_tokens[1], current_stamp)
                s1_logits = s1_logits[:, -1, :]
                sample_pre = sfw(s1_logits, temperature=temperature, top_k=top_k, top_p=top_p, sample_logits=True)

                s2_logits = mdl.decode_s2(context, sample_pre)
                s2_logits = s2_logits[:, -1, :]
                sample_post = sfw(s2_logits, temperature=temperature, top_k=top_k, top_p=top_p, sample_logits=True)

                generated_pre[:, step_i] = sample_pre.squeeze(-1)
                generated_post[:, step_i] = sample_post.squeeze(-1)

                if current_seq_len < max_ctx:
                    pre_buffer[:, current_seq_len] = sample_pre.squeeze(-1)
                    post_buffer[:, current_seq_len] = sample_post.squeeze(-1)
                else:
                    pre_buffer.copy_(torch.roll(pre_buffer, shifts=-1, dims=1))
                    post_buffer.copy_(torch.roll(post_buffer, shifts=-1, dims=1))
                    pre_buffer[:, -1] = sample_pre.squeeze(-1)
                    post_buffer[:, -1] = sample_post.squeeze(-1)

            full_pre = torch.cat([x_token[0], generated_pre], dim=1)
            full_post = torch.cat([x_token[1], generated_post], dim=1)
            context_start = max(0, total_seq_len - max_ctx)
            dec_tokens = [
                full_pre[:, context_start:total_seq_len].contiguous(),
                full_post[:, context_start:total_seq_len].contiguous(),
            ]
            z = tok.decode(dec_tokens, half=True)
            # z shape: [sample_count, decoded_len, 6]; extract close price (col index 3) over last req.horizon steps
            close_norm = z[:, -req.horizon :, 3].detach().cpu().numpy().astype("float64")
            return np.maximum(1e-4, close_norm * (float(x_std[3]) + 1e-5) + float(x_mean[3]))

    def _sample_paths(run_dev: str, bnd: dict[str, Any]) -> np.ndarray:
        return np.concatenate([
            _run_autoregressive(run_dev, bnd, min(sample_batch_size, sample_count - offset), offset)
            for offset in range(0, sample_count, sample_batch_size)
        ], axis=0)

    try:
        paths = _sample_paths(torch_dev, bundle)
    except torch.cuda.OutOfMemoryError:
        unload_kronos_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _get_kronos_bundle(model_variant, torch_dev)
        paths = _sample_paths(torch_dev, bundle)

    vram_mb = (
        round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)
        if target_device == "cuda"
        else 0.0
    )

    quantiles: list[QuantileStep] = []
    vol_forecast: list[float] = []
    for h in range(1, req.horizon + 1):
        col = paths[:, h - 1]
        emp_qs = np.quantile(col, [0.10, 0.25, 0.50, 0.75, 0.90]).tolist()
        mean_pt = float(np.mean(col))
        q_step = _enforce_sorted_quantiles(h, future_ts[h - 1], mean_pt, emp_qs)
        quantiles.append(q_step)
        rel_sigma = max(1e-5, (q_step.q90 - q_step.q10) / (2.5631 * max(1e-4, last_close)))
        vol_forecast.append(round(rel_sigma, 6))

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="kline_foundation",
        quantiles=quantiles,
        sample_paths=[[round(float(v), 6) for v in row] for row in paths.tolist()],
        volatility_forecast=vol_forecast,
        latency_ms=elapsed_ms,
        vram_peak_mb=vram_mb,
        device=target_device,
        is_mock=False,
    )


async def kronos_live_predictor(req: PredictRequest, runtime_ctx: dict[str, Any]) -> PredictResponse:
    """Live UMAC predictor callback for kronos_worker."""
    import asyncio

    active_params = dict(runtime_ctx.get("active_params", {}))
    version = str(runtime_ctx.get("active_version", "1.0.0"))
    return await asyncio.to_thread(run_kronos_forecast, req, active_params, version)
