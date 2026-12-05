"""Rolling Walk-Forward Evaluator with Pinball Loss, Winkler Score, Coverage, Regime Tags & Dual-Layer Baselines (EVAL-02)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable, Literal
import uuid

import httpx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.config import ModelEntry, ModelsRegistryConfig, load_models_registry
from gateway.core.data_feed import (
    MAX_CCXT_FETCH_LIMIT,
    MAX_LOOKBACK_DAYS,
    is_crypto_pair_symbol,
    normalize_ccxt_symbol,
)
from gateway.core.db import DuckDBStore, persist_forecast_responses
from gateway.core.entry_engine import EntrySignal, EntrySignalSynthesizer
from gateway.core.features import INDICATOR_COLUMNS, compute_causal_features
from gateway.core.inprocess_fallback import (
    resolve_default_predictor,
    run_arch_volatility_forecast,
    run_statsforecast_baseline,
)
from gateway.core.macro_feed import build_causal_macro_covariates
from gateway.core.vram_arbiter import call_fast_lane, call_gpu_leased
from workers.common.umac_schema import (
    FiniteFloat,
    HistoryBar,
    PredictRequest,
    PredictResponse,
    QuantileStep,
    TimeframeLiteral,
)

RegimeLiteral = Literal["Low-Vol", "Normal-Vol", "High-Vol"]


class WalkForwardMetrics(BaseModel):
    """Aggregated out-of-sample Walk-Forward evaluation metrics for a single model across rolling folds."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: str
    symbol: str
    timeframe: str
    model_id: str
    model_version: str
    adapter_type: str
    is_baseline: bool = False
    baseline_layer: Literal["zero_skill_prior", "statistical_control", "challenger_or_champion"] = (
        "challenger_or_champion"
    )
    n_folds: int = Field(ge=1)
    n_evaluated_points: int = Field(ge=1)
    pinball_loss: FiniteFloat = Field(ge=0.0)
    winkler_score_80: FiniteFloat = Field(ge=0.0)
    winkler_score_50: FiniteFloat = Field(ge=0.0)
    empirical_coverage_80: FiniteFloat = Field(ge=0.0, le=1.0)
    ace_80: FiniteFloat
    empirical_coverage_50: FiniteFloat = Field(ge=0.0, le=1.0)
    ace_50: FiniteFloat
    mpiw_pct_80: FiniteFloat = Field(ge=0.0)
    directional_hit_rate: FiniteFloat = Field(ge=0.0, le=1.0)
    mae: FiniteFloat = Field(ge=0.0)
    regime_tag: RegimeLiteral
    regime_breakdown: dict[str, dict[str, FiniteFloat]] = Field(default_factory=dict)
    quantile_calibration: dict[str, FiniteFloat] = Field(default_factory=dict)
    mean_latency_ms: FiniteFloat = Field(ge=0.0)
    max_vram_mb: FiniteFloat = Field(ge=0.0)


def compute_pinball_loss(y_true: float, q_step: QuantileStep) -> float:
    """Compute Multi-Quantile Pinball Loss (MQLoss) across q10, q25, q50, q75, q90 (GEMINI.md Rule 7)."""
    y = float(y_true)
    pairs = [
        (0.10, float(q_step.q10)),
        (0.25, float(q_step.q25)),
        (0.50, float(q_step.q50)),
        (0.75, float(q_step.q75)),
        (0.90, float(q_step.q90)),
    ]
    losses: list[float] = []
    for tau, q_hat in pairs:
        err = y - q_hat
        losses.append(max(tau * err, (tau - 1.0) * err))
    return float(np.mean(losses))


def compute_winkler_score(y_true: float, lower: float, upper: float, alpha: float = 0.20) -> float:
    """Compute Winkler Interval Score for nominal coverage (1 - alpha) (GEMINI.md Rule 7)."""
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha must be in (0, 1), got {alpha}")
    y = float(y_true)
    lo = float(lower)
    hi = max(lo, float(upper))
    width = hi - lo
    if y < lo:
        return float(width + (2.0 / alpha) * (lo - y))
    if y > hi:
        return float(width + (2.0 / alpha) * (y - hi))
    return float(width)


def compute_empirical_coverage(y_trues: list[float], lowers: list[float], uppers: list[float]) -> float:
    """Compute Empirical Coverage (PICP) as the fraction of realized prices inside [lower, upper]."""
    if not y_trues:
        return 0.0
    hits = [1.0 if (lo <= y <= hi) else 0.0 for y, lo, hi in zip(y_trues, lowers, uppers)]
    return float(np.mean(hits))


def classify_volatility_regime(
    history_closes: np.ndarray,
    current_window_closes: np.ndarray,
    window: int = 20,
) -> RegimeLiteral:
    """Causally classify current volatility regime (Low-Vol / Normal-Vol / High-Vol) using past-only quantiles."""
    hist = np.asarray(history_closes, dtype="float64")
    curr = np.asarray(current_window_closes, dtype="float64")
    if len(hist) < window + 5 or len(curr) < 5:
        return "Normal-Vol"

    hist_rets = np.diff(np.log(hist))
    rolling_vols = (
        pd.Series(hist_rets)
        .rolling(window=min(window, len(hist_rets)), min_periods=5)
        .std(ddof=0)
        .dropna()
        .to_numpy(dtype="float64")
    )
    if len(rolling_vols) < 3:
        return "Normal-Vol"

    q33, q67 = np.quantile(rolling_vols, [0.33, 0.67])
    curr_rets = np.diff(np.log(curr[-min(len(curr), window + 1) :]))
    curr_vol = float(np.std(curr_rets, ddof=0))

    if curr_vol <= float(q33):
        return "Low-Vol"
    if curr_vol >= float(q67):
        return "High-Vol"
    return "Normal-Vol"


class WalkForwardEvaluator:
    """Strictly chronological walk-forward evaluator scoring models against Dual-Layer Baselines and logging to DuckDB."""

    def __init__(
        self,
        db: DuckDBStore | None = None,
        registry: ModelsRegistryConfig | None = None,
        vram_arbiter: Any | None = None,
    ) -> None:
        self.db = db
        self.vram_arbiter = vram_arbiter
        if registry is not None:
            self.registry = registry
        else:
            try:
                self.registry = load_models_registry()
            except Exception:
                self.registry = ModelsRegistryConfig()
        self.model_entries_by_id: dict[str, ModelEntry] = {m.model_id: m for m in self.registry.models}
        if self.db is not None:
            self._ensure_eval_table()

    def _ensure_eval_table(self) -> None:
        if self.db is None:
            return
        self.db.ensure_evaluation_table()

    def _default_predictor_for_model(self, model_id: str) -> Callable[[PredictRequest], PredictResponse]:
        return resolve_default_predictor(model_id, entry=self.model_entries_by_id.get(model_id))

    async def evaluate_models_async(
        self,
        ohlcv_df: pd.DataFrame,
        symbol: str,
        timeframe: TimeframeLiteral = "1h",
        horizon: int = 4,
        n_folds: int = 5,
        stride: int = 4,
        model_ids: list[str] | None = None,
        param_overrides_by_model: dict[str, dict[str, Any]] | None = None,
    ) -> list[WalkForwardMetrics]:
        """Async Walk-Forward evaluator dispatching registered models through VramArbiter when workers are online."""
        import asyncio

        if self.vram_arbiter is None:
            return await asyncio.to_thread(
                self.evaluate_models,
                ohlcv_df,
                symbol,
                timeframe,
                horizon,
                n_folds,
                stride,
                model_ids,
                None,
                param_overrides_by_model,
            )

        ordered = ohlcv_df.sort_values("timestamp").reset_index(drop=True).copy()
        ordered["timestamp"] = pd.to_datetime(ordered["timestamp"], utc=True)
        min_context = 40
        required_total = min_context + (n_folds - 1) * stride + horizon
        if len(ordered) < required_total:
            raise ValueError(
                f"Walk-forward evaluation requires at least {required_total} bars, got {len(ordered)}"
            )

        requested = list(model_ids or ["naive-random-walk", "statsforecast-auto", "arch-garch"])
        for mandatory_base in ("naive-random-walk", "statsforecast-auto", "arch-garch"):
            if mandatory_base not in requested:
                requested.insert(0, mandatory_base)

        train_cutoff = len(ordered) - ((n_folds - 1) * stride + horizon)
        bars_all: list[HistoryBar] = [
            HistoryBar(
                timestamp=pd.to_datetime(r["timestamp"], utc=True).to_pydatetime(),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            for r in ordered.to_dict(orient="records")
        ]

        # Precompute fold responses sequentially per model so GPU VRAM stays within single-GPU lease budget
        macro_all = await asyncio.to_thread(build_causal_macro_covariates, ordered["timestamp"], timeframe, symbol)
        overrides_map = param_overrides_by_model or {}
        fold_responses: dict[tuple[str, int], PredictResponse] = {}
        for mid in requested:
            entry = self.model_entries_by_id.get(mid)
            local_fn = self._default_predictor_for_model(mid)
            m_overrides = overrides_map.get(mid)
            for fold_idx in range(n_folds):
                anchor_idx = train_cutoff + fold_idx * stride - 1
                context_bars = bars_all[: anchor_idx + 1]
                context_df = ordered.iloc[: anchor_idx + 1]
                fold_feat = compute_causal_features(context_df)
                covs = {
                    col: fold_feat[col].fillna(0.0).astype("float64").tolist()
                    for col in INDICATOR_COLUMNS
                }
                for mcol, mvals in macro_all.items():
                    covs[mcol] = mvals[: anchor_idx + 1]
                if entry is not None and mid != "naive-random-walk":
                    try:
                        if entry.device_preference in ("cpu", "remote") or entry.estimated_vram_mb <= 0.0:
                            resp = await call_fast_lane(
                                self.vram_arbiter,
                                entry,
                                symbol,
                                timeframe,
                                horizon,
                                context_bars,
                                covariates=covs,
                                param_overrides=m_overrides,
                            )
                        else:
                            resp = await call_gpu_leased(
                                self.vram_arbiter,
                                entry,
                                symbol,
                                timeframe,
                                horizon,
                                context_bars,
                                covariates=covs,
                                param_overrides=m_overrides,
                            )
                        fold_responses[(mid, fold_idx)] = resp
                        continue
                    except httpx.ConnectError:
                        pass
                local_params = entry.params_for(timeframe, horizon) if entry is not None else {}
                if m_overrides:
                    local_params.update(m_overrides)
                req = PredictRequest(
                    model_id=mid,
                    symbol=symbol,
                    timeframe=timeframe,
                    horizon=horizon,
                    history=context_bars,
                    covariates=covs,
                    params=local_params,
                )
                fold_responses[(mid, fold_idx)] = await asyncio.to_thread(local_fn, req)

        def _lookup_custom(mid_key: str) -> Callable[[PredictRequest], PredictResponse]:
            state = {"fold": 0}

            def _fn(req: PredictRequest) -> PredictResponse:
                idx = state["fold"]
                state["fold"] += 1
                return fold_responses[(mid_key, idx)]

            return _fn

        custom_map = {mid: _lookup_custom(mid) for mid in requested}
        return await asyncio.to_thread(
            self.evaluate_models,
            ohlcv_df,
            symbol,
            timeframe,
            horizon,
            n_folds,
            stride,
            requested,
            custom_map,
            param_overrides_by_model,
        )

    def evaluate_models(
        self,
        ohlcv_df: pd.DataFrame,
        symbol: str,
        timeframe: TimeframeLiteral = "1h",
        horizon: int = 4,
        n_folds: int = 5,
        stride: int = 4,
        model_ids: list[str] | None = None,
        custom_predictors: dict[str, Callable[[PredictRequest], PredictResponse]] | None = None,
        param_overrides_by_model: dict[str, dict[str, Any]] | None = None,
    ) -> list[WalkForwardMetrics]:
        """Run rolling chronological walk-forward evaluation across requested models + mandatory Dual-Layer Baselines."""
        ordered = ohlcv_df.sort_values("timestamp").reset_index(drop=True).copy()
        ordered["timestamp"] = pd.to_datetime(ordered["timestamp"], utc=True)

        min_context = 40
        required_total = min_context + (n_folds - 1) * stride + horizon
        if len(ordered) < required_total:
            raise ValueError(
                f"Walk-forward evaluation requires at least {required_total} bars, got {len(ordered)}"
            )

        # Always include Dual-Layer Baselines (GEMINI.md Rule 10):
        # 1. Zero-Skill Statistical Prior: naive-random-walk
        # 2. Modeling Control Baseline: statsforecast-auto and arch-garch
        requested = list(model_ids or ["naive-random-walk", "statsforecast-auto", "arch-garch"])
        for mandatory_base in ("naive-random-walk", "statsforecast-auto", "arch-garch"):
            if mandatory_base not in requested:
                requested.insert(0, mandatory_base)

        run_id = f"wf-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        predictors = dict(custom_predictors or {})

        all_closes = ordered["close"].to_numpy(dtype="float64")
        train_cutoff = len(ordered) - ((n_folds - 1) * stride + horizon)
        train_closes = all_closes[:train_cutoff]

        bars_all: list[HistoryBar] = [
            HistoryBar(
                timestamp=pd.to_datetime(r["timestamp"], utc=True).to_pydatetime(),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            for r in ordered.to_dict(orient="records")
        ]

        # Precompute strictly per-fold causal technical + macro covariates sliced at <= anchor_idx
        macro_all_sync = build_causal_macro_covariates(ordered["timestamp"], timeframe=timeframe, symbol=symbol)
        fold_covs_by_idx: dict[int, dict[str, list[float]]] = {}
        for fold_idx in range(n_folds):
            anchor_idx = train_cutoff + fold_idx * stride - 1
            context_df = ordered.iloc[: anchor_idx + 1]
            fold_feat = compute_causal_features(context_df)
            cov_dict = {
                col: fold_feat[col].fillna(0.0).astype("float64").tolist()
                for col in INDICATOR_COLUMNS
            }
            for mcol, mvals in macro_all_sync.items():
                cov_dict[mcol] = mvals[: anchor_idx + 1]
            fold_covs_by_idx[fold_idx] = cov_dict

        results_list: list[WalkForwardMetrics] = []
        forecast_log_rows: list[dict[str, Any]] = []

        for mid in requested:
            pred_fn = predictors.get(mid) or self._default_predictor_for_model(mid)
            pinballs: list[float] = []
            winklers_80: list[float] = []
            winklers_50: list[float] = []
            y_trues: list[float] = []
            q10s: list[float] = []
            q25s: list[float] = []
            q50s: list[float] = []
            q75s: list[float] = []
            q90s: list[float] = []
            anchor_prices: list[float] = []
            maes: list[float] = []
            dir_hits: list[float] = []
            mpiw_pcts: list[float] = []
            latencies: list[float] = []
            vrams: list[float] = []
            regimes_per_point: list[RegimeLiteral] = []
            last_resp: PredictResponse | None = None

            for fold_idx in range(n_folds):
                anchor_idx = train_cutoff + fold_idx * stride - 1
                context_bars = bars_all[: anchor_idx + 1]
                future_bars = bars_all[anchor_idx + 1 : anchor_idx + 1 + horizon]
                anchor_bar = context_bars[-1]
                anchor_close = float(anchor_bar.close)

                fold_regime = classify_volatility_regime(
                    history_closes=train_closes,
                    current_window_closes=all_closes[: anchor_idx + 1],
                )

                req_params = (
                    self.model_entries_by_id[mid].params_for(timeframe, horizon)
                    if mid in self.model_entries_by_id
                    else {}
                )
                m_overrides = (param_overrides_by_model or {}).get(mid)
                if m_overrides:
                    req_params.update(m_overrides)

                req = PredictRequest(
                    model_id=mid,
                    symbol=symbol,
                    timeframe=timeframe,
                    horizon=horizon,
                    history=context_bars,
                    covariates=fold_covs_by_idx[fold_idx],
                    params=req_params,
                )
                resp = pred_fn(req)
                last_resp = resp
                latencies.append(float(resp.latency_ms))
                vrams.append(float(resp.vram_peak_mb))
                fc_id = f"{run_id}-{mid}-f{fold_idx}"

                for step_i, (q_step, realized_bar) in enumerate(zip(resp.quantiles, future_bars)):
                    y_real = float(realized_bar.close)
                    pb = compute_pinball_loss(y_real, q_step)
                    w80 = compute_winkler_score(y_real, q_step.q10, q_step.q90, alpha=0.20)
                    w50 = compute_winkler_score(y_real, q_step.q25, q_step.q75, alpha=0.50)

                    pinballs.append(pb)
                    winklers_80.append(w80)
                    winklers_50.append(w50)
                    y_trues.append(y_real)
                    q10s.append(float(q_step.q10))
                    q25s.append(float(q_step.q25))
                    q50s.append(float(q_step.q50))
                    q75s.append(float(q_step.q75))
                    q90s.append(float(q_step.q90))
                    anchor_prices.append(anchor_close)
                    maes.append(abs(y_real - float(q_step.q50)))
                    mpiw_pcts.append(((float(q_step.q90) - float(q_step.q10)) / max(1.0, anchor_close)) * 100.0)

                    pred_delta = float(q_step.q50) - anchor_close
                    real_delta = y_real - anchor_close
                    if abs(real_delta) < 1e-9:
                        dir_hits.append(1.0 if abs(pred_delta) < 1e-4 else 0.5)
                    else:
                        dir_hits.append(1.0 if (np.sign(pred_delta) == np.sign(real_delta)) else 0.0)
                    regimes_per_point.append(fold_regime)

                    vol_step = (
                        float(resp.volatility_forecast[step_i])
                        if (resp.volatility_forecast and step_i < len(resp.volatility_forecast))
                        else None
                    )
                    forecast_log_rows.append(
                        {
                            "forecast_id": fc_id,
                            "run_id": run_id,
                            "symbol": symbol,
                            "timeframe": timeframe,
                            "model_id": mid,
                            "model_version": resp.model_version,
                            "adapter_type": resp.adapter_type,
                            "anchor_timestamp": anchor_bar.timestamp,
                            "step": q_step.step,
                            "target_timestamp": realized_bar.timestamp,
                            "point": float(q_step.point),
                            "q10": float(q_step.q10),
                            "q25": float(q_step.q25),
                            "q50": float(q_step.q50),
                            "q75": float(q_step.q75),
                            "q90": float(q_step.q90),
                            "volatility": vol_step,
                            "latency_ms": float(resp.latency_ms),
                            "vram_peak_mb": float(resp.vram_peak_mb),
                            "device": resp.device,
                        }
                    )

            cov80 = compute_empirical_coverage(y_trues, q10s, q90s)
            cov50 = compute_empirical_coverage(y_trues, q25s, q75s)
            overall_regime = classify_volatility_regime(train_closes, all_closes)
            q_calibration = {
                "q10": round(float(np.mean([1.0 if y <= q else 0.0 for y, q in zip(y_trues, q10s)])), 4),
                "q25": round(float(np.mean([1.0 if y <= q else 0.0 for y, q in zip(y_trues, q25s)])), 4),
                "q50": round(float(np.mean([1.0 if y <= q else 0.0 for y, q in zip(y_trues, q50s)])), 4),
                "q75": round(float(np.mean([1.0 if y <= q else 0.0 for y, q in zip(y_trues, q75s)])), 4),
                "q90": round(float(np.mean([1.0 if y <= q else 0.0 for y, q in zip(y_trues, q90s)])), 4),
            }

            # Build per-regime stratification breakdown
            regime_breakdown: dict[str, dict[str, float]] = {}
            for r_tag in ("Low-Vol", "Normal-Vol", "High-Vol"):
                idxs = [i for i, rt in enumerate(regimes_per_point) if rt == r_tag]
                if idxs:
                    r_cov = float(
                        np.mean([1.0 if (q10s[i] <= y_trues[i] <= q90s[i]) else 0.0 for i in idxs])
                    )
                    r_pb = float(np.mean([pinballs[i] for i in idxs]))
                    r_hit = float(np.mean([dir_hits[i] for i in idxs]))
                    regime_breakdown[r_tag] = {
                        "count": float(len(idxs)),
                        "pinball_loss": round(r_pb, 4),
                        "empirical_coverage_80": round(r_cov, 4),
                        "directional_hit_rate": round(r_hit, 4),
                    }

            is_base = mid in ("naive-random-walk", "statsforecast-auto", "arch-garch")
            if mid == "naive-random-walk":
                base_layer: Literal["zero_skill_prior", "statistical_control", "challenger_or_champion"] = (
                    "zero_skill_prior"
                )
            elif is_base:
                base_layer = "statistical_control"
            else:
                base_layer = "challenger_or_champion"

            metric_obj = WalkForwardMetrics(
                run_id=run_id,
                symbol=symbol,
                timeframe=timeframe,
                model_id=mid,
                model_version=last_resp.model_version if last_resp else "1.0.0",
                adapter_type=last_resp.adapter_type if last_resp else "econometric",
                is_baseline=is_base,
                baseline_layer=base_layer,
                n_folds=n_folds,
                n_evaluated_points=len(y_trues),
                pinball_loss=round(float(np.mean(pinballs)), 4),
                winkler_score_80=round(float(np.mean(winklers_80)), 4),
                winkler_score_50=round(float(np.mean(winklers_50)), 4),
                empirical_coverage_80=round(cov80, 4),
                ace_80=round(cov80 - 0.80, 4),
                empirical_coverage_50=round(cov50, 4),
                ace_50=round(cov50 - 0.50, 4),
                mpiw_pct_80=round(float(np.mean(mpiw_pcts)), 4),
                directional_hit_rate=round(float(np.mean(dir_hits)), 4),
                mae=round(float(np.mean(maes)), 4),
                regime_tag=overall_regime,
                regime_breakdown=regime_breakdown,
                quantile_calibration=q_calibration,
                mean_latency_ms=round(float(np.mean(latencies)), 3),
                max_vram_mb=round(float(np.max(vrams)), 2),
            )
            results_list.append(metric_obj)

        if self.db is not None:
            self._persist_to_duckdb(forecast_log_rows, results_list)

        return results_list

    def _persist_to_duckdb(
        self,
        forecast_log_rows: list[dict[str, Any]],
        metrics_list: list[WalkForwardMetrics],
    ) -> None:
        if self.db is None:
            return
        if forecast_log_rows:
            self.db.upsert_forecast_logs(forecast_log_rows)
        if metrics_list:
            m_rows = [
                m.model_dump(exclude={"regime_breakdown", "quantile_calibration"})
                for m in metrics_list
            ]
            self.db.upsert_evaluation_metrics(m_rows)

    def query_leaderboard(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Query the latest walk-forward evaluation metrics ordered by Pinball Loss ascending."""
        if self.db is None:
            return []
        return self.db.query_evaluation_leaderboard(symbol=symbol, limit=limit)


FAST_EVAL_PARAM_OVERRIDES: dict[str, dict[str, Any]] = {
    "autogluon-tabular": {"auto_profile": False, "time_limit": 20, "presets": "medium_quality"},
    "neuralforecast-nhits": {"auto_profile": False, "max_steps": 150},
}


class NoEvaluationBarsError(LookupError):
    """Raised when cached OHLCV bars are absent for entry synthesis or walk-forward evaluation."""


class EmptyModelIdsError(ValueError):
    """Raised when a caller passes a non-null but empty model_ids filter."""


class UnknownTelemetryModelsError(KeyError):
    """Raised when telemetry summary receives unregistered model_ids."""

    def __init__(self, unknown_ids: list[str]) -> None:
        super().__init__(f"Unknown model_ids: {unknown_ids}")
        self.unknown_ids = unknown_ids


def resolve_telemetry_param_overrides(fast_eval: bool) -> dict[str, dict[str, Any]] | None:
    """Return walk-forward fast-evaluation parameter overrides when fast_eval is enabled."""
    if not fast_eval:
        return None
    return {k: dict(v) for k, v in FAST_EVAL_PARAM_OVERRIDES.items()}


def evaluate_drift_alerts(
    metrics: list[WalkForwardMetrics],
    naive_pinball: float,
) -> list[dict[str, Any]]:
    """Evaluate empirical under-coverage (<65%), over-conservatism (>96% & wide), and Pinball degradation (>1.15x)."""
    drift_alerts: list[dict[str, Any]] = []
    for m in metrics:
        if m.model_id == "naive-random-walk":
            continue
        if m.empirical_coverage_80 < 0.65:
            drift_alerts.append(
                {
                    "model_id": m.model_id,
                    "severity": "warning",
                    "alert_type": "under_coverage",
                    "message": (
                        f"Empirical 80% coverage dropped to {m.empirical_coverage_80 * 100:.1f}% "
                        f"(< 65.0% safety floor, ACE={m.ace_80 * 100:+.1f}%)."
                    ),
                    "recommendation": "Increase conformal calibration window / temperature or evaluate Challenger.",
                }
            )
        elif m.empirical_coverage_80 > 0.96 and m.mpiw_pct_80 > 8.0:
            drift_alerts.append(
                {
                    "model_id": m.model_id,
                    "severity": "info",
                    "alert_type": "over_conservative_interval",
                    "message": f"Coverage {m.empirical_coverage_80 * 100:.1f}% with wide MPIW {m.mpiw_pct_80:.2f}%.",
                    "recommendation": "Tighten GARCH simulation degrees of freedom or lower Conformal alpha.",
                }
            )
        if m.pinball_loss > 1.15 * naive_pinball:
            drift_alerts.append(
                {
                    "model_id": m.model_id,
                    "severity": "warning",
                    "alert_type": "pinball_degradation",
                    "message": (
                        f"Pinball Loss {m.pinball_loss:.4f} exceeds 1.15x Layer-1 Random Walk ({naive_pinball:.4f})."
                    ),
                    "recommendation": f"Hot-upgrade or switch weight priority away from {m.model_id} in {m.regime_tag}.",
                }
            )
    return drift_alerts


def build_telemetry_summary_payload(
    metrics: list[WalkForwardMetrics],
    symbol: str,
    timeframe: str,
    horizon: int,
    n_folds: int,
) -> dict[str, Any]:
    """Build calibration curves, drift alerts, regime leaderboards, and Dual-Layer Baselines payload."""
    by_id = {m.model_id: m for m in metrics}
    naive_m = by_id.get("naive-random-walk")
    naive_pinball = naive_m.pinball_loss if naive_m else min(m.pinball_loss for m in metrics)

    calibration_curves = [
        {
            "model_id": m.model_id,
            "baseline_layer": m.baseline_layer,
            "nominal": [0.10, 0.25, 0.50, 0.75, 0.90],
            "empirical": [
                m.quantile_calibration.get("q10", 0.10),
                m.quantile_calibration.get("q25", 0.25),
                m.quantile_calibration.get("q50", 0.50),
                m.quantile_calibration.get("q75", 0.75),
                m.quantile_calibration.get("q90", 0.90),
            ],
            "empirical_coverage_80": m.empirical_coverage_80,
            "empirical_coverage_50": m.empirical_coverage_50,
            "ace_80": m.ace_80,
        }
        for m in metrics
    ]

    drift_alerts = evaluate_drift_alerts(metrics, naive_pinball)

    regime_leaderboard: dict[str, list[dict[str, Any]]] = {"Low-Vol": [], "Normal-Vol": [], "High-Vol": []}
    for m in metrics:
        for r_tag, stats in m.regime_breakdown.items():
            regime_leaderboard.setdefault(r_tag, []).append(
                {
                    "model_id": m.model_id,
                    "baseline_layer": m.baseline_layer,
                    **stats,
                }
            )
    for r_tag in regime_leaderboard:
        regime_leaderboard[r_tag].sort(key=lambda row: row["pinball_loss"])

    dual_layer_baselines = {
        "zero_skill_prior": naive_m.model_dump(mode="json") if naive_m else None,
        "statistical_controls": [
            m.model_dump(mode="json") for m in metrics if m.baseline_layer == "statistical_control"
        ],
    }

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "horizon": horizon,
        "n_folds": n_folds,
        "count_models": len(metrics),
        "calibration_curves": calibration_curves,
        "drift_alerts": drift_alerts,
        "regime_leaderboard": regime_leaderboard,
        "dual_layer_baselines": dual_layer_baselines,
        "models_metrics": [m.model_dump(mode="json") for m in metrics],
    }


def _canonicalize_symbol(symbol: str) -> str:
    raw = symbol.strip().upper()
    return normalize_ccxt_symbol(raw)[0] if is_crypto_pair_symbol(raw) else raw


async def synthesize_entry_for_symbol(
    *,
    db: Any,
    registry: ModelsRegistryConfig | None,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    current_price: float | None = None,
    predictions: list[PredictResponse] | None = None,
    arch_predictor: Callable[[PredictRequest], PredictResponse] = run_arch_volatility_forecast,
    statsforecast_predictor: Callable[[PredictRequest], PredictResponse] = run_statsforecast_baseline,
) -> EntrySignal:
    """Build PredictRequests when predictions are omitted and synthesize a short-term EntrySignal."""
    canonical_sym = _canonicalize_symbol(symbol)
    resolved_preds = predictions
    resolved_price = current_price

    if not resolved_preds or resolved_price is None:
        ohlcv_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
        if ohlcv_df.empty:
            raise NoEvaluationBarsError(
                f"No cached OHLCV bars for {canonical_sym} ({timeframe}); upload or fetch bars first."
            )
        if resolved_price is None:
            resolved_price = float(ohlcv_df["close"].iloc[-1])

        if not resolved_preds:
            history = [
                HistoryBar(
                    timestamp=pd.to_datetime(row["timestamp"], utc=True).to_pydatetime(),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                )
                for row in ohlcv_df.to_dict(orient="records")
            ]
            reg_map = {m.model_id: m.params_for(timeframe, horizon) for m in registry.models} if registry else {}
            arch_req = PredictRequest(
                model_id="arch-garch",
                symbol=canonical_sym,
                timeframe=timeframe,
                horizon=horizon,
                history=history,
                params=reg_map.get("arch-garch", {"vol_model": "GJR-GARCH", "dist": "skewt"}),
            )
            sf_req = PredictRequest(
                model_id="statsforecast-auto",
                symbol=canonical_sym,
                timeframe=timeframe,
                horizon=horizon,
                history=history,
                params=reg_map.get("statsforecast-auto", {"family": "AutoARIMA"}),
            )
            arch_pred, sf_pred = await asyncio.gather(
                asyncio.to_thread(arch_predictor, arch_req),
                asyncio.to_thread(statsforecast_predictor, sf_req),
            )
            resolved_preds = [arch_pred, sf_pred]

    return EntrySignalSynthesizer().synthesize(
        symbol=canonical_sym,
        timeframe=timeframe,
        current_price=float(resolved_price),
        predictions=resolved_preds,
    )


async def run_walk_forward_for_symbol(
    *,
    db: Any,
    registry: ModelsRegistryConfig | None,
    vram_arbiter: Any | None,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    n_folds: int,
    stride: int,
    model_ids: list[str] | None,
) -> tuple[str, list[WalkForwardMetrics]]:
    """Run rolling Walk-Forward evaluation for a symbol using cached DuckDB OHLCV bars."""
    canonical_sym = _canonicalize_symbol(symbol)
    ohlcv_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
    if ohlcv_df.empty:
        raise NoEvaluationBarsError(
            f"No cached OHLCV bars for {canonical_sym} ({timeframe}); upload or fetch bars first."
        )
    evaluator = WalkForwardEvaluator(db=db, registry=registry, vram_arbiter=vram_arbiter)
    metrics = await evaluator.evaluate_models_async(
        ohlcv_df=ohlcv_df,
        symbol=canonical_sym,
        timeframe=timeframe,
        horizon=horizon,
        n_folds=n_folds,
        stride=stride,
        model_ids=model_ids,
    )
    return canonical_sym, metrics


async def run_telemetry_summary(
    *,
    db: Any,
    market_service: Any,
    registry: ModelsRegistryConfig,
    vram_arbiter: Any | None,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    n_folds: int,
    stride: int,
    model_ids: str | None,
    fast_eval: bool,
) -> dict[str, Any]:
    """Execute telemetry walk-forward calibration summary, drift alert evaluation, and baseline breakdown."""
    canonical_sym = _canonicalize_symbol(symbol)
    ohlcv_df = await asyncio.to_thread(db.query_ohlcv, canonical_sym, timeframe, None)
    if ohlcv_df.empty:
        fetched = await market_service.fetch_and_cache(
            symbol=canonical_sym,
            timeframe=timeframe,
            limit=MAX_CCXT_FETCH_LIMIT,
            lookback_days=MAX_LOOKBACK_DAYS,
            prefer_offline=False,
        )
        ohlcv_df = fetched["bars"]

    non_retired = [m.model_id for m in registry.models if m.role != "retired"]
    known_ids = {m.model_id for m in registry.models} | {"naive-random-walk"}
    if model_ids is not None:
        parsed_ids = [mid.strip() for mid in model_ids.split(",") if mid.strip()]
        if not parsed_ids:
            raise EmptyModelIdsError("model_ids parameter cannot be empty")
        unknown = [mid for mid in parsed_ids if mid not in known_ids]
        if unknown:
            raise UnknownTelemetryModelsError(unknown)
        active_ids = parsed_ids
    else:
        active_ids = non_retired

    param_overrides_by_model = resolve_telemetry_param_overrides(fast_eval)
    evaluator = WalkForwardEvaluator(db=db, registry=registry, vram_arbiter=vram_arbiter)
    metrics = await evaluator.evaluate_models_async(
        ohlcv_df=ohlcv_df,
        symbol=canonical_sym,
        timeframe=timeframe,
        horizon=horizon,
        n_folds=n_folds,
        stride=stride,
        model_ids=active_ids,
        param_overrides_by_model=param_overrides_by_model,
    )
    return build_telemetry_summary_payload(
        metrics=metrics,
        symbol=canonical_sym,
        timeframe=timeframe,
        horizon=horizon,
        n_folds=n_folds,
    )
