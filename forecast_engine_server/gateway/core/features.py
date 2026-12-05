"""Strictly causal vectorized technical indicators, calendar flags, 3-way chronological split & train-only scaler (D-02, DATA-02)."""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd

FEATURE_VERSION = "1.0.0"
MAX_WARMUP_BARS = 34

INDICATOR_COLUMNS = [
    "ema_9",
    "ema_21",
    "rsi_14",
    "macd",
    "macd_signal",
    "macd_hist",
    "atr_14",
    "bb_width",
    "volume_zscore",
]

CALENDAR_COLUMNS = [
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "is_weekend",
]


class InsufficientHistoryError(ValueError):
    """Raised when an OHLCV/feature DataFrame has fewer rows than warmup + 3 * min_split_rows + 2 * embargo_bars."""


@dataclass(frozen=True)
class ChronologicalSplit:
    """Container for strictly disjoint [Train | Calibration | Test] chronological slices."""

    train: pd.DataFrame
    calibration: pd.DataFrame
    test: pd.DataFrame
    warmup_dropped: int
    embargo_bars: int
    boundaries: dict[str, tuple[pd.Timestamp, pd.Timestamp]]


def compute_calendar_features(timestamps: pd.Series | pd.DatetimeIndex) -> pd.DataFrame:
    """Compute deterministic UTC cyclic calendar features safe for both past <= t and future t+1..t+H steps."""
    ts_utc = pd.to_datetime(pd.Series(timestamps), utc=True).reset_index(drop=True)
    if ts_utc.empty:
        return pd.DataFrame(columns=CALENDAR_COLUMNS)

    hour = ts_utc.dt.hour.astype("float64")
    dow = ts_utc.dt.dayofweek.astype("float64")
    two_pi = 2.0 * np.pi
    return pd.DataFrame(
        {
            "hour_sin": np.sin(two_pi * hour / 24.0),
            "hour_cos": np.cos(two_pi * hour / 24.0),
            "dow_sin": np.sin(two_pi * dow / 7.0),
            "dow_cos": np.cos(two_pi * dow / 7.0),
            "is_weekend": (ts_utc.dt.dayofweek >= 5).astype(bool),
        }
    )


def compute_causal_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly causal technical indicators (row t depends ONLY on rows <= t) and always emit feature_version."""
    base_cols = ["timestamp", *INDICATOR_COLUMNS, *CALENDAR_COLUMNS, "feature_version"]
    if df is None or df.empty:
        empty_cols: list[str] = []
        if df is not None and "symbol" in df.columns:
            empty_cols.append("symbol")
        if df is not None and "timeframe" in df.columns:
            empty_cols.append("timeframe")
        empty_cols.extend(base_cols)
        return pd.DataFrame(columns=empty_cols)

    ordered = df.sort_values("timestamp").reset_index(drop=True).copy()
    ts_utc = pd.to_datetime(ordered["timestamp"], utc=True)
    close = ordered["close"].astype("float64")
    high = ordered["high"].astype("float64")
    low = ordered["low"].astype("float64")
    vol = ordered["volume"].astype("float64")
    n = len(ordered)

    # 1. EMA(9) and EMA(21)
    ema_9 = close.ewm(span=9, min_periods=9, adjust=False).mean()
    ema_21 = close.ewm(span=21, min_periods=21, adjust=False).mean()

    # 2. RSI(14) Wilder causal smoothing preserving diff[0] = NaN and flat-price 50.0 guard
    diff = close.diff(1)
    up = diff.clip(lower=0.0)
    dn = (-diff).clip(lower=0.0)
    ema_up = up.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    ema_dn = dn.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rsi_14 = pd.Series(np.nan, index=ordered.index, dtype="float64")
    valid_rsi = ema_up.notna() & ema_dn.notna()
    both_zero = valid_rsi & (ema_up <= 1e-15) & (ema_dn <= 1e-15)
    dn_zero_only = valid_rsi & (ema_dn <= 1e-15) & (ema_up > 1e-15)
    normal_rsi = valid_rsi & (ema_dn > 1e-15)
    rsi_14.loc[normal_rsi] = 100.0 - (100.0 / (1.0 + (ema_up.loc[normal_rsi] / ema_dn.loc[normal_rsi])))
    rsi_14.loc[dn_zero_only] = 100.0
    rsi_14.loc[both_zero] = 50.0

    # 3. MACD(12, 26, 9)
    ema_12 = close.ewm(span=12, min_periods=12, adjust=False).mean()
    ema_26 = close.ewm(span=26, min_periods=26, adjust=False).mean()
    macd = ema_12 - ema_26
    macd_signal = macd.ewm(span=9, min_periods=9, adjust=False).mean()
    macd_hist = macd - macd_signal

    # 4. ATR(14) Wilder causal smoothing seeded at tr[0] (safe when n < 14)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    if n >= 14:
        atr_14 = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    else:
        atr_14 = pd.Series(np.nan, index=ordered.index, dtype="float64")

    # 5. Normalized Bollinger Bandwidth(20, 2): (4.0 * std) / mid (without * 100)
    bb_mid = close.rolling(window=20, min_periods=20).mean()
    bb_std = close.rolling(window=20, min_periods=20).std(ddof=0)
    bb_width = pd.Series(np.nan, index=ordered.index, dtype="float64")
    valid_bb = bb_mid.notna() & bb_std.notna() & (bb_mid.abs() > 1e-12)
    bb_width.loc[valid_bb] = (4.0 * bb_std.loc[valid_bb]) / bb_mid.loc[valid_bb]

    # 6. Volume Z-score(20) with constant-volume 0.0 guard
    v_mean = vol.rolling(window=20, min_periods=20).mean()
    v_std = vol.rolling(window=20, min_periods=20).std(ddof=0)
    volume_zscore = pd.Series(np.nan, index=ordered.index, dtype="float64")
    valid_vz = v_mean.notna() & v_std.notna()
    nonzero_vz = valid_vz & (v_std > 1e-12)
    zero_vz = valid_vz & (v_std <= 1e-12)
    volume_zscore.loc[nonzero_vz] = (vol.loc[nonzero_vz] - v_mean.loc[nonzero_vz]) / v_std.loc[nonzero_vz]
    volume_zscore.loc[zero_vz] = 0.0

    # 7. Deterministic calendar flags
    cal_df = compute_calendar_features(ts_utc)

    out_dict: dict[str, Any] = {}
    if "symbol" in ordered.columns:
        out_dict["symbol"] = ordered["symbol"].astype(str)
    if "timeframe" in ordered.columns:
        out_dict["timeframe"] = ordered["timeframe"].astype(str)

    out_dict["timestamp"] = ts_utc
    out_dict["ema_9"] = ema_9
    out_dict["ema_21"] = ema_21
    out_dict["rsi_14"] = rsi_14
    out_dict["macd"] = macd
    out_dict["macd_signal"] = macd_signal
    out_dict["macd_hist"] = macd_hist
    out_dict["atr_14"] = atr_14
    out_dict["bb_width"] = bb_width
    out_dict["volume_zscore"] = volume_zscore
    for col in CALENDAR_COLUMNS:
        out_dict[col] = cal_df[col]
    out_dict["feature_version"] = pd.Series(FEATURE_VERSION, index=ordered.index, dtype="object")

    return pd.DataFrame(out_dict)


def split_chronological(
    df: pd.DataFrame,
    train_ratio: float = 0.6,
    cal_ratio: float = 0.2,
    embargo_bars: int = 0,
    min_split_rows: int = 10,
    warmup_bars: int = MAX_WARMUP_BARS,
) -> ChronologicalSplit:
    """Split a time-ordered DataFrame into disjoint [Train | Calibration | Test] windows after dropping warmup bars."""
    if not (0.0 < train_ratio < 1.0) or not (0.0 < cal_ratio < 1.0) or (train_ratio + cal_ratio >= 1.0):
        raise ValueError(f"Invalid split ratios: train_ratio={train_ratio}, cal_ratio={cal_ratio}")
    if embargo_bars < 0 or min_split_rows < 1 or warmup_bars < 0:
        raise ValueError("embargo_bars >= 0, min_split_rows >= 1, and warmup_bars >= 0 are required")

    if df is None or df.empty:
        raise InsufficientHistoryError("Cannot split an empty DataFrame")

    ordered = df.sort_values("timestamp").reset_index(drop=True).copy()
    ordered["timestamp"] = pd.to_datetime(ordered["timestamp"], utc=True)

    min_required = int(warmup_bars + 3 * min_split_rows + 2 * embargo_bars)
    if len(ordered) < min_required:
        raise InsufficientHistoryError(
            f"Insufficient history: got {len(ordered)} bars, minimum required is {min_required} "
            f"(warmup={warmup_bars}, min_split_rows={min_split_rows}, embargo_bars={embargo_bars})"
        )

    usable = ordered.iloc[warmup_bars:].reset_index(drop=True)
    remaining_after_embargo = len(usable) - 2 * embargo_bars
    extra = remaining_after_embargo - 3 * min_split_rows
    extra_train = int(extra * train_ratio)
    extra_cal = int(extra * cal_ratio)
    extra_test = extra - extra_train - extra_cal

    n_train = min_split_rows + extra_train
    n_cal = min_split_rows + extra_cal
    n_test = min_split_rows + extra_test

    train_end = n_train
    cal_start = train_end + embargo_bars
    cal_end = cal_start + n_cal
    test_start = cal_end + embargo_bars

    train_df = usable.iloc[:train_end].reset_index(drop=True)
    cal_df = usable.iloc[cal_start:cal_end].reset_index(drop=True)
    test_df = usable.iloc[test_start : test_start + n_test].reset_index(drop=True)

    if not (train_df["timestamp"].max() < cal_df["timestamp"].min() < cal_df["timestamp"].max() < test_df["timestamp"].min()):
        raise ValueError("Chronological split timestamps are not strictly disjoint and increasing")

    boundaries = {
        "train": (train_df["timestamp"].iloc[0], train_df["timestamp"].iloc[-1]),
        "calibration": (cal_df["timestamp"].iloc[0], cal_df["timestamp"].iloc[-1]),
        "test": (test_df["timestamp"].iloc[0], test_df["timestamp"].iloc[-1]),
    }
    return ChronologicalSplit(
        train=train_df,
        calibration=cal_df,
        test=test_df,
        warmup_dropped=warmup_bars,
        embargo_bars=embargo_bars,
        boundaries=boundaries,
    )


class CausalStandardScaler:
    """Strictly causal standard scaler fitted exclusively on post-warmup training rows."""

    def __init__(self) -> None:
        self.feature_cols_: list[str] | None = None
        self.mean_: pd.Series | None = None
        self.std_: pd.Series | None = None

    def fit(self, train_df: pd.DataFrame, feature_cols: list[str]) -> CausalStandardScaler:
        if not feature_cols:
            raise ValueError("feature_cols must not be empty")
        sub = train_df[feature_cols].astype("float64")
        finite_mask = np.isfinite(sub.to_numpy(dtype="float64")).all(axis=1)
        valid = sub.loc[finite_mask]
        if valid.empty:
            raise ValueError("No finite post-warmup rows available to fit CausalStandardScaler")

        mean = valid.mean(axis=0).astype("float64")
        std = valid.std(axis=0, ddof=0).astype("float64")
        std = std.where(std > 1e-12, 1.0)

        self.feature_cols_ = list(feature_cols)
        self.mean_ = mean
        self.std_ = std
        return self

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        if self.feature_cols_ is None or self.mean_ is None or self.std_ is None:
            raise RuntimeError("CausalStandardScaler must be fitted via fit() before calling transform()")
        out = df.copy()
        for col in self.feature_cols_:
            vals = out[col].astype("float64")
            out[col] = (vals - float(self.mean_[col])) / float(self.std_[col])
        return out

    def fit_transform(self, train_df: pd.DataFrame, feature_cols: list[str]) -> pd.DataFrame:
        return self.fit(train_df, feature_cols).transform(train_df)
