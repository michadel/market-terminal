"""Real Trainable DL (Nixtla NeuralForecast TimeXer/iTransformer/xLSTM/RMoK/NHITS/TFT/NLinear/DLinear) & Darts Conformal engines."""

from __future__ import annotations

from datetime import timedelta
import gc
import logging
import math
import subprocess
import sys
import threading
import time
from typing import Any
import warnings

from fastapi import HTTPException
import numpy as np
import pandas as pd

from workers.common.base_worker import infer_future_timestamps
from workers.common.umac_schema import (
    DeviceLiteral,
    PredictRequest,
    PredictResponse,
    QuantileStep,
)
from workers.kronos_worker.engine import _enforce_sorted_quantiles

_NF_LOCK = threading.Lock()
_ACTIVE_RUN_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENT: dict[str, threading.Event | None] = {"event": None}
logger = logging.getLogger(__name__)


class NeuralForecastCancelledError(RuntimeError):
    """Raised when an active NeuralForecast training/inference run is cancelled."""


def cancel_active_trainable_run() -> bool:
    """Signal any active NeuralForecast training run to stop promptly."""
    with _ACTIVE_RUN_LOCK:
        ev = _ACTIVE_CANCEL_EVENT.get("event")
        if ev is None:
            return False
        ev.set()
        return True


def _make_cancel_callback(cancel_ev: threading.Event) -> Any | None:
    """Build a PyTorch Lightning Callback that aborts training when cancel_ev is set."""
    try:
        from pytorch_lightning.callbacks import Callback  # type: ignore[import-not-found]
    except Exception:
        return None

    class _CancelTrainingCallback(Callback):
        def _check_cancel(self, trainer: Any) -> None:
            if cancel_ev.is_set():
                trainer.should_stop = True
                raise NeuralForecastCancelledError("NeuralForecast training cancelled")

        def on_train_batch_start(self, trainer: Any, pl_module: Any, batch: Any, batch_idx: int) -> None:
            self._check_cancel(trainer)

        def on_train_batch_end(
            self, trainer: Any, pl_module: Any, outputs: Any, batch: Any, batch_idx: int
        ) -> None:
            self._check_cancel(trainer)

        def on_validation_batch_start(
            self, trainer: Any, pl_module: Any, batch: Any, batch_idx: int, dataloader_idx: int = 0
        ) -> None:
            self._check_cancel(trainer)

    return _CancelTrainingCallback()


def _parse_bool_param(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def unload_trainable_models(_model_id: str | None = None) -> None:
    """Release any residual PyTorch Lightning / GPU memory held by trainable_worker."""
    gc.collect()
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        try:
            if torch_mod.cuda.is_available():
                torch_mod.cuda.empty_cache()
        except Exception:
            pass


def _build_nf_model(
    model_type: str,
    horizon: int,
    input_size: int,
    max_steps: int,
    lr: float,
    hidden_size: int,
    dropout: float,
    scaler_type: str,
    smooth_interpolation: bool,
    accel: str,
    hist_exog_cols: list[str] | None,
    MQLoss: Any,
    NHITS: Any,
    TFT: Any,
    TimeXer: Any,
    NLinear: Any,
    DLinear: Any,
    iTransformer: Any,
    xLSTM: Any,
    RMoK: Any,
    windows_batch_size: int = 32,
    n_series: int = 1,
    e_layers: int = 2,
    n_heads: int = 4,
    xlstm_backbone: str = "mLSTM",
    xlstm_n_blocks: int = 2,
    rmok_taylor_order: int = 3,
    rmok_jacobi_degree: int = 6,
    rmok_wavelet: str = "mexican_hat",
    optimizer_cls: Any = None,
    weight_decay: float = 0.0,
    callbacks: list[Any] | None = None,
) -> Any:
    common_kwargs: dict[str, Any] = {
        "h": horizon,
        "input_size": input_size,
        "max_steps": max_steps,
        "val_check_steps": max_steps,
        "learning_rate": lr,
        "loss": MQLoss(level=[50, 80]),
        "scaler_type": scaler_type,
        "accelerator": accel,
        "devices": 1,
        "enable_progress_bar": False,
        "logger": False,
        "enable_checkpointing": False,
        "random_seed": 42,
        "windows_batch_size": windows_batch_size,
        "inference_windows_batch_size": windows_batch_size,
    }
    if callbacks:
        common_kwargs["callbacks"] = list(callbacks)
    if optimizer_cls is not None:
        common_kwargs["optimizer"] = optimizer_cls
        common_kwargs["optimizer_kwargs"] = {"weight_decay": weight_decay}
    exog_kwargs: dict[str, Any] = {}
    if hist_exog_cols:
        exog_kwargs["hist_exog_list"] = list(hist_exog_cols)

    eff_heads = n_heads if n_heads in (2, 4, 6, 8) else 4
    aligned_hidden = max(32, (hidden_size // eff_heads) * eff_heads)

    if model_type == "TimeXer":
        # Prefer the upstream patch length while keeping short or manual windows divisible.
        patch_len = next(size for size in (16, 8, 4, 2, 1) if input_size % size == 0)
        return TimeXer(
            n_series=1,
            patch_len=patch_len,
            hidden_size=aligned_hidden,
            n_heads=eff_heads,
            e_layers=e_layers,
            d_ff=aligned_hidden * 4,
            dropout=dropout,
            **exog_kwargs,
            **common_kwargs,
        )
    if model_type == "iTransformer":
        return iTransformer(
            n_series=max(1, n_series),
            hidden_size=aligned_hidden,
            n_heads=eff_heads,
            e_layers=e_layers,
            d_ff=aligned_hidden * 4,
            dropout=dropout,
            use_norm=True,
            **common_kwargs,
        )
    if model_type == "xLSTM":
        xlstm_hidden = max(32, (hidden_size // 16) * 16)
        xlstm_kwargs: dict[str, Any] = {
            "encoder_n_blocks": xlstm_n_blocks,
            "encoder_hidden_size": xlstm_hidden,
            "encoder_dropout": dropout,
            "decoder_hidden_size": xlstm_hidden,
            "decoder_layers": 2,
            "decoder_dropout": dropout,
            **exog_kwargs,
            **common_kwargs,
        }
        if xlstm_backbone == "sLSTM":
            try:
                return xLSTM(backbone="sLSTM", **xlstm_kwargs)
            except (RuntimeError, OSError, ImportError, subprocess.CalledProcessError) as exc:
                logger.warning("xLSTM sLSTM kernel unavailable (%s); falling back to mLSTM", exc)
        return xLSTM(backbone="mLSTM", **xlstm_kwargs)
    if model_type == "RMoK":
        # WaveKANLayer uses BatchNorm1d, which requires at least 2 samples per batch when n_series=1.
        rmok_common = dict(common_kwargs)
        rmok_common["windows_batch_size"] = max(2, windows_batch_size)
        rmok_common["inference_windows_batch_size"] = max(2, windows_batch_size)
        return RMoK(
            n_series=1,
            taylor_order=rmok_taylor_order,
            jacobi_degree=rmok_jacobi_degree,
            wavelet_function=rmok_wavelet,
            dropout=dropout,
            revin_affine=True,
            **rmok_common,
        )
    if model_type == "TFT":
        return TFT(
            hidden_size=aligned_hidden,
            dropout=dropout,
            n_head=eff_heads,
            **exog_kwargs,
            **common_kwargs,
        )
    if model_type == "NLinear":
        return NLinear(**common_kwargs)
    if model_type == "DLinear":
        ma_win = max(3, min(25, (input_size // 2) | 1))
        return DLinear(moving_avg_window=ma_win, **common_kwargs)

    # Regularized NHITS with optional horizon-adaptive smooth frequency downsampling
    if smooth_interpolation:
        if horizon >= 8:
            n_freq = [max(4, horizon // 3), max(2, horizon // 6), max(2, horizon // 12)]
        else:
            n_freq = [max(2, horizon // 2), 1, 1]
    else:
        n_freq = [4, 2, 1]
    return NHITS(
        mlp_units=[[hidden_size, hidden_size]] * 3,
        n_freq_downsample=n_freq,
        dropout_prob_theta=dropout,
        **exog_kwargs,
        **common_kwargs,
    )


def _extract_ohlc_and_macro_exog(
    bars: list[Any],
    req_covariates: dict[str, list[float]] | None,
    use_macro_exog: bool,
) -> dict[str, np.ndarray]:
    """Build strictly causal stock OHLC relative geometry + macro/cross-asset historical exogenous arrays."""
    n = len(bars)
    opens = np.array([float(b.open) for b in bars], dtype="float64")
    highs = np.array([float(b.high) for b in bars], dtype="float64")
    lows = np.array([float(b.low) for b in bars], dtype="float64")
    closes = np.maximum(1e-8, np.array([float(b.close) for b in bars], dtype="float64"))

    exog: dict[str, np.ndarray] = {
        "ohlc_open_rel": np.clip(np.log(np.maximum(1e-8, opens) / closes), -0.25, 0.25),
        "ohlc_high_rel": np.clip(np.log(np.maximum(1e-8, highs) / closes), 0.0, 0.25),
        "ohlc_low_rel": np.clip(np.log(np.maximum(1e-8, lows) / closes), -0.25, 0.0),
    }

    if use_macro_exog and req_covariates:
        for key in sorted(req_covariates.keys()):
            if not key.startswith("macro_"):
                continue
            raw_vals = req_covariates.get(key)
            if not raw_vals:
                continue
            arr = np.asarray(raw_vals[-n:], dtype="float64")
            if len(arr) < n:
                pad = np.zeros(n - len(arr), dtype="float64")
                arr = np.concatenate([pad, arr])
            arr = np.where(np.isfinite(arr), arr, 0.0)
            # Keep only non-degenerate columns or keep finite zero-safe values
            exog[key] = arr
    return exog


def run_neuralforecast_conformal(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
    cancel_event: threading.Event | None = None,
) -> PredictResponse:
    """Fit and predict with Nixtla NeuralForecast (TimeXer/iTransformer/xLSTM/RMoK/NHITS/TFT/NLinear/DLinear) + OHLC/Macro exog + Split-Conformal CQR."""
    import torch

    try:
        from neuralforecast import NeuralForecast  # type: ignore[import-not-found]
        from neuralforecast.losses.pytorch import MQLoss  # type: ignore[import-not-found]
        from neuralforecast.models import (  # type: ignore[import-not-found]
            DLinear,
            NHITS,
            NLinear,
            RMoK,
            TFT,
            TimeXer,
            iTransformer,
            xLSTM,
        )
    except Exception as exc:
        raise RuntimeError(
            f"neuralforecast upstream package unavailable. Run scripts/setup_envs.ps1 -Only trainable. Error: {exc}"
        ) from exc

    t0 = time.perf_counter()
    merged = dict(runtime_params or {})
    merged.update(req.params)

    raw_mt = str(merged.get("model_type", "xLSTM")).strip().upper()
    mt_map = {
        "TIMEXER": "TimeXer",
        "ITRANSFORMER": "iTransformer",
        "XLSTM": "xLSTM",
        "RMOK": "RMoK",
        "NHITS": "NHITS",
        "TFT": "TFT",
        "NLINEAR": "NLinear",
        "DLINEAR": "DLinear",
    }
    model_type = mt_map.get(raw_mt, "xLSTM")

    ctx_len = max(64, min(5000, int(merged.get("context_length", 512))))
    max_steps = max(10, min(1000, int(merged.get("max_steps", 150))))
    req_input_size = max(12, min(256, int(merged.get("input_size", 24))))
    lr = max(1e-4, min(2e-2, float(merged.get("learning_rate", 0.001))))
    hidden_size = max(32, min(512, int(merged.get("hidden_size", 128))))
    dropout = max(0.0, min(0.5, float(merged.get("dropout", 0.15))))
    scaler_type = str(merged.get("scaler_type", "robust")).strip().lower()
    if scaler_type not in ("standard", "robust", "revin"):
        scaler_type = "robust"
    smooth_interpolation = _parse_bool_param(merged.get("smooth_interpolation"), True)
    use_conformal = _parse_bool_param(merged.get("use_conformal"), True)
    use_macro_exog = _parse_bool_param(merged.get("use_macro_exog"), True)

    windows_batch_size = max(1, min(128, int(merged.get("windows_batch_size", 32))))
    e_layers = max(1, min(4, int(merged.get("e_layers", 2))))
    raw_heads = max(2, min(8, int(merged.get("n_heads", 4))))
    n_heads = min((2, 4, 6, 8), key=lambda c: abs(c - raw_heads))
    xlstm_backbone = (
        "sLSTM" if str(merged.get("xlstm_backbone", "mLSTM")).strip().lower() == "slstm" else "mLSTM"
    )
    xlstm_n_blocks = max(1, min(4, int(merged.get("xlstm_n_blocks", 2))))
    rmok_taylor_order = max(1, min(5, int(merged.get("rmok_taylor_order", 3))))
    rmok_jacobi_degree = max(2, min(8, int(merged.get("rmok_jacobi_degree", 6))))
    raw_wav = str(merged.get("rmok_wavelet", "mexican_hat")).strip().lower()
    rmok_wavelet = (
        raw_wav if raw_wav in ("mexican_hat", "morlet", "dog", "meyer", "shannon") else "mexican_hat"
    )
    default_opt = "AdamW" if model_type in ("TimeXer", "iTransformer", "xLSTM", "TFT") else "Adam"
    raw_opt = str(merged.get("optimizer", default_opt)).strip().lower()
    optimizer_name = "AdamW" if raw_opt == "adamw" else "Adam"
    optimizer_cls = torch.optim.AdamW if optimizer_name == "AdamW" else torch.optim.Adam
    default_wd = 0.01 if optimizer_name == "AdamW" else 0.0
    weight_decay = max(0.0, min(0.1, float(merged.get("weight_decay", default_wd))))

    bars = req.history[-ctx_len:]
    closes = np.array([float(b.close) for b in bars], dtype="float64")
    log_closes = np.log(np.maximum(1e-8, closes))
    last_close = float(closes[-1])
    future_ts = infer_future_timestamps(bars, req.timeframe, req.horizon)

    # Ensure sufficient training windows (NeuralForecast needs len(log_closes) > input_size + horizon)
    eff_input_size = max(4, min(req_input_size, len(log_closes) - req.horizon - 2))

    exog_map = _extract_ohlc_and_macro_exog(bars, req.covariates, use_macro_exog=use_macro_exog)
    supports_hist_exog = model_type in ("TimeXer", "NHITS", "TFT", "xLSTM")
    is_multivariate_panel = model_type == "iTransformer"
    is_multivariate_model = model_type in ("TimeXer", "iTransformer", "RMoK")
    hist_exog_cols = list(exog_map.keys()) if supports_hist_exog else []
    mv_exog_cols = (
        [col for col, arr in exog_map.items() if float(np.nanstd(arr)) > 1e-12]
        if is_multivariate_panel
        else []
    )
    n_series = 1 + len(mv_exog_cols) if is_multivariate_panel else 1

    def _make_nf_df(y_arr: np.ndarray, start_idx: int, end_idx: int, target_uid: str) -> pd.DataFrame:
        ds_arr = np.arange(1, len(y_arr) + 1, dtype="int64")
        if is_multivariate_panel:
            frames: list[pd.DataFrame] = [
                pd.DataFrame(
                    {
                        "unique_id": [target_uid] * len(y_arr),
                        "ds": ds_arr,
                        "y": y_arr,
                    }
                )
            ]
            for col in mv_exog_cols:
                frames.append(
                    pd.DataFrame(
                        {
                            "unique_id": [f"__exog__:{col}"] * len(y_arr),
                            "ds": ds_arr,
                            "y": exog_map[col][start_idx:end_idx],
                        }
                    )
                )
            return pd.concat(frames, ignore_index=True)

        seg_dict: dict[str, Any] = {
            "unique_id": [target_uid] * len(y_arr),
            "ds": ds_arr,
            "y": y_arr,
        }
        for col in hist_exog_cols:
            seg_dict[col] = exog_map[col][start_idx:end_idx]
        return pd.DataFrame(seg_dict)

    df_full = _make_nf_df(log_closes, 0, len(log_closes), req.symbol)

    use_cuda = req.execution_mode != "cpu" and torch.cuda.is_available()
    target_device: DeviceLiteral = (
        "remote" if req.execution_mode == "remote" else ("cuda" if use_cuda else "cpu")
    )

    cancel_ev = cancel_event or threading.Event()

    def _fit_and_predict_with_cqr(dev_kind: DeviceLiteral) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
        accel = "gpu" if dev_kind == "cuda" else "cpu"
        if dev_kind == "cuda":
            torch.cuda.reset_peak_memory_stats()

        prev_level = logging.getLogger("pytorch_lightning").level
        logging.getLogger("pytorch_lightning").setLevel(logging.ERROR)
        s80_vec = np.zeros(req.horizon, dtype="float64")
        s50_vec = np.zeros(req.horizon, dtype="float64")

        def _check_cancelled() -> None:
            if cancel_ev.is_set():
                raise NeuralForecastCancelledError("NeuralForecast training cancelled")

        def _build_current_model(steps: int) -> Any:
            cancel_cb = _make_cancel_callback(cancel_ev)
            return _build_nf_model(
                model_type,
                req.horizon,
                eff_input_size,
                steps,
                lr,
                hidden_size,
                dropout,
                scaler_type,
                smooth_interpolation,
                accel,
                hist_exog_cols,
                MQLoss,
                NHITS,
                TFT,
                TimeXer,
                NLinear,
                DLinear,
                iTransformer,
                xLSTM,
                RMoK,
                windows_batch_size=windows_batch_size,
                n_series=n_series,
                e_layers=e_layers,
                n_heads=n_heads,
                xlstm_backbone=xlstm_backbone,
                xlstm_n_blocks=xlstm_n_blocks,
                rmok_taylor_order=rmok_taylor_order,
                rmok_jacobi_degree=rmok_jacobi_degree,
                rmok_wavelet=rmok_wavelet,
                optimizer_cls=optimizer_cls,
                weight_decay=weight_decay,
                callbacks=[cancel_cb] if cancel_cb is not None else None,
            )

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")

                # 1. Strictly chronological Split-Conformal CQR residual calibration in log-price space
                min_needed_for_cqr = eff_input_size + 2 * req.horizon + 12
                if use_conformal and max_steps >= 25 and len(log_closes) >= min_needed_for_cqr:
                    n_cal_bars = min(
                        max(req.horizon + 12, int(len(log_closes) * 0.22)),
                        len(log_closes) - eff_input_size - req.horizon - 8,
                    )
                    train_end = len(log_closes) - n_cal_bars
                    if train_end >= eff_input_size + req.horizon + 4:
                        _check_cancelled()
                        cal_steps = max_steps
                        mdl_cal = _build_current_model(cal_steps)
                        nf_cal = NeuralForecast(models=[mdl_cal], freq=1)
                        df_train = df_full[df_full["ds"] <= train_end].copy()
                        nf_cal.fit(df=df_train, verbose=False)

                        max_cut = len(log_closes) - req.horizon
                        raw_cutoffs = list(range(train_end, max_cut + 1))
                        if len(raw_cutoffs) > 12:
                            idxs = np.linspace(0, len(raw_cutoffs) - 1, 12, dtype=int)
                            cutoffs = [raw_cutoffs[int(i)] for i in idxs]
                        else:
                            cutoffs = raw_cutoffs

                        win_slice = max(eff_input_size + 32, min(len(log_closes), eff_input_size + 128))
                        batch_frames: list[pd.DataFrame] = []
                        cut_meta: list[tuple[str, int]] = []
                        for ci, cut in enumerate(cutoffs):
                            uid = req.symbol if is_multivariate_model else f"cal_{ci}"
                            start_i = max(0, cut - win_slice)
                            y_seg = log_closes[start_i:cut]
                            batch_frames.append(_make_nf_df(y_seg, start_i, cut, uid))
                            cut_meta.append((uid, cut))

                        if batch_frames:
                            scores80: list[np.ndarray] = []
                            scores50: list[np.ndarray] = []
                            lo80_col = f"{model_type}-lo-80"
                            hi80_col = f"{model_type}-hi-80"
                            lo50_col = f"{model_type}-lo-50"
                            hi50_col = f"{model_type}-hi-50"

                            if is_multivariate_model:
                                # MULTIVARIATE models (TimeXer/iTransformer/RMoK) expect a fixed n_series panel per predict call
                                for seg_df, (_, cut) in zip(batch_frames, cut_meta):
                                    _check_cancelled()
                                    sub_fc = nf_cal.predict(df=seg_df, verbose=False)
                                    if "unique_id" not in sub_fc.columns:
                                        sub_fc = sub_fc.reset_index()
                                    sub_fc = sub_fc[sub_fc["unique_id"] == req.symbol]
                                    if len(sub_fc) != req.horizon:
                                        continue
                                    y_true = log_closes[cut : cut + req.horizon]
                                    lo80_p = sub_fc[lo80_col].to_numpy(dtype="float64")
                                    hi80_p = sub_fc[hi80_col].to_numpy(dtype="float64")
                                    lo50_p = sub_fc[lo50_col].to_numpy(dtype="float64")
                                    hi50_p = sub_fc[hi50_col].to_numpy(dtype="float64")
                                    scores80.append(np.maximum(lo80_p - y_true, y_true - hi80_p))
                                    scores50.append(np.maximum(lo50_p - y_true, y_true - hi50_p))
                            else:
                                _check_cancelled()
                                batched_df = pd.concat(batch_frames, ignore_index=True)
                                cal_preds = nf_cal.predict(df=batched_df, verbose=False)
                                if "unique_id" not in cal_preds.columns:
                                    cal_preds = cal_preds.reset_index()

                                for uid, cut in cut_meta:
                                    _check_cancelled()
                                    sub_fc = cal_preds[cal_preds["unique_id"] == uid]
                                    if len(sub_fc) != req.horizon:
                                        continue
                                    y_true = log_closes[cut : cut + req.horizon]
                                    lo80_p = sub_fc[lo80_col].to_numpy(dtype="float64")
                                    hi80_p = sub_fc[hi80_col].to_numpy(dtype="float64")
                                    lo50_p = sub_fc[lo50_col].to_numpy(dtype="float64")
                                    hi50_p = sub_fc[hi50_col].to_numpy(dtype="float64")
                                    scores80.append(np.maximum(lo80_p - y_true, y_true - hi80_p))
                                    scores50.append(np.maximum(lo50_p - y_true, y_true - hi50_p))

                            if len(scores80) >= 3:
                                s80_mat = np.vstack(scores80)
                                s50_mat = np.vstack(scores50)
                                m_cuts = s80_mat.shape[0]
                                q_lvl80 = min(1.0, float(np.ceil(0.80 * (m_cuts + 1)) / m_cuts))
                                q_lvl50 = min(1.0, float(np.ceil(0.50 * (m_cuts + 1)) / m_cuts))
                                if m_cuts >= 6:
                                    # Smooth horizon-wise conformal adjustment with 3-tap edge-padded kernel
                                    raw_s80 = np.quantile(s80_mat, q_lvl80, axis=0)
                                    raw_s50 = np.quantile(s50_mat, q_lvl50, axis=0)

                                    def _smooth_cqr(arr: np.ndarray) -> np.ndarray:
                                        pos = np.maximum(0.0, arr)
                                        if len(pos) >= 3:
                                            kernel = np.array([0.25, 0.50, 0.25], dtype="float64")
                                            pos = np.convolve(np.pad(pos, (1, 1), mode="edge"), kernel, mode="valid")
                                        return np.clip(pos, 0.0, 0.25)

                                    s80_vec = _smooth_cqr(raw_s80)
                                    s50_vec = np.minimum(_smooth_cqr(raw_s50), s80_vec)
                                else:
                                    # Pooled CQR score scaled gently with sqrt(h)
                                    norm_scale = np.sqrt(np.arange(1, req.horizon + 1, dtype="float64"))
                                    pooled80 = float(np.quantile(s80_mat / norm_scale[None, :], min(1.0, float(np.ceil(0.80 * (s80_mat.size + 1)) / s80_mat.size))))
                                    pooled50 = float(np.quantile(s50_mat / norm_scale[None, :], min(1.0, float(np.ceil(0.50 * (s50_mat.size + 1)) / s50_mat.size))))
                                    s80_vec = np.clip(max(0.0, pooled80) * norm_scale, 0.0, 0.25)
                                    s50_vec = np.clip(max(0.0, pooled50) * norm_scale, 0.0, s80_vec)
                        del nf_cal, mdl_cal

                # 2. Live fit on full chronological context window for sharp up-to-date forecast
                _check_cancelled()
                mdl_live = _build_current_model(max_steps)
                nf_live = NeuralForecast(models=[mdl_live], freq=1)
                nf_live.fit(df=df_full, verbose=False)
                _check_cancelled()
                pred_df = nf_live.predict(df=df_full, verbose=False)
                if "unique_id" not in pred_df.columns:
                    pred_df = pred_df.reset_index()
                pred_df = pred_df[pred_df["unique_id"] == req.symbol].reset_index(drop=True)
                del nf_live, mdl_live
        finally:
            logging.getLogger("pytorch_lightning").setLevel(prev_level)
        return pred_df, s80_vec, s50_vec

    with _NF_LOCK:
        with _ACTIVE_RUN_LOCK:
            _ACTIVE_CANCEL_EVENT["event"] = cancel_ev
        try:
            if cancel_ev.is_set():
                raise NeuralForecastCancelledError("NeuralForecast training cancelled")
            try:
                fc_df, cqr_s80, cqr_s50 = _fit_and_predict_with_cqr(target_device)
            except NeuralForecastCancelledError:
                raise
            except torch.cuda.OutOfMemoryError:
                unload_trainable_models()
                if cancel_ev.is_set():
                    raise NeuralForecastCancelledError("NeuralForecast training cancelled")
                target_device = "cpu"
                fc_df, cqr_s80, cqr_s50 = _fit_and_predict_with_cqr("cpu")

            vram_mb = (
                round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)
                if target_device == "cuda"
                else 0.0
            )
        finally:
            with _ACTIVE_RUN_LOCK:
                if _ACTIVE_CANCEL_EVENT.get("event") is cancel_ev:
                    _ACTIVE_CANCEL_EVENT["event"] = None
            unload_trainable_models()

    prefix = model_type
    last_log = float(log_closes[-1])
    quantiles: list[QuantileStep] = []
    vol_forecast: list[float] = []
    for h in range(1, req.horizon + 1):
        idx = h - 1
        row = fc_df.iloc[idx]
        med_log = float(row.get(f"{prefix}-median", row.get(prefix, last_log)))
        lo80_log = float(row.get(f"{prefix}-lo-80", med_log - 0.01)) - float(cqr_s80[idx])
        lo50_log = float(row.get(f"{prefix}-lo-50", med_log - 0.005)) - float(cqr_s50[idx])
        hi50_log = float(row.get(f"{prefix}-hi-50", med_log + 0.005)) + float(cqr_s50[idx])
        hi80_log = float(row.get(f"{prefix}-hi-80", med_log + 0.01)) + float(cqr_s80[idx])

        med = float(np.exp(np.clip(med_log, -15.0, 20.0)))
        lo80 = float(np.exp(np.clip(lo80_log, -15.0, 20.0)))
        lo50 = float(np.exp(np.clip(lo50_log, -15.0, 20.0)))
        hi50 = float(np.exp(np.clip(hi50_log, -15.0, 20.0)))
        hi80 = float(np.exp(np.clip(hi80_log, -15.0, 20.0)))

        q_step = _enforce_sorted_quantiles(h, future_ts[idx], med, [lo80, lo50, med, hi50, hi80])
        quantiles.append(q_step)
        rel_sigma = max(1e-5, (q_step.q90 - q_step.q10) / (2.5631 * max(1e-4, last_close)))
        vol_forecast.append(round(rel_sigma, 6))

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="probabilistic_dl",
        quantiles=quantiles,
        volatility_forecast=vol_forecast,
        latency_ms=elapsed_ms,
        vram_peak_mb=vram_mb,
        device=target_device,
        is_mock=False,
    )


def run_darts_conformal(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    """Fit and calibrate Darts ConformalNaiveModel / ConformalQRModel in stationary log-return space."""
    try:
        from darts import TimeSeries  # type: ignore[import-not-found]
        from darts.models import (  # type: ignore[import-not-found]
            ConformalNaiveModel,
            ConformalQRModel,
            LightGBMModel,
            LinearRegressionModel,
            SKLearnModel,
        )
        from sklearn.linear_model import Ridge  # type: ignore[import-not-found]
    except Exception as exc:
        raise RuntimeError(
            f"darts upstream package unavailable. Run scripts/setup_envs.ps1 -Only trainable. Error: {exc}"
        ) from exc

    t0 = time.perf_counter()
    merged = dict(runtime_params or {})
    merged.update(req.params)

    conformal_method = str(merged.get("conformal_method", "ConformalNaiveModel")).strip()
    if conformal_method not in ("ConformalQRModel", "ConformalNaiveModel"):
        conformal_method = "ConformalNaiveModel"

    raw_bm = str(merged.get("base_model", "")).strip()
    if not raw_bm:
        base_model_name = "QuantileLinear" if conformal_method == "ConformalQRModel" else "Ridge"
    elif raw_bm in ("Ridge", "QuantileLinear", "LightGBM"):
        base_model_name = raw_bm
    else:
        base_model_name = "Ridge"

    ctx_len = max(64, min(5000, int(merged.get("context_length", 512))))
    req_lags = max(4, min(96, int(merged.get("lags", 16))))
    alpha = max(0.01, min(200.0, float(merged.get("alpha", 25.0))))
    req_cal_length = max(12, min(240, int(merged.get("cal_length", 48))))
    cal_num_samples = max(50, min(1000, int(merged.get("cal_num_samples", 300))))
    symmetric = _parse_bool_param(merged.get("symmetric"), True)

    bars = req.history[-ctx_len:]
    closes = np.array([float(b.close) for b in bars], dtype="float64")
    last_close = float(closes[-1])
    future_ts = infer_future_timestamps(bars, req.timeframe, req.horizon)

    log_closes = np.log(np.maximum(1e-8, closes))
    log_rets = np.diff(log_closes)
    n_r = len(log_rets)

    # Ensure strictly causal chronological split with safe calibration window even for long horizons
    eff_lags = max(2, min(req_lags, max(2, (n_r - 20) // 4)))
    eff_cal_h = min(req.horizon, max(1, (n_r - eff_lags - 16) // 3))
    min_train_len = eff_lags + 10
    max_train_end = max(min_train_len, n_r - eff_cal_h - 6)
    train_end = min(max_train_end, max(min_train_len, int(n_r * 0.65)))
    cal_start = max(0, train_end - eff_lags)

    ts_all = TimeSeries.from_values(log_rets)
    train_ts = ts_all[:train_end]
    cal_ts = ts_all[cal_start:]
    max_feasible_cal = max(2, len(cal_ts) - eff_lags - eff_cal_h + 1)
    eff_cal_len = max(2, min(req_cal_length, max_feasible_cal))

    q_levels = [0.10, 0.25, 0.50, 0.75, 0.90]
    effective_method = conformal_method
    if conformal_method == "ConformalQRModel" and base_model_name == "Ridge":
        base_model_name = "QuantileLinear"

    if base_model_name == "LightGBM":
        base_model: Any = LightGBMModel(
            lags=eff_lags,
            output_chunk_length=1,
            likelihood="quantile",
            quantiles=q_levels,
            n_estimators=40,
            max_depth=3,
            reg_alpha=min(5.0, alpha / 10.0),
            verbose=-1,
            random_state=42,
        )
        base_live: Any = LightGBMModel(
            lags=eff_lags,
            output_chunk_length=1,
            likelihood="quantile",
            quantiles=q_levels,
            n_estimators=40,
            max_depth=3,
            reg_alpha=min(5.0, alpha / 10.0),
            verbose=-1,
            random_state=42,
        )
    elif base_model_name == "QuantileLinear":
        q_alpha = alpha if alpha <= 2.0 else min(0.5, alpha / 250.0)
        base_model = LinearRegressionModel(
            lags=eff_lags,
            output_chunk_length=1,
            likelihood="quantile",
            quantiles=q_levels,
            alpha=q_alpha,
            random_state=42,
        )
        base_live = LinearRegressionModel(
            lags=eff_lags,
            output_chunk_length=1,
            likelihood="quantile",
            quantiles=q_levels,
            alpha=q_alpha,
            random_state=42,
        )
    else:
        effective_method = "ConformalNaiveModel"
        base_model = SKLearnModel(
            lags=eff_lags,
            output_chunk_length=1,
            model=Ridge(alpha=alpha),
        )
        base_live = SKLearnModel(
            lags=eff_lags,
            output_chunk_length=1,
            model=Ridge(alpha=alpha),
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        base_model.fit(train_ts)
        base_live.fit(ts_all)

        win_tail = max(eff_lags + 4, 32)
        live_lo80 = np.zeros(req.horizon, dtype="float64")
        live_lo50 = np.zeros(req.horizon, dtype="float64")
        live_hi50 = np.zeros(req.horizon, dtype="float64")
        live_hi80 = np.zeros(req.horizon, dtype="float64")

        # Smooth deterministic point trajectory & RSS spreads on full log-returns (zero Monte Carlo zigzag)
        if base_model_name == "Ridge":
            det_pred = base_live.predict(n=req.horizon, series=ts_all, num_samples=1, show_warnings=False)
            det_r = np.clip(det_pred.values()[:, 0], -0.35, 0.35)
        else:
            # predict_likelihood_parameters=True only supports n <= output_chunk_length; step deterministically
            hist_buf = log_rets.tolist()
            det_r_list: list[float] = []
            sq_lo80 = sq_lo50 = sq_hi50 = sq_hi80 = 0.0
            for idx in range(req.horizon):
                step_ts = TimeSeries.from_values(np.asarray(hist_buf[-win_tail:], dtype="float64"))
                step_pred = base_live.predict(
                    n=1,
                    series=step_ts,
                    num_samples=1,
                    predict_likelihood_parameters=True,
                    show_warnings=False,
                )
                raw_vals = np.asarray(step_pred.values()[0], dtype="float64")
                if raw_vals.size >= 5:
                    q_vals = np.sort(np.clip(raw_vals[:5], -0.35, 0.35))
                    r_hat = float(q_vals[2])
                    sq_lo80 += max(0.0, r_hat - float(q_vals[0])) ** 2
                    sq_lo50 += max(0.0, r_hat - float(q_vals[1])) ** 2
                    sq_hi50 += max(0.0, float(q_vals[3]) - r_hat) ** 2
                    sq_hi80 += max(0.0, float(q_vals[4]) - r_hat) ** 2
                else:
                    r_hat = float(np.clip(raw_vals[0], -0.35, 0.35))
                det_r_list.append(r_hat)
                hist_buf.append(r_hat)
                live_lo80[idx] = math.sqrt(sq_lo80)
                live_lo50[idx] = math.sqrt(sq_lo50)
                live_hi50[idx] = math.sqrt(sq_hi50)
                live_hi80[idx] = math.sqrt(sq_hi80)
            det_r = np.asarray(det_r_list, dtype="float64")
        det_r = np.clip(det_r, -0.35, 0.35)
        det_cum = np.cumsum(det_r)

        if effective_method == "ConformalQRModel":
            conf_model: Any = ConformalQRModel(
                model=base_model,
                quantiles=q_levels,
                symmetric=symmetric,
                cal_length=eff_cal_len,
                cal_stride=1,
                cal_num_samples=cal_num_samples,
                random_state=42,
            )
        else:
            conf_model = ConformalNaiveModel(
                model=base_model,
                quantiles=q_levels,
                symmetric=symmetric,
                cal_length=eff_cal_len,
                cal_stride=1,
                cal_num_samples=cal_num_samples,
                random_state=42,
            )

        # Deterministic step-1 Darts conformal prediction (eliminates unseeded sample_from_quantiles RNG)
        step1_conf_ts = conf_model.predict(
            n=1,
            series=cal_ts,
            num_samples=1,
            predict_likelihood_parameters=True,
            show_warnings=False,
        )
        raw_step1 = np.asarray(step1_conf_ts.values()[0], dtype="float64")
        if raw_step1.size >= 5:
            step1_q = np.sort(np.clip(raw_step1[:5], -0.35, 0.35))
        else:
            fill_v = float(np.clip(raw_step1.flat[0], -0.35, 0.35)) if raw_step1.size > 0 else 0.0
            step1_q = np.full(5, fill_v, dtype="float64")
        d1_lo80 = max(0.0, float(step1_q[2] - step1_q[0]))
        d1_lo50 = max(0.0, float(step1_q[2] - step1_q[1]))
        d1_hi50 = max(0.0, float(step1_q[3] - step1_q[2]))
        d1_hi80 = max(0.0, float(step1_q[4] - step1_q[2]))

        # Strictly out-of-sample multi-step cumulative log-return conformal calibration on t in [train_end, n_r)
        raw_origins = list(range(train_end, n_r))
        if len(raw_origins) > 48:
            sel_idx = np.linspace(0, len(raw_origins) - 1, 48, dtype=int)
            cal_origins = list(dict.fromkeys(raw_origins[int(i)] for i in sel_idx))
        else:
            cal_origins = raw_origins

        n_origins = len(cal_origins)
        cal_cum_pred = np.zeros((n_origins, eff_cal_h), dtype="float64")
        cal_lo80 = np.zeros((n_origins, eff_cal_h), dtype="float64")
        cal_lo50 = np.zeros((n_origins, eff_cal_h), dtype="float64")
        cal_hi50 = np.zeros((n_origins, eff_cal_h), dtype="float64")
        cal_hi80 = np.zeros((n_origins, eff_cal_h), dtype="float64")

        if n_origins > 0:
            if base_model_name == "Ridge":
                origin_series = [
                    TimeSeries.from_values(np.asarray(log_rets[max(0, t - win_tail) : t], dtype="float64"))
                    for t in cal_origins
                ]
                batch_preds = base_model.predict(
                    n=eff_cal_h,
                    series=origin_series,
                    num_samples=1,
                    show_warnings=False,
                )
                pred_list = batch_preds if isinstance(batch_preds, list) else [batch_preds]
                for i, pred_ts in enumerate(pred_list):
                    r_vec = np.clip(pred_ts.values()[:, 0], -0.35, 0.35)
                    cal_cum_pred[i, :] = np.cumsum(r_vec)
            else:
                origin_bufs = [log_rets[max(0, t - win_tail) : t].tolist() for t in cal_origins]
                sq_arr = np.zeros((n_origins, 4), dtype="float64")
                cum_arr = np.zeros(n_origins, dtype="float64")
                for k in range(eff_cal_h):
                    active_indices = [i for i, t in enumerate(cal_origins) if t + k < n_r]
                    if not active_indices:
                        break
                    series_batch = [
                        TimeSeries.from_values(np.asarray(origin_bufs[i][-win_tail:], dtype="float64"))
                        for i in active_indices
                    ]
                    batch_preds = base_model.predict(
                        n=1,
                        series=series_batch,
                        num_samples=1,
                        predict_likelihood_parameters=True,
                        show_warnings=False,
                    )
                    pred_list = batch_preds if isinstance(batch_preds, list) else [batch_preds]
                    for i, pred_ts in zip(active_indices, pred_list):
                        raw_vals = np.asarray(pred_ts.values()[0], dtype="float64")
                        if raw_vals.size >= 5:
                            q_vals = np.sort(np.clip(raw_vals[:5], -0.35, 0.35))
                            r_hat = float(q_vals[2])
                            sq_arr[i, 0] += max(0.0, r_hat - float(q_vals[0])) ** 2
                            sq_arr[i, 1] += max(0.0, r_hat - float(q_vals[1])) ** 2
                            sq_arr[i, 2] += max(0.0, float(q_vals[3]) - r_hat) ** 2
                            sq_arr[i, 3] += max(0.0, float(q_vals[4]) - r_hat) ** 2
                        else:
                            r_hat = float(np.clip(raw_vals[0], -0.35, 0.35))
                        cum_arr[i] += r_hat
                        origin_bufs[i].append(r_hat)
                        cal_cum_pred[i, k] = cum_arr[i]
                        cal_lo80[i, k] = math.sqrt(sq_arr[i, 0])
                        cal_lo50[i, k] = math.sqrt(sq_arr[i, 1])
                        cal_hi50[i, k] = math.sqrt(sq_arr[i, 2])
                        cal_hi80[i, k] = math.sqrt(sq_arr[i, 3])

    adj_lo80 = np.zeros(eff_cal_h, dtype="float64")
    adj_lo50 = np.zeros(eff_cal_h, dtype="float64")
    adj_hi50 = np.zeros(eff_cal_h, dtype="float64")
    adj_hi80 = np.zeros(eff_cal_h, dtype="float64")

    for h_idx in range(eff_cal_h):
        h_step = h_idx + 1
        valid_pairs = [(i, cal_origins[i]) for i in range(n_origins) if cal_origins[i] + h_step <= n_r]
        if not valid_pairs:
            if h_idx > 0:
                grow = math.sqrt(float(h_step) / float(h_idx))
                adj_lo80[h_idx] = adj_lo80[h_idx - 1] * grow
                adj_lo50[h_idx] = adj_lo50[h_idx - 1] * grow
                adj_hi50[h_idx] = adj_hi50[h_idx - 1] * grow
                adj_hi80[h_idx] = adj_hi80[h_idx - 1] * grow
            continue

        v_idx = np.asarray([p[0] for p in valid_pairs], dtype=int)
        y_true = np.asarray([float(np.sum(log_rets[t : t + h_step])) for _, t in valid_pairs], dtype="float64")
        pred_c = cal_cum_pred[v_idx, h_idx]
        q10_p = pred_c - cal_lo80[v_idx, h_idx]
        q25_p = pred_c - cal_lo50[v_idx, h_idx]
        q75_p = pred_c + cal_hi50[v_idx, h_idx]
        q90_p = pred_c + cal_hi80[v_idx, h_idx]
        m = len(v_idx)

        if symmetric:
            lvl80 = min(1.0, math.ceil(0.80 * (m + 1)) / m)
            lvl50 = min(1.0, math.ceil(0.50 * (m + 1)) / m)
            s80 = np.maximum(q10_p - y_true, y_true - q90_p)
            s50 = np.maximum(q25_p - y_true, y_true - q75_p)
            q_s80 = float(np.quantile(s80, lvl80, method="higher"))
            q_s50 = float(np.quantile(s50, lvl50, method="higher"))
            adj_lo80[h_idx] = q_s80
            adj_hi80[h_idx] = q_s80
            adj_lo50[h_idx] = q_s50
            adj_hi50[h_idx] = q_s50
        else:
            lvl_t80 = min(1.0, math.ceil(0.90 * (m + 1)) / m)
            lvl_t50 = min(1.0, math.ceil(0.75 * (m + 1)) / m)
            adj_lo80[h_idx] = float(np.quantile(q10_p - y_true, lvl_t80, method="higher"))
            adj_hi80[h_idx] = float(np.quantile(y_true - q90_p, lvl_t80, method="higher"))
            adj_lo50[h_idx] = float(np.quantile(q25_p - y_true, lvl_t50, method="higher"))
            adj_hi50[h_idx] = float(np.quantile(y_true - q75_p, lvl_t50, method="higher"))

    quantiles: list[QuantileStep] = []
    vol_forecast: list[float] = []
    ref_idx = eff_cal_h - 1
    for h in range(1, req.horizon + 1):
        idx = h - 1
        c_center = float(det_cum[idx])
        if h <= eff_cal_h:
            sp_lo80 = max(0.0, float(live_lo80[idx] + adj_lo80[idx]))
            sp_lo50 = max(0.0, float(live_lo50[idx] + adj_lo50[idx]))
            sp_hi50 = max(0.0, float(live_hi50[idx] + adj_hi50[idx]))
            sp_hi80 = max(0.0, float(live_hi80[idx] + adj_hi80[idx]))
            if h == 1:
                sp_lo80 = 0.5 * d1_lo80 + 0.5 * sp_lo80
                sp_lo50 = 0.5 * d1_lo50 + 0.5 * sp_lo50
                sp_hi50 = 0.5 * d1_hi50 + 0.5 * sp_hi50
                sp_hi80 = 0.5 * d1_hi80 + 0.5 * sp_hi80
        else:
            scale = math.sqrt(float(h) / float(eff_cal_h))
            sp_lo80 = max(0.0, float(live_lo80[idx] + adj_lo80[ref_idx] * scale))
            sp_lo50 = max(0.0, float(live_lo50[idx] + adj_lo50[ref_idx] * scale))
            sp_hi50 = max(0.0, float(live_hi50[idx] + adj_hi50[ref_idx] * scale))
            sp_hi80 = max(0.0, float(live_hi80[idx] + adj_hi80[ref_idx] * scale))

        sp_lo50 = min(sp_lo50, sp_lo80)
        sp_hi50 = min(sp_hi50, sp_hi80)

        cum_qs = [
            float(np.clip(v, -1.5, 1.5))
            for v in (
                c_center - sp_lo80,
                c_center - sp_lo50,
                c_center,
                c_center + sp_hi50,
                c_center + sp_hi80,
            )
        ]
        q_prices = [last_close * float(np.exp(v)) for v in cum_qs]
        pt_price = q_prices[2]
        q_step = _enforce_sorted_quantiles(h, future_ts[idx], pt_price, q_prices)
        quantiles.append(q_step)
        rel_sigma = max(1e-5, (q_step.q90 - q_step.q10) / (2.5631 * max(1e-4, last_close)))
        vol_forecast.append(round(rel_sigma, 6))

    target_device: DeviceLiteral = (
        "remote" if req.execution_mode == "remote" else "cpu"
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return PredictResponse(
        model_id=req.model_id,
        model_version=version,
        adapter_type="probabilistic_dl",
        quantiles=quantiles,
        volatility_forecast=vol_forecast,
        latency_ms=elapsed_ms,
        vram_peak_mb=0.0,
        device=target_device,
        is_mock=False,
    )


async def trainable_live_predictor(req: PredictRequest, runtime_ctx: dict[str, Any]) -> PredictResponse:
    """Unified live UMAC predictor callback for trainable_worker (NeuralForecast & Darts Conformal)."""
    import asyncio

    active_params = dict(runtime_ctx.get("active_params", {}))
    version = str(runtime_ctx.get("active_version", "1.0.0"))
    mid = req.model_id.strip().lower()
    if "darts" in mid or "conformal" in mid:
        return await asyncio.to_thread(run_darts_conformal, req, active_params, version)
    try:
        return await asyncio.to_thread(run_neuralforecast_conformal, req, active_params, version)
    except NeuralForecastCancelledError as exc:
        raise HTTPException(status_code=499, detail=str(exc)) from exc
