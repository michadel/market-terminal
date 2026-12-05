"""FinLab-style Cross-Sectional Portfolio Rebalancing & Dual-Friction Backtest Engine.

Implements strictly causal Point-in-Time rebalancing across ``M`` / ``W`` / ``D`` schedules
with mandatory dual-friction accounting:
- Zero friction (0% fees, 0% tax, 0% slippage)
- Realistic friction:
  - Taiwan (TW): buy fee 0.001425 * discount (default 0.6), sell fee 0.001425 * discount
    + 0.003 (0.3%) securities transaction tax + slippage (default 0.0005)
  - US (US): buy/sell fee 0.0005 + slippage 0.0005

Also computes Buy-and-Hold benchmark (``0050.TW`` or ``SPY``), yearly return breakdown,
annualized turnover, and moving-block bootstrap confidence intervals preserving
serial autocorrelation and strategy-benchmark cross-correlation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Literal

import numpy as np
import pandas as pd

from gateway.core.factor_screener import (
    DEFAULT_FACTORS,
    FactorScreener,
    PointInTimeStoreProtocol,
    canonicalize_factors,
)

RebalanceFreq = Literal["M", "W", "D"]

TW_BASE_BROKER_FEE = 0.001425
TW_SELL_TAX_RATE = 0.003
US_BROKER_FEE = 0.0005
DEFAULT_TW_FEE_DISCOUNT = 0.6
DEFAULT_SLIPPAGE = 0.0005


@dataclass(frozen=True)
class FrictionSchedule:
    """Per-market transaction cost schedule."""

    tw_fee_discount: float = DEFAULT_TW_FEE_DISCOUNT
    tw_sell_tax: float = TW_SELL_TAX_RATE
    us_fee_rate: float = US_BROKER_FEE
    slippage: float = DEFAULT_SLIPPAGE

    def buy_cost_rate(self, symbol: str, market: str) -> float:
        is_tw = symbol.upper().endswith((".TW", ".TWO")) or market.upper() == "TW"
        if is_tw:
            return TW_BASE_BROKER_FEE * self.tw_fee_discount + self.slippage
        return self.us_fee_rate + self.slippage

    def sell_cost_rate(self, symbol: str, market: str) -> float:
        is_tw = symbol.upper().endswith((".TW", ".TWO")) or market.upper() == "TW"
        if is_tw:
            return TW_BASE_BROKER_FEE * self.tw_fee_discount + self.tw_sell_tax + self.slippage
        return self.us_fee_rate + self.slippage


def compute_portfolio_metrics(
    daily_returns: np.ndarray,
    equity_values: np.ndarray,
    trading_days_per_year: int = 252,
) -> dict[str, float]:
    """Compute CAGR, Sharpe, Sortino, MDD (<= 0), and daily win_rate from equity & return series."""
    if len(equity_values) < 2 or len(daily_returns) == 0:
        return {
            "cagr": 0.0,
            "sharpe": 0.0,
            "sortino": 0.0,
            "mdd": 0.0,
            "win_rate": 0.0,
        }

    start_val = float(equity_values[0])
    end_val = float(equity_values[-1])
    n_days = len(daily_returns)
    if start_val > 0.0 and end_val > 0.0 and n_days > 0:
        cagr = float((end_val / start_val) ** (trading_days_per_year / n_days) - 1.0)
    elif end_val <= 0.0:
        cagr = -1.0
    else:
        cagr = 0.0

    mean_r = float(np.mean(daily_returns))
    std_r = float(np.std(daily_returns, ddof=1)) if n_days > 1 else 0.0
    sharpe = float((mean_r / std_r) * math.sqrt(trading_days_per_year)) if std_r > 1e-12 else 0.0

    downside = np.minimum(daily_returns, 0.0)
    downside_rms = float(np.sqrt(np.mean(downside ** 2)))
    sortino = float((mean_r / downside_rms) * math.sqrt(trading_days_per_year)) if downside_rms > 1e-12 else 0.0

    running_max = np.maximum.accumulate(equity_values)
    drawdowns = equity_values / np.maximum(running_max, 1e-12) - 1.0
    mdd = float(np.min(drawdowns))

    active_days = daily_returns[np.abs(daily_returns) > 1e-12]
    win_rate = float(np.mean(active_days > 0.0)) if len(active_days) > 0 else 0.0

    return {
        "cagr": round(cagr, 6),
        "sharpe": round(sharpe, 4),
        "sortino": round(sortino, 4),
        "mdd": round(min(0.0, mdd), 6),
        "win_rate": round(win_rate, 4),
    }


def compute_block_bootstrap_ci(
    strategy_returns: np.ndarray,
    benchmark_returns: np.ndarray,
    block_size: int = 10,
    n_samples: int = 500,
    seed: int = 42,
    trading_days_per_year: int = 252,
) -> dict[str, Any]:
    """Moving-block bootstrap preserving serial autocorrelation and cross-correlation.

    Resamples contiguous blocks of length ``block_size`` jointly from
    ``(strategy_returns, benchmark_returns)`` to compute 95% Sharpe CI and a
    one-sided centered bootstrap p-value for excess return over benchmark.
    """
    n = min(len(strategy_returns), len(benchmark_returns))
    if n < 5:
        return {
            "block_size": int(max(1, block_size)),
            "n_samples": int(n_samples),
            "sharpe_ci_low": 0.0,
            "sharpe_ci_high": 0.0,
            "excess_return_p_value": 1.0,
        }

    s_ret = np.asarray(strategy_returns[:n], dtype="float64")
    b_ret = np.asarray(benchmark_returns[:n], dtype="float64")
    blk = max(2, min(int(block_size), n))
    n_blocks = int(math.ceil(n / blk))
    max_start = max(1, n - blk + 1)

    rng = np.random.default_rng(seed)
    excess = s_ret - b_ret
    obs_excess_mean = float(np.mean(excess))
    centered_excess = excess - obs_excess_mean

    boot_sharpes = np.empty(n_samples, dtype="float64")
    exceed_count = 0

    for i in range(n_samples):
        starts = rng.integers(0, max_start, size=n_blocks)
        idx = np.concatenate([np.arange(st, st + blk) for st in starts])[:n]
        sample_s = s_ret[idx]
        std_s = float(np.std(sample_s, ddof=1)) if n > 1 else 0.0
        boot_sharpes[i] = (
            float(np.mean(sample_s) / std_s * math.sqrt(trading_days_per_year))
            if std_s > 1e-12
            else 0.0
        )
        # Centered null test for H0: E[excess] <= 0
        if float(np.mean(centered_excess[idx])) >= obs_excess_mean:
            exceed_count += 1

    ci_low = float(np.percentile(boot_sharpes, 2.5))
    ci_high = float(np.percentile(boot_sharpes, 97.5))
    p_value = float((exceed_count + 1) / (n_samples + 1))

    return {
        "block_size": blk,
        "n_samples": int(n_samples),
        "sharpe_ci_low": round(ci_low, 4),
        "sharpe_ci_high": round(ci_high, 4),
        "excess_return_p_value": round(p_value, 4),
    }


def select_rebalance_dates(dates: pd.DatetimeIndex, freq: RebalanceFreq) -> set[str]:
    """Select causal end-of-period rebalance dates from an ordered trading-day index."""
    if len(dates) == 0:
        return set()
    freq_u = freq.upper()
    if freq_u == "D":
        return {d.strftime("%Y-%m-%d") for d in dates[:-1]}

    df_idx = pd.DataFrame({"dt": dates})
    if freq_u == "W":
        iso = dates.isocalendar()
        df_idx["period"] = [f"{int(y)}-W{int(w):02d}" for y, w in zip(iso.year, iso.week)]
    elif freq_u == "M":
        df_idx["period"] = dates.strftime("%Y-%m")
    else:
        raise ValueError(f"Unsupported rebalance_freq: {freq!r}. Expected 'M', 'W', or 'D'.")

    period_ends = df_idx.groupby("period", sort=False)["dt"].last().tolist()
    last_date_str = dates[-1].strftime("%Y-%m-%d")
    selected = {d.strftime("%Y-%m-%d") for d in period_ends}
    selected.add(dates[0].strftime("%Y-%m-%d"))
    selected.discard(last_date_str)
    return selected


def _compute_yearly_returns(
    dates: list[str],
    zero_values: list[float],
    fric_values: list[float],
    bench_values: list[float],
) -> list[dict[str, Any]]:
    """Compute calendar-year percentage return breakdown for all three equity curves."""
    if not dates:
        return []
    df = pd.DataFrame(
        {
            "year": [int(d[:4]) for d in dates],
            "zero": zero_values,
            "fric": fric_values,
            "bench": bench_values,
        }
    )
    out: list[dict[str, Any]] = []
    prev_zero = float(zero_values[0])
    prev_fric = float(fric_values[0])
    prev_bench = float(bench_values[0])

    for yr, grp in df.groupby("year", sort=True):
        end_zero = float(grp["zero"].iloc[-1])
        end_fric = float(grp["fric"].iloc[-1])
        end_bench = float(grp["bench"].iloc[-1])
        z_pct = ((end_zero / prev_zero) - 1.0) * 100.0 if prev_zero > 0 else 0.0
        f_pct = ((end_fric / prev_fric) - 1.0) * 100.0 if prev_fric > 0 else 0.0
        b_pct = ((end_bench / prev_bench) - 1.0) * 100.0 if prev_bench > 0 else 0.0
        out.append(
            {
                "year": int(yr),
                "zero_friction_pct": round(z_pct, 2),
                "with_friction_pct": round(f_pct, 2),
                "benchmark_pct": round(b_pct, 2),
            }
        )
        prev_zero = end_zero
        prev_fric = end_fric
        prev_bench = end_bench
    return out


class PortfolioBacktester:
    """FinLab-style cross-sectional portfolio backtester with dual-friction accounting."""

    def __init__(self, store: PointInTimeStoreProtocol) -> None:
        self._store = store
        self._screener = FactorScreener(store)

    def run(
        self,
        market: str = "TW",
        symbols: list[str] | None = None,
        rebalance_freq: RebalanceFreq = "M",
        top_k: int = 5,
        factors: list[str] | None = None,
        weights: dict[str, float] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        initial_capital: float = 1_000_000.0,
        tw_fee_discount: float = DEFAULT_TW_FEE_DISCOUNT,
        slippage: float = DEFAULT_SLIPPAGE,
        bootstrap_block_size: int = 10,
        bootstrap_samples: int = 500,
    ) -> dict[str, Any]:
        """Execute a strictly causal Point-in-Time cross-sectional backtest."""
        mkt_norm = market.upper() if market else "TW"
        canon_factors = canonicalize_factors(factors or list(DEFAULT_FACTORS))
        friction = FrictionSchedule(tw_fee_discount=tw_fee_discount, slippage=slippage)

        uni = self._store.get_universe(market=None if mkt_norm == "ALL" else mkt_norm)
        if symbols is not None:
            req_set = {s.strip().upper() for s in symbols if s.strip()}
            uni = uni[uni["symbol"].str.upper().isin(req_set)]
        elif "index_group" in uni.columns:
            uni = uni[uni["index_group"].fillna("").str.upper() != "BENCHMARK"]

        if "is_active" in uni.columns:
            uni = uni[uni["is_active"].astype(bool)]

        if uni.empty:
            raise ValueError(f"No symbols available in PointInTimeStore for market={mkt_norm!r}")

        trade_symbols = [str(s) for s in uni["symbol"].tolist()]
        sym_market_map = {str(r["symbol"]): str(r["market"]).upper() for r in uni.to_dict(orient="records")}

        # Fetch full OHLCV panel including 90-day warmup before start_date so 60D factors work on day 1
        panel_all = self._store.get_ohlcv_panel(trade_symbols, "1990-01-01", end_date or "2099-12-31")
        if panel_all.empty:
            raise ValueError(f"No OHLCV data available for symbols={trade_symbols[:5]}")

        panel_all = panel_all.copy()
        panel_all["_dt"] = pd.to_datetime(panel_all["trade_date"])
        panel_all["_d_str"] = panel_all["_dt"].dt.strftime("%Y-%m-%d")
        panel_all = panel_all.sort_values(["_dt", "symbol"]).reset_index(drop=True)

        all_dates = pd.DatetimeIndex(sorted(panel_all["_dt"].unique()))
        if len(all_dates) < 25:
            raise ValueError(f"Insufficient trading days ({len(all_dates)}) for cross-sectional backtest")

        # Default start_date skips initial 60-day factor warmup if caller omitted start_date
        if start_date:
            s_ts = pd.Timestamp(start_date)
            eval_dates = all_dates[all_dates >= s_ts]
            if len(eval_dates) < 5:
                eval_dates = all_dates[min(60, len(all_dates) // 3) :]
        else:
            warmup_idx = min(60, max(10, len(all_dates) // 4))
            eval_dates = all_dates[warmup_idx:]

        if end_date:
            e_ts = pd.Timestamp(end_date)
            eval_dates = eval_dates[eval_dates <= e_ts]

        if len(eval_dates) < 5:
            raise ValueError("Backtest evaluation window has fewer than 5 trading days")

        eval_start_str = eval_dates[0].strftime("%Y-%m-%d")
        eval_end_str = eval_dates[-1].strftime("%Y-%m-%d")

        # Build close price matrix (index = date_str, columns = symbols)
        close_col = "adj_close" if ("adj_close" in panel_all.columns and panel_all["adj_close"].notna().all()) else "close"
        px_wide = (
            panel_all.pivot_table(index="_d_str", columns="symbol", values=close_col, aggfunc="last")
            .sort_index()
            .ffill()
        )

        # Fetch or construct Buy-and-Hold Benchmark (0050.TW for TW/ALL, SPY for US)
        bench_symbol = "SPY" if mkt_norm == "US" else "0050.TW"
        bench_panel = self._store.get_ohlcv_panel([bench_symbol], eval_start_str, eval_end_str)
        bench_is_proxy = False
        date_strs = [d.strftime("%Y-%m-%d") for d in eval_dates]

        if not bench_panel.empty:
            bp = bench_panel.copy()
            bp["_d_str"] = pd.to_datetime(bp["trade_date"]).dt.strftime("%Y-%m-%d")
            b_col = "adj_close" if ("adj_close" in bp.columns and bp["adj_close"].notna().all()) else "close"
            b_series = bp.groupby("_d_str")[b_col].last().reindex(date_strs).ffill().bfill()
            bench_rets = b_series.pct_change().fillna(0.0).to_numpy(dtype="float64")
        else:
            bench_is_proxy = True
            sub_px = px_wide.reindex(date_strs).ffill().bfill()
            bench_rets = sub_px.pct_change().mean(axis=1).fillna(0.0).to_numpy(dtype="float64")

        rebalance_dates = select_rebalance_dates(eval_dates, rebalance_freq)

        current_weights_zero: dict[str, float] = {}
        current_weights_fric: dict[str, float] = {}
        latest_holdings: list[dict[str, Any]] = []

        eq_zero = float(initial_capital)
        eq_fric = float(initial_capital)
        eq_bench = float(initial_capital)

        zero_curve: list[dict[str, Any]] = [{"date": date_strs[0], "value": round(eq_zero, 2)}]
        fric_curve: list[dict[str, Any]] = [{"date": date_strs[0], "value": round(eq_fric, 2)}]
        bench_curve: list[dict[str, Any]] = [{"date": date_strs[0], "value": round(eq_bench, 2)}]

        daily_rets_zero: list[float] = []
        daily_rets_fric: list[float] = []
        daily_rets_bench: list[float] = []

        total_one_way_turnover = 0.0
        total_trades = 0
        total_tax_paid_fraction = 0.0
        total_fee_slip_fraction = 0.0
        pending_init_cost_frac = 0.0

        for idx, d_str in enumerate(date_strs):
            # 1. Apply today's market return from t-1 -> t using holdings decided at or before t-1
            if idx > 0:
                prev_d_str = date_strs[idx - 1]
                r_z = 0.0
                r_f = 0.0
                asset_rets: dict[str, float] = {}
                for sym in set(current_weights_zero) | set(current_weights_fric):
                    if sym in px_wide.columns:
                        p_prev = px_wide.at[prev_d_str, sym]
                        p_curr = px_wide.at[d_str, sym]
                        if pd.notna(p_prev) and pd.notna(p_curr) and float(p_prev) > 0:
                            asset_rets[sym] = float(p_curr) / float(p_prev) - 1.0
                        else:
                            asset_rets[sym] = 0.0
                    else:
                        asset_rets[sym] = 0.0

                for sym, w in current_weights_zero.items():
                    r_z += w * asset_rets.get(sym, 0.0)
                for sym, w in current_weights_fric.items():
                    r_f += w * asset_rets.get(sym, 0.0)

                eq_zero *= 1.0 + r_z
                if pending_init_cost_frac > 0.0:
                    r_f = (1.0 - pending_init_cost_frac) * (1.0 + r_f) - 1.0
                    pending_init_cost_frac = 0.0
                eq_fric *= 1.0 + r_f
                r_b = float(bench_rets[idx])
                eq_bench *= 1.0 + r_b

                # Drift weights naturally with asset returns before checking rebalance
                current_weights_zero = _drift_weights(current_weights_zero, asset_rets, r_z)
                current_weights_fric = _drift_weights(current_weights_fric, asset_rets, r_f)

                daily_rets_zero.append(r_z)
                daily_rets_fric.append(r_f)
                daily_rets_bench.append(r_b)

                zero_curve.append({"date": d_str, "value": round(eq_zero, 2)})
                fric_curve.append({"date": d_str, "value": round(eq_fric, 2)})
                bench_curve.append({"date": d_str, "value": round(eq_bench, 2)})

            # 2. If d_str is a rebalance date, compute causal factors <= d_str for next-day onward
            if d_str in rebalance_dates:
                panel_causal = panel_all.loc[panel_all["_d_str"] <= d_str]
                factor_df, _ = self._screener.compute_factor_frame(
                    as_of_date=d_str,
                    market=mkt_norm,
                    symbols=trade_symbols,
                    factors=canon_factors,
                    weights=weights,
                    include_quantglass_forecast=False,
                    ohlcv_panel=panel_causal,
                )
                if not factor_df.empty:
                    picked = factor_df.head(max(1, int(top_k)))
                    n_pick = len(picked)
                    target_w = {str(r["symbol"]): 1.0 / n_pick for r in picked.to_dict(orient="records")}

                    # Compute exact rebalance turnover & friction cost on eq_fric
                    all_held = set(current_weights_fric) | set(target_w)
                    buy_cost = 0.0
                    sell_cost = 0.0
                    sell_tax_only = 0.0
                    fee_slip_only = 0.0
                    abs_delta_sum = 0.0
                    rebalance_trades = 0

                    for sym in all_held:
                        w_pre = current_weights_fric.get(sym, 0.0)
                        w_tgt = target_w.get(sym, 0.0)
                        dw = w_tgt - w_pre
                        if abs(dw) > 1e-6:
                            rebalance_trades += 1
                            abs_delta_sum += abs(dw)
                            sym_mkt = sym_market_map.get(sym, mkt_norm)
                            if dw > 0:
                                c_rate = friction.buy_cost_rate(sym, sym_mkt)
                                buy_cost += dw * c_rate
                                fee_slip_only += dw * c_rate
                            else:
                                sell_amt = -dw
                                c_rate = friction.sell_cost_rate(sym, sym_mkt)
                                sell_cost += sell_amt * c_rate
                                is_tw = sym.upper().endswith((".TW", ".TWO")) or sym_mkt.upper() == "TW"
                                if is_tw:
                                    sell_tax_only += sell_amt * friction.tw_sell_tax
                                    fee_slip_only += sell_amt * (c_rate - friction.tw_sell_tax)
                                else:
                                    fee_slip_only += sell_amt * c_rate

                    total_cost_frac = min(0.5, buy_cost + sell_cost)
                    if total_cost_frac > 0.0:
                        if idx == 0:
                            pending_init_cost_frac = total_cost_frac
                        else:
                            eq_fric *= 1.0 - total_cost_frac
                            fric_curve[-1]["value"] = round(eq_fric, 2)
                            if daily_rets_fric:
                                daily_rets_fric[-1] = (1.0 + daily_rets_fric[-1]) * (1.0 - total_cost_frac) - 1.0

                    total_trades += rebalance_trades
                    total_one_way_turnover += 0.5 * abs_delta_sum
                    total_tax_paid_fraction += sell_tax_only
                    total_fee_slip_fraction += fee_slip_only

                    current_weights_zero = dict(target_w)
                    current_weights_fric = dict(target_w)
                    latest_holdings = [
                        {
                            "symbol": str(r["symbol"]),
                            "weight": round(1.0 / n_pick, 4),
                            "score": round(float(r["composite_score"]), 4),
                            "entry_price": round(float(r["close"]), 4),
                        }
                        for r in picked.to_dict(orient="records")
                    ]

        n_eval_days = max(1, len(daily_rets_zero))
        years = n_eval_days / 252.0
        turnover_annual = float(total_one_way_turnover / years) if years > 0 else 0.0

        arr_z = np.asarray(daily_rets_zero, dtype="float64")
        arr_f = np.asarray(daily_rets_fric, dtype="float64")
        arr_b = np.asarray(daily_rets_bench, dtype="float64")

        val_z = np.asarray([pt["value"] for pt in zero_curve], dtype="float64")
        val_f = np.asarray([pt["value"] for pt in fric_curve], dtype="float64")
        val_b = np.asarray([pt["value"] for pt in bench_curve], dtype="float64")

        m_zero = compute_portfolio_metrics(arr_z, val_z)
        m_fric = compute_portfolio_metrics(arr_f, val_f)
        m_bench = compute_portfolio_metrics(arr_b, val_b)

        cost_drag_pct = max(0.0, ((val_z[-1] - val_f[-1]) / max(initial_capital, 1e-9)) * 100.0)
        yearly = _compute_yearly_returns(
            date_strs,
            [pt["value"] for pt in zero_curve],
            [pt["value"] for pt in fric_curve],
            [pt["value"] for pt in bench_curve],
        )
        bootstrap_ci = compute_block_bootstrap_ci(
            strategy_returns=arr_f,
            benchmark_returns=arr_b,
            block_size=bootstrap_block_size,
            n_samples=bootstrap_samples,
        )

        return {
            "market": mkt_norm,
            "rebalance_freq": rebalance_freq.upper(),
            "top_k": int(top_k),
            "factors": canon_factors,
            "start_date": eval_start_str,
            "end_date": eval_end_str,
            "initial_capital": float(initial_capital),
            "zero_friction": {
                **m_zero,
                "turnover_annual": round(turnover_annual, 4),
                "total_trades": int(total_trades),
                "equity_curve": zero_curve,
            },
            "with_friction": {
                **m_fric,
                "turnover_annual": round(turnover_annual, 4),
                "total_trades": int(total_trades),
                "total_cost_drag_pct": round(cost_drag_pct, 4),
                "equity_curve": fric_curve,
            },
            "benchmark": {
                "symbol": bench_symbol,
                "is_proxy": bench_is_proxy,
                "cagr": m_bench["cagr"],
                "sharpe": m_bench["sharpe"],
                "mdd": m_bench["mdd"],
                "equity_curve": bench_curve,
            },
            "yearly_returns": yearly,
            "holdings_latest": latest_holdings,
            "bootstrap_ci": bootstrap_ci,
            "friction_breakdown": {
                "tw_fee_discount": tw_fee_discount,
                "tw_sell_tax_rate": friction.tw_sell_tax,
                "us_fee_rate": friction.us_fee_rate,
                "slippage": slippage,
                "cumulative_tax_turnover_pct": round(total_tax_paid_fraction * 100.0, 4),
                "cumulative_fee_slippage_turnover_pct": round(total_fee_slip_fraction * 100.0, 4),
            },
        }


def _drift_weights(
    weights: dict[str, float],
    asset_rets: dict[str, float],
    portfolio_ret: float,
) -> dict[str, float]:
    """Update asset weights after a single day's return."""
    if not weights:
        return {}
    denom = 1.0 + portfolio_ret
    if denom <= 1e-12:
        return dict(weights)
    return {
        sym: (w * (1.0 + asset_rets.get(sym, 0.0))) / denom
        for sym, w in weights.items()
    }
