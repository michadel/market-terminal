"""Strictly causal OHLC and macro/cross-asset tabular features with Direct Anchor-Horizon expansion."""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np
import pandas as pd

from workers.common.umac_schema import HistoryBar

MACRO_RETURN_COLUMNS: tuple[str, ...] = (
    "macro_rsp_ret",
    "macro_sp500_ret",
    "macro_ndx100_ret",
    "macro_gold_ret",
    "macro_oil_ret",
)

MACRO_LEVEL_COLUMNS: tuple[str, ...] = (
    "macro_bond_spread",
    "macro_ig_oas",
    "macro_hy_oas",
    "macro_vix_log",
    "macro_ppi_yoy",
    "macro_cpi_yoy",
    "macro_stock_pe",
)

MACRO_COVARIATE_COLUMNS: tuple[str, ...] = (
    "macro_bond_spread",
    "macro_ig_oas",
    "macro_hy_oas",
    "macro_rsp_ret",
    "macro_sp500_ret",
    "macro_ndx100_ret",
    "macro_vix_log",
    "macro_gold_ret",
    "macro_oil_ret",
    "macro_ppi_yoy",
    "macro_cpi_yoy",
    "macro_stock_pe",
)

MACRO_DERIVATIVE_COLUMNS: tuple[str, ...] = tuple(
    deriv_col
    for base_col in (
        "macro_bond_spread",
        "macro_ig_oas",
        "macro_hy_oas",
        "macro_vix_log",
        "macro_ppi_yoy",
        "macro_cpi_yoy",
    )
    for deriv_col in (f"{base_col}_d1", f"{base_col}_d2")
)

_ANCHOR_CANDIDATES: tuple[int, ...] = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256)


def compute_anchor_horizons(horizon: int, max_anchor: int | None = None) -> list[int]:
    """Compute log-spaced Anchor Horizons covering [1..horizon] with exact endpoint horizon."""
    h = max(1, int(horizon))
    if h <= 4:
        anchors = list(range(1, h + 1))
    else:
        anchors = []
        for cand in _ANCHOR_CANDIDATES:
            if cand >= h:
                break
            if h >= 16 and cand == 3:
                continue
            if h >= 48 and cand == 6:
                continue
            anchors.append(cand)
        if not anchors or anchors[-1] != h:
            anchors.append(h)

    if max_anchor is not None:
        cap = max(1, int(max_anchor))
        anchors = [a for a in anchors if a <= cap]
        if not anchors:
            anchors = [1]

    return sorted(set(anchors))


def resolve_feasible_anchors_and_split(
    n_bars: int,
    horizon: int,
    base_cal_fraction: float = 0.20,
    base_n_blocks: int = 5,
) -> tuple[list[int], float, int]:
    """Resolve feasible Anchor Horizons, calibration fraction, and CV blocks for (n_bars, horizon).

    Adapts `cal_fraction` up inside [base_cal_fraction, 0.34] when long horizons need extra
    calibration rows, caps `max_anchor` if history is shorter than ~3*horizon, and lowers
    `n_blocks` down to 2 so every returned anchor populates >=16 train rows across >=2 blocks
    and >=8 calibration rows.
    """
    n = max(0, int(n_bars))
    h_req = max(1, int(horizon))
    min_cf = float(min(0.34, max(0.05, float(base_cal_fraction))))
    base_nb = max(2, min(5, int(base_n_blocks)))

    if n < 30:
        anchors = compute_anchor_horizons(h_req, max_anchor=max(1, n // 3))
        return anchors, min_cf, base_nb

    def _calc_split(cf: float) -> tuple[int, int]:
        s_idx = max(1, min(n - 1, int(n * (1.0 - cf))))
        return s_idx, (n - 1 - s_idx)

    eff_cf = min_cf
    split_idx, cal_len = _calc_split(eff_cf)
    target_cal_len = h_req + 8
    if cal_len < target_cal_len and eff_cf < 0.34:
        needed_cf = (target_cal_len + 1) / float(n)
        eff_cf = min(0.34, max(min_cf, needed_cf))
        split_idx, cal_len = _calc_split(eff_cf)
        while cal_len < target_cal_len and eff_cf < 0.34:
            eff_cf = min(0.34, eff_cf + 0.001)
            split_idx, cal_len = _calc_split(eff_cf)

    max_feasible_cal = cal_len - 8
    max_feasible_train = split_idx // 2 - 8
    max_anchor_cap = max(1, min(h_req, max_feasible_cal, max_feasible_train))
    anchors = compute_anchor_horizons(h_req, max_anchor=max_anchor_cap)

    max_a = max(anchors) if anchors else 1
    eff_blocks = base_nb
    while eff_blocks > 2 and (split_idx // eff_blocks) <= (max_a + 16):
        eff_blocks -= 1

    verified_anchors: list[int] = []
    for h_val in anchors:
        cal_rows = max(0, (n - 1) - split_idx - h_val)
        train_rows = max(0, split_idx - h_val + 1)
        if train_rows > 0:
            max_train_t = split_idx - h_val
            max_block_for_h = min(eff_blocks - 1, (max_train_t * eff_blocks) // max(1, split_idx))
            train_blocks = max_block_for_h + 1
        else:
            train_blocks = 0
        if cal_rows >= 8 and train_rows >= 16 and train_blocks >= 2:
            verified_anchors.append(h_val)

    if not verified_anchors:
        verified_anchors = [1]

    return verified_anchors, float(eff_cf), int(eff_blocks)


def _align_series(raw_vals: Sequence[float], n: int) -> np.ndarray:
    """Align a covariate series to length n (tail-slice or left-zero-pad) with finite sanitization."""
    arr = np.asarray(raw_vals, dtype="float64")
    if len(arr) > n:
        arr = arr[-n:]
    elif len(arr) < n:
        arr = np.concatenate([np.zeros(n - len(arr), dtype="float64"), arr])
    return np.where(np.isfinite(arr), arr, 0.0)


def _dedup_step_aggregates(arr: np.ndarray, *, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Compute strictly causal 5-step and 20-step sums or diffs across step transitions."""
    n = len(arr)
    if n == 0:
        empty = np.zeros(0, dtype="float64")
        return empty, empty.copy()

    change_mask = np.empty(n, dtype=bool)
    change_mask[0] = True
    if n > 1:
        change_mask[1:] = arr[1:] != arr[:-1]

    step_vals = arr[change_mask]
    s_steps = pd.Series(step_vals, dtype="float64")
    if mode == "sum":
        step_5 = s_steps.rolling(5, min_periods=1).sum().fillna(0.0).to_numpy(dtype="float64")
        step_20 = s_steps.rolling(20, min_periods=1).sum().fillna(0.0).to_numpy(dtype="float64")
    else:
        step_5 = s_steps.diff(5).fillna(0.0).to_numpy(dtype="float64")
        step_20 = s_steps.diff(20).fillna(0.0).to_numpy(dtype="float64")

    group_idx = np.cumsum(change_mask) - 1
    return step_5[group_idx], step_20[group_idx]


def build_causal_tabular_features(
    history: Sequence[HistoryBar],
    covariates: dict[str, list[float]] | None = None,
    use_macro_exog: bool = True,
    timeframe: str = "1d",
) -> pd.DataFrame:
    """Build strictly causal OHLC (15 cols) + optional macro/cross-asset features.

    Every feature at bar index t depends strictly on data at indices <= t.
    """
    n = len(history)
    if n == 0:
        return pd.DataFrame()

    opens = np.maximum(1e-8, np.array([float(b.open) for b in history], dtype="float64"))
    highs = np.maximum(1e-8, np.array([float(b.high) for b in history], dtype="float64"))
    lows = np.maximum(1e-8, np.array([float(b.low) for b in history], dtype="float64"))
    closes = np.maximum(1e-8, np.array([float(b.close) for b in history], dtype="float64"))
    volumes = np.maximum(0.0, np.array([float(b.volume) for b in history], dtype="float64"))

    log_c = np.log(closes)
    log_o = np.log(opens)
    log_h = np.log(highs)
    log_l = np.log(lows)

    ohlc_gap = np.zeros(n, dtype="float64")
    if n > 1:
        ohlc_gap[1:] = log_o[1:] - log_c[:-1]

    ohlc_body = log_c - log_o
    ohlc_range = np.maximum(0.0, log_h - log_l)
    ohlc_upper_wick = np.maximum(0.0, log_h - np.maximum(log_o, log_c))
    ohlc_lower_wick = np.maximum(0.0, np.minimum(log_o, log_c) - log_l)
    ohlc_clv = np.clip((2.0 * closes - highs - lows) / np.maximum(1e-8, highs - lows), -1.0, 1.0)

    def _causal_log_ret(lag: int) -> np.ndarray:
        out = np.zeros(n, dtype="float64")
        if n > lag:
            out[lag:] = log_c[lag:] - log_c[:-lag]
        return out

    ret_1 = _causal_log_ret(1)
    ret_2 = _causal_log_ret(2)
    ret_5 = _causal_log_ret(5)
    ret_10 = _causal_log_ret(10)
    ret_20 = _causal_log_ret(20)

    ret_1_series = pd.Series(ret_1, dtype="float64")
    rv_5 = ret_1_series.rolling(5, min_periods=2).std().fillna(0.0).to_numpy(dtype="float64")
    rv_10 = ret_1_series.rolling(10, min_periods=2).std().fillna(0.0).to_numpy(dtype="float64")
    rv_20 = ret_1_series.rolling(20, min_periods=2).std().fillna(0.0).to_numpy(dtype="float64")

    vol_ma20 = (
        pd.Series(volumes, dtype="float64")
        .rolling(20, min_periods=1)
        .mean()
        .fillna(0.0)
        .to_numpy(dtype="float64")
    )
    vol_log_ratio = np.log((volumes + 1.0) / (vol_ma20 + 1.0))

    cols: dict[str, np.ndarray] = {
        "ohlc_gap": ohlc_gap,
        "ohlc_body": ohlc_body,
        "ohlc_range": ohlc_range,
        "ohlc_upper_wick": ohlc_upper_wick,
        "ohlc_lower_wick": ohlc_lower_wick,
        "ohlc_clv": ohlc_clv,
        "ret_1": ret_1,
        "ret_2": ret_2,
        "ret_5": ret_5,
        "ret_10": ret_10,
        "ret_20": ret_20,
        "rv_5": rv_5,
        "rv_10": rv_10,
        "rv_20": rv_20,
        "vol_log_ratio": vol_log_ratio,
    }

    if use_macro_exog and covariates:
        is_daily = (timeframe or "1d").strip().lower() == "1d"

        def _prefer_native_or_compute(
            arr: np.ndarray,
            native_k5: str,
            native_k20: str,
            *,
            mode: str,
        ) -> tuple[np.ndarray, np.ndarray]:
            raw5 = covariates.get(native_k5)
            raw20 = covariates.get(native_k20)
            has5 = raw5 is not None and len(raw5) > 0
            has20 = raw20 is not None and len(raw20) > 0
            if has5 and has20:
                return _align_series(raw5, n), _align_series(raw20, n)
            if is_daily:
                s = pd.Series(arr, dtype="float64")
                if mode == "sum":
                    comp5 = s.rolling(5, min_periods=1).sum().fillna(0.0).to_numpy(dtype="float64")
                    comp20 = s.rolling(20, min_periods=1).sum().fillna(0.0).to_numpy(dtype="float64")
                else:
                    comp5 = s.diff(5).fillna(0.0).to_numpy(dtype="float64")
                    comp20 = s.diff(20).fillna(0.0).to_numpy(dtype="float64")
            else:
                comp5, comp20 = _dedup_step_aggregates(arr, mode=mode)
            return (
                _align_series(raw5, n) if has5 else comp5,
                _align_series(raw20, n) if has20 else comp20,
            )

        for col in MACRO_COVARIATE_COLUMNS:
            raw_vals = covariates.get(col)
            if raw_vals is None or len(raw_vals) == 0:
                continue
            arr = _align_series(raw_vals, n)
            cols[col] = arr
            if col in MACRO_RETURN_COLUMNS:
                sum5, sum20 = _prefer_native_or_compute(
                    arr,
                    f"native_macro_{col}_sum5",
                    f"native_macro_{col}_sum20",
                    mode="sum",
                )
                cols[f"{col}_sum5"] = sum5
                cols[f"{col}_sum20"] = sum20
            elif col in MACRO_LEVEL_COLUMNS:
                chg5, chg20 = _prefer_native_or_compute(
                    arr,
                    f"native_macro_{col}_chg5",
                    f"native_macro_{col}_chg20",
                    mode="diff",
                )
                cols[f"{col}_chg5"] = chg5
                cols[f"{col}_chg20"] = chg20

        if "macro_sp500_ret_sum5" in cols and "macro_sp500_ret_sum20" in cols:
            cols["rel_stock_vs_sp500_5"] = ret_5 - cols["macro_sp500_ret_sum5"]
            cols["rel_stock_vs_sp500_20"] = ret_20 - cols["macro_sp500_ret_sum20"]

        raw_b5 = covariates.get("native_macro_breadth_5")
        raw_b20 = covariates.get("native_macro_breadth_20")
        if raw_b5 is not None and len(raw_b5) > 0:
            cols["macro_breadth_5"] = _align_series(raw_b5, n)
        elif "macro_rsp_ret_sum5" in cols and "macro_sp500_ret_sum5" in cols:
            cols["macro_breadth_5"] = cols["macro_rsp_ret_sum5"] - cols["macro_sp500_ret_sum5"]
        if raw_b20 is not None and len(raw_b20) > 0:
            cols["macro_breadth_20"] = _align_series(raw_b20, n)
        elif "macro_rsp_ret_sum20" in cols and "macro_sp500_ret_sum20" in cols:
            cols["macro_breadth_20"] = cols["macro_rsp_ret_sum20"] - cols["macro_sp500_ret_sum20"]

        raw_cdiff = covariates.get("native_macro_credit_hy_ig_diff")
        if raw_cdiff is not None and len(raw_cdiff) > 0:
            credit_diff = _align_series(raw_cdiff, n)
            has_cdiff = True
        elif "macro_hy_oas" in cols and "macro_ig_oas" in cols:
            credit_diff = cols["macro_hy_oas"] - cols["macro_ig_oas"]
            has_cdiff = True
        else:
            credit_diff = np.zeros(0, dtype="float64")
            has_cdiff = False

        if has_cdiff:
            cols["macro_credit_hy_ig_diff"] = credit_diff
            cd_chg5, cd_chg20 = _prefer_native_or_compute(
                credit_diff,
                "native_macro_credit_hy_ig_diff_chg5",
                "native_macro_credit_hy_ig_diff_chg20",
                mode="diff",
            )
            cols["macro_credit_hy_ig_diff_chg5"] = cd_chg5
            cols["macro_credit_hy_ig_diff_chg20"] = cd_chg20

        for deriv_col in MACRO_DERIVATIVE_COLUMNS:
            raw_deriv = covariates.get(deriv_col)
            if raw_deriv is not None and len(raw_deriv) > 0:
                cols[deriv_col] = _align_series(raw_deriv, n)

    df = pd.DataFrame(cols, dtype="float64")
    df = df.replace([np.inf, -np.inf], 0.0).fillna(0.0)
    return df


def expand_anchor_horizon_dataset(
    feat_df: pd.DataFrame,
    closes: np.ndarray,
    anchors: Sequence[int],
    cal_fraction: float = 0.20,
    n_blocks: int = 5,
    purge_block_overlap: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Expand causal features across Anchor Horizons into strictly non-overlapping train/cal DataFrames.

    Guarantees:
      - Every train row has origin_idx + h <= split_idx (zero target leakage into calibration window).
      - Every calibration row has origin_idx > split_idx and origin_idx + h < n_bars (fallback >= split_idx on short series).
      - `_chron_block` is monotonic in origin time t and identical across all h for the same origin t.
    """
    n_bars = len(feat_df)
    closes_arr = np.maximum(1e-8, np.asarray(closes, dtype="float64"))
    log_c = np.log(closes_arr)
    rv20_arr = (
        feat_df["rv_20"].to_numpy(dtype="float64")
        if "rv_20" in feat_df.columns
        else np.zeros(n_bars, dtype="float64")
    )

    clean_anchors = sorted({int(h) for h in anchors if int(h) >= 1})
    split_idx = max(1, min(n_bars - 1, int(n_bars * (1.0 - float(cal_fraction)))))

    train_origins: list[int] = []
    train_hs: list[int] = []
    for t in range(split_idx):
        for h in clean_anchors:
            if t + h <= split_idx:
                train_origins.append(t)
                train_hs.append(h)

    cal_origins: list[int] = []
    cal_hs: list[int] = []
    for t in range(split_idx + 1, n_bars):
        for h in clean_anchors:
            if t + h < n_bars:
                cal_origins.append(t)
                cal_hs.append(h)

    # Graceful fallback on very short histories where split_idx + 1 + min_h >= n_bars
    if not cal_origins:
        for t in range(split_idx, n_bars):
            for h in clean_anchors:
                if t + h < n_bars:
                    cal_origins.append(t)
                    cal_hs.append(h)

    def _assemble(
        origins: list[int],
        hs: list[int],
        block_ids: np.ndarray,
    ) -> pd.DataFrame:
        if not origins:
            empty_cols = list(feat_df.columns) + [
                "horizon_step",
                "sqrt_horizon",
                "vol_x_sqrt_h",
                "target_cum_log_ret",
                "_chron_block",
            ]
            return pd.DataFrame(columns=empty_cols)
        orig_arr = np.asarray(origins, dtype="int64")
        h_arr = np.asarray(hs, dtype="int64")
        sqrt_h = np.sqrt(h_arr.astype("float64"))
        out = feat_df.iloc[orig_arr].reset_index(drop=True).copy()
        out["horizon_step"] = h_arr.astype("float64")
        out["sqrt_horizon"] = sqrt_h
        out["vol_x_sqrt_h"] = rv20_arr[orig_arr] * sqrt_h
        out["target_cum_log_ret"] = log_c[orig_arr + h_arr] - log_c[orig_arr]
        out["_chron_block"] = block_ids.astype("int64")
        return out

    if train_origins:
        orig_np = np.asarray(train_origins, dtype="int64")
        min_t = int(orig_np.min())
        max_t = int(orig_np.max())
        unique_t = int(np.unique(orig_np).size)
        eff_blocks = max(1, min(int(n_blocks), unique_t))
        span = max(1, max_t - min_t + 1)
        train_blocks = np.minimum(eff_blocks - 1, ((orig_np - min_t) * eff_blocks) // span)
    else:
        eff_blocks = 1
        train_blocks = np.array([], dtype="int64")

    cal_blocks = np.full(len(cal_origins), eff_blocks, dtype="int64")

    train_df = _assemble(train_origins, train_hs, train_blocks)
    cal_df = _assemble(cal_origins, cal_hs, cal_blocks)

    if purge_block_overlap and eff_blocks >= 2 and not train_df.empty:
        orig_np = np.asarray(train_origins, dtype="int64")
        h_np = np.asarray(train_hs, dtype="int64")
        block_end_t: dict[int, int] = {}
        for b in range(eff_blocks - 1):
            b_mask = train_blocks == b
            if np.any(b_mask):
                block_end_t[b] = int(orig_np[b_mask].max())
        keep_mask = np.array(
            [
                True
                if (int(train_blocks[idx]) >= eff_blocks - 1 or int(train_blocks[idx]) not in block_end_t)
                else int(orig_np[idx] + h_np[idx]) <= (block_end_t[int(train_blocks[idx])] + 1)
                for idx in range(len(train_df))
            ],
            dtype=bool,
        )
        # Never let cross-block overlap purging starve any anchor h below min(16, raw_h_count)
        # or < 2 blocks; all rows already satisfy origin + h <= split_idx (zero train->cal leakage).
        for h_val in clean_anchors:
            h_mask = h_np == h_val
            raw_h_count = int(np.sum(h_mask))
            if raw_h_count == 0:
                continue
            raw_h_blocks = int(np.unique(train_blocks[h_mask]).size)
            purged_h_mask = h_mask & keep_mask
            purged_h_count = int(np.sum(purged_h_mask))
            purged_h_blocks = int(np.unique(train_blocks[purged_h_mask]).size) if purged_h_count > 0 else 0
            min_rows_req = min(16, raw_h_count)
            min_blocks_req = min(2, raw_h_blocks)
            if purged_h_count < min_rows_req or purged_h_blocks < min_blocks_req:
                keep_mask[h_mask] = True

        purged_df = train_df.loc[keep_mask].reset_index(drop=True)
        if len(purged_df) >= 24 and int(purged_df["_chron_block"].nunique()) >= 2:
            train_df = purged_df

    return train_df, cal_df


def build_live_anchor_rows(feat_df: pd.DataFrame, anchors: Sequence[int]) -> pd.DataFrame:
    """Build inference feature rows at the latest bar t = len(feat_df) - 1 for each Anchor Horizon.

    Excludes `_chron_block` and `target_cum_log_ret`.
    """
    if feat_df.empty:
        raise ValueError("feat_df must contain at least 1 row")
    clean_anchors = sorted({int(h) for h in anchors if int(h) >= 1})
    last_idx = len(feat_df) - 1
    rv20_last = float(feat_df["rv_20"].iloc[last_idx]) if "rv_20" in feat_df.columns else 0.0

    repeated = feat_df.iloc[[last_idx] * len(clean_anchors)].reset_index(drop=True).copy()
    h_arr = np.asarray(clean_anchors, dtype="float64")
    sqrt_h = np.sqrt(h_arr)
    repeated["horizon_step"] = h_arr
    repeated["sqrt_horizon"] = sqrt_h
    repeated["vol_x_sqrt_h"] = rv20_last * sqrt_h
    return repeated
