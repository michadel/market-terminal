"""Funnel Timing Orchestrator: connects M1 Top-K symbols -> QuantGlass quantiles -> TensorTrade worker/fallback."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Sequence

import httpx
import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_OHLCV_PATH = REPO_ROOT / "data" / "sample_ohlcv.csv"


def _infer_market(symbol: str, market: str | None = None) -> str:
    if market is not None:
        m = market.strip().upper()
        if m in ("TW", "US"):
            return m
    sym = symbol.strip().upper()
    if sym.endswith((".TW", ".TWO")) or (sym.isdigit() and len(sym) in (4, 5, 6)):
        return "TW"
    return "US"


def _extract_date_str(df: pd.DataFrame) -> pd.Series:
    for col in ("date", "trade_date", "timestamp"):
        if col in df.columns:
            return pd.to_datetime(df[col], utc=True).dt.strftime("%Y-%m-%d")
    raise ValueError(f"DataFrame must contain one of date/trade_date/timestamp columns, got {list(df.columns)}")


def _load_ohlcv_from_sources(
    symbol: str,
    market: str,
    ohlcv_df: pd.DataFrame | None = None,
    pit_store: Any | None = None,
    db: Any | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> pd.DataFrame:
    """Resolve daily OHLCV bars from explicit DataFrame, PointInTimeStore, DuckDBStore, sample CSV, or synthetic."""
    if ohlcv_df is not None and not ohlcv_df.empty:
        df = ohlcv_df.copy()
        df["date"] = _extract_date_str(df)
        if "symbol" in df.columns:
            sub = df[df["symbol"].astype(str).str.upper() == symbol.strip().upper()]
            if not sub.empty:
                df = sub.copy()
        df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    elif pit_store is not None and hasattr(pit_store, "get_ohlcv_panel"):
        s_dt = start_date or "1900-01-01"
        e_dt = end_date or "2100-01-01"
        panel = pit_store.get_ohlcv_panel([symbol], s_dt, e_dt)
        if panel is not None and not panel.empty:
            df = panel.copy()
            df["date"] = _extract_date_str(df)
            df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
        else:
            df = pd.DataFrame()
    elif db is not None and hasattr(db, "query_ohlcv"):
        q_df = db.query_ohlcv(symbol=symbol, timeframe="1d", limit=1000)
        if q_df is not None and not q_df.empty:
            df = q_df.copy()
            df["date"] = _extract_date_str(df)
            df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
        else:
            df = pd.DataFrame()
    else:
        df = pd.DataFrame()

    if df.empty and SAMPLE_OHLCV_PATH.exists():
        sample_df = pd.read_csv(SAMPLE_OHLCV_PATH)
        sub = sample_df[
            (sample_df["symbol"].astype(str).str.upper() == symbol.strip().upper())
            & (sample_df["timeframe"].astype(str) == "1d")
        ]
        if not sub.empty:
            df = sub.copy()
            df["date"] = _extract_date_str(df)
            df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)

    if not df.empty:
        if start_date:
            df = df[df["date"] >= str(start_date)[:10]]
        if end_date:
            df = df[df["date"] <= str(end_date)[:10]]
        df = df.reset_index(drop=True)

    if df.empty or len(df) < 12:
        from workers.tensortrade_worker.app import generate_synthetic_timing_bars

        df = generate_synthetic_timing_bars(symbol=symbol, market=market, n_days=160, horizon=5)
        if start_date:
            filtered = df[df["date"] >= str(start_date)[:10]].reset_index(drop=True)
            if len(filtered) >= 12:
                df = filtered
        if end_date:
            filtered = df[df["date"] <= str(end_date)[:10]].reset_index(drop=True)
            if len(filtered) >= 12:
                df = filtered

    return df[["date", "close"] + [c for c in ("q10", "q50", "q90") if c in df.columns]].copy()


def _attach_causal_quantiles(
    bars_df: pd.DataFrame,
    forecast_quantiles: pd.DataFrame | list[dict[str, Any]] | None = None,
    horizon: int = 5,
    predictor_fn: Callable[[pd.DataFrame, int], tuple[float, float, float]] | None = None,
) -> pd.DataFrame:
    """Attach strictly causal QuantGlass [q10, q50, q90] bounds anchored at <= t for each bar t."""
    from workers.tensortrade_worker.app import build_causal_quantiles_from_closes

    df = bars_df.copy().reset_index(drop=True)
    closes = df["close"].astype("float64").to_numpy()

    if forecast_quantiles is not None:
        q_df = forecast_quantiles.copy() if isinstance(forecast_quantiles, pd.DataFrame) else pd.DataFrame(forecast_quantiles)
        if not q_df.empty:
            rename_map = {}
            if "forecast_p10" in q_df.columns and "q10" not in q_df.columns:
                rename_map["forecast_p10"] = "q10"
            if "forecast_p50" in q_df.columns and "q50" not in q_df.columns:
                rename_map["forecast_p50"] = "q50"
            if "forecast_p90" in q_df.columns and "q90" not in q_df.columns:
                rename_map["forecast_p90"] = "q90"
            if rename_map:
                q_df = q_df.rename(columns=rename_map)

            if any(c in q_df.columns for c in ("date", "trade_date", "timestamp")):
                q_df["date"] = _extract_date_str(q_df)
                df = df.drop(columns=[c for c in ("q10", "q50", "q90") if c in df.columns]).merge(
                    q_df[["date", "q10", "q50", "q90"]].drop_duplicates(subset=["date"], keep="last"),
                    on="date",
                    how="left",
                )
            elif len(q_df) == len(df):
                df["q10"] = q_df["q10"].astype("float64").to_numpy()
                df["q50"] = q_df["q50"].astype("float64").to_numpy()
                df["q90"] = q_df["q90"].astype("float64").to_numpy()

    if not {"q10", "q50", "q90"}.issubset(df.columns) or df[["q10", "q50", "q90"]].isna().any().any():
        if predictor_fn is not None:
            q10_list: list[float] = []
            q50_list: list[float] = []
            q90_list: list[float] = []
            for t in range(len(df)):
                # Strictly pass only bars <= t to guarantee zero look-ahead leakage
                lo, mid, hi = predictor_fn(df.iloc[: t + 1].copy(), horizon)
                lo_s, mid_s, hi_s = sorted((float(lo), float(mid), float(hi)))
                q10_list.append(lo_s)
                q50_list.append(mid_s)
                q90_list.append(hi_s)
            c_q10 = np.asarray(q10_list, dtype="float64")
            c_q50 = np.asarray(q50_list, dtype="float64")
            c_q90 = np.asarray(q90_list, dtype="float64")
        else:
            c_q10, c_q50, c_q90 = build_causal_quantiles_from_closes(closes, horizon=horizon)

        if "q10" not in df.columns:
            df["q10"] = c_q10
            df["q50"] = c_q50
            df["q90"] = c_q90
        else:
            df["q10"] = df["q10"].fillna(pd.Series(c_q10))
            df["q50"] = df["q50"].fillna(pd.Series(c_q50))
            df["q90"] = df["q90"].fillna(pd.Series(c_q90))

    # Enforce monotonic q10 <= q50 <= q90 across every row
    q_mat = np.sort(df[["q10", "q50", "q90"]].astype("float64").to_numpy(), axis=1)
    df["q10"] = q_mat[:, 0]
    df["q50"] = q_mat[:, 1]
    df["q90"] = q_mat[:, 2]
    return df


def _dispatch_worker_http(
    worker_url: str,
    payload: dict[str, Any],
    http_client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Attempt POST /timing/evaluate on standalone TensorTrade worker; return None on transport/HTTP error."""
    target = f"{worker_url.rstrip('/')}/timing/evaluate"
    try:
        if http_client is not None:
            resp = http_client.post(target, json=payload)
        else:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(target, json=payload)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and {"buy_and_hold", "rule_baseline", "sb3_ppo"}.issubset(data.keys()):
            return data
        return None
    except (httpx.HTTPError, ValueError):
        return None


def evaluate_timing(
    symbol: str,
    market: str | None = None,
    ohlcv_df: pd.DataFrame | None = None,
    forecast_quantiles: pd.DataFrame | list[dict[str, Any]] | None = None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    min_hold_days: int = 5,
    confidence_threshold: float = 0.25,
    run_ppo: bool = True,
    initial_capital: float = 1_000_000.0,
    horizon: int = 5,
    total_timesteps: int = 2048,
    worker_url: str | None = None,
    http_client: httpx.Client | None = None,
    pit_store: Any | None = None,
    db: Any | None = None,
    predictor_fn: Callable[[pd.DataFrame, int], tuple[float, float, float]] | None = None,
) -> dict[str, Any]:
    """Evaluate 3-way timing (buy_and_hold vs rule_baseline vs sb3_ppo) via TensorTrade worker or fallback."""
    resolved_market = _infer_market(symbol, market)
    bars_df = _load_ohlcv_from_sources(
        symbol=symbol,
        market=resolved_market,
        ohlcv_df=ohlcv_df,
        pit_store=pit_store,
        db=db,
        start_date=start_date,
        end_date=end_date,
    )
    aligned_df = _attach_causal_quantiles(
        bars_df=bars_df,
        forecast_quantiles=forecast_quantiles,
        horizon=horizon,
        predictor_fn=predictor_fn,
    )

    resolved_worker_url = worker_url if worker_url is not None else os.getenv("TENSORTRADE_WORKER_URL")
    if resolved_worker_url:
        payload = {
            "symbol": symbol,
            "market": resolved_market,
            "ohlcv": aligned_df[["date", "close"]].to_dict(orient="records"),
            "forecast_quantiles": aligned_df[["date", "q10", "q50", "q90"]].to_dict(orient="records"),
            "start_date": start_date,
            "end_date": end_date,
            "min_hold_days": int(min_hold_days),
            "confidence_threshold": float(confidence_threshold),
            "run_ppo": bool(run_ppo),
            "initial_capital": float(initial_capital),
            "horizon": int(horizon),
            "total_timesteps": int(total_timesteps),
        }
        remote_res = _dispatch_worker_http(resolved_worker_url, payload, http_client=http_client)
        if remote_res is not None:
            return remote_res

    from workers.tensortrade_worker.sb3_ppo_trainer import evaluate_three_way_timing

    return evaluate_three_way_timing(
        symbol=symbol,
        bars_df=aligned_df,
        market=resolved_market,  # type: ignore[arg-type]
        min_hold_days=min_hold_days,
        confidence_threshold=confidence_threshold,
        run_ppo=run_ppo,
        initial_capital=initial_capital,
        total_timesteps=total_timesteps,
    )


def evaluate_top_k_funnel_timing(
    candidates: Sequence[str | dict[str, Any]],
    market: str | None = None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    min_hold_days: int = 5,
    confidence_threshold: float = 0.25,
    run_ppo: bool = True,
    initial_capital: float = 1_000_000.0,
    worker_url: str | None = None,
    http_client: httpx.Client | None = None,
    pit_store: Any | None = None,
    db: Any | None = None,
) -> dict[str, Any]:
    """Connect M1 Top-K candidate symbols to QuantGlass quantiles and 3-way TensorTrade timing evaluation."""
    items_out: list[dict[str, Any]] = []
    for cand in candidates:
        if isinstance(cand, str):
            sym = cand
            cand_market = _infer_market(sym, market)
            m1_score = None
        else:
            sym = str(cand["symbol"])
            cand_market = _infer_market(sym, cand.get("market") or market)
            m1_score = cand.get("composite_score")

        timing_res = evaluate_timing(
            symbol=sym,
            market=cand_market,
            start_date=start_date,
            end_date=end_date,
            min_hold_days=min_hold_days,
            confidence_threshold=confidence_threshold,
            run_ppo=run_ppo,
            initial_capital=initial_capital,
            worker_url=worker_url,
            http_client=http_client,
            pit_store=pit_store,
            db=db,
        )
        items_out.append(
            {
                **timing_res,
                "m1_composite_score": m1_score,
            }
        )

    return {
        "market": market or (items_out[0]["market"] if items_out else "TW"),
        "min_hold_days": int(min_hold_days),
        "confidence_threshold": float(confidence_threshold),
        "count": len(items_out),
        "results": items_out,
    }
