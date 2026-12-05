from __future__ import annotations

import gc
import math
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
import numpy as np

from workers.common.base_worker import infer_future_timestamps
from workers.common.umac_schema import (
    DeviceLiteral,
    HistoryBar,
    PredictRequest,
    PredictResponse,
    QuantileStep,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
轉接根目錄 = REPO_ROOT / "models" / "4blora"

基座預設 = "Qwen/Qwen3-4B-Base"
基座修訂 = "906bfd4b4dc7f14ee4320094d8b41684abff8539"
轉接預設 = "qwen3-4b-lora-kbar"
回顧根數 = 60
漲跌門檻 = 10.0
類別字串 = "ABC"
提示範本 = (
    "微台 TMF8 連續60根5分K，從舊到新。"
    "欄位為相對前收點數、收減開、上影線、下影線、成交量。"
    "下一根相對本根收盤漲至少10點選A，跌至少10點選B，其餘選C。\n"
)
中位數漂移上限 = 0.025
常態倍數 = 8.0

_MODEL_LOCK = threading.Lock()
_LOADED_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}


def 組提示(棒群: list[HistoryBar]) -> str:
    if len(棒群) < 2:
        raise HTTPException(status_code=422, detail="歷史棒數不足，至少需要 2 根已收盤 K 棒才能構成特徵")
    使用 = 棒群[-(回顧根數 + 1):]
    收 = [round(float(b.close)) for b in 使用]
    開 = [round(float(b.open)) for b in 使用]
    高 = [round(float(b.high)) for b in 使用]
    低 = [round(float(b.low)) for b in 使用]
    量 = [round(float(b.volume)) for b in 使用]
    特徵: list[str] = []
    for i in range(1, len(使用)):
        特徵.append(",".join((
            str(收[i] - 收[i - 1]),
            str(收[i] - 開[i]),
            str(高[i] - max(開[i], 收[i])),
            str(min(開[i], 收[i]) - 低[i]),
            str(量[i]),
        )))
    while len(特徵) < 回顧根數:
        特徵.insert(0, 特徵[0])
    return 提示範本 + "\n".join(特徵[-回顧根數:]) + "\n答案："


def 歷史類別統計(棒群: list[HistoryBar]) -> tuple[dict[str, float], float]:
    收 = np.asarray([float(b.close) for b in 棒群], dtype="float64")
    差 = np.diff(收) if 收.size >= 2 else np.asarray([0.0], dtype="float64")
    漂移: dict[str, float] = {}
    for 類別 in 類別字串:
        if 類別 == "A":
            選取 = 差[差 >= 漲跌門檻]
            預設值 = 漲跌門檻
        elif 類別 == "B":
            選取 = 差[差 <= -漲跌門檻]
            預設值 = -漲跌門檻
        else:
            選取 = 差[(差 > -漲跌門檻) & (差 < 漲跌門檻)]
            預設值 = 0.0
        漂移[類別] = float(np.mean(選取)) if 選取.size else 預設值
    波動 = float(np.std(差, ddof=1)) if 差.size >= 2 else 0.0
    下限 = max(0.25 * 漲跌門檻, float(np.max(np.abs(差))) * 1e-3, float(np.mean(收)) * 1e-5)
    return 漂移, max(波動, 下限)


def _常態cdf(x: float, μ: float, σ: float) -> float:
    return 0.5 * (1.0 + math.erf((x - μ) / (σ * math.sqrt(2.0))))


def _混合分位數(權重: list[float], 均值: list[float], σ: float, 目標: list[float]) -> list[float]:
    下界 = min(均值) - 常態倍數 * σ - 1.0
    上界 = max(均值) + 常態倍數 * σ + 1.0
    結果: list[float] = []
    for 機率 in 目標:
        lo, hi = 下界, 上界
        for _ in range(80):
            mid = 0.5 * (lo + hi)
            cdf = sum(w * _常態cdf(mid, m, σ) for w, m in zip(權重, 均值))
            if cdf < 機率:
                lo = mid
            else:
                hi = mid
        結果.append(0.5 * (lo + hi))
    return 結果


def _嚴格遞增(值: list[float], 基準: float) -> list[float]:
    間距 = max(1e-6, abs(基準) * 1e-9)
    結果 = [值[0]]
    for v in 值[1:]:
        結果.append(max(v, 結果[-1] + 間距))
    return 結果


def _解析基座參數(基座名: str) -> dict[str, Any]:
    if "/" in 基座名 and not Path(基座名).expanduser().exists():
        return {"revision": 基座修訂}
    return {}


def _解析轉接目錄(轉接名: str) -> str:
    for 目錄 in (Path(轉接名).expanduser(), 轉接根目錄 / 轉接名):
        if (目錄 / "adapter_model.safetensors").is_file() and (目錄 / "adapter_config.json").is_file():
            return str(目錄)
    raise HTTPException(
        status_code=422,
        detail=f"找不到 PEFT 轉接權重: {轉接名}；請先執行 scripts/MLX轉PEFT.py 產出到 {轉接根目錄}",
    )


def _取得模型(基座名: str, 轉接目錄: str, 裝置: str) -> dict[str, Any]:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    鍵 = (基座名, 轉接目錄, 裝置)
    with _MODEL_LOCK:
        if 鍵 in _LOADED_CACHE:
            return _LOADED_CACHE[鍵]

        if _LOADED_CACHE:
            _LOADED_CACHE.clear()
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

        載入參數 = _解析基座參數(基座名)
        權重器 = AutoTokenizer.from_pretrained(基座名, **載入參數)
        權重器.padding_side = "left"
        try:
            模型 = AutoModelForCausalLM.from_pretrained(
                基座名, dtype=torch.bfloat16, attn_implementation="sdpa", **載入參數
            )
        except TypeError:
            模型 = AutoModelForCausalLM.from_pretrained(
                基座名, torch_dtype=torch.bfloat16, attn_implementation="sdpa", **載入參數
            )
        模型 = 模型.to(裝置)
        模型 = PeftModel.from_pretrained(模型, 轉接目錄)
        模型 = 模型.eval()
        for 參數 in 模型.parameters():
            參數.requires_grad_(False)

        類別id: list[int] = []
        for 類別 in 類別字串:
            編碼 = 權重器.encode(類別, add_special_tokens=False)
            if len(編碼) != 1:
                raise RuntimeError(f"類別 {類別} 在基座權重器不是單一代號，無法做受限解碼")
            類別id.append(int(編碼[0]))

        bundle = {
            "tokenizer": 權重器,
            "model": 模型,
            "class_ids": 類別id,
        }
        _LOADED_CACHE[鍵] = bundle
        return bundle


def unload_blora_models(_model_id: str | None = None) -> None:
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


def _取類別權重(
    bundle: dict[str, Any],
    提示: str,
    裝置: str,
    取樣數: int,
    每批: int,
    溫度: float,
    頂p: float,
    頂k: int,
) -> tuple[list[float], list[float]]:
    import torch

    權重器 = bundle["tokenizer"]
    模型 = bundle["model"]
    類別id = bundle["class_ids"]

    輸入 = 權重器(提示, add_special_tokens=False, return_tensors="pt").to(裝置)
    with torch.no_grad():
        輸出 = 模型(**輸入)
    對數 = 輸出.logits[0, -1, 類別id].to(torch.float32).cpu()

    if 溫度 <= 1e-6:
        計數 = torch.zeros(len(類別字串), dtype=torch.long)
        計數[int(torch.argmax(對數).item())] = 取樣數
    else:
        縮放 = 對數 / 溫度
        if 頂k > 0:
            k = max(1, min(頂k, len(類別字串)))
            閾值 = torch.topk(縮放, k).values[-1]
            縮放 = 縮放.masked_fill(縮放 < 閾值, float("-inf"))
        機率 = torch.softmax(縮放, dim=-1)
        if 頂p < 1.0:
            排序, 索引 = torch.sort(機率, descending=True)
            累積 = torch.cumsum(排序, dim=0)
            保留 = torch.ones_like(排序, dtype=torch.bool)
            保留[1:] = 累積[:-1] < 頂p
            篩選 = torch.zeros_like(機率, dtype=torch.bool)
            篩選[索引[保留]] = True
            機率 = 機率 * 篩選
        總和 = float(機率.sum())
        機率 = torch.full_like(機率, 1.0 / len(類別字串)) if 總和 <= 0.0 else 機率 / 總和
        計數 = torch.zeros(len(類別字串), dtype=torch.long)
        剩餘 = 取樣數
        while 剩餘 > 0:
            本次 = min(每批, 剩餘)
            抽到 = torch.multinomial(機率, 本次, replacement=True)
            計數 += torch.bincount(抽到, minlength=len(類別字串))
            剩餘 -= 本次
    經驗權重 = (計數.to(torch.float64) / float(取樣數)).tolist()
    確定權重 = torch.softmax(對數, dim=-1).tolist()
    return 經驗權重, 確定權重


def run_blora_forecast(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    import torch

    t0 = time.perf_counter()
    merged = dict(runtime_params or {})
    merged.update(req.params)

    基座名 = str(merged.get("model_variant", 基座預設) or 基座預設).strip()
    轉接名 = str(merged.get("lora_adapter", 轉接預設) or 轉接預設).strip()
    取樣數 = max(1, min(256, int(merged.get("sample_count", 32))))
    溫度 = max(0.0, min(2.0, float(merged.get("temperature", 1.0))))
    頂p = max(0.1, min(1.0, float(merged.get("top_p", 0.9))))
    頂k = max(0, min(3, int(merged.get("top_k", 0))))
    每批 = max(1, min(32, int(merged.get("sample_batch_size", 4))))
    脈絡根數 = max(回顧根數 + 1, min(2048, int(merged.get("max_context", 256))))

    用_cuda = req.execution_mode != "cpu" and torch.cuda.is_available()
    target_device: DeviceLiteral = (
        "remote" if req.execution_mode == "remote" else ("cuda" if 用_cuda else "cpu")
    )
    torch_dev = "cuda:0" if target_device in ("cuda", "remote") else "cpu"
    轉接目錄 = _解析轉接目錄(轉接名)

    try:
        bundle = _取得模型(基座名, 轉接目錄, torch_dev)
    except torch.cuda.OutOfMemoryError:
        unload_blora_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _取得模型(基座名, 轉接目錄, torch_dev)

    棒群 = req.history
    提示 = 組提示(棒群)
    統計棒 = 棒群[-脈絡根數:]
    漂移, 單根波動 = 歷史類別統計(統計棒)

    if target_device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    try:
        經驗權重, 確定權重 = _取類別權重(
            bundle, 提示, torch_dev, 取樣數, 每批, 溫度, 頂p, 頂k
        )
    except torch.cuda.OutOfMemoryError:
        unload_blora_models()
        target_device = "cpu"
        torch_dev = "cpu"
        bundle = _取得模型(基座名, 轉接目錄, torch_dev)
        經驗權重, 確定權重 = _取類別權重(
            bundle, 提示, torch_dev, 取樣數, 每批, 溫度, 頂p, 頂k
        )

    vram_mb = (
        round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)
        if target_device == "cuda"
        else 0.0
    )

    基準收盤 = float(棒群[-1].close)
    未來時間 = infer_future_timestamps(棒群, req.timeframe, req.horizon)
    漂移上限 = 中位數漂移上限 * abs(基準收盤)
    權重列 = [max(0.0, float(w)) for w in 經驗權重]
    總權重 = sum(權重列)
    if 總權重 <= 0.0:
        權重列 = [max(0.0, float(w)) for w in 確定權重]
        總權重 = sum(權重列) or 1.0
    權重列 = [w / 總權重 for w in 權重列]

    quantiles: list[QuantileStep] = []
    vol_forecast: list[float] = []
    sample_paths: list[list[float]] = []
    for 類別 in 類別字串:
        路徑 = []
        for h in range(1, req.horizon + 1):
            累計漂移 = max(-漂移上限, min(漂移上限, 漂移[類別] * h))
            路徑.append(round(基準收盤 + 累計漂移, 6))
        sample_paths.append(路徑)

    for h in range(1, req.horizon + 1):
        σ = 單根波動 * math.sqrt(h)
        均值: list[float] = []
        for 類別 in 類別字串:
            累計漂移 = max(-漂移上限, min(漂移上限, 漂移[類別] * h))
            均值.append(基準收盤 + 累計漂移)
        原始分位 = _混合分位數(權重列, 均值, σ, [0.10, 0.25, 0.50, 0.75, 0.90])
        分位 = _嚴格遞增(原始分位, 基準收盤)
        期望 = sum(w * m for w, m in zip(權重列, 均值))
        點值 = min(max(期望, 分位[0]), 分位[-1])
        分位步 = QuantileStep(
            step=h,
            timestamp=未來時間[h - 1],
            point=round(點值, 6),
            q10=round(分位[0], 6),
            q25=round(分位[1], 6),
            q50=round(分位[2], 6),
            q75=round(分位[3], 6),
            q90=round(分位[4], 6),
        )
        quantiles.append(分位步)
        rel_sigma = max(1e-5, (分位步.q90 - 分位步.q10) / (2.5631 * max(1e-4, abs(分位步.q50))))
        vol_forecast.append(round(rel_sigma, 6))

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="kline_foundation",
        quantiles=quantiles,
        sample_paths=sample_paths,
        volatility_forecast=vol_forecast,
        latency_ms=elapsed_ms,
        vram_peak_mb=vram_mb,
        device=target_device,
        is_mock=False,
    )


async def blora_live_predictor(req: PredictRequest, runtime_ctx: dict[str, Any]) -> PredictResponse:
    import asyncio

    active_params = dict(runtime_ctx.get("active_params", {}))
    version = str(runtime_ctx.get("active_version", "1.0.0"))
    return await asyncio.to_thread(run_blora_forecast, req, active_params, version)
