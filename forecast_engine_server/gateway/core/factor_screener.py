"""Cross-sectional Point-in-Time (PIT) Factor Screener for QuantGlass Strategy Workbench.

Computes strictly causal cross-sectional factors as of ``as_of_date`` using the
``PointInTimeStore`` protocol:
- Price momentum (20D / 60D) & realized volatility (20D)
- Value (earnings yield 1/PE, book-to-price 1/PB)
- Quality (ROE, gross margin)
- Taiwan monthly revenue growth (YoY %, MoM %)
- Taiwan 3-institutional net-buy ratio ((foreign + trust + dealer) / volume)
- Optional QuantGlass forecast expected-return & interval-width score injection

Zero look-ahead bias: all OHLCV rows are strictly filtered to ``trade_date <= as_of_date``
and fundamentals/revenue/chips come solely from ``get_point_in_time_snapshot(as_of_date)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Callable, Protocol, runtime_checkable

import numpy as np
import pandas as pd

DEFAULT_FACTORS: tuple[str, ...] = (
    "momentum",
    "volatility",
    "value",
    "quality",
    "tw_rev_yoy",
    "tw_inst_net_buy",
)

FACTOR_ALIASES: dict[str, str] = {
    "momentum": "momentum",
    "momentum_20d": "momentum",
    "mom_20d": "momentum",
    "momentum_60d": "momentum_60d",
    "mom_60d": "momentum_60d",
    "volatility": "volatility",
    "volatility_20d": "volatility",
    "low_vol": "volatility",
    "value": "value",
    "value_pe": "value_pe",
    "pe": "value_pe",
    "pe_ratio": "value_pe",
    "value_pb": "value_pb",
    "pb": "value_pb",
    "pb_ratio": "value_pb",
    "quality": "quality",
    "quality_roe": "quality_roe",
    "roe": "quality_roe",
    "quality_gm": "quality_gm",
    "gross_margin": "quality_gm",
    "tw_rev_yoy": "tw_rev_yoy",
    "rev_yoy": "tw_rev_yoy",
    "yoy_pct": "tw_rev_yoy",
    "revenue_yoy": "tw_rev_yoy",
    "tw_rev_mom": "tw_rev_mom",
    "rev_mom": "tw_rev_mom",
    "mom_pct": "tw_rev_mom",
    "revenue_mom": "tw_rev_mom",
    "tw_inst_net_buy": "tw_inst_net_buy",
    "inst_net_buy": "tw_inst_net_buy",
    "inst_net_buy_ratio": "tw_inst_net_buy",
    "tw_chips": "tw_inst_net_buy",
    "chips": "tw_inst_net_buy",
    "forecast_return": "forecast_expected_return",
    "forecast_expected_return": "forecast_expected_return",
    "forecast_certainty": "forecast_interval_width",
    "forecast_interval_width": "forecast_interval_width",
}

CANONICAL_FACTOR_CHOICES: tuple[str, ...] = (
    "momentum",
    "momentum_60d",
    "volatility",
    "value",
    "value_pe",
    "value_pb",
    "quality",
    "quality_roe",
    "quality_gm",
    "tw_rev_yoy",
    "tw_rev_mom",
    "tw_inst_net_buy",
    "forecast_expected_return",
    "forecast_interval_width",
)


@runtime_checkable
class PointInTimeStoreProtocol(Protocol):
    """Protocol matching gateway.core.pit_store.PointInTimeStore."""

    def get_universe(self, market: str | None = None) -> pd.DataFrame: ...

    def get_ohlcv_panel(
        self,
        symbols: list[str],
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame: ...

    def get_point_in_time_snapshot(
        self,
        as_of_date: str,
        symbols: list[str] | None = None,
        market: str | None = None,
    ) -> pd.DataFrame: ...

    def seed_synthetic_pit_dataset(
        self,
        n_tw: int = 12,
        n_us: int = 8,
        n_days: int = 320,
    ) -> dict[str, Any]: ...


class InMemoryFallbackPITStore:
    """Deterministic in-memory PointInTimeStore implementation for standalone tests and fallbacks.

    Strictly enforces ``announced_at <= as_of_date``, ``filed_at <= as_of_date``,
    ``available_at <= as_of_date``, and ``trade_date <= as_of_date``.
    """

    def __init__(self) -> None:
        self.universe_df: pd.DataFrame = pd.DataFrame()
        self.ohlcv_df: pd.DataFrame = pd.DataFrame()
        self.tw_rev_df: pd.DataFrame = pd.DataFrame()
        self.financials_df: pd.DataFrame = pd.DataFrame()
        self.tw_chips_df: pd.DataFrame = pd.DataFrame()

    def seed_synthetic_pit_dataset(
        self,
        n_tw: int = 12,
        n_us: int = 8,
        n_days: int = 320,
    ) -> dict[str, Any]:
        """Seed a deterministic multi-market synthetic Point-in-Time dataset."""
        rng = np.random.default_rng(20261129)
        tw_catalog = [
            ("2330.TW", "台積電", "Semiconductors"),
            ("2317.TW", "鴻海", "Electronics"),
            ("2454.TW", "聯發科", "Semiconductors"),
            ("2308.TW", "台達電", "Electronics"),
            ("2382.TW", "廣達", "AI Servers"),
            ("2881.TW", "富邦金", "Financials"),
            ("2882.TW", "國泰金", "Financials"),
            ("2412.TW", "中華電", "Telecom"),
            ("2303.TW", "聯電", "Semiconductors"),
            ("3711.TW", "日月光投控", "Semiconductors"),
            ("2603.TW", "長榮", "Shipping"),
            ("2891.TW", "中信金", "Financials"),
            ("3008.TW", "大立光", "Optics"),
            ("2357.TW", "華碩", "Hardware"),
            ("3231.TW", "緯創", "AI Servers"),
        ]
        us_catalog = [
            ("AAPL", "Apple Inc.", "Technology"),
            ("MSFT", "Microsoft Corp.", "Technology"),
            ("NVDA", "NVIDIA Corp.", "Semiconductors"),
            ("GOOGL", "Alphabet Inc.", "Communication"),
            ("AMZN", "Amazon.com Inc.", "Consumer"),
            ("META", "Meta Platforms", "Communication"),
            ("AVGO", "Broadcom Inc.", "Semiconductors"),
            ("TSM", "TSMC ADR", "Semiconductors"),
            ("AMD", "Advanced Micro Devices", "Semiconductors"),
            ("JPM", "JPMorgan Chase", "Financials"),
        ]

        tw_items = tw_catalog[: max(1, n_tw)]
        us_items = us_catalog[: max(1, n_us)]

        end_dt = pd.Timestamp("2026-10-30")
        dates = pd.bdate_range(end=end_dt, periods=max(60, n_days))
        now_utc = pd.Timestamp("2026-10-30T00:00:00Z")

        uni_rows: list[dict[str, Any]] = []
        for sym, name, sector in tw_items:
            uni_rows.append(
                {
                    "symbol": sym,
                    "market": "TW",
                    "name": name,
                    "sector": sector,
                    "index_group": "TW50",
                    "is_active": True,
                    "updated_at": now_utc,
                }
            )
        for sym, name, sector in us_items:
            uni_rows.append(
                {
                    "symbol": sym,
                    "market": "US",
                    "name": name,
                    "sector": sector,
                    "index_group": "NASDAQ100",
                    "is_active": True,
                    "updated_at": now_utc,
                }
            )
        uni_rows.append(
            {
                "symbol": "0050.TW",
                "market": "TW",
                "name": "元大台灣50",
                "sector": "ETF",
                "index_group": "BENCHMARK",
                "is_active": True,
                "updated_at": now_utc,
            }
        )
        uni_rows.append(
            {
                "symbol": "SPY",
                "market": "US",
                "name": "SPDR S&P 500 ETF",
                "sector": "ETF",
                "index_group": "BENCHMARK",
                "is_active": True,
                "updated_at": now_utc,
            }
        )
        self.universe_df = pd.DataFrame(uni_rows)

        all_assets = (
            [(s, "TW", 120.0 + i * 35.0, 0.0005 + (i % 5) * 0.00025, 0.015 + (i % 4) * 0.004) for i, (s, _, _) in enumerate(tw_items)]
            + [(s, "US", 150.0 + i * 28.0, 0.0004 + (i % 4) * 0.00025, 0.014 + (i % 3) * 0.004) for i, (s, _, _) in enumerate(us_items)]
            + [("0050.TW", "TW", 180.0, 0.00035, 0.011), ("SPY", "US", 520.0, 0.00035, 0.010)]
        )

        # Shared market factor so cross-sectional dispersion is realistic
        tw_mkt_ret = rng.normal(0.0003, 0.009, size=len(dates))
        us_mkt_ret = rng.normal(0.00035, 0.0085, size=len(dates))

        ohlcv_rows: list[dict[str, Any]] = []
        chips_rows: list[dict[str, Any]] = []
        for idx, (sym, mkt, start_px, drift, idio_vol) in enumerate(all_assets):
            mkt_factor = tw_mkt_ret if mkt == "TW" else us_mkt_ret
            if sym in ("0050.TW", "SPY"):
                rets = mkt_factor + rng.normal(0.00005, 0.002, size=len(dates))
            else:
                # Introduce subtle regime/factor tilt across symbols
                tilt = (idx % 3 - 1) * 0.00025
                rets = 0.7 * mkt_factor + drift + tilt + rng.normal(0.0, idio_vol, size=len(dates))
            closes = start_px * np.cumprod(1.0 + np.clip(rets, -0.095, 0.095))
            vols = rng.integers(1_200_000, 18_000_000, size=len(dates)).astype(float)
            for t_idx, dt in enumerate(dates):
                c = float(closes[t_idx])
                o = float(c / (1.0 + rets[t_idx] * 0.5))
                hi = float(max(o, c) * (1.0 + abs(rng.normal(0.004, 0.003))))
                lo = float(min(o, c) * (1.0 - abs(rng.normal(0.004, 0.003))))
                v = float(vols[t_idx])
                d_str = dt.strftime("%Y-%m-%d")
                ohlcv_rows.append(
                    {
                        "symbol": sym,
                        "market": mkt,
                        "trade_date": d_str,
                        "open": round(o, 4),
                        "high": round(hi, 4),
                        "low": round(lo, 4),
                        "close": round(c, 4),
                        "adj_close": round(c, 4),
                        "volume": v,
                        "source": "synthetic_pit",
                    }
                )
                if mkt == "TW" and sym != "0050.TW":
                    # Institutional flow slightly positively correlated with recent drift
                    bias = (0.04 if drift > 0.0008 else -0.01) * v
                    f_net = float(bias + rng.normal(0.0, 0.06 * v))
                    t_net = float(0.25 * bias + rng.normal(0.0, 0.02 * v))
                    d_net = float(rng.normal(0.0, 0.015 * v))
                    chips_rows.append(
                        {
                            "symbol": sym,
                            "trade_date": d_str,
                            "foreign_net": round(f_net, 2),
                            "trust_net": round(t_net, 2),
                            "dealer_net": round(d_net, 2),
                            "margin_balance": round(float(rng.uniform(1000, 12000)), 2),
                            "short_balance": round(float(rng.uniform(50, 800)), 2),
                            "available_at": f"{d_str}T15:00:00Z",
                            "source": "synthetic_pit",
                        }
                    )
        self.ohlcv_df = pd.DataFrame(ohlcv_rows)
        self.tw_chips_df = pd.DataFrame(chips_rows)

        # Monthly TW revenue announced on 10th of following month (strictly lagged!)
        rev_rows: list[dict[str, Any]] = []
        month_starts = pd.date_range(start=dates[0].replace(day=1), end=dates[-1], freq="MS")
        for s_idx, (sym, _, _) in enumerate(tw_items):
            base_rev = 5e9 + s_idx * 1.2e9
            for m_idx, ms in enumerate(month_starts):
                ann_dt = (ms + pd.DateOffset(months=1) + pd.DateOffset(days=9)).strftime("%Y-%m-%dT10:00:00Z")
                yoy = float(8.0 + (s_idx % 5) * 4.5 + rng.normal(0.0, 5.0) + 0.3 * m_idx)
                mom = float(1.5 + rng.normal(0.0, 4.0))
                rev_rows.append(
                    {
                        "symbol": sym,
                        "period_ym": ms.strftime("%Y-%m"),
                        "revenue": round(base_rev * (1.0 + yoy / 100.0), 2),
                        "mom_pct": round(mom, 4),
                        "yoy_pct": round(yoy, 4),
                        "announced_at": ann_dt,
                        "source": "synthetic_pit",
                    }
                )
        self.tw_rev_df = pd.DataFrame(rev_rows)

        # Quarterly financials filed 45 days after quarter end
        fin_rows: list[dict[str, Any]] = []
        quarter_ends = pd.date_range(start=dates[0] - pd.DateOffset(months=4), end=dates[-1], freq="QE")
        for s_idx, (sym, mkt) in enumerate([(s, "TW") for s, _, _ in tw_items] + [(s, "US") for s, _, _ in us_items]):
            base_pe = 11.0 + (s_idx % 6) * 4.5
            base_pb = 1.4 + (s_idx % 5) * 0.8
            base_roe = 0.12 + (s_idx % 5) * 0.04
            base_gm = 0.28 + (s_idx % 4) * 0.08
            for q_dt in quarter_ends:
                filed_at = (q_dt + pd.DateOffset(days=45)).strftime("%Y-%m-%dT16:00:00Z")
                fiscal_p = f"{q_dt.year}Q{((q_dt.month - 1) // 3) + 1}"
                metrics = {
                    "pe_ratio": round(max(4.0, base_pe + float(rng.normal(0.0, 1.5))), 4),
                    "pb_ratio": round(max(0.5, base_pb + float(rng.normal(0.0, 0.2))), 4),
                    "roe": round(base_roe + float(rng.normal(0.0, 0.015)), 4),
                    "gross_margin": round(min(0.85, max(0.05, base_gm + float(rng.normal(0.0, 0.02)))), 4),
                    "eps": round(max(0.2, 2.5 + (s_idx % 4) * 1.1 + float(rng.normal(0.0, 0.3))), 4),
                    "debt_ratio": round(0.30 + (s_idx % 4) * 0.08, 4),
                }
                for m_name, m_val in metrics.items():
                    fin_rows.append(
                        {
                            "symbol": sym,
                            "market": mkt,
                            "fiscal_period": fiscal_p,
                            "metric_name": m_name,
                            "metric_value": m_val,
                            "filed_at": filed_at,
                            "source": "synthetic_pit",
                        }
                    )
        self.financials_df = pd.DataFrame(fin_rows)

        return {
            "universe_count": len(self.universe_df),
            "ohlcv_rows": len(self.ohlcv_df),
            "tw_revenue_rows": len(self.tw_rev_df),
            "financials_rows": len(self.financials_df),
            "tw_chips_rows": len(self.tw_chips_df),
        }

    def get_universe(self, market: str | None = None) -> pd.DataFrame:
        if self.universe_df.empty:
            return pd.DataFrame(columns=["symbol", "market", "name", "sector", "index_group", "is_active", "updated_at"])
        df = self.universe_df.copy()
        if market and market.upper() != "ALL":
            df = df[df["market"].str.upper() == market.upper()]
        return df.reset_index(drop=True)

    def get_ohlcv_panel(
        self,
        symbols: list[str],
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        if self.ohlcv_df.empty or not symbols:
            return pd.DataFrame(columns=["symbol", "market", "trade_date", "open", "high", "low", "close", "adj_close", "volume", "source"])
        s_norm = str(pd.Timestamp(start_date).date())
        e_norm = str(pd.Timestamp(end_date).date())
        mask = (
            self.ohlcv_df["symbol"].isin(symbols)
            & (self.ohlcv_df["trade_date"] >= s_norm)
            & (self.ohlcv_df["trade_date"] <= e_norm)
        )
        return self.ohlcv_df.loc[mask].sort_values(["symbol", "trade_date"]).reset_index(drop=True)

    def get_point_in_time_snapshot(
        self,
        as_of_date: str,
        symbols: list[str] | None = None,
        market: str | None = None,
    ) -> pd.DataFrame:
        as_of_dt = pd.Timestamp(as_of_date).date()
        as_of_str = str(as_of_dt)
        as_of_ts = pd.Timestamp(f"{as_of_str}T23:59:59Z")

        uni = self.get_universe(market=market)
        if symbols is not None:
            uni = uni[uni["symbol"].isin(symbols)]
        if uni.empty:
            return pd.DataFrame()

        target_syms = uni["symbol"].tolist()
        rows: list[dict[str, Any]] = []

        # Filter OHLCV strictly <= as_of_date
        ohlcv_valid = pd.DataFrame()
        if not self.ohlcv_df.empty:
            o_mask = self.ohlcv_df["symbol"].isin(target_syms) & (self.ohlcv_df["trade_date"] <= as_of_str)
            ohlcv_valid = self.ohlcv_df.loc[o_mask].sort_values("trade_date")

        rev_valid = pd.DataFrame()
        if not self.tw_rev_df.empty:
            ann_ts = pd.to_datetime(self.tw_rev_df["announced_at"], utc=True)
            r_mask = self.tw_rev_df["symbol"].isin(target_syms) & (ann_ts <= as_of_ts)
            rev_valid = self.tw_rev_df.loc[r_mask].assign(_ann=ann_ts[r_mask]).sort_values("_ann")

        fin_valid = pd.DataFrame()
        if not self.financials_df.empty:
            fld_ts = pd.to_datetime(self.financials_df["filed_at"], utc=True)
            f_mask = self.financials_df["symbol"].isin(target_syms) & (fld_ts <= as_of_ts)
            fin_valid = self.financials_df.loc[f_mask].assign(_fld=fld_ts[f_mask]).sort_values("_fld")

        chips_valid = pd.DataFrame()
        if not self.tw_chips_df.empty:
            av_ts = pd.to_datetime(self.tw_chips_df["available_at"], utc=True)
            c_mask = (
                self.tw_chips_df["symbol"].isin(target_syms)
                & (self.tw_chips_df["trade_date"] <= as_of_str)
                & (av_ts <= as_of_ts)
            )
            chips_valid = self.tw_chips_df.loc[c_mask].sort_values("trade_date")

        for u_row in uni.to_dict(orient="records"):
            sym = str(u_row["symbol"])
            rec: dict[str, Any] = {
                "symbol": sym,
                "market": str(u_row["market"]),
                "name": str(u_row.get("name", sym)),
                "sector": str(u_row.get("sector", "")),
                "index_group": str(u_row.get("index_group", "")),
                "as_of_date": as_of_str,
            }
            if not ohlcv_valid.empty:
                so = ohlcv_valid[ohlcv_valid["symbol"] == sym]
                if not so.empty:
                    last_o = so.iloc[-1]
                    rec["trade_date"] = str(last_o["trade_date"])
                    rec["close"] = float(last_o["close"])
                    rec["adj_close"] = float(last_o.get("adj_close", last_o["close"]))
                    rec["volume"] = float(last_o["volume"])
            if not rev_valid.empty:
                sr = rev_valid[rev_valid["symbol"] == sym]
                if not sr.empty:
                    last_r = sr.iloc[-1]
                    rec["yoy_pct"] = float(last_r["yoy_pct"])
                    rec["mom_pct"] = float(last_r["mom_pct"])
            if not fin_valid.empty:
                sf = fin_valid[fin_valid["symbol"] == sym]
                if not sf.empty:
                    latest_metrics = sf.groupby("metric_name", sort=False)["metric_value"].last().to_dict()
                    for k, v in latest_metrics.items():
                        rec[str(k)] = float(v)
            if not chips_valid.empty:
                sc = chips_valid[chips_valid["symbol"] == sym]
                if not sc.empty:
                    last_c = sc.iloc[-1]
                    rec["foreign_net"] = float(last_c["foreign_net"])
                    rec["trust_net"] = float(last_c["trust_net"])
                    rec["dealer_net"] = float(last_c["dealer_net"])
            rows.append(rec)

        return pd.DataFrame(rows)


def normalize_factor_name(name: str) -> str:
    """Resolve user-supplied factor aliases to canonical factor names."""
    key = name.strip().lower()
    if key in FACTOR_ALIASES:
        return FACTOR_ALIASES[key]
    raise ValueError(f"Unsupported factor name: {name!r}. Supported: {sorted(set(FACTOR_ALIASES))}")


def canonicalize_factors(factors: list[str] | None) -> list[str]:
    """Normalize and deduplicate factor names while preserving order."""
    raw = list(factors) if factors else list(DEFAULT_FACTORS)
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        canon = normalize_factor_name(item)
        if canon not in seen:
            seen.add(canon)
            out.append(canon)
    return out


def _cross_sectional_zscore(values: pd.Series) -> pd.Series:
    """Compute winsorized cross-sectional z-score strictly within one date's cross-section."""
    numeric = pd.to_numeric(values, errors="coerce").astype("float64")
    valid = numeric.dropna()
    if valid.empty:
        return pd.Series(np.nan, index=values.index, dtype="float64")
    if len(valid) == 1:
        out = pd.Series(np.nan, index=values.index, dtype="float64")
        out.loc[valid.index] = 0.0
        return out

    med = float(valid.median())
    mad = float((valid - med).abs().median())
    if mad > 1e-12:
        scale = 1.4826 * mad
        clipped = valid.clip(lower=med - 3.5 * scale, upper=med + 3.5 * scale)
    else:
        std_raw = float(valid.std(ddof=0))
        if std_raw > 1e-12:
            mean_raw = float(valid.mean())
            clipped = valid.clip(lower=mean_raw - 3.5 * std_raw, upper=mean_raw + 3.5 * std_raw)
        else:
            clipped = valid

    mean = float(clipped.mean())
    std = float(clipped.std(ddof=0))
    out = pd.Series(np.nan, index=values.index, dtype="float64")
    if std <= 1e-12 or not math.isfinite(std):
        out.loc[valid.index] = 0.0
    else:
        out.loc[valid.index] = ((clipped - mean) / std).round(6)
    return out


def _estimate_causal_quantglass_forecast(closes: np.ndarray) -> dict[str, float]:
    """Deterministic causal 5-step quantile band estimator strictly using closes <= as_of_date."""
    if len(closes) < 5 or closes[-1] <= 0:
        spot = float(closes[-1]) if len(closes) > 0 else 1.0
        return {"p10": spot, "p50": spot, "p90": spot}
    spot = float(closes[-1])
    tail = closes[-min(len(closes), 61) :]
    log_rets = np.diff(np.log(np.maximum(tail, 1e-8)))
    if len(log_rets) < 2:
        return {"p10": spot, "p50": spot, "p90": spot}
    mu = float(np.mean(log_rets[-min(len(log_rets), 20) :]))
    sigma = float(np.std(log_rets, ddof=1))
    horizon = 5.0
    drift = float(np.clip(mu * horizon, -0.15, 0.15))
    spread = float(max(sigma * math.sqrt(horizon) * 1.2816, 1e-4))
    p50 = spot * math.exp(drift)
    p10 = spot * math.exp(drift - spread)
    p90 = spot * math.exp(drift + spread)
    return {
        "p10": round(float(min(p10, p50)), 4),
        "p50": round(float(p50), 4),
        "p90": round(float(max(p90, p50)), 4),
    }


@dataclass(frozen=True)
class ScreenedCandidate:
    """Single ranked security from cross-sectional Point-in-Time screening."""

    rank: int
    symbol: str
    name: str
    market: str
    close: float
    composite_score: float
    factor_scores: dict[str, float | None]
    raw_factors: dict[str, float | None] = field(default_factory=dict)
    forecast_p10: float | None = None
    forecast_p50: float | None = None
    forecast_p90: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "rank": self.rank,
            "symbol": self.symbol,
            "name": self.name,
            "market": self.market,
            "close": self.close,
            "composite_score": self.composite_score,
            "factor_scores": dict(self.factor_scores),
        }
        if self.forecast_p10 is not None:
            payload["forecast_p10"] = self.forecast_p10
        if self.forecast_p50 is not None:
            payload["forecast_p50"] = self.forecast_p50
        if self.forecast_p90 is not None:
            payload["forecast_p90"] = self.forecast_p90
        return payload


@dataclass(frozen=True)
class ScreenResult:
    """Output bundle from FactorScreener.screen()."""

    market: str
    as_of_date: str
    top_k: int
    factors_used: list[str]
    total_universe: int
    items: list[ScreenedCandidate]

    def to_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "as_of_date": self.as_of_date,
            "top_k": self.top_k,
            "factors_used": list(self.factors_used),
            "total_universe": self.total_universe,
            "count": len(self.items),
            "items": [c.to_dict() for c in self.items],
        }


class FactorScreener:
    """Strictly Point-in-Time cross-sectional factor computation and Top-K screening engine."""

    def __init__(self, store: PointInTimeStoreProtocol) -> None:
        self._store = store

    def resolve_latest_as_of_date(self, market: str | None = None) -> str:
        """Determine the latest available trade_date from the store without look-ahead."""
        uni = self._store.get_universe(market=None if (market is None or market.upper() == "ALL") else market.upper())
        if uni.empty:
            return datetime.now(timezone.utc).strftime("%Y-%m-%d")
        syms = [str(s) for s in uni["symbol"].tolist()][:10]
        panel = self._store.get_ohlcv_panel(syms, "1990-01-01", "2099-12-31")
        if panel.empty or "trade_date" not in panel.columns:
            return datetime.now(timezone.utc).strftime("%Y-%m-%d")
        max_dt = pd.to_datetime(panel["trade_date"]).max()
        return max_dt.strftime("%Y-%m-%d")

    def compute_factor_frame(
        self,
        as_of_date: str,
        market: str = "TW",
        symbols: list[str] | None = None,
        factors: list[str] | None = None,
        weights: dict[str, float] | None = None,
        include_quantglass_forecast: bool = False,
        forecast_overrides: dict[str, dict[str, float]] | None = None,
        forecast_provider: Callable[[str, pd.DataFrame], dict[str, float]] | None = None,
        ohlcv_panel: pd.DataFrame | None = None,
    ) -> tuple[pd.DataFrame, list[str]]:
        """Compute raw and cross-sectionally standardized factor scores strictly as of ``as_of_date``."""
        as_of_norm = pd.Timestamp(as_of_date).strftime("%Y-%m-%d")
        mkt_norm = market.upper() if market else "ALL"
        canon_factors = canonicalize_factors(factors)
        if include_quantglass_forecast:
            for f_name in ("forecast_expected_return", "forecast_interval_width"):
                if f_name not in canon_factors:
                    canon_factors.append(f_name)

        uni = self._store.get_universe(market=None if mkt_norm == "ALL" else mkt_norm)
        if symbols is not None:
            req_set = {s.strip().upper() for s in symbols if s.strip()}
            uni = uni[uni["symbol"].str.upper().isin(req_set)]
        elif "index_group" in uni.columns:
            uni = uni[uni["index_group"].fillna("").str.upper() != "BENCHMARK"]

        if "is_active" in uni.columns:
            uni = uni[uni["is_active"].astype(bool)]

        if uni.empty:
            return pd.DataFrame(), canon_factors

        target_syms = [str(s) for s in uni["symbol"].tolist()]
        snapshot_df = self._store.get_point_in_time_snapshot(
            as_of_date=as_of_norm,
            symbols=target_syms,
            market=None if mkt_norm == "ALL" else mkt_norm,
        )

        # Fetch OHLCV strictly bounded to <= as_of_norm (lookback ~130 calendar days for 60 trading days)
        start_lb = (pd.Timestamp(as_of_norm) - timedelta(days=160)).strftime("%Y-%m-%d")
        if ohlcv_panel is None:
            panel = self._store.get_ohlcv_panel(target_syms, start_lb, as_of_norm)
        else:
            panel = ohlcv_panel.copy()

        # Defensive hard causal filter on trade_date <= as_of_norm regardless of store behavior
        if not panel.empty and "trade_date" in panel.columns:
            td_norm = pd.to_datetime(panel["trade_date"]).dt.strftime("%Y-%m-%d")
            panel = panel.loc[(td_norm <= as_of_norm) & (panel["symbol"].isin(target_syms))].copy()
            panel["_td"] = td_norm.loc[panel.index]
            panel = panel.sort_values(["symbol", "_td"])

        snap_by_sym: dict[str, dict[str, Any]] = {}
        if not snapshot_df.empty:
            for row in snapshot_df.to_dict(orient="records"):
                snap_by_sym[str(row["symbol"])] = row

        uni_by_sym: dict[str, dict[str, Any]] = {
            str(r["symbol"]): r for r in uni.to_dict(orient="records")
        }

        grouped_ohlcv: dict[str, pd.DataFrame] = {}
        if not panel.empty:
            for sym, grp in panel.groupby("symbol", sort=False):
                grouped_ohlcv[str(sym)] = grp.reset_index(drop=True)

        raw_rows: list[dict[str, Any]] = []
        for sym in target_syms:
            u_info = uni_by_sym.get(sym, {})
            s_info = snap_by_sym.get(sym, {})
            sym_df = grouped_ohlcv.get(sym, pd.DataFrame())

            # Price series up to as_of_date
            close_col = "adj_close" if (not sym_df.empty and "adj_close" in sym_df.columns and sym_df["adj_close"].notna().all()) else "close"
            closes = sym_df[close_col].astype("float64").to_numpy() if (not sym_df.empty and close_col in sym_df.columns) else np.array([], dtype="float64")
            latest_close = float(closes[-1]) if len(closes) > 0 else _safe_float(s_info.get("close"))
            latest_vol = float(sym_df["volume"].iloc[-1]) if (not sym_df.empty and "volume" in sym_df.columns) else _safe_float(s_info.get("volume"))

            if latest_close is None or not math.isfinite(latest_close) or latest_close <= 0:
                continue

            mom_20 = (float(closes[-1] / closes[-21] - 1.0) if len(closes) >= 21 and closes[-21] > 0 else np.nan)
            mom_60 = (float(closes[-1] / closes[-61] - 1.0) if len(closes) >= 61 and closes[-61] > 0 else np.nan)
            if len(closes) >= 21:
                rets_20 = np.diff(closes[-21:]) / np.maximum(closes[-21:-1], 1e-8)
                vol_20 = float(np.std(rets_20, ddof=1) * math.sqrt(252.0))
            elif len(closes) >= 6:
                rets_k = np.diff(closes) / np.maximum(closes[:-1], 1e-8)
                vol_20 = float(np.std(rets_k, ddof=1) * math.sqrt(252.0))
            else:
                vol_20 = np.nan

            pe = _safe_float(s_info.get("pe_ratio") if "pe_ratio" in s_info else s_info.get("pe"))
            pb = _safe_float(s_info.get("pb_ratio") if "pb_ratio" in s_info else s_info.get("pb"))
            earnings_yield = (1.0 / pe) if (pe is not None and pe > 0.0) else np.nan
            book_to_price = (1.0 / pb) if (pb is not None and pb > 0.0) else np.nan

            roe = _safe_float(s_info.get("roe"))
            gm = _safe_float(s_info.get("gross_margin"))

            rev_yoy = _safe_float(s_info.get("yoy_pct") if "yoy_pct" in s_info else s_info.get("rev_yoy"))
            rev_mom = _safe_float(s_info.get("mom_pct") if "mom_pct" in s_info else s_info.get("rev_mom"))

            f_net = _safe_float(s_info.get("foreign_net"))
            t_net = _safe_float(s_info.get("trust_net"))
            d_net = _safe_float(s_info.get("dealer_net"))
            inst_ratio_direct = _safe_float(s_info.get("inst_net_buy_ratio"))
            if inst_ratio_direct is not None:
                inst_net_buy = inst_ratio_direct
            elif (f_net is not None or t_net is not None or d_net is not None) and latest_vol is not None and latest_vol > 0:
                inst_net_buy = ((f_net or 0.0) + (t_net or 0.0) + (d_net or 0.0)) / max(latest_vol, 1.0)
            else:
                inst_net_buy = np.nan

            p10 = p50 = p90 = None
            f_exp_ret = np.nan
            f_width_score = np.nan
            if include_quantglass_forecast or "forecast_expected_return" in canon_factors or "forecast_interval_width" in canon_factors:
                ov = (forecast_overrides or {}).get(sym)
                if ov is not None:
                    p10 = _safe_float(ov.get("p10", ov.get("forecast_p10")))
                    p50 = _safe_float(ov.get("p50", ov.get("forecast_p50")))
                    p90 = _safe_float(ov.get("p90", ov.get("forecast_p90")))
                elif forecast_provider is not None and not sym_df.empty:
                    prov = forecast_provider(sym, sym_df)
                    p10 = _safe_float(prov.get("p10", prov.get("forecast_p10")))
                    p50 = _safe_float(prov.get("p50", prov.get("forecast_p50")))
                    p90 = _safe_float(prov.get("p90", prov.get("forecast_p90")))
                else:
                    est = _estimate_causal_quantglass_forecast(closes)
                    p10, p50, p90 = est["p10"], est["p50"], est["p90"]

                if p50 is not None and latest_close > 0:
                    f_exp_ret = float((p50 - latest_close) / latest_close)
                if p10 is not None and p90 is not None and latest_close > 0:
                    f_width_score = -float(max(0.0, p90 - p10) / latest_close)

            raw_rows.append(
                {
                    "symbol": sym,
                    "name": str(s_info.get("name") or u_info.get("name") or sym),
                    "market": str(s_info.get("market") or u_info.get("market") or mkt_norm),
                    "close": round(float(latest_close), 4),
                    "raw_momentum": mom_20,
                    "raw_momentum_60d": mom_60,
                    "raw_volatility": (-vol_20 if (vol_20 is not None and math.isfinite(vol_20)) else np.nan),
                    "raw_value_pe": earnings_yield,
                    "raw_value_pb": book_to_price,
                    "raw_quality_roe": roe if roe is not None else np.nan,
                    "raw_quality_gm": gm if gm is not None else np.nan,
                    "raw_tw_rev_yoy": rev_yoy if rev_yoy is not None else np.nan,
                    "raw_tw_rev_mom": rev_mom if rev_mom is not None else np.nan,
                    "raw_tw_inst_net_buy": inst_net_buy,
                    "raw_forecast_expected_return": f_exp_ret,
                    "raw_forecast_interval_width": f_width_score,
                    "forecast_p10": p10,
                    "forecast_p50": p50,
                    "forecast_p90": p90,
                }
            )

        if not raw_rows:
            return pd.DataFrame(), canon_factors

        df = pd.DataFrame(raw_rows)

        # Standardize atomic factors strictly across this single as_of_date cross-section
        atomic_cols = [
            "momentum",
            "momentum_60d",
            "volatility",
            "value_pe",
            "value_pb",
            "quality_roe",
            "quality_gm",
            "tw_rev_yoy",
            "tw_rev_mom",
            "tw_inst_net_buy",
            "forecast_expected_return",
            "forecast_interval_width",
        ]
        for f in atomic_cols:
            df[f"z_{f}"] = _cross_sectional_zscore(df[f"raw_{f}"])

        # Composite value & quality factors from their standardized components
        df["z_value"] = df[["z_value_pe", "z_value_pb"]].mean(axis=1, skipna=True)
        df["z_quality"] = df[["z_quality_roe", "z_quality_gm"]].mean(axis=1, skipna=True)

        # Weighted composite score across requested canonical factors
        norm_weights: dict[str, float] = {}
        for f in canon_factors:
            w = 1.0
            if weights:
                for k, val in weights.items():
                    if normalize_factor_name(k) == f:
                        w = float(val)
                        break
            norm_weights[f] = max(0.0, w)

        comp_scores: list[float] = []
        for row in df.to_dict(orient="records"):
            w_sum = 0.0
            s_sum = 0.0
            for f in canon_factors:
                val = row.get(f"z_{f}")
                w = norm_weights.get(f, 1.0)
                if val is not None and pd.notna(val) and math.isfinite(float(val)) and w > 0.0:
                    s_sum += float(val) * w
                    w_sum += w
            comp_scores.append(round(s_sum / w_sum, 6) if w_sum > 0.0 else float("nan"))

        df["composite_score"] = comp_scores
        df = df.dropna(subset=["composite_score"]).copy()
        df = df.sort_values(["composite_score", "symbol"], ascending=[False, True]).reset_index(drop=True)
        df["rank"] = np.arange(1, len(df) + 1)
        return df, canon_factors

    def screen(
        self,
        market: str = "TW",
        as_of_date: str | None = None,
        top_k: int = 15,
        factors: list[str] | None = None,
        weights: dict[str, float] | None = None,
        symbols: list[str] | None = None,
        include_quantglass_forecast: bool = False,
        forecast_overrides: dict[str, dict[str, float]] | None = None,
        forecast_provider: Callable[[str, pd.DataFrame], dict[str, float]] | None = None,
    ) -> ScreenResult:
        """Rank the Point-in-Time universe on ``as_of_date`` and return the Top-K candidates."""
        resolved_date = as_of_date or self.resolve_latest_as_of_date(market=market)
        df, canon_factors = self.compute_factor_frame(
            as_of_date=resolved_date,
            market=market,
            symbols=symbols,
            factors=factors,
            weights=weights,
            include_quantglass_forecast=include_quantglass_forecast,
            forecast_overrides=forecast_overrides,
            forecast_provider=forecast_provider,
        )

        total_universe = len(df)
        top_df = df.head(max(1, int(top_k))) if not df.empty else df
        items: list[ScreenedCandidate] = []
        for row in top_df.to_dict(orient="records"):
            f_scores: dict[str, float | None] = {}
            r_scores: dict[str, float | None] = {}
            for f in canon_factors:
                zv = row.get(f"z_{f}")
                f_scores[f] = round(float(zv), 4) if (zv is not None and pd.notna(zv) and math.isfinite(float(zv))) else None
                raw_col = f"raw_{f}"
                if raw_col in row:
                    rv = row.get(raw_col)
                    r_scores[f] = round(float(rv), 6) if (rv is not None and pd.notna(rv) and math.isfinite(float(rv))) else None

            p10 = _safe_float(row.get("forecast_p10"))
            p50 = _safe_float(row.get("forecast_p50"))
            p90 = _safe_float(row.get("forecast_p90"))
            items.append(
                ScreenedCandidate(
                    rank=int(row["rank"]),
                    symbol=str(row["symbol"]),
                    name=str(row["name"]),
                    market=str(row["market"]),
                    close=float(row["close"]),
                    composite_score=round(float(row["composite_score"]), 4),
                    factor_scores=f_scores,
                    raw_factors=r_scores,
                    forecast_p10=round(p10, 4) if p10 is not None else None,
                    forecast_p50=round(p50, 4) if p50 is not None else None,
                    forecast_p90=round(p90, 4) if p90 is not None else None,
                )
            )

        return ScreenResult(
            market=market.upper() if market else "ALL",
            as_of_date=pd.Timestamp(resolved_date).strftime("%Y-%m-%d"),
            top_k=max(1, int(top_k)),
            factors_used=canon_factors,
            total_universe=total_universe,
            items=items,
        )


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None
