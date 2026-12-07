"""In-process infrastructure adapter isolating all direct `workers.*` engine imports from Gateway API routers."""

from __future__ import annotations

from typing import Any, Callable

from gateway.core.config import ModelEntry
from workers.common.umac_schema import HistoryBar, PredictRequest, PredictResponse, TimeframeLiteral


def run_arch_volatility_forecast(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    """Lazy wrapper delegating to workers.stat_worker.engine.run_arch_volatility_forecast."""
    from workers.stat_worker import engine as stat_engine

    return stat_engine.run_arch_volatility_forecast(req, runtime_params=runtime_params, version=version)


def run_statsforecast_baseline(
    req: PredictRequest,
    runtime_params: dict[str, Any] | None = None,
    version: str = "1.0.0",
) -> PredictResponse:
    """Lazy wrapper delegating to workers.stat_worker.engine.run_statsforecast_baseline."""
    from workers.stat_worker import engine as stat_engine

    return stat_engine.run_statsforecast_baseline(req, runtime_params=runtime_params, version=version)


def build_offline_mock_prediction(model: ModelEntry, req: PredictRequest) -> PredictResponse:
    """Build deterministic mock UMAC prediction when standalone worker daemons are unavailable."""
    from workers.common.base_worker import _api_version, _generate_mock_quantiles

    qs = _generate_mock_quantiles(req)
    return PredictResponse(
        model_id=model.model_id,
        model_version=model.model_version,
        adapter_type=model.adapter_type,
        quantiles=qs,
        sample_paths=[[q.q25 for q in qs], [q.q50 for q in qs], [q.q75 for q in qs]]
        if model.adapter_type == "kline_foundation"
        else None,
        volatility_forecast=[round((q.q90 - q.q10) / max(1.0, q.q50), 6) for q in qs],
        latency_ms=0.1,
        vram_peak_mb=0.0,
        device="cpu",
        is_mock=True,
        api_version=_api_version("mock"),
    )


def resolve_default_predictor(
    model_id: str,
    entry: ModelEntry | None = None,
) -> Callable[[PredictRequest], PredictResponse]:
    """Resolve an in-process predictor callable for walk-forward evaluation or offline daemon fallback."""
    reg_params = dict(entry.default_params) if entry is not None else {}
    reg_ver = entry.model_version if entry is not None else "1.0.0"
    mid = model_id.strip().lower()

    if "naive" in mid:
        def _run_naive(req: PredictRequest) -> PredictResponse:
            from workers.stat_worker import engine as stat_engine

            return stat_engine.run_naive_random_walk_baseline(req, version=reg_ver)

        return _run_naive
    if "statsforecast" in mid or "ets" in mid or "arima" in mid or "theta" in mid:
        return lambda req: run_statsforecast_baseline(req, runtime_params=reg_params, version=reg_ver)
    if "arch" in mid or "garch" in mid:
        return lambda req: run_arch_volatility_forecast(req, runtime_params=reg_params, version=reg_ver)

    fn: Callable[[PredictRequest], PredictResponse] | None = None
    if "kronos" in mid:
        def _run_kronos(req: PredictRequest) -> PredictResponse:
            from workers.kronos_worker import engine as kronos_engine

            return kronos_engine.run_kronos_forecast(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_kronos
    elif mid == "kit" or mid.startswith("kit-"):
        def _run_kit(req: PredictRequest) -> PredictResponse:
            from workers.kit_worker import engine as kit_engine

            return kit_engine.run_kit_forecast(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_kit
    elif "fincast" in mid:
        def _run_fincast(req: PredictRequest) -> PredictResponse:
            from workers.fincast_worker import engine as fincast_engine

            return fincast_engine.run_fincast_forecast(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_fincast
    elif "timesfm" in mid:
        def _run_timesfm(req: PredictRequest) -> PredictResponse:
            from workers.foundation_worker import engine as foundation_engine

            return foundation_engine.run_timesfm_forecast(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_timesfm
    elif "chronos" in mid:
        def _run_chronos(req: PredictRequest) -> PredictResponse:
            from workers.foundation_worker import engine as foundation_engine

            return foundation_engine.run_chronos2_forecast(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_chronos
    elif "neuralforecast" in mid or "nhits" in mid:
        def _run_nf(req: PredictRequest) -> PredictResponse:
            from workers.trainable_worker import engine as trainable_engine

            return trainable_engine.run_neuralforecast_conformal(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_nf
    elif "darts" in mid or "conformal" in mid:
        def _run_darts(req: PredictRequest) -> PredictResponse:
            from workers.trainable_worker import engine as trainable_engine

            return trainable_engine.run_darts_conformal(req, runtime_params=reg_params, version=reg_ver)

        fn = _run_darts
    elif "autogluon" in mid:
        def _run_ag(req: PredictRequest) -> PredictResponse:
            from workers.autogluon_worker import engine as ag_engine

            return ag_engine.run_autogluon_tabular_forecast(
                req,
                runtime_params=reg_params,
                version=reg_ver,
            )

        fn = _run_ag

    if fn is not None:
        def _dl_or_offline_mock(req: PredictRequest) -> PredictResponse:
            try:
                return fn(req)
            except (ModuleNotFoundError, ImportError, RuntimeError):
                from workers.common.base_worker import _api_version, _generate_mock_quantiles

                qs = _generate_mock_quantiles(req)
                return PredictResponse(
                    model_id=req.model_id,
                    model_version=reg_ver,
                    adapter_type=entry.adapter_type if entry else "probabilistic_dl",
                    quantiles=qs,
                    volatility_forecast=[round((q.q90 - q.q10) / max(1.0, q.q50), 6) for q in qs],
                    latency_ms=0.1,
                    vram_peak_mb=0.0,
                    device="cpu",
                    is_mock=True,
                    api_version=_api_version("mock"),
                )

        return _dl_or_offline_mock

    def _calibrated_model_fallback(req: PredictRequest) -> PredictResponse:
        base = run_statsforecast_baseline(req, runtime_params={"family": "AutoTheta"})
        return base.model_copy(update={"model_id": req.model_id})

    return _calibrated_model_fallback


def run_local_inprocess_engine(
    model: ModelEntry,
    symbol: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    history: list[HistoryBar],
    covariates: dict[str, list[float]] | None = None,
) -> PredictResponse:
    """In-process fallback when standalone worker ports (8001-8006) are offline."""
    req = PredictRequest(
        model_id=model.model_id,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        history=history,
        covariates=covariates,
        execution_mode="cpu",
        params=model.params_for(timeframe, horizon),
    )
    mid = model.model_id.strip().lower()
    if "arch" in mid or "garch" in mid:
        return run_arch_volatility_forecast(req, runtime_params=model.default_params, version=model.model_version)
    if "statsforecast" in mid or "ets" in mid or "arima" in mid or "theta" in mid:
        return run_statsforecast_baseline(req, runtime_params=model.default_params, version=model.model_version)
    try:
        if "kronos" in mid:
            from workers.kronos_worker import engine as kronos_engine

            return kronos_engine.run_kronos_forecast(req, runtime_params=model.default_params, version=model.model_version)
        if mid == "kit" or mid.startswith("kit-"):
            from workers.kit_worker import engine as kit_engine

            return kit_engine.run_kit_forecast(req, runtime_params=model.default_params, version=model.model_version)
        if "fincast" in mid:
            from workers.fincast_worker import engine as fincast_engine

            return fincast_engine.run_fincast_forecast(req, runtime_params=model.default_params, version=model.model_version)
        if "timesfm" in mid:
            from workers.foundation_worker import engine as foundation_engine

            return foundation_engine.run_timesfm_forecast(req, runtime_params=model.default_params, version=model.model_version)
        if "chronos" in mid:
            from workers.foundation_worker import engine as foundation_engine

            return foundation_engine.run_chronos2_forecast(req, runtime_params=model.default_params, version=model.model_version)
        if "neuralforecast" in mid or "nhits" in mid:
            from workers.trainable_worker import engine as trainable_engine

            return trainable_engine.run_neuralforecast_conformal(
                req, runtime_params=model.default_params, version=model.model_version
            )
        if "darts" in mid or "conformal" in mid:
            from workers.trainable_worker import engine as trainable_engine

            return trainable_engine.run_darts_conformal(
                req, runtime_params=model.default_params, version=model.model_version
            )
        if "autogluon" in mid:
            from workers.autogluon_worker import engine as ag_engine

            return ag_engine.run_autogluon_tabular_forecast(
                req,
                runtime_params=model.default_params,
                version=model.model_version,
            )
    except (ModuleNotFoundError, ImportError, RuntimeError):
        return build_offline_mock_prediction(model, req)
    from workers.stat_worker import engine as stat_engine

    return stat_engine.run_naive_random_walk_baseline(req, version=model.model_version)


__all__ = [
    "build_offline_mock_prediction",
    "resolve_default_predictor",
    "run_arch_volatility_forecast",
    "run_local_inprocess_engine",
    "run_statsforecast_baseline",
]
