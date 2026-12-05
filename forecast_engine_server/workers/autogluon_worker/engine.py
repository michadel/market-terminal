"""Direct Anchor-Horizon Quantile TabularPredictor engine with Split-CQR, PCHIP & LRU cache."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import copy
from datetime import datetime, timedelta, timezone
import gc
import glob
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Sequence

from fastapi import HTTPException
import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator

from workers.autogluon_worker.features import (
    MACRO_COVARIATE_COLUMNS,
    build_causal_tabular_features,
    build_live_anchor_rows,
    expand_anchor_horizon_dataset,
    resolve_feasible_anchors_and_split,
)
from workers.common.base_worker import TIMEFRAME_DELTAS, infer_future_timestamps
from workers.common.umac_schema import (
    HistoryBar,
    PredictRequest,
    PredictResponse,
    QuantileStep,
    TimeframeLiteral,
)

REPO_ROOT: str = str(Path(__file__).resolve().parents[2])
QUANTILE_LEVELS: list[float] = [0.10, 0.25, 0.50, 0.75, 0.90]
MAX_CACHE_ENTRIES: int = 6

CPU_QUANTILE_HYPERPARAMETERS: dict[str, Any] = {
    "GBM": [
        {"extra_trees": True, "ag_args": {"name_suffix": "XT", "priority": 90}},
        {"ag_args": {"priority": 80}},
    ],
    "CAT": {"ag_args": {"priority": 85}},
    "XGB": {},
    "XT": [
        {
            "criterion": "squared_error",
            "max_depth": 12,
            "n_estimators": 60,
            "min_samples_leaf": 10,
            "ag_args": {"name_suffix": "MSE", "problem_types": ["quantile"], "priority": 70},
        }
    ],
    "RF": [
        {
            "criterion": "squared_error",
            "max_depth": 12,
            "n_estimators": 60,
            "min_samples_leaf": 10,
            "ag_args": {"name_suffix": "MSE", "problem_types": ["quantile"], "priority": 60},
        }
    ],
}

_VALID_PRESETS: tuple[str, ...] = ("best_quality", "high_quality", "medium_quality")
_CACHE_LOCK = threading.Lock()
_PREDICT_CACHE: OrderedDict[str, PredictResponse] = OrderedDict()

_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROC_STATE: dict[str, dict[str, Any] | None] = {"current": None}


def _norm_abs_path(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _remove_temp_dir_robust(path: str | None) -> None:
    """Remove a temporary directory reliably on Windows with read-only clearing and short retries."""
    if not path or not os.path.exists(path):
        return

    def _retry_readonly(func: Any, fpath: str, _exc: Any) -> None:
        try:
            os.chmod(fpath, stat.S_IWRITE)
        except OSError:
            pass
        func(fpath)

    gc.collect()
    use_onexc = sys.version_info >= (3, 12)
    for attempt in range(5):
        if not os.path.exists(path):
            return
        try:
            if use_onexc:
                shutil.rmtree(path, onexc=_retry_readonly)
            else:
                shutil.rmtree(path, onerror=_retry_readonly)
            return
        except OSError:
            if attempt < 4:
                time.sleep(0.05)
                gc.collect()
    shutil.rmtree(path, ignore_errors=True)


def _sweep_stale_autogluon_temp_dirs(
    max_age_sec: float = 3600.0,
    exclude_dirs: set[str] | None = None,
) -> int:
    """Sweep stale qg_ag_* directories inside tempfile.gettempdir() while sparing active/excluded dirs."""
    temp_root = tempfile.gettempdir()
    excluded: set[str] = set()
    if exclude_dirs:
        for d in exclude_dirs:
            if d:
                excluded.add(_norm_abs_path(d))
    with _ACTIVE_PROC_LOCK:
        active = _ACTIVE_PROC_STATE.get("current")
        active_dir = active.get("work_dir") if active else None
        if active_dir:
            excluded.add(_norm_abs_path(str(active_dir)))

    now = time.time()
    removed = 0
    try:
        with os.scandir(temp_root) as it:
            entries = list(it)
    except OSError:
        return 0

    for entry in entries:
        if not entry.name.startswith("qg_ag_"):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            full_path = entry.path
            if _norm_abs_path(full_path) in excluded:
                continue
            mtime = entry.stat(follow_symlinks=False).st_mtime
        except OSError:
            continue

        if (now - mtime) >= float(max_age_sec):
            _remove_temp_dir_robust(full_path)
            if not os.path.exists(full_path):
                removed += 1
    return removed


def _terminate_proc_tree(proc: Any) -> bool:
    """Terminate a child process and its descendants (using taskkill /F /T on Windows)."""
    if proc is None:
        return False
    pid = getattr(proc, "pid", None)
    returncode = getattr(proc, "returncode", None)
    killed = False
    if pid is not None and returncode is None:
        if os.name == "nt":
            try:
                res = subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=4.0,
                )
                if res.returncode == 0:
                    killed = True
            except Exception:
                pass
        for method_name in ("terminate", "kill"):
            fn = getattr(proc, method_name, None)
            if callable(fn):
                try:
                    fn()
                    killed = True
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
    return killed


def cancel_active_autogluon_run() -> bool:
    """Cancel any active AutoGluon child training process tree and clean up its qg_ag_* temp dir."""
    with _ACTIVE_PROC_LOCK:
        run_state = _ACTIVE_PROC_STATE.get("current")
        if run_state is None:
            return False
        was_cancelled = bool(run_state.get("cancelled", False))
        run_state["cancelled"] = True
        proc = run_state.get("proc")
        work_dir = run_state.get("work_dir")
        _ACTIVE_PROC_STATE["current"] = None

    killed = _terminate_proc_tree(proc)
    if work_dir:
        _remove_temp_dir_robust(str(work_dir))
    return bool(killed or not was_cancelled)


def _parse_bool_param(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _enforce_sorted_quantiles(q_mat: np.ndarray) -> np.ndarray:
    """Enforce finite, monotonically non-decreasing quantiles along the last axis."""
    arr = np.asarray(q_mat, dtype="float64").copy()
    if arr.ndim == 1:
        finite = arr[np.isfinite(arr)]
        fill = float(np.median(finite)) if finite.size > 0 else 0.0
        arr = np.where(np.isfinite(arr), arr, fill)
        return np.sort(arr)

    for idx in range(arr.shape[0]):
        row = arr[idx]
        if not np.all(np.isfinite(row)):
            finite = row[np.isfinite(row)]
            fill = float(np.median(finite)) if finite.size > 0 else 0.0
            row = np.where(np.isfinite(row), row, fill)
        arr[idx] = np.sort(row)
    return arr


def compute_split_cqr_adjustments(
    y_cal: np.ndarray,
    h_cal: np.ndarray,
    q_cal: np.ndarray,
) -> tuple[float, float]:
    """Compute finite-sample Split-Conformal (CQR) horizon-scaled residual adjustments (s80, s50)."""
    y = np.asarray(y_cal, dtype="float64")
    h = np.maximum(1.0, np.asarray(h_cal, dtype="float64"))
    q = _enforce_sorted_quantiles(np.asarray(q_cal, dtype="float64"))

    m = int(y.shape[0])
    if m == 0 or q.shape != (m, 5):
        return 0.0, 0.0

    scale = np.sqrt(h)
    e80 = np.maximum(q[:, 0] - y, y - q[:, 4]) / scale
    e50 = np.maximum(q[:, 1] - y, y - q[:, 3]) / scale

    e80 = e80[np.isfinite(e80)]
    e50 = e50[np.isfinite(e50)]
    if e80.size == 0 or e50.size == 0:
        return 0.0, 0.0

    level80 = min(1.0, math.ceil(0.80 * (e80.size + 1)) / e80.size)
    level50 = min(1.0, math.ceil(0.50 * (e50.size + 1)) / e50.size)

    raw_s80 = float(np.quantile(e80, level80, method="higher"))
    raw_s50 = float(np.quantile(e50, level50, method="higher"))

    s80 = float(np.clip(raw_s80, 0.0, 0.15))
    s50 = float(np.clip(raw_s50, 0.0, 0.15))
    s50 = min(s50, s80)
    return s80, s50


def interpolate_and_restore_prices(
    last_close: float,
    last_ts: datetime,
    timeframe: TimeframeLiteral,
    horizon: int,
    anchors: Sequence[int],
    anchor_q_logret: np.ndarray,
    future_timestamps: Sequence[datetime] | None = None,
) -> list[QuantileStep]:
    """Interpolate anchor log-return quantiles via PCHIP, restore prices, and enforce monotonic quantiles."""
    anchor_arr = np.asarray(anchors, dtype="float64")
    q_mat = _enforce_sorted_quantiles(np.asarray(anchor_q_logret, dtype="float64"))
    if q_mat.shape != (len(anchor_arr), 5):
        raise ValueError(
            f"Expected anchor_q_logret shape ({len(anchor_arr)}, 5), got {q_mat.shape}"
        )

    h_total = max(1, int(horizon))
    target_steps = np.arange(1, h_total + 1, dtype="float64")
    x_knots = np.concatenate([[0.0], anchor_arr])
    max_anchor = float(anchor_arr[-1])

    interp_logret = np.zeros((h_total, 5), dtype="float64")
    in_range_mask = target_steps <= max_anchor
    out_range_mask = ~in_range_mask

    for col_idx in range(5):
        y_knots = np.concatenate([[0.0], q_mat[:, col_idx]])
        if len(x_knots) == 2:
            # Linear interpolation when only anchor [1] is present
            slope = y_knots[1] / max(1e-8, x_knots[1])
            interp_logret[in_range_mask, col_idx] = slope * target_steps[in_range_mask]
        else:
            pchip = PchipInterpolator(x_knots, y_knots)
            interp_logret[in_range_mask, col_idx] = pchip(target_steps[in_range_mask])

        if np.any(out_range_mask):
            scale_ext = np.sqrt(target_steps[out_range_mask] / max(1.0, max_anchor))
            interp_logret[out_range_mask, col_idx] = q_mat[-1, col_idx] * scale_ext

    interp_logret = _enforce_sorted_quantiles(interp_logret)
    base_price = max(1e-6, float(last_close))
    prices = base_price * np.exp(np.clip(interp_logret, -15.0, 20.0))
    prices = _enforce_sorted_quantiles(np.maximum(1e-6, prices))

    delta = TIMEFRAME_DELTAS[timeframe]
    resolved_ts = (
        list(future_timestamps)
        if future_timestamps is not None and len(future_timestamps) >= h_total
        else [last_ts + delta * step_idx for step_idx in range(1, h_total + 1)]
    )
    steps: list[QuantileStep] = []
    for step_idx in range(1, h_total + 1):
        row = prices[step_idx - 1]
        q10, q25, q50, q75, q90 = (round(float(v), 6) for v in row)
        # Re-enforce monotonicity after rounding
        q25 = max(q10, q25)
        q50 = max(q25, q50)
        q75 = max(q50, q75)
        q90 = max(q75, q90)
        steps.append(
            QuantileStep(
                step=step_idx,
                timestamp=resolved_ts[step_idx - 1],
                point=q50,
                q10=q10,
                q25=q25,
                q50=q50,
                q75=q75,
                q90=q90,
            )
        )
    return steps


def _make_cache_key(req: PredictRequest, merged_params: dict[str, Any], version: str) -> str:
    input_payload = {
        "model_id": req.model_id,
        "history": [bar.model_dump(mode="json") for bar in req.history],
        "covariates": req.covariates,
    }
    input_blob = json.dumps(input_payload, sort_keys=True, separators=(",", ":"), default=str)
    input_hash = hashlib.sha256(input_blob.encode("utf-8")).hexdigest()
    cache_payload = {
        "symbol": req.symbol,
        "timeframe": req.timeframe,
        "horizon": req.horizon,
        "version": version,
        "params": merged_params,
        "input_hash": input_hash,
    }
    cache_blob = json.dumps(cache_payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(cache_blob.encode("utf-8")).hexdigest()


def clear_autogluon_cache(_model_id: str | None = None) -> None:
    """Cancel active training, sweep stale temp dirs, and clear the AutoGluon LRU prediction cache."""
    cancel_active_autogluon_run()
    _sweep_stale_autogluon_temp_dirs()
    with _CACHE_LOCK:
        _PREDICT_CACHE.clear()
    gc.collect()


def _extract_quantile_matrix(preds: pd.DataFrame) -> np.ndarray:
    """Extract ordered [0.10, 0.25, 0.50, 0.75, 0.90] columns from AutoGluon quantile prediction output."""
    if not isinstance(preds, pd.DataFrame):
        arr = np.asarray(preds, dtype="float64")
        if arr.ndim == 1:
            return np.repeat(arr[:, None], 5, axis=1)
        return arr[:, :5]

    cols = list(preds.columns)
    ordered_cols: list[Any] = []
    for target_q in QUANTILE_LEVELS:
        matched = None
        for c in cols:
            try:
                if abs(float(c) - target_q) < 1e-6:
                    matched = c
                    break
            except (TypeError, ValueError):
                continue
        if matched is None:
            raise ValueError(f"AutoGluon quantile output missing level {target_q}; got columns {cols}")
        ordered_cols.append(matched)
    return preds[ordered_cols].to_numpy(dtype="float64")


_MODEL_TIME_RATIOS: dict[str, Any] = {
    "GBM": [0.24, 0.34],
    "CAT": 0.34,
    "XT": [0.55],
    "RF": [0.80],
}


def _build_fit_hyperparameters(bagged: bool) -> dict[str, Any]:
    """Attach per-model remaining-time caps without double-scaling bagged fold models."""
    hps = copy.deepcopy(CPU_QUANTILE_HYPERPARAMETERS)
    for model_key, ratio_spec in _MODEL_TIME_RATIOS.items():
        if model_key not in hps:
            continue
        entry = hps[model_key]
        if isinstance(entry, list):
            ratios = ratio_spec if isinstance(ratio_spec, list) else [ratio_spec] * len(entry)
            for item, ratio in zip(entry, ratios):
                if bagged:
                    item["ag_args_ensemble"] = {"ag.max_time_limit_ratio": float(ratio)}
                else:
                    item["ag.max_time_limit_ratio"] = float(ratio)
        elif isinstance(entry, dict):
            ratio = float(ratio_spec[0] if isinstance(ratio_spec, list) else ratio_spec)
            if bagged:
                entry["ag_args_ensemble"] = {"ag.max_time_limit_ratio": ratio}
            else:
                entry["ag.max_time_limit_ratio"] = ratio
    return hps


def _resolve_autogluon_fit_strategy(
    presets: str,
    time_limit: float,
    n_unique_blocks: int,
) -> dict[str, Any]:
    """Resolve (presets, time_limit, blocks)-aware bagging, stacking, and validation strategy."""
    tl = float(time_limit)
    n_blocks = max(2, int(n_unique_blocks))
    if presets == "medium_quality" or tl < 40.0:
        num_bag_folds = 0
        num_stack_levels = 0
        validation_mode = "holdout"
    elif presets == "high_quality" or (presets == "best_quality" and tl < 75.0):
        num_bag_folds = min(3, n_blocks)
        num_stack_levels = 0
        validation_mode = "bag"
    else:
        num_bag_folds = min(5, n_blocks)
        num_stack_levels = 1
        validation_mode = "bag"

    bagged = num_bag_folds >= 2
    # Reserve small headroom for AutoGluon preprocessing, ensemble fit, and cal_df prediction
    fit_time_limit = round(max(8.0, tl - min(5.0, tl * 0.14)), 2)
    fit_kwargs: dict[str, Any] = {
        "presets": presets,
        "time_limit": fit_time_limit,
        "hyperparameters": _build_fit_hyperparameters(bagged=bagged),
        "dynamic_stacking": False,
        "num_bag_folds": num_bag_folds,
        "num_stack_levels": num_stack_levels,
        "refit_full": False,
        "set_best_to_refit_full": False,
        "num_gpus": 0,
        "ag_args_fit": {"num_gpus": 0},
    }
    if bagged:
        fit_kwargs["save_bag_folds"] = True
    return {
        "validation_mode": validation_mode,
        "fit_kwargs": fit_kwargs,
    }


def _fit_and_predict_autogluon(
    train_df: pd.DataFrame,
    cal_df: pd.DataFrame,
    live_X: pd.DataFrame,
    presets: str,
    time_limit: float,
    tmp_dir: str | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Fit a single CPU-only Direct Anchor-Horizon Quantile TabularPredictor and predict live + cal rows."""
    from autogluon.tabular import TabularPredictor  # type: ignore[import-not-found]

    owns_tmp_dir = tmp_dir is None
    if owns_tmp_dir:
        base_dir = tempfile.mkdtemp(prefix="qg_ag_")
        fit_dir = base_dir
    else:
        base_dir = str(tmp_dir)
        fit_dir = (
            base_dir
            if os.path.basename(os.path.normpath(base_dir)) == "model"
            else os.path.join(base_dir, "model")
        )
        os.makedirs(fit_dir, exist_ok=True)

    predictor = None
    try:
        predictor = TabularPredictor(
            label="target_cum_log_ret",
            problem_type="quantile",
            quantile_levels=QUANTILE_LEVELS,
            eval_metric="pinball_loss",
            path=fit_dir,
            verbosity=0,
            learner_kwargs={"ignored_columns": ["_chron_block"]},
        )

        n_unique_blocks = max(2, int(train_df["_chron_block"].nunique()))
        strategy = _resolve_autogluon_fit_strategy(presets, time_limit, n_unique_blocks)
        validation_mode = str(strategy["validation_mode"])
        fit_kwargs: dict[str, Any] = dict(strategy["fit_kwargs"])

        sig_params = inspect.signature(predictor.fit).parameters
        supports_vs = "validation_structure" in sig_params or "kwargs" in sig_params

        if validation_mode == "holdout":
            last_blk = train_df["_chron_block"].max()
            tr_split = train_df[train_df["_chron_block"] < last_blk].reset_index(drop=True)
            val_split = train_df[train_df["_chron_block"] == last_blk].reset_index(drop=True)
            has_manual_split = not tr_split.empty and not val_split.empty

            if supports_vs:
                fit_kwargs["validation_structure"] = {"time_on": "_chron_block"}
                try:
                    predictor.fit(train_df, **fit_kwargs)
                except ValueError as exc:
                    if "validation_structure" in str(exc) and "validation_structure" in fit_kwargs:
                        fit_kwargs.pop("validation_structure", None)
                        if has_manual_split:
                            predictor.fit(tr_split, tuning_data=val_split, **fit_kwargs)
                        else:
                            predictor.fit(train_df, **fit_kwargs)
                    else:
                        raise
            elif has_manual_split:
                predictor.fit(tr_split, tuning_data=val_split, **fit_kwargs)
            else:
                predictor.fit(train_df, **fit_kwargs)
        else:
            if supports_vs:
                fit_kwargs["validation_structure"] = {"group_on": "_chron_block"}
                try:
                    predictor.fit(train_df, **fit_kwargs)
                except ValueError as exc:
                    if "validation_structure" in str(exc) and "validation_structure" in fit_kwargs:
                        fit_kwargs.pop("validation_structure", None)
                        fit_kwargs["groups"] = "_chron_block"
                        predictor.fit(train_df, **fit_kwargs)
                    else:
                        raise
            else:
                fit_kwargs["groups"] = "_chron_block"
                predictor.fit(train_df, **fit_kwargs)

        # Guard: verify _chron_block was excluded from predictor features (Pitfall 2)
        used_features = list(predictor.feature_metadata_in.get_features())
        if "_chron_block" in used_features:
            raise RuntimeError("Leakage guard triggered: '_chron_block' was not ignored by TabularPredictor")

        live_preds = _extract_quantile_matrix(predictor.predict(live_X))

        cal_preds: np.ndarray | None = None
        if not cal_df.empty:
            cal_X = cal_df.drop(columns=["target_cum_log_ret", "_chron_block"], errors="ignore")
            cal_preds = _extract_quantile_matrix(predictor.predict(cal_X))

        return live_preds, cal_preds
    finally:
        if predictor is not None:
            del predictor
        gc.collect()
        if owns_tmp_dir:
            _remove_temp_dir_robust(base_dir)
        else:
            _remove_temp_dir_robust(fit_dir)


def _empirical_fallback_quantiles(
    closes: np.ndarray,
    anchors: Sequence[int],
) -> np.ndarray:
    """Fallback empirical rolling log-return quantiles for ultra-short histories (< 30 bars)."""
    log_c = np.log(np.maximum(1e-8, closes))
    rets = np.diff(log_c) if len(log_c) >= 2 else np.array([0.0], dtype="float64")
    rets = rets[np.isfinite(rets)]
    if rets.size == 0:
        rets = np.array([0.0], dtype="float64")
    base_q = np.quantile(rets, QUANTILE_LEVELS)
    # Ensure minimal non-zero spread if constant series
    if abs(base_q[-1] - base_q[0]) < 1e-6:
        base_q = np.array([-0.01, -0.005, 0.0, 0.005, 0.01], dtype="float64")
    out = np.zeros((len(anchors), 5), dtype="float64")
    for idx, h in enumerate(anchors):
        out[idx] = base_q * math.sqrt(float(h))
    return _enforce_sorted_quantiles(out)


def _sanitize_params(
    req_params: dict[str, Any],
    runtime_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge and clamp user/runtime params per T-10-01 DoS mitigation."""
    merged: dict[str, Any] = {}
    if runtime_params:
        merged.update(runtime_params)
    if req_params:
        merged.update(req_params)

    try:
        raw_tl = float(merged.get("time_limit", 30))
    except (TypeError, ValueError):
        raw_tl = 30.0
    time_limit = max(10.0, min(3600.0, raw_tl))

    raw_preset = str(merged.get("presets", "best_quality")).strip()
    presets = raw_preset if raw_preset in _VALID_PRESETS else "best_quality"

    use_conformal = _parse_bool_param(merged.get("use_conformal"), True)
    use_macro_exog = _parse_bool_param(merged.get("use_macro_exog"), True)

    try:
        raw_ctx = int(merged.get("context_length", 512))
    except (TypeError, ValueError):
        raw_ctx = 512
    context_length = max(128, min(2048, raw_ctx))

    return {
        "time_limit": time_limit,
        "presets": presets,
        "use_conformal": use_conformal,
        "use_macro_exog": use_macro_exog,
        "context_length": context_length,
    }


def _store_in_cache(cache_key: str, resp: PredictResponse) -> None:
    with _CACHE_LOCK:
        _PREDICT_CACHE[cache_key] = resp
        _PREDICT_CACHE.move_to_end(cache_key)
        while len(_PREDICT_CACHE) > MAX_CACHE_ENTRIES:
            _PREDICT_CACHE.popitem(last=False)


def run_autogluon_tabular_forecast(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
    tmp_dir: str | None = None,
) -> PredictResponse:
    """Run Direct Anchor-Horizon Quantile AutoGluon Tabular forecast with Split-CQR, PCHIP & LRU cache."""
    t0 = time.perf_counter()
    clean_params = _sanitize_params(req.params, runtime_params)
    cache_key = _make_cache_key(req, clean_params, version)

    with _CACHE_LOCK:
        cached = _PREDICT_CACHE.get(cache_key)
        if cached is not None:
            _PREDICT_CACHE.move_to_end(cache_key)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return cached.model_copy(update={"latency_ms": elapsed_ms})

    ctx_len = int(clean_params["context_length"])
    bars = req.history[-ctx_len:]
    n_bars = len(bars)

    sliced_covs: dict[str, list[float]] | None = None
    if req.covariates is not None:
        sliced_covs = {
            k: list(v[-n_bars:]) if len(v) >= n_bars else list(v)
            for k, v in req.covariates.items()
        }

    closes = np.array([float(b.close) for b in bars], dtype="float64")
    last_close = float(closes[-1])
    last_ts = bars[-1].timestamp

    base_n_blocks = max(2, min(5, max(1, n_bars // 20)))
    anchors, eff_cal_fraction, eff_n_blocks = resolve_feasible_anchors_and_split(
        n_bars,
        req.horizon,
        base_cal_fraction=0.20,
        base_n_blocks=base_n_blocks,
    )

    feat_df = build_causal_tabular_features(
        bars,
        sliced_covs,
        use_macro_exog=bool(clean_params["use_macro_exog"]),
        timeframe=req.timeframe,
    )

    train_df, cal_df = expand_anchor_horizon_dataset(
        feat_df,
        closes,
        anchors,
        cal_fraction=eff_cal_fraction,
        n_blocks=eff_n_blocks,
        purge_block_overlap=(n_bars >= 80),
    )

    if (
        n_bars < 30
        or len(train_df) < 24
        or int(train_df["_chron_block"].nunique()) < 2
    ):
        anchor_q = _empirical_fallback_quantiles(closes, anchors)
    else:
        live_X = build_live_anchor_rows(feat_df, anchors)
        fit_call_kwargs: dict[str, Any] = {
            "train_df": train_df,
            "cal_df": cal_df,
            "live_X": live_X,
            "presets": str(clean_params["presets"]),
            "time_limit": float(clean_params["time_limit"]),
        }
        if tmp_dir is not None and "tmp_dir" in inspect.signature(_fit_and_predict_autogluon).parameters:
            fit_call_kwargs["tmp_dir"] = tmp_dir
        anchor_q, cal_preds = _fit_and_predict_autogluon(**fit_call_kwargs)
        anchor_q = _enforce_sorted_quantiles(anchor_q)

        if bool(clean_params["use_conformal"]) and cal_preds is not None and len(cal_df) >= 8:
            y_cal = cal_df["target_cum_log_ret"].to_numpy(dtype="float64")
            h_cal = cal_df["horizon_step"].to_numpy(dtype="float64")
            s80, s50 = compute_split_cqr_adjustments(y_cal, h_cal, cal_preds)
            sqrt_anchors = np.sqrt(np.asarray(anchors, dtype="float64"))
            anchor_q[:, 0] -= s80 * sqrt_anchors
            anchor_q[:, 4] += s80 * sqrt_anchors
            anchor_q[:, 1] -= s50 * sqrt_anchors
            anchor_q[:, 3] += s50 * sqrt_anchors
            anchor_q = _enforce_sorted_quantiles(anchor_q)

    future_ts = infer_future_timestamps(bars, req.timeframe, req.horizon)
    steps = interpolate_and_restore_prices(
        last_close=last_close,
        last_ts=last_ts,
        timeframe=req.timeframe,
        horizon=req.horizon,
        anchors=anchors,
        anchor_q_logret=anchor_q,
        future_timestamps=future_ts,
    )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    resp = PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="tabular_ml",
        quantiles=steps,
        latency_ms=elapsed_ms,
        vram_peak_mb=0.0,
        device="cpu",
        is_mock=False,
    )

    _store_in_cache(cache_key, resp)
    return resp


def _build_child_command(
    req_json_path: str,
    resp_json_path: str,
    model_sub_dir: str,
) -> list[str]:
    """Return child CLI command argv list (never shell=True, per T-261124-02)."""
    return [
        sys.executable,
        "-m",
        "workers.autogluon_worker.engine",
        req_json_path,
        resp_json_path,
        model_sub_dir,
    ]


async def autogluon_live_predictor(
    req: PredictRequest,
    runtime_params: dict[str, Any],
) -> PredictResponse:
    """Async UMAC live predictor isolating cold AutoGluon fits inside a cancellable child process."""
    t0 = time.perf_counter()
    if "active_params" in runtime_params:
        active_params = dict(runtime_params.get("active_params") or {})
        version = str(runtime_params.get("active_version", "1.0.0"))
    else:
        active_params = dict(runtime_params or {})
        version = "1.0.0"

    clean_params = _sanitize_params(req.params, active_params)
    cache_key = _make_cache_key(req, clean_params, version)

    with _CACHE_LOCK:
        cached = _PREDICT_CACHE.get(cache_key)
        if cached is not None:
            _PREDICT_CACHE.move_to_end(cache_key)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return cached.model_copy(update={"latency_ms": elapsed_ms})

    inproc_flag = os.getenv("QUANTGLASS_AUTOGLUON_INPROCESS", "").strip().lower() in ("1", "true", "yes")
    bars_slice_len = len(req.history[-int(clean_params["context_length"]) :])
    if inproc_flag or bars_slice_len < 30:
        return await asyncio.to_thread(run_autogluon_tabular_forecast, req, active_params, version)

    await asyncio.to_thread(_sweep_stale_autogluon_temp_dirs)

    work_dir = tempfile.mkdtemp(prefix="qg_ag_")
    req_json_path = os.path.join(work_dir, "req.json")
    resp_json_path = os.path.join(work_dir, "resp.json")
    err_txt_path = os.path.join(work_dir, "err.txt")
    model_sub_dir = os.path.join(work_dir, "model")

    run_state: dict[str, Any] = {
        "proc": None,
        "work_dir": work_dir,
        "cancelled": False,
    }
    with _ACTIVE_PROC_LOCK:
        _ACTIVE_PROC_STATE["current"] = run_state

    proc: asyncio.subprocess.Process | None = None
    try:
        ipc_payload = {
            "req": req.model_dump(mode="json"),
            "runtime_params": active_params,
            "version": version,
            "err_path": err_txt_path,
        }
        Path(req_json_path).write_text(
            json.dumps(ipc_payload, separators=(",", ":"), default=str),
            encoding="utf-8",
        )

        child_env = os.environ.copy()
        existing_py_path = child_env.get("PYTHONPATH", "")
        child_env["PYTHONPATH"] = (
            f"{REPO_ROOT}{os.pathsep}{existing_py_path}" if existing_py_path else REPO_ROOT
        )
        child_env["PYTHONIOENCODING"] = "utf-8"

        cmd = _build_child_command(req_json_path, resp_json_path, model_sub_dir)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=REPO_ROOT,
            env=child_env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        with _ACTIVE_PROC_LOCK:
            run_state["proc"] = proc
            cancelled_early = bool(run_state["cancelled"])

        if cancelled_early:
            await asyncio.to_thread(_terminate_proc_tree, proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
            raise HTTPException(status_code=499, detail="AutoGluon training cancelled")

        try:
            returncode = await proc.wait()
        except asyncio.CancelledError:
            run_state["cancelled"] = True
            await asyncio.to_thread(_terminate_proc_tree, proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
            raise HTTPException(status_code=499, detail="AutoGluon training cancelled")

        if run_state["cancelled"]:
            raise HTTPException(status_code=499, detail="AutoGluon training cancelled")

        if returncode != 0 or not os.path.exists(resp_json_path):
            err_detail = ""
            if os.path.exists(err_txt_path):
                try:
                    err_detail = Path(err_txt_path).read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    err_detail = ""
            raise RuntimeError(
                f"AutoGluon child process exited with code {returncode}"
                + (f": {err_detail}" if err_detail else "")
            )

        raw_resp = Path(resp_json_path).read_text(encoding="utf-8")
        resp = PredictResponse.model_validate_json(raw_resp)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        resp = resp.model_copy(update={"latency_ms": elapsed_ms})
        _store_in_cache(cache_key, resp)
        return resp
    finally:
        with _ACTIVE_PROC_LOCK:
            if _ACTIVE_PROC_STATE.get("current") is run_state:
                _ACTIVE_PROC_STATE["current"] = None
        if proc is not None and proc.returncode is None:
            await asyncio.to_thread(_terminate_proc_tree, proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
        await asyncio.to_thread(_remove_temp_dir_robust, work_dir)


def run_live_smoke_check() -> dict[str, float]:
    """End-to-end live smoke check running real AutoGluon Tabular (presets='best_quality', CPU-only)."""
    clear_autogluon_cache()

    rng = np.random.default_rng(2026)
    n_bars = 160
    base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rets = rng.normal(0.0004, 0.011, size=n_bars)
    closes = 150.0 * np.exp(np.cumsum(rets))

    bars: list[HistoryBar] = []
    for i in range(n_bars):
        c = float(closes[i])
        prev_c = float(closes[i - 1]) if i > 0 else c
        o = max(0.5, prev_c * math.exp(float(rng.normal(0.0, 0.003))))
        hi = max(o, c) * (1.0 + abs(float(rng.normal(0.004, 0.002))))
        lo = max(0.1, min(o, c) * (1.0 - abs(float(rng.normal(0.004, 0.002)))))
        vol = float(max(0.0, rng.lognormal(mean=10.5, sigma=0.35)))
        bars.append(
            HistoryBar(
                timestamp=base_ts + timedelta(hours=i),
                open=round(o, 6),
                high=round(hi, 6),
                low=round(lo, 6),
                close=round(c, 6),
                volume=round(vol, 2),
            )
        )

    covariates: dict[str, list[float]] = {}
    for col in MACRO_COVARIATE_COLUMNS:
        if col.endswith("_ret"):
            covariates[col] = rng.normal(0.0002, 0.007, size=n_bars).tolist()
        elif col == "macro_vix_log":
            covariates[col] = (np.log(17.5) + np.cumsum(rng.normal(0.0, 0.01, size=n_bars))).tolist()
        else:
            covariates[col] = (0.4 + np.cumsum(rng.normal(0.0, 0.015, size=n_bars))).tolist()

    req = PredictRequest(
        model_id="autogluon-tabular",
        symbol="AAPL",
        timeframe="1h",
        horizon=12,
        history=bars,
        covariates=covariates,
        params={
            "presets": "best_quality",
            "time_limit": 15,
            "use_conformal": True,
            "use_macro_exog": True,
        },
    )

    tmp_pattern = os.path.join(tempfile.gettempdir(), "qg_ag_*")
    before_dirs = set(glob.glob(tmp_pattern))

    res1 = asyncio.run(autogluon_live_predictor(req, {}))
    assert res1.is_mock is False, "Expected live prediction (is_mock=False)"
    assert res1.device == "cpu", f"Expected cpu device, got {res1.device}"
    assert res1.vram_peak_mb == 0.0, f"Expected 0.0 VRAM, got {res1.vram_peak_mb}"
    assert res1.adapter_type == "tabular_ml", f"Expected tabular_ml, got {res1.adapter_type}"
    assert len(res1.quantiles) == 12, f"Expected 12 quantile steps, got {len(res1.quantiles)}"
    for q in res1.quantiles:
        assert q.q10 <= q.q25 <= q.q50 <= q.q75 <= q.q90

    res2 = asyncio.run(autogluon_live_predictor(req, {}))
    assert res2.latency_ms < 50.0, f"Expected warm LRU cache hit < 50ms, got {res2.latency_ms}ms"
    assert [q.q50 for q in res1.quantiles] == [q.q50 for q in res2.quantiles]

    after_dirs = set(glob.glob(tmp_pattern))
    leaked_dirs = after_dirs - before_dirs
    assert not leaked_dirs, f"Leaked AutoGluon temp dirs: {leaked_dirs}"

    print(
        f"LIVE_SMOKE_OK cold_ms={res1.latency_ms:.1f} warm_ms={res2.latency_ms:.3f} "
        f"q10_h12={res1.quantiles[-1].q10:.4f} q90_h12={res1.quantiles[-1].q90:.4f}"
    )
    return {"cold_ms": float(res1.latency_ms), "warm_ms": float(res2.latency_ms)}


def _run_child_cli(argv: Sequence[str]) -> int:
    if len(argv) < 4:
        return 2
    req_json_path, resp_json_path, model_sub_dir = argv[1], argv[2], argv[3]
    err_path: str | None = None
    try:
        payload = json.loads(Path(req_json_path).read_text(encoding="utf-8"))
        err_path = payload.get("err_path")
        req = PredictRequest.model_validate(payload["req"])
        runtime_params = dict(payload.get("runtime_params") or {})
        version = str(payload.get("version", "1.0.0"))
        resp = run_autogluon_tabular_forecast(
            req,
            runtime_params=runtime_params,
            version=version,
            tmp_dir=model_sub_dir,
        )
        tmp_resp_path = f"{resp_json_path}.tmp"
        Path(tmp_resp_path).write_text(resp.model_dump_json(), encoding="utf-8")
        os.replace(tmp_resp_path, resp_json_path)
        return 0
    except BaseException:
        tb = traceback.format_exc()
        target_err = err_path or os.path.join(os.path.dirname(os.path.abspath(resp_json_path)), "err.txt")
        try:
            Path(target_err).write_text(tb, encoding="utf-8")
        except OSError:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(_run_child_cli(sys.argv))
