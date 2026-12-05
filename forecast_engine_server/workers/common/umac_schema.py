"""Unified Model Adapter Contract (UMAC) Pydantic v2 schemas (D-03, DEPL-01, DEPL-02)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from typing_extensions import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
PositiveFiniteFloat = Annotated[float, Field(gt=0.0, allow_inf_nan=False)]
NonNegativeFiniteFloat = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]

TimeframeLiteral = Literal["1m", "5m", "15m", "1h", "4h", "1d"]
AdapterTypeLiteral = Literal["kline_foundation", "probabilistic_dl", "econometric", "tabular_ml"]
DeviceLiteral = Literal["cuda", "cpu", "remote"]
ExecutionModeLiteral = Literal["auto", "cuda", "cpu", "remote"]
WorkerModeLiteral = Literal["mock", "live"]
ApiVersionLiteral = Literal["v1", "v1mock"]


class UmacBaseModel(BaseModel):
    """Strict UMAC base schema forbidding NaN/Inf floats and undeclared extra keys."""

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")


class HistoryBar(UmacBaseModel):
    """Single historical OHLCV bar passed in PredictRequest."""

    timestamp: datetime
    open: PositiveFiniteFloat
    high: PositiveFiniteFloat
    low: PositiveFiniteFloat
    close: PositiveFiniteFloat
    volume: NonNegativeFiniteFloat

    @model_validator(mode="after")
    def verify_ohlc_geometry(self) -> Self:
        if self.high < self.low:
            raise ValueError(f"Invalid OHLC geometry: high ({self.high}) < low ({self.low})")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError(
                f"Invalid OHLC envelope: high={self.high}, low={self.low}, open={self.open}, close={self.close}"
            )
        return self


class PredictRequest(UmacBaseModel):
    """Standard UMAC inference request payload sent from Gateway to isolated model workers."""

    model_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    timeframe: TimeframeLiteral
    horizon: int = Field(ge=1, le=256)
    history: list[HistoryBar] = Field(min_length=1)
    covariates: dict[str, list[FiniteFloat]] | None = None
    future_covariates: dict[str, list[FiniteFloat]] | None = None
    execution_mode: ExecutionModeLiteral = "auto"
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def verify_monotonic_history(self) -> Self:
        for idx in range(1, len(self.history)):
            prev_ts = self.history[idx - 1].timestamp
            curr_ts = self.history[idx].timestamp
            if curr_ts <= prev_ts:
                raise ValueError(
                    f"History timestamps must be strictly increasing at index {idx}: {prev_ts} -> {curr_ts}"
                )
        return self


class QuantileStep(UmacBaseModel):
    """Single forecast horizon step with monotonic quantile interval bounds."""

    step: int = Field(ge=1)
    timestamp: datetime
    point: FiniteFloat
    q10: FiniteFloat
    q25: FiniteFloat
    q50: FiniteFloat
    q75: FiniteFloat
    q90: FiniteFloat

    @model_validator(mode="after")
    def verify_monotonic_quantiles(self) -> Self:
        if not (self.q10 <= self.q25 <= self.q50 <= self.q75 <= self.q90):
            raise ValueError(
                f"Quantile crossing detected at step {self.step}: "
                f"q10={self.q10}, q25={self.q25}, q50={self.q50}, q75={self.q75}, q90={self.q90}"
            )
        return self


class PredictResponse(UmacBaseModel):
    """Standard UMAC inference response payload returned by every model worker."""

    model_id: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    adapter_type: AdapterTypeLiteral
    quantiles: list[QuantileStep] = Field(min_length=1)
    sample_paths: list[list[FiniteFloat]] | None = None
    volatility_forecast: list[FiniteFloat] | None = None
    latency_ms: float = Field(ge=0.0, allow_inf_nan=False)
    vram_peak_mb: float = Field(ge=0.0, allow_inf_nan=False)
    device: DeviceLiteral
    is_mock: bool = False
    api_version: ApiVersionLiteral = "v1"


class HealthResponse(UmacBaseModel):
    """Worker health and resident VRAM status payload returned by GET /health."""

    status: Literal["ok", "degraded"]
    worker_group: str = Field(min_length=1)
    mode: WorkerModeLiteral
    device_available: Literal["cuda", "cpu"]
    vram_allocated_mb: float = Field(ge=0.0, allow_inf_nan=False)
    loaded_models: list[str] = Field(default_factory=list)
    version: str = Field(min_length=1)
    api_version: ApiVersionLiteral = "v1"


class UnloadRequest(UmacBaseModel):
    """Request payload for POST /unload to evict a specific model or all models in a worker."""

    model_id: str | None = None


class UnloadResponse(UmacBaseModel):
    """Response payload for POST /unload reporting freed and remaining VRAM."""

    status: Literal["unloaded", "noop"]
    unloaded_models: list[str] = Field(default_factory=list)
    freed_vram_mb: float = Field(ge=0.0, allow_inf_nan=False)
    remaining_vram_mb: float = Field(ge=0.0, allow_inf_nan=False)


class ReloadRequest(UmacBaseModel):
    """Request payload for POST /reload to hot-swap model version or parameters."""

    model_id: str = Field(min_length=1)
    model_version: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    device: Literal["auto", "cuda", "cpu"] = "auto"
    replace: bool = False


class ReloadResponse(UmacBaseModel):
    """Response payload for POST /reload."""

    status: Literal["reloaded", "rejected"]
    model_id: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    vram_allocated_mb: float = Field(ge=0.0, allow_inf_nan=False)
    message: str = ""
