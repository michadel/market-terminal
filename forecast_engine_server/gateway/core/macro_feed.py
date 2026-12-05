"""Strictly causal macro & cross-asset exogenous data feed for NeuralForecast (Zero Look-Ahead)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import logging
import os
import threading
import time
from typing import Any

import httpx
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

MACRO_BASE_COVARIATE_COLUMNS: tuple[str, ...] = (
    "macro_bond_spread",  # US 10Y-2Y Treasury Spread (FRED T10Y2Y, fallback ^TNX - ^IRX)
    "macro_ig_oas",       # ICE BofA US Corporate Investment Grade OAS (FRED BAMLC0A0CM)
    "macro_hy_oas",       # ICE BofA US High Yield Master II OAS (FRED BAMLH0A0HYM2)
    "macro_rsp_ret",      # Equal-Weight S&P 500 log-return (RSP)
    "macro_sp500_ret",    # S&P 500 log-return (^GSPC, fallback SPY)
    "macro_ndx100_ret",   # NASDAQ 100 log-return (^NDX, fallback QQQ)
    "macro_vix_log",      # CBOE VIX log-level (^VIX)
    "macro_gold_ret",     # Gold futures log-return (GC=F, fallback GLD)
    "macro_oil_ret",      # WTI Crude Oil futures log-return (CL=F, fallback USO)
    "macro_ppi_yoy",      # US PPI YoY log-change (FRED PPIACO, +45d release lag)
    "macro_cpi_yoy",      # US CPI YoY log-change (FRED CPIAUCSL, +45d release lag)
    "macro_stock_pe",     # Selected stock trailing P/E, shifted 45d after reported as-of date
)

# Continuous macro state/level/inflation series suitable for 1st & 2nd causal derivatives.
# Daily log-return series are already 1st derivatives of log-price and are intentionally excluded.
MACRO_DERIVATIVE_DAILY_COLUMNS: tuple[str, ...] = (
    "macro_bond_spread",
    "macro_ig_oas",
    "macro_hy_oas",
    "macro_vix_log",
)
MACRO_DERIVATIVE_MONTHLY_COLUMNS: tuple[str, ...] = (
    "macro_ppi_yoy",
    "macro_cpi_yoy",
)
MACRO_DERIVATIVE_BASE_COLUMNS: tuple[str, ...] = (
    MACRO_DERIVATIVE_DAILY_COLUMNS + MACRO_DERIVATIVE_MONTHLY_COLUMNS
)
MACRO_DERIVATIVE_COLUMNS: tuple[str, ...] = tuple(
    deriv_col
    for base_col in MACRO_DERIVATIVE_BASE_COLUMNS
    for deriv_col in (f"{base_col}_d1", f"{base_col}_d2")
)
MACRO_COVARIATE_COLUMNS: tuple[str, ...] = MACRO_BASE_COVARIATE_COLUMNS + MACRO_DERIVATIVE_COLUMNS

# Native-frequency multi-scale aggregates exported for tabular workers under `native_macro_*`
# (intentionally NOT prefixed with `macro_` or included in MACRO_COVARIATE_COLUMNS so TimeXer is untouched).
NATIVE_MACRO_RETURN_COLUMNS: tuple[str, ...] = (
    "macro_rsp_ret",
    "macro_sp500_ret",
    "macro_ndx100_ret",
    "macro_gold_ret",
    "macro_oil_ret",
)
NATIVE_MACRO_DAILY_LEVEL_COLUMNS: tuple[str, ...] = (
    "macro_bond_spread",
    "macro_ig_oas",
    "macro_hy_oas",
    "macro_vix_log",
)
NATIVE_MACRO_SLOW_LEVEL_COLUMNS: tuple[str, ...] = (
    "macro_ppi_yoy",
    "macro_cpi_yoy",
    "macro_stock_pe",
)
NATIVE_MACRO_AGGREGATE_COLUMNS: tuple[str, ...] = (
    tuple(
        key
        for col in NATIVE_MACRO_RETURN_COLUMNS
        for key in (f"native_macro_{col}_sum5", f"native_macro_{col}_sum20")
    )
    + tuple(
        key
        for col in (NATIVE_MACRO_DAILY_LEVEL_COLUMNS + NATIVE_MACRO_SLOW_LEVEL_COLUMNS)
        for key in (f"native_macro_{col}_chg5", f"native_macro_{col}_chg20")
    )
    + (
        "native_macro_breadth_5",
        "native_macro_breadth_20",
        "native_macro_credit_hy_ig_diff",
        "native_macro_credit_hy_ig_diff_chg5",
        "native_macro_credit_hy_ig_diff_chg20",
    )
)

_MACRO_DERIVATIVE_LABELS: dict[str, tuple[str, str]] = {
    "macro_bond_spread": ("10Y-2Y 美債利差", "pp/日"),
    "macro_ig_oas": ("投資級債利差 (IG OAS)", "pp/日"),
    "macro_hy_oas": ("高收益債利差 (HY OAS)", "pp/日"),
    "macro_vix_log": ("VIX 對數恐慌水準", "log/日"),
    "macro_cpi_yoy": ("美國 CPI 年增率", "YoY/月"),
    "macro_ppi_yoy": ("美國 PPI 年增率", "YoY/月"),
}

_YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}
_FRED_BASE_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
_YAHOO_CHART_BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"

_MARKET_TTL_SEC = 900.0   # 15 minutes
_FRED_TTL_SEC = 21600.0   # 6 hours
_MONTHLY_RELEASE_LAG_DAYS = 45

_CACHE_LOCK = threading.Lock()
_SERIES_CACHE: dict[str, tuple[float, pd.DataFrame]] = {}


def _fetch_fred_csv(series_id: str, timeout: float = 8.0) -> pd.DataFrame:
    """Fetch a daily or monthly FRED CSV series into DataFrame[timestamp, value]."""
    url = f"{_FRED_BASE_URL}{series_id}"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    if df.shape[1] < 2:
        return pd.DataFrame(columns=["timestamp", "value"])
    date_col, val_col = df.columns[0], df.columns[1]
    out = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(df[date_col], errors="coerce", utc=True),
            "value": pd.to_numeric(df[val_col], errors="coerce"),
        }
    )
    out = out.dropna(subset=["timestamp", "value"]).sort_values("timestamp").reset_index(drop=True)
    return out


def _fetch_yahoo_daily_close(symbols: tuple[str, ...], range_str: str = "10y", timeout: float = 10.0) -> pd.DataFrame:
    """Fetch daily closing prices from Yahoo Finance chart API with fallback symbol list."""
    base_ranges = ["10y", "5y", "2y"]
    if range_str and range_str != "max":
        range_candidates = list(dict.fromkeys([range_str, *base_ranges]))
    else:
        range_candidates = base_ranges
    with httpx.Client(timeout=timeout, headers=_YAHOO_HEADERS, follow_redirects=True) as client:
        for sym in symbols:
            for cand_range in range_candidates:
                try:
                    url = f"{_YAHOO_CHART_BASE}{sym}?range={cand_range}&interval=1d"
                    resp = client.get(url)
                    if resp.status_code != 200:
                        continue
                    payload = resp.json()
                    result = (payload.get("chart") or {}).get("result") or []
                    if not result:
                        continue
                    node = result[0]
                    ts_list = node.get("timestamp") or []
                    quote = ((node.get("indicators") or {}).get("quote") or [{}])[0]
                    closes = quote.get("close") or []
                    if not ts_list or len(ts_list) != len(closes):
                        continue
                    out = pd.DataFrame(
                        {
                            "timestamp": pd.to_datetime(ts_list, unit="s", utc=True).normalize(),
                            "value": pd.to_numeric(closes, errors="coerce"),
                        }
                    )
                    out = out.dropna(subset=["timestamp", "value"])
                    out = out[out["value"] > 0.0].drop_duplicates(subset=["timestamp"], keep="last")
                    out = out.sort_values("timestamp").reset_index(drop=True)
                    if len(out) >= 5:
                        spacing_days = out["timestamp"].diff().dt.total_seconds().median() / 86400.0
                        if pd.notna(spacing_days) and float(spacing_days) > 5.0:
                            logger.debug(
                                "Rejecting coarse Yahoo macro cadence for %s (%s): median spacing %.1fd",
                                sym,
                                cand_range,
                                float(spacing_days),
                            )
                            continue
                    if not out.empty:
                        return out
                except Exception as exc:
                    logger.debug("Yahoo macro fetch failed for %s (%s): %s", sym, cand_range, exc)
    return pd.DataFrame(columns=["timestamp", "value"])


def _fetch_yahoo_trailing_pe(symbol: str, timeout: float = 8.0) -> pd.DataFrame:
    """Fetch Yahoo P/E observations (quarterly/annual, with trailingPe fallback) as DataFrame[timestamp, value]."""
    now = pd.Timestamp.now(tz="UTC").ceil("D")
    start = now - pd.DateOffset(years=30)
    url = f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}"
    params = {
        "symbol": symbol,
        "type": "quarterlyPeRatio,annualPeRatio",
        "period1": int(start.timestamp()),
        "period2": int(now.timestamp()),
    }
    with httpx.Client(timeout=timeout, headers=_YAHOO_HEADERS, follow_redirects=True) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
    results = ((resp.json().get("timeseries") or {}).get("result") or [])
    observations: list[dict[str, Any]] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        for prio, key in enumerate(("annualPeRatio", "quarterlyPeRatio", "trailingPe")):
            for item in result.get(key) or []:
                if not isinstance(item, dict):
                    continue
                reported = item.get("reportedValue") or {}
                value = reported.get("raw")
                date = item.get("asOfDate")
                if value is not None and date:
                    observations.append({"timestamp": date, "value": value, "_priority": prio})
    if not observations:
        return pd.DataFrame(columns=["timestamp", "value"])
    out = pd.DataFrame(observations)
    out["timestamp"] = pd.to_datetime(out["timestamp"], errors="coerce", utc=True)
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    out = out.dropna(subset=["timestamp", "value"])
    out = out[out["value"].abs() <= 1000.0]
    return (
        out.sort_values(["timestamp", "_priority"])
        .drop_duplicates("timestamp", keep="last")
        .drop(columns=["_priority"])
        .reset_index(drop=True)
    )


def _get_cached_series(key: str, ttl_sec: float, fetcher: Any) -> pd.DataFrame:
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _SERIES_CACHE.get(key)
        if cached is not None and (now - cached[0]) < ttl_sec:
            return cached[1]
    try:
        df = fetcher()
    except Exception as exc:
        logger.warning("Macro series fetch failed for %s: %s", key, exc)
        df = pd.DataFrame(columns=["timestamp", "value"])
    with _CACHE_LOCK:
        if df.empty and key in _SERIES_CACHE:
            return _SERIES_CACHE[key][1]
        _SERIES_CACHE[key] = (now, df)
    return df


def _to_daily_log_return(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty or len(df) < 2:
        return pd.DataFrame(columns=["timestamp", "value"])
    vals = df["value"].to_numpy(dtype="float64")
    rets = np.zeros(len(vals), dtype="float64")
    rets[1:] = np.clip(np.diff(np.log(np.maximum(1e-8, vals))), -0.25, 0.25)
    return pd.DataFrame({"timestamp": df["timestamp"].copy(), "value": rets})


def _to_monthly_yoy_lagged(df: pd.DataFrame, lag_days: int = _MONTHLY_RELEASE_LAG_DAYS) -> pd.DataFrame:
    """Compute YoY log-change and shift observation dates forward by publication lag to prevent look-ahead."""
    if df.empty or len(df) < 13:
        return pd.DataFrame(columns=["timestamp", "value"])
    vals = df["value"].to_numpy(dtype="float64")
    yoy = np.full(len(vals), np.nan, dtype="float64")
    yoy[12:] = np.clip(np.log(np.maximum(1e-8, vals[12:]) / np.maximum(1e-8, vals[:-12])), -0.5, 0.5)
    out = pd.DataFrame(
        {
            "timestamp": df["timestamp"] + pd.Timedelta(days=lag_days),
            "value": yoy,
        }
    )
    return out.dropna(subset=["timestamp", "value"]).sort_values("timestamp").reset_index(drop=True)


def _fetch_fred_clipped_level(series_id: str, lo: float, hi: float) -> pd.DataFrame:
    """Fetch a daily FRED level series and clip values to finite domain bounds."""
    df = _fetch_fred_csv(series_id)
    if not df.empty:
        df["value"] = np.clip(df["value"].to_numpy(dtype="float64"), lo, hi)
    return df


def _fetch_bond_spread_series() -> pd.DataFrame:
    """Fetch 10Y-2Y Treasury spread (FRED T10Y2Y), falling back to Yahoo ^TNX - ^IRX."""
    df = _fetch_fred_csv("T10Y2Y")
    if not df.empty:
        df["value"] = np.clip(df["value"].to_numpy(dtype="float64"), -5.0, 5.0)
        return df
    tnx = _fetch_yahoo_daily_close(("^TNX",))
    irx = _fetch_yahoo_daily_close(("^IRX",))
    if tnx.empty or irx.empty:
        return pd.DataFrame(columns=["timestamp", "value"])
    merged = pd.merge(tnx, irx, on="timestamp", suffixes=("_10y", "_3m")).sort_values("timestamp")
    if merged.empty:
        return pd.DataFrame(columns=["timestamp", "value"])
    spread = np.clip(
        merged["value_10y"].to_numpy(dtype="float64") - merged["value_3m"].to_numpy(dtype="float64"),
        -5.0,
        5.0,
    )
    return pd.DataFrame({"timestamp": merged["timestamp"].reset_index(drop=True), "value": spread})


def _load_all_macro_series(symbol: str | None = None) -> dict[str, pd.DataFrame]:
    """Fetch and cache strictly causal macro, cross-asset, and optional stock valuation series."""
    if os.environ.get("QUANTGLASS_DISABLE_MACRO_NETWORK", "").strip().lower() in ("1", "true", "yes"):
        return {col: pd.DataFrame(columns=["timestamp", "value"]) for col in MACRO_BASE_COVARIATE_COLUMNS}

    tasks: dict[str, tuple[float, Any]] = {
        "macro_bond_spread": (_FRED_TTL_SEC, _fetch_bond_spread_series),
        "macro_ig_oas": (_FRED_TTL_SEC, lambda: _fetch_fred_clipped_level("BAMLC0A0CM", 0.0, 20.0)),
        "macro_hy_oas": (_FRED_TTL_SEC, lambda: _fetch_fred_clipped_level("BAMLH0A0HYM2", 0.0, 35.0)),
        "macro_rsp_ret": (_MARKET_TTL_SEC, lambda: _to_daily_log_return(_fetch_yahoo_daily_close(("RSP",)))),
        "macro_sp500_ret": (_MARKET_TTL_SEC, lambda: _to_daily_log_return(_fetch_yahoo_daily_close(("^GSPC", "SPY")))),
        "macro_ndx100_ret": (_MARKET_TTL_SEC, lambda: _to_daily_log_return(_fetch_yahoo_daily_close(("^NDX", "QQQ")))),
        "macro_vix_log": (
            _MARKET_TTL_SEC,
            lambda: _transform_vix_log(_fetch_yahoo_daily_close(("^VIX",))),
        ),
        "macro_gold_ret": (_MARKET_TTL_SEC, lambda: _to_daily_log_return(_fetch_yahoo_daily_close(("GC=F", "GLD")))),
        "macro_oil_ret": (_MARKET_TTL_SEC, lambda: _to_daily_log_return(_fetch_yahoo_daily_close(("CL=F", "USO")))),
        "macro_ppi_yoy": (_FRED_TTL_SEC, lambda: _to_monthly_yoy_lagged(_fetch_fred_csv("PPIACO"))),
        "macro_cpi_yoy": (_FRED_TTL_SEC, lambda: _to_monthly_yoy_lagged(_fetch_fred_csv("CPIAUCSL"))),
    }
    results: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_map = {
            col: pool.submit(_get_cached_series, col, ttl, fn)
            for col, (ttl, fn) in tasks.items()
        }
        for col, fut in future_map.items():
            try:
                results[col] = fut.result(timeout=12.0)
            except Exception as exc:
                logger.warning("Macro covariate %s timed out or failed: %s", col, exc)
                results[col] = pd.DataFrame(columns=["timestamp", "value"])
        if symbol:
            symbol_key = symbol.strip().upper()
            if not symbol_key.endswith(("-USDT", "-USDC", "-BUSD", "-FDUSD", "-TUSD", "-DAI", "-BTC", "-ETH", "-BNB", "-SOL")):
                pe_future = pool.submit(
                    _get_cached_series,
                    f"macro_stock_pe:{symbol_key}",
                    _FRED_TTL_SEC,
                    lambda: _fetch_yahoo_trailing_pe(symbol_key),
                )
                try:
                    results["macro_stock_pe"] = pe_future.result(timeout=12.0)
                except Exception as exc:
                    logger.warning("Macro covariate macro_stock_pe timed out or failed: %s", exc)
                    results["macro_stock_pe"] = pd.DataFrame(columns=["timestamp", "value"])
    return results


def _transform_vix_log(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["timestamp", "value"])
    return pd.DataFrame(
        {
            "timestamp": df["timestamp"].copy(),
            "value": np.log(np.maximum(1.0, df["value"].to_numpy(dtype="float64"))),
        }
    )


def _compute_causal_derivatives(
    df: pd.DataFrame,
    step: int,
    normalize_by_step: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compute strictly causal 1st (velocity) and 2nd (acceleration) finite-difference derivatives on native frequency."""
    empty = pd.DataFrame(columns=["timestamp", "value"])
    if df is None or df.empty:
        return empty, empty.copy()
    clean = df[["timestamp", "value"]].copy()
    clean["timestamp"] = pd.to_datetime(clean["timestamp"], errors="coerce", utc=True)
    clean["value"] = pd.to_numeric(clean["value"], errors="coerce")
    clean = clean.dropna(subset=["timestamp", "value"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
    if clean.empty:
        return empty, empty.copy()

    vals = clean["value"].to_numpy(dtype="float64")
    n_obs = len(vals)
    denom = float(step) if normalize_by_step else 1.0
    d1 = np.zeros(n_obs, dtype="float64")
    d2 = np.zeros(n_obs, dtype="float64")
    if n_obs > step:
        d1[step:] = (vals[step:] - vals[:-step]) / denom
        d2[step:] = (d1[step:] - d1[:-step]) / denom

    d1 = np.where(np.isfinite(d1), np.clip(d1, -10.0, 10.0), 0.0)
    d2 = np.where(np.isfinite(d2), np.clip(d2, -10.0, 10.0), 0.0)
    return (
        pd.DataFrame({"timestamp": clean["timestamp"].copy(), "value": d1}),
        pd.DataFrame({"timestamp": clean["timestamp"].copy(), "value": d2}),
    )


def _clean_native_series(df: pd.DataFrame | None) -> pd.DataFrame:
    """Sanitize and deduplicate a native-frequency macro series sorted ascending by UTC timestamp."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["timestamp", "value"])
    clean = df[["timestamp", "value"]].copy()
    clean["timestamp"] = pd.to_datetime(clean["timestamp"], errors="coerce", utc=True).dt.as_unit("ns")
    clean["value"] = pd.to_numeric(clean["value"], errors="coerce")
    return (
        clean.dropna(subset=["timestamp", "value"])
        .sort_values("timestamp")
        .drop_duplicates("timestamp", keep="last")
        .reset_index(drop=True)
    )


def _transform_stock_pe_native(df: pd.DataFrame | None) -> pd.DataFrame:
    """Apply +45d release lag and log1p valuation transform to raw P/E observations."""
    clean = _clean_native_series(df)
    if clean.empty:
        return clean
    clean["timestamp"] = clean["timestamp"] + pd.DateOffset(days=_MONTHLY_RELEASE_LAG_DAYS)
    pe = clean["value"].to_numpy(dtype="float64")
    clean["value"] = np.where(pe > 0.0, np.log1p(np.clip(pe, 0.0, 200.0)), 0.0)
    return clean.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)


def _align_native_pair(df_a: pd.DataFrame, df_b: pd.DataFrame) -> pd.DataFrame:
    """Strictly causally align two native-frequency series onto their union timestamp grid."""
    if df_a.empty or df_b.empty:
        return pd.DataFrame(columns=["timestamp", "value_a", "value_b"])
    left = df_a[["timestamp", "value"]].rename(columns={"value": "value_a"}).copy()
    right = df_b[["timestamp", "value"]].rename(columns={"value": "value_b"}).copy()
    left["timestamp"] = pd.to_datetime(left["timestamp"], utc=True).dt.as_unit("ns")
    right["timestamp"] = pd.to_datetime(right["timestamp"], utc=True).dt.as_unit("ns")
    left = left.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
    right = right.sort_values("timestamp").drop_duplicates("timestamp", keep="last")

    union_ts = pd.DataFrame(
        {
            "timestamp": pd.concat([left["timestamp"], right["timestamp"]], ignore_index=True)
            .drop_duplicates()
            .sort_values()
            .reset_index(drop=True)
        }
    )
    merged = pd.merge_asof(union_ts, left, on="timestamp", direction="backward")
    merged = pd.merge_asof(merged, right, on="timestamp", direction="backward")
    return merged.dropna(subset=["value_a", "value_b"]).reset_index(drop=True)


def _align_macro_frame(
    mdf: pd.DataFrame | None,
    col: str,
    target_df: pd.DataFrame,
    is_intraday: bool,
    apply_pe_transform: bool = True,
) -> list[float]:
    n = len(target_df)
    if mdf is None or mdf.empty:
        return [0.0] * n
    aligned_src = mdf[["timestamp", "value"]].copy()
    aligned_src["timestamp"] = pd.to_datetime(aligned_src["timestamp"], utc=True).dt.as_unit("ns")
    if col == "macro_stock_pe" and apply_pe_transform:
        aligned_src["timestamp"] = aligned_src["timestamp"] + pd.DateOffset(days=_MONTHLY_RELEASE_LAG_DAYS)
        pe = aligned_src["value"].to_numpy(dtype="float64")
        aligned_src["value"] = np.where(pe > 0.0, np.log1p(np.clip(pe, 0.0, 200.0)), 0.0)
    # Daily market series: on intraday timeframes, make day D close visible only after US close (21:00 UTC)
    if is_intraday and col not in ("macro_ppi_yoy", "macro_cpi_yoy"):
        aligned_src["timestamp"] = aligned_src["timestamp"].dt.normalize() + pd.Timedelta(hours=21)
    aligned_src = aligned_src.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last")

    merged = pd.merge_asof(
        target_df,
        aligned_src,
        on="timestamp",
        direction="backward",
    )
    vals = pd.to_numeric(merged["value"], errors="coerce").fillna(0.0).to_numpy(dtype="float64")
    vals = np.where(np.isfinite(vals), vals, 0.0)
    return [round(float(v), 6) for v in vals.tolist()]


def build_causal_macro_covariates(
    timestamps: pd.Series | list[Any],
    timeframe: str = "1d",
    symbol: str | None = None,
) -> dict[str, list[float]]:
    """Align macro, cross-asset, causal 1st/2nd derivatives, and native daily aggregates strictly causally.

    For intraday target bars (1m..4h), daily market close timestamps are shifted to 21:00 UTC
    (post US close) so day D's daily close is never visible during day D's intraday bars.
    Monthly CPI/PPI series are shifted forward by +45 days to account for BLS release lag.
    Stock trailing P/E observations are also shifted forward by 45 days.
    1st/2nd derivatives and multi-scale `native_macro_*` aggregates are computed on native
    observation frequency BEFORE intraday 21:00 UTC alignment.
    """
    ts_utc = pd.to_datetime(pd.Series(timestamps), utc=True).dt.as_unit("ns").reset_index(drop=True)
    n = len(ts_utc)
    if n == 0:
        return {col: [] for col in (MACRO_COVARIATE_COLUMNS + NATIVE_MACRO_AGGREGATE_COLUMNS)}

    is_intraday = timeframe.strip().lower() in ("1m", "5m", "15m", "1h", "4h")
    target_df = pd.DataFrame({"timestamp": ts_utc})
    raw_series = _load_all_macro_series(symbol)

    out: dict[str, list[float]] = {}
    clean_series: dict[str, pd.DataFrame] = {}
    for col in MACRO_BASE_COVARIATE_COLUMNS:
        mdf = raw_series.get(col)
        clean_series[col] = _clean_native_series(mdf)
        out[col] = _align_macro_frame(mdf, col, target_df, is_intraday)
        if col in MACRO_DERIVATIVE_BASE_COLUMNS:
            is_monthly = col in MACRO_DERIVATIVE_MONTHLY_COLUMNS
            step = 1 if is_monthly else 5
            d1_df, d2_df = _compute_causal_derivatives(mdf, step=step, normalize_by_step=not is_monthly)
            out[f"{col}_d1"] = _align_macro_frame(d1_df, col, target_df, is_intraday)
            out[f"{col}_d2"] = _align_macro_frame(d2_df, col, target_df, is_intraday)

    native_sum5_dfs: dict[str, pd.DataFrame] = {}
    native_sum20_dfs: dict[str, pd.DataFrame] = {}
    for col in NATIVE_MACRO_RETURN_COLUMNS:
        cdf = clean_series[col]
        if cdf.empty:
            sum5_df = cdf
            sum20_df = cdf
        else:
            sum5_df = pd.DataFrame(
                {
                    "timestamp": cdf["timestamp"],
                    "value": cdf["value"].rolling(5, min_periods=1).sum().fillna(0.0),
                }
            )
            sum20_df = pd.DataFrame(
                {
                    "timestamp": cdf["timestamp"],
                    "value": cdf["value"].rolling(20, min_periods=1).sum().fillna(0.0),
                }
            )
        native_sum5_dfs[col] = sum5_df
        native_sum20_dfs[col] = sum20_df
        out[f"native_macro_{col}_sum5"] = _align_macro_frame(sum5_df, col, target_df, is_intraday)
        out[f"native_macro_{col}_sum20"] = _align_macro_frame(sum20_df, col, target_df, is_intraday)

    for col in NATIVE_MACRO_DAILY_LEVEL_COLUMNS:
        cdf = clean_series[col]
        if cdf.empty:
            chg5_df = cdf
            chg20_df = cdf
        else:
            chg5_df = pd.DataFrame({"timestamp": cdf["timestamp"], "value": cdf["value"].diff(5).fillna(0.0)})
            chg20_df = pd.DataFrame({"timestamp": cdf["timestamp"], "value": cdf["value"].diff(20).fillna(0.0)})
        out[f"native_macro_{col}_chg5"] = _align_macro_frame(chg5_df, col, target_df, is_intraday)
        out[f"native_macro_{col}_chg20"] = _align_macro_frame(chg20_df, col, target_df, is_intraday)

    for col in NATIVE_MACRO_SLOW_LEVEL_COLUMNS:
        if col == "macro_stock_pe":
            cdf = _transform_stock_pe_native(clean_series[col])
            apply_pe = False
        else:
            cdf = clean_series[col]
            apply_pe = True
        if cdf.empty:
            chg5_df = cdf
            chg20_df = cdf
        else:
            chg5_df = pd.DataFrame({"timestamp": cdf["timestamp"], "value": cdf["value"].diff(1).fillna(0.0)})
            chg20_df = pd.DataFrame({"timestamp": cdf["timestamp"], "value": cdf["value"].diff(3).fillna(0.0)})
        out[f"native_macro_{col}_chg5"] = _align_macro_frame(
            chg5_df, col, target_df, is_intraday, apply_pe_transform=apply_pe
        )
        out[f"native_macro_{col}_chg20"] = _align_macro_frame(
            chg20_df, col, target_df, is_intraday, apply_pe_transform=apply_pe
        )

    b5_pair = _align_native_pair(native_sum5_dfs["macro_rsp_ret"], native_sum5_dfs["macro_sp500_ret"])
    b5_df = (
        pd.DataFrame({"timestamp": b5_pair["timestamp"], "value": b5_pair["value_a"] - b5_pair["value_b"]})
        if not b5_pair.empty
        else pd.DataFrame(columns=["timestamp", "value"])
    )
    out["native_macro_breadth_5"] = _align_macro_frame(b5_df, "native_macro_breadth_5", target_df, is_intraday)

    b20_pair = _align_native_pair(native_sum20_dfs["macro_rsp_ret"], native_sum20_dfs["macro_sp500_ret"])
    b20_df = (
        pd.DataFrame({"timestamp": b20_pair["timestamp"], "value": b20_pair["value_a"] - b20_pair["value_b"]})
        if not b20_pair.empty
        else pd.DataFrame(columns=["timestamp", "value"])
    )
    out["native_macro_breadth_20"] = _align_macro_frame(b20_df, "native_macro_breadth_20", target_df, is_intraday)

    cr_pair = _align_native_pair(clean_series["macro_hy_oas"], clean_series["macro_ig_oas"])
    if cr_pair.empty:
        out["native_macro_credit_hy_ig_diff"] = [0.0] * n
        out["native_macro_credit_hy_ig_diff_chg5"] = [0.0] * n
        out["native_macro_credit_hy_ig_diff_chg20"] = [0.0] * n
    else:
        cr_diff = cr_pair["value_a"] - cr_pair["value_b"]
        cr_df = pd.DataFrame({"timestamp": cr_pair["timestamp"], "value": cr_diff})
        cr_chg5_df = pd.DataFrame({"timestamp": cr_pair["timestamp"], "value": cr_diff.diff(5).fillna(0.0)})
        cr_chg20_df = pd.DataFrame({"timestamp": cr_pair["timestamp"], "value": cr_diff.diff(20).fillna(0.0)})
        out["native_macro_credit_hy_ig_diff"] = _align_macro_frame(
            cr_df, "native_macro_credit_hy_ig_diff", target_df, is_intraday
        )
        out["native_macro_credit_hy_ig_diff_chg5"] = _align_macro_frame(
            cr_chg5_df, "native_macro_credit_hy_ig_diff", target_df, is_intraday
        )
        out["native_macro_credit_hy_ig_diff_chg20"] = _align_macro_frame(
            cr_chg20_df, "native_macro_credit_hy_ig_diff", target_df, is_intraday
        )

    return out


def _classify_derivative_regime(d1: float | None, d2: float | None, eps: float = 1e-5) -> str:
    """Classify macro momentum phase from 1st derivative (velocity) and 2nd derivative (acceleration)."""
    if d1 is None or not np.isfinite(d1):
        return "無資料"
    d2_val = 0.0 if (d2 is None or not np.isfinite(d2)) else float(d2)
    if d1 > eps:
        return "加速上行" if d2_val > eps else "上行趨緩"
    if d1 < -eps:
        return "加速下行" if d2_val < -eps else "下行趨緩"
    return "持平"


def _classify_credit_regime(hy_oas: float | None, ig_oas: float | None) -> str:
    """Classify credit risk regime from HY OAS (BAMLH0A0HYM2) and IG OAS (BAMLC0A0CM)."""
    if hy_oas is None or not np.isfinite(hy_oas):
        if ig_oas is None or not np.isfinite(ig_oas):
            return "無即時資料"
        if ig_oas < 1.0:
            return "寬鬆 (<1.0% IG)"
        if ig_oas <= 1.5:
            return "正常 (1.0–1.5% IG)"
        return "警戒 (>1.5% IG)"
    if hy_oas < 3.5:
        return "寬鬆 (<3.5% HY)"
    if hy_oas <= 4.5:
        return "正常 (3.5–4.5% HY)"
    if hy_oas <= 6.0:
        return "警戒 (4.5–6.0% HY)"
    return "緊縮 (>6.0% HY)"


def get_latest_macro_snapshot(symbol: str | None = None) -> dict[str, Any]:
    """Return latest causal macro, cross-asset, derivative momentum, and FRED credit-risk readings."""
    raw_series = _load_all_macro_series(symbol)
    indicators: dict[str, dict[str, Any]] = {}
    derivatives: list[dict[str, Any]] = []

    for col in MACRO_BASE_COVARIATE_COLUMNS:
        mdf = raw_series.get(col)
        if mdf is None or mdf.empty:
            continue
        clean = mdf.dropna(subset=["timestamp", "value"]).sort_values("timestamp").reset_index(drop=True)
        if clean.empty:
            continue
        vals = pd.to_numeric(clean["value"], errors="coerce").dropna().to_numpy(dtype="float64")
        if vals.size == 0:
            continue
        latest_val = float(vals[-1])
        chg_5 = float(latest_val - vals[-6]) if vals.size >= 6 else None
        chg_20 = float(latest_val - vals[-21]) if vals.size >= 21 else None
        ts = pd.to_datetime(clean["timestamp"].iloc[-1], utc=True)
        if col == "macro_stock_pe":
            as_of = (ts + pd.DateOffset(days=_MONTHLY_RELEASE_LAG_DAYS)).strftime("%Y-%m-%d")
        else:
            as_of = ts.strftime("%Y-%m-%d")

        entry: dict[str, Any] = {
            "latest": round(latest_val, 6),
            "as_of": as_of,
            "chg_5": round(chg_5, 6) if chg_5 is not None else None,
            "chg_20": round(chg_20, 6) if chg_20 is not None else None,
        }
        if col == "macro_vix_log":
            vix_level = float(np.exp(latest_val))
            entry["vix_level"] = round(vix_level, 2)

        if col in MACRO_DERIVATIVE_BASE_COLUMNS:
            is_monthly = col in MACRO_DERIVATIVE_MONTHLY_COLUMNS
            step = 1 if is_monthly else 5
            d1_df, d2_df = _compute_causal_derivatives(clean, step=step, normalize_by_step=not is_monthly)
            d1_val = float(d1_df["value"].iloc[-1]) if (not d1_df.empty and len(vals) > step) else None
            d2_val = float(d2_df["value"].iloc[-1]) if (not d2_df.empty and len(vals) > 2 * step) else None
            d_regime = _classify_derivative_regime(d1_val, d2_val)
            label, unit_str = _MACRO_DERIVATIVE_LABELS.get(col, (col, ""))
            entry["d1"] = round(d1_val, 6) if d1_val is not None else None
            entry["d2"] = round(d2_val, 6) if d2_val is not None else None
            entry["d1_unit"] = unit_str
            entry["momentum_regime"] = d_regime
            derivatives.append(
                {
                    "key": col,
                    "label": label,
                    "latest": round(entry.get("vix_level", latest_val), 4) if col == "macro_vix_log" else round(latest_val, 4),
                    "d1": round(d1_val, 6) if d1_val is not None else None,
                    "d2": round(d2_val, 6) if d2_val is not None else None,
                    "unit": unit_str,
                    "regime": d_regime,
                    "as_of": as_of,
                }
            )
        indicators[col] = entry

    ig_info = indicators.get("macro_ig_oas") or {}
    hy_info = indicators.get("macro_hy_oas") or {}
    ig_oas = ig_info.get("latest")
    hy_oas = hy_info.get("latest")
    hy_ig_spread = (
        round(float(hy_oas) - float(ig_oas), 4)
        if (ig_oas is not None and hy_oas is not None)
        else None
    )
    credit_risk = {
        "ig_oas_pct": round(float(ig_oas), 4) if ig_oas is not None else None,
        "ig_oas_as_of": ig_info.get("as_of"),
        "ig_oas_chg5": ig_info.get("chg_5"),
        "ig_oas_chg20": ig_info.get("chg_20"),
        "ig_oas_d1": ig_info.get("d1"),
        "ig_oas_d2": ig_info.get("d2"),
        "ig_oas_regime": ig_info.get("momentum_regime"),
        "hy_oas_pct": round(float(hy_oas), 4) if hy_oas is not None else None,
        "hy_oas_as_of": hy_info.get("as_of"),
        "hy_oas_chg5": hy_info.get("chg_5"),
        "hy_oas_chg20": hy_info.get("chg_20"),
        "hy_oas_d1": hy_info.get("d1"),
        "hy_oas_d2": hy_info.get("d2"),
        "hy_oas_regime": hy_info.get("momentum_regime"),
        "hy_ig_spread_pct": hy_ig_spread,
        "regime": _classify_credit_regime(hy_oas, ig_oas),
        "sources": {"ig_oas": "FRED:BAMLC0A0CM", "hy_oas": "FRED:BAMLH0A0HYM2"},
    }
    return {
        "symbol": symbol.strip().upper() if symbol else None,
        "credit_risk": credit_risk,
        "derivatives": derivatives,
        "indicators": indicators,
    }
