"""Fibonacci retracement reference entry price calculator with 1-year base detection & analyst targets."""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from typing import Any

import numpy as np
import pandas as pd

from gateway.core.data_feed import _ensure_ascii_ca_bundle, is_crypto_pair_symbol

logger = logging.getLogger(__name__)

FIB_RATIOS: tuple[float, ...] = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618)
FIB_LABELS: tuple[str, ...] = ("0", "0.236", "0.382", "0.5", "0.618", "0.786", "1", "1.618", "2.618")
_FIB_ARR = np.asarray(FIB_RATIOS, dtype="float64")
_IDX_ARR = np.arange(len(FIB_RATIOS), dtype="float64")

ABOVE_TARGET_CAP_GRID: float = 5.0  # 0.786 Fibonacci level

_TARGET_TTL_SEC = 21600.0  # 6 hours
_TARGET_CACHE_LOCK = threading.Lock()
_TARGET_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


def ratio_to_grid(r: np.ndarray | float) -> np.ndarray | float:
    """Map Fibonacci retracement ratio(s) to piecewise-linear grid index (0..8) with linear extrapolation."""
    arr = np.asarray(r, dtype="float64")
    scalar = arr.ndim == 0
    arr_1d = np.atleast_1d(arr)

    grid = np.interp(arr_1d, _FIB_ARR, _IDX_ARR)
    # Extrapolate below 0.0 using first step slope (1 / 0.236)
    low_mask = arr_1d < _FIB_ARR[0]
    if np.any(low_mask):
        low_slope = 1.0 / (_FIB_ARR[1] - _FIB_ARR[0])
        grid = np.where(low_mask, (arr_1d - _FIB_ARR[0]) * low_slope, grid)

    # Extrapolate above 2.618 using last step slope (1 / (2.618 - 1.618) = 1.0)
    high_mask = arr_1d > _FIB_ARR[-1]
    if np.any(high_mask):
        high_slope = 1.0 / (_FIB_ARR[-1] - _FIB_ARR[-2])
        grid = np.where(high_mask, _IDX_ARR[-1] + (arr_1d - _FIB_ARR[-1]) * high_slope, grid)

    return float(grid[0]) if scalar else grid


def grid_to_ratio(g: float) -> float:
    """Map grid index g back to Fibonacci ratio with piecewise-linear inverse interpolation."""
    gf = float(g)
    if not math.isfinite(gf):
        return 0.5
    if gf < _IDX_ARR[0]:
        low_slope = _FIB_ARR[1] - _FIB_ARR[0]
        return float(_FIB_ARR[0] + gf * low_slope)
    if gf > _IDX_ARR[-1]:
        high_slope = _FIB_ARR[-1] - _FIB_ARR[-2]
        return float(_FIB_ARR[-1] + (gf - _IDX_ARR[-1]) * high_slope)
    return float(np.interp(gf, _IDX_ARR, _FIB_ARR))


def round_clean_entry_price(price: float) -> float:
    """Round raw reference entry price to a clean order-book integer / step based on price magnitude."""
    p = float(price)
    if not math.isfinite(p) or p <= 0.0:
        return 0.0
    if p >= 2000.0:
        step = 100.0
    elif p >= 1000.0:
        step = 50.0
    elif p >= 200.0:
        step = 10.0
    elif p >= 50.0:
        step = 5.0
    elif p >= 10.0:
        step = 1.0
    elif p >= 1.0:
        step = 0.5
    else:
        return round(p, 4)
    rounded = round(p / step) * step
    return round(float(max(step if p >= 1.0 else 0.0001, rounded)), 4)


def _describe_grid_band(grid_val: float) -> str:
    """Describe the enclosing Fibonacci interval for a given grid coordinate."""
    if grid_val >= 6.0:
        return f"> 1.0 (高於目標價，約 {grid_to_ratio(grid_val):.3f})"
    if grid_val <= 0.0:
        return f"<= 0 (低於起漲點，約 {grid_to_ratio(grid_val):.3f})"
    lo_idx = max(0, min(len(FIB_LABELS) - 2, int(math.floor(grid_val))))
    hi_idx = lo_idx + 1
    return f"{FIB_LABELS[lo_idx]} ~ {FIB_LABELS[hi_idx]}"


def fetch_analyst_target_price(symbol: str, timeout_sec: float = 8.0) -> dict[str, Any] | None:
    """Fetch analyst consensus target prices via yfinance (with 6h cache and Windows ASCII CA bundle)."""
    sym = str(symbol or "").strip().upper()
    if not sym or is_crypto_pair_symbol(sym):
        return None
    if os.environ.get("QUANTGLASS_DISABLE_MACRO_NETWORK", "").strip().lower() in ("1", "true", "yes"):
        return None

    now = time.monotonic()
    with _TARGET_CACHE_LOCK:
        cached = _TARGET_CACHE.get(sym)
        if cached is not None and (now - cached[0]) < _TARGET_TTL_SEC:
            return cached[1]

    result: dict[str, Any] | None = None
    try:
        _ensure_ascii_ca_bundle()
        import yfinance as yf

        raw = yf.Ticker(sym).analyst_price_targets
        if isinstance(raw, dict) and raw:
            parsed: dict[str, float] = {}
            for k in ("mean", "median", "low", "high", "current"):
                v = raw.get(k)
                try:
                    fv = float(v)
                    if math.isfinite(fv) and fv > 0.0:
                        parsed[k] = round(fv, 4)
                except (TypeError, ValueError):
                    continue
            if parsed.get("mean") or parsed.get("median"):
                result = parsed
    except Exception as exc:
        logger.debug("Analyst target price fetch failed for %s: %s", sym, exc)
        result = None

    with _TARGET_CACHE_LOCK:
        if result is None and sym in _TARGET_CACHE and _TARGET_CACHE[sym][1] is not None:
            return _TARGET_CACHE[sym][1]
        _TARGET_CACHE[sym] = (now, result)
    return result


def compute_fib_entry_reference(
    daily_df: pd.DataFrame,
    symbol: str,
    target_price: float | None = None,
    base_price: float | None = None,
    analyst_targets: dict[str, Any] | None = None,
    half_year_days: int = 180,
) -> dict[str, Any]:
    """Compute Fibonacci retracement reference entry price from 1Y base and target price."""
    sym = str(symbol or "").strip().upper()
    if daily_df is None or daily_df.empty:
        return {
            "symbol": sym,
            "status": "no_data",
            "message": "尚無日線歷史資料，無法推算斐波那契參考開倉價位。",
            "analyst_targets": analyst_targets,
        }

    df = daily_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["timestamp", "high", "low", "close"]).sort_values("timestamp").reset_index(drop=True)
    if df.empty:
        return {
            "symbol": sym,
            "status": "no_data",
            "message": "日線資料無有效收盤價，無法推算斐波那契參考開倉價位。",
            "analyst_targets": analyst_targets,
        }

    now_ts = pd.Timestamp(df["timestamp"].iloc[-1])
    current_price = float(df["close"].iloc[-1])

    # 1. Resolve target price (Fib 1.0)
    resolved_target: float | None = None
    target_source = "none"
    if target_price is not None and math.isfinite(float(target_price)) and float(target_price) > 0.0:
        resolved_target = float(target_price)
        target_source = "user"
    elif isinstance(analyst_targets, dict):
        if analyst_targets.get("mean") and float(analyst_targets["mean"]) > 0.0:
            resolved_target = float(analyst_targets["mean"])
            target_source = "analyst_mean"
        elif analyst_targets.get("median") and float(analyst_targets["median"]) > 0.0:
            resolved_target = float(analyst_targets["median"])
            target_source = "analyst_median"

    # 2. Resolve 1-year takeoff low (Fib 0.0)
    base_date: str | None = None
    if base_price is not None and math.isfinite(float(base_price)) and float(base_price) > 0.0:
        resolved_base = float(base_price)
        base_source = "user"
    else:
        win_start = now_ts - pd.Timedelta(days=400)
        win_end = now_ts - pd.Timedelta(days=120)
        y_win = df[(df["timestamp"] >= win_start) & (df["timestamp"] <= win_end)]
        if len(y_win) < 10:
            y_win = df[df["timestamp"] >= (now_ts - pd.Timedelta(days=365))]
        if y_win.empty:
            y_win = df
        min_idx = y_win["low"].idxmin()
        min_row = y_win.loc[min_idx]
        resolved_base = float(min_row["low"])
        base_date = pd.Timestamp(min_row["timestamp"]).strftime("%Y-%m-%d")
        base_source = "auto_1y_low"

    if resolved_target is None:
        return {
            "symbol": sym,
            "status": "needs_target",
            "message": "此標的尚無自動分析師平均目標價（例如加密貨幣或台股 ETF），請手動填入目標價以計算開倉價位。",
            "current_price": round(current_price, 4),
            "base_price": round(resolved_base, 4),
            "base_date": base_date,
            "base_source": base_source,
            "target_price": None,
            "target_source": "none",
            "analyst_targets": analyst_targets,
        }

    if resolved_target <= resolved_base:
        return {
            "symbol": sym,
            "status": "invalid_range",
            "message": f"目標價 ({resolved_target:.2f}) 須高於起漲價位 ({resolved_base:.2f})，請調整目標價或手動指定起漲點。",
            "current_price": round(current_price, 4),
            "base_price": round(resolved_base, 4),
            "base_date": base_date,
            "base_source": base_source,
            "target_price": round(resolved_target, 4),
            "target_source": target_source,
            "analyst_targets": analyst_targets,
        }

    # 3. Extract half-year window and project onto Fibonacci grid
    half_start = now_ts - pd.Timedelta(days=int(max(30, half_year_days)))
    half_df = df[df["timestamp"] >= half_start]
    if len(half_df) < 10:
        half_df = df.tail(min(len(df), 126))

    span = resolved_target - resolved_base
    closes_half = half_df["close"].to_numpy(dtype="float64")
    r_c = (closes_half - resolved_base) / span
    g_c = np.asarray(ratio_to_grid(r_c), dtype="float64")

    mean_grid = float(np.mean(g_c))
    mean_ratio = float(grid_to_ratio(mean_grid))
    mean_price = float(resolved_base + mean_ratio * span)

    p15_grid = float(np.percentile(g_c, 15))
    p85_grid = float(np.percentile(g_c, 85))
    raw_swing_grids = max(0.0, p85_grid - p15_grid)
    swing_grids = float(np.clip(raw_swing_grids, 0.5, 2.5))
    half_swing_grids = 0.5 * swing_grids

    if mean_grid > ABOVE_TARGET_CAP_GRID:
        is_above_target_regime = True
        anchor_grid = ABOVE_TARGET_CAP_GRID
        anchor_label = "0.786 基準線（長期高於目標價封頂）"
    else:
        is_above_target_regime = False
        anchor_grid = mean_grid
        anchor_label = f"半年均線位置 ({mean_ratio:.3f})"

    entry_grid = max(0.0, anchor_grid - half_swing_grids)
    entry_ratio = float(grid_to_ratio(entry_grid))
    raw_entry_price = float(resolved_base + entry_ratio * span)
    recommended_entry_price = round_clean_entry_price(raw_entry_price)
    distance_to_spot_pct = ((recommended_entry_price - current_price) / max(1e-8, current_price)) * 100.0

    fib_levels = [
        {
            "ratio": float(r),
            "label": lbl,
            "price": round(float(resolved_base + float(r) * span), 4),
        }
        for r, lbl in zip(FIB_RATIOS, FIB_LABELS)
    ]

    daily_series = [
        {
            "timestamp": pd.Timestamp(row["timestamp"]).strftime("%Y-%m-%d"),
            "close": round(float(row["close"]), 4),
            "high": round(float(row["high"]), 4),
            "low": round(float(row["low"]), 4),
        }
        for row in half_df.to_dict(orient="records")
    ]

    mean_band_label = _describe_grid_band(mean_grid)
    rule_summary = (
        f"起漲點 {resolved_base:.2f} (0) → 目標價 {resolved_target:.2f} (1)；"
        f"近半年平均回測位於 {mean_band_label}，震盪幅度 {swing_grids:.2f} 格（半幅 {half_swing_grids:.2f} 格）。"
        f"基準採「{anchor_label}」扣減 {half_swing_grids:.2f} 格得精算價 {raw_entry_price:.2f}，"
        f"取整數參考開倉價 {recommended_entry_price:g}。"
    )

    return {
        "symbol": sym,
        "status": "ok",
        "current_price": round(current_price, 4),
        "base_price": round(resolved_base, 4),
        "base_date": base_date,
        "base_source": base_source,
        "target_price": round(resolved_target, 4),
        "target_source": target_source,
        "analyst_targets": analyst_targets,
        "half_year_bars": int(len(half_df)),
        "mean_grid": round(mean_grid, 4),
        "mean_ratio": round(mean_ratio, 4),
        "mean_price": round(mean_price, 4),
        "mean_band_label": mean_band_label,
        "swing_grids": round(swing_grids, 4),
        "half_swing_grids": round(half_swing_grids, 4),
        "is_above_target_regime": is_above_target_regime,
        "anchor_grid": round(anchor_grid, 4),
        "anchor_label": anchor_label,
        "entry_grid": round(entry_grid, 4),
        "entry_ratio": round(entry_ratio, 4),
        "raw_entry_price": round(raw_entry_price, 4),
        "recommended_entry_price": recommended_entry_price,
        "distance_to_spot_pct": round(distance_to_spot_pct, 2),
        "fib_levels": fib_levels,
        "daily_series": daily_series,
        "rule_summary": rule_summary,
    }
