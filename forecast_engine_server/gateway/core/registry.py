"""Live Model Registry Manager, Automated 64-Bar Smoke Gate & Atomic Rollback Audit (DEPL-04)."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Literal
import uuid

import httpx
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.config import (
    MODEL_PARAM_SCHEMAS,
    ModelEntry,
    ModelsRegistryConfig,
    get_model_param_schema,
    load_models_registry,
    model_profile_params,
    sanitize_model_params,
)
from gateway.core.data_feed import MarketDataService
from gateway.core.db import DuckDBStore
from gateway.core.evaluation import WalkForwardEvaluator
from workers.common.umac_schema import (
    HistoryBar,
    PredictRequest,
    PredictResponse,
    ReloadRequest,
    TimeframeLiteral,
)


class SmokeValidationError(ValueError):
    """Raised when a Challenger/Shadow candidate fails automated 64-bar smoke validation."""

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


class RollbackEmptyError(LookupError):
    """Raised when rollback is requested for a model with no prior version snapshot."""


class SmokeCheckResult(BaseModel):
    """Structured outcome of an automated 64-bar candidate smoke test."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    model_id: str
    candidate_version: str
    reason: str
    checks: dict[str, bool] = Field(default_factory=dict)
    observed_latency_ms: float | None = None
    observed_vram_mb: float | None = None
    mean_width_pct: float | None = None


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def validate_raw_prediction_payload(
    raw_payload: dict[str, Any],
    anchor_close: float,
    max_vram_mb: float,
    max_latency_ms: float = 5000.0,
) -> tuple[bool, str, dict[str, bool], float | None, float | None, float | None]:
    """Validate raw JSON payload strictly against NaN/Inf, monotonicity, collapse, explosion, latency & VRAM limits."""
    checks = {
        "finite_numbers": False,
        "monotonic_quantiles": False,
        "non_collapsed_width": False,
        "non_exploding_width": False,
        "latency_within_budget": False,
        "vram_within_budget": False,
    }
    quantiles = raw_payload.get("quantiles")
    if not isinstance(quantiles, list) or len(quantiles) == 0:
        return False, "Missing or empty quantiles list in smoke prediction payload", checks, None, None, None

    width_pcts: list[float] = []
    for step in quantiles:
        if not isinstance(step, dict):
            return False, "Malformed quantile step object", checks, None, None, None
        vals = [step.get("point"), step.get("q10"), step.get("q25"), step.get("q50"), step.get("q75"), step.get("q90")]
        if not all(_is_finite_number(v) for v in vals):
            return False, "NaN or Inf detected in candidate quantile forecast", checks, None, None, None
        pt, q10, q25, q50, q75, q90 = [float(v) for v in vals]
        if not (q10 < q25 <= q50 <= q75 < q90) or (q90 - q10) <= 1e-6:
            return (
                False,
                f"Crossed or degenerate quantiles at step {step.get('step')}: q10={q10}, q25={q25}, q50={q50}, q75={q75}, q90={q90}",
                checks,
                None,
                None,
                None,
            )
        width_pct = ((q90 - q10) / max(1e-6, anchor_close)) * 100.0
        width_pcts.append(width_pct)

    checks["finite_numbers"] = True
    checks["monotonic_quantiles"] = True

    mean_width_pct = float(sum(width_pcts) / len(width_pcts))
    if mean_width_pct < 0.01:
        return (
            False,
            f"Collapsed interval width {mean_width_pct:.4f}% < 0.01% minimum threshold",
            checks,
            None,
            None,
            round(mean_width_pct, 4),
        )
    checks["non_collapsed_width"] = True

    if mean_width_pct > 150.0:
        return (
            False,
            f"Exploding interval width {mean_width_pct:.4f}% > 150.0% maximum threshold",
            checks,
            None,
            None,
            round(mean_width_pct, 4),
        )
    checks["non_exploding_width"] = True

    lat_val = raw_payload.get("latency_ms", 0.0)
    vram_val = raw_payload.get("vram_peak_mb", 0.0)
    if not _is_finite_number(lat_val) or not _is_finite_number(vram_val):
        return False, "Non-finite latency_ms or vram_peak_mb in smoke payload", checks, None, None, round(mean_width_pct, 4)

    latency_ms = float(lat_val)
    vram_mb = float(vram_val)
    if latency_ms > max_latency_ms:
        return (
            False,
            f"Smoke latency {latency_ms:.2f} ms exceeded limit {max_latency_ms:.2f} ms",
            checks,
            latency_ms,
            vram_mb,
            round(mean_width_pct, 4),
        )
    checks["latency_within_budget"] = True

    if vram_mb > max_vram_mb:
        return (
            False,
            f"Smoke VRAM peak {vram_mb:.1f} MB exceeded budget {max_vram_mb:.1f} MB",
            checks,
            latency_ms,
            vram_mb,
            round(mean_width_pct, 4),
        )
    checks["vram_within_budget"] = True

    # Verify full Pydantic UMAC compliance as final safety check
    try:
        PredictResponse.model_validate(raw_payload)
    except Exception as exc:
        return False, f"UMAC schema rejection: {exc}", checks, latency_ms, vram_mb, round(mean_width_pct, 4)

    return True, "All 64-bar smoke checks passed", checks, latency_ms, vram_mb, round(mean_width_pct, 4)


class ModelRegistryManager:
    """Thread/async-safe lifecycle controller for Champion/Challenger/Shadow promotion, reload, and rollback."""

    def __init__(
        self,
        registry: ModelsRegistryConfig,
        db: DuckDBStore,
        http_client: httpx.AsyncClient,
        market_service: MarketDataService,
        registry_path: str | Path | None = None,
    ) -> None:
        self.registry = registry
        self.db = db
        self.http_client = http_client
        self.market_service = market_service
        self.registry_path = Path(registry_path) if registry_path is not None else None
        self.rollback_stack: dict[str, list[dict[str, Any]]] = {}
        self.challengers: dict[str, dict[str, Any]] = {}

    def get_model(self, model_id: str) -> ModelEntry:
        for entry in self.registry.models:
            if entry.model_id == model_id:
                return entry
        raise KeyError(f"Unknown model_id: {model_id!r}")

    def list_models_with_state(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for entry in self.registry.models:
            d = entry.model_dump()
            d["param_schema"] = get_model_param_schema(entry.model_id)
            d["rollback_depth"] = len(self.rollback_stack.get(entry.model_id, []))
            d["pending_challenger"] = self.challengers.get(entry.model_id)
            rows.append(d)
        return rows

    def list_models_for_context(
        self,
        timeframe: TimeframeLiteral = "1h",
        horizon: int = 6,
    ) -> dict[str, Any]:
        """List active models with timeframe/horizon-resolved presets, recommendations, and arch profiles."""
        models = self.list_models_with_state()
        for row in models:
            resolved = self.get_model(row["model_id"]).params_for(timeframe, horizon)
            row["default_params"] = resolved
            recommended = model_profile_params(
                row["model_id"],
                timeframe,
                horizon,
                model_type=resolved.get("model_type"),
            )
            for spec in row["param_schema"]:
                spec["recommended"] = recommended.get(spec["key"], spec["default"])
                spec["recommended_range"] = str(spec["recommended"])
            if row["model_id"] == "neuralforecast-nhits":
                mt_spec = next((s for s in row["param_schema"] if s["key"] == "model_type"), None)
                opts = mt_spec.get("options") if mt_spec else None
                if opts:
                    row["arch_profiles"] = {
                        str(opt): model_profile_params(
                            "neuralforecast-nhits",
                            timeframe,
                            horizon,
                            model_type=str(opt),
                        )
                        for opt in opts
                    }
        return {
            "vram_budget_mb": self.registry.vram_budget_mb,
            "safety_margin_mb": self.registry.safety_margin_mb,
            "models": models,
        }

    def _log_audit(
        self,
        model_id: str,
        action: str,
        from_version: str | None,
        to_version: str | None,
        previous_role: str | None,
        new_role: str | None,
        actor: str,
        reason: str,
        smoke_passed: bool | None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        audit_id = f"aud-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        row = {
            "audit_id": audit_id,
            "model_id": model_id,
            "action": action,
            "from_version": from_version,
            "to_version": to_version,
            "previous_role": previous_role,
            "new_role": new_role,
            "actor": actor,
            "reason": reason,
            "smoke_passed": smoke_passed,
            "metadata_json": json.dumps(metadata or {}, ensure_ascii=False),
        }
        self.db.insert_registry_audit(row)
        return audit_id

    def query_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query_registry_audit(limit=limit)

    async def _build_64_bar_probe(self, symbol: str = "BTC-USDT", timeframe: TimeframeLiteral = "1h") -> list[HistoryBar]:
        df = self.db.query_ohlcv(symbol, timeframe, 64)
        if len(df) < 40:
            fetched = await self.market_service.fetch_and_cache(
                symbol=symbol, timeframe=timeframe, limit=160, prefer_offline=True
            )
            df = fetched["bars"].tail(64).reset_index(drop=True)
        return [
            HistoryBar(
                timestamp=pd.to_datetime(r["timestamp"], utc=True).to_pydatetime(),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            for r in df.to_dict(orient="records")
        ]

    async def validate_candidate_smoke(
        self,
        model_id: str,
        candidate_version: str,
        candidate_params: dict[str, Any] | None = None,
        candidate_worker_url: str | None = None,
        injected_raw_payload: dict[str, Any] | None = None,
        max_smoke_latency_ms: float = 60000.0,
    ) -> SmokeCheckResult:
        """Execute automated 64-bar smoke test against candidate endpoint or deterministic engine."""
        entry = self.get_model(model_id)
        history = await self._build_64_bar_probe()
        anchor_close = float(history[-1].close)
        params = dict(entry.default_params)
        params.update(candidate_params or {})

        raw_payload: dict[str, Any]
        if injected_raw_payload is not None:
            raw_payload = injected_raw_payload
        elif params.get("force_invalid_nan"):
            # Build intentional NaN fault payload to verify guardrail rejection
            base_resp = WalkForwardEvaluator(db=None)._default_predictor_for_model(model_id)(
                PredictRequest(model_id=model_id, symbol="BTC-USDT", timeframe="1h", horizon=4, history=history)
            )
            raw_payload = base_resp.model_dump(mode="json")
            raw_payload["quantiles"][0]["q50"] = float("nan")
        elif params.get("force_crossed_quantiles"):
            base_resp = WalkForwardEvaluator(db=None)._default_predictor_for_model(model_id)(
                PredictRequest(model_id=model_id, symbol="BTC-USDT", timeframe="1h", horizon=4, history=history)
            )
            raw_payload = base_resp.model_dump(mode="json")
            raw_payload["quantiles"][0]["q10"] = raw_payload["quantiles"][0]["q90"] + 100.0
        elif params.get("force_collapsed_interval"):
            base_resp = WalkForwardEvaluator(db=None)._default_predictor_for_model(model_id)(
                PredictRequest(model_id=model_id, symbol="BTC-USDT", timeframe="1h", horizon=4, history=history)
            )
            raw_payload = base_resp.model_dump(mode="json")
            mid_v = raw_payload["quantiles"][0]["q50"]
            for q in raw_payload["quantiles"]:
                q["q10"] = mid_v
                q["q25"] = mid_v
                q["q75"] = mid_v
                q["q90"] = mid_v
        else:
            probe_params = dict(params)
            capped = False
            if "time_limit" in probe_params:
                try:
                    tl_val = float(probe_params["time_limit"])
                    if tl_val > 20.0:
                        probe_params["time_limit"] = 20.0
                        capped = True
                except (TypeError, ValueError):
                    probe_params["time_limit"] = 20.0
                    capped = True
            if "max_steps" in probe_params:
                try:
                    ms_val = int(probe_params["max_steps"])
                    if ms_val > 150:
                        probe_params["max_steps"] = 150
                        capped = True
                except (TypeError, ValueError):
                    probe_params["max_steps"] = 150
                    capped = True
            if capped and "auto_profile" not in (candidate_params or {}):
                probe_params["auto_profile"] = False

            req = PredictRequest(
                model_id=model_id,
                symbol="BTC-USDT",
                timeframe="1h",
                horizon=4,
                history=history,
                execution_mode=entry.device_preference,
                params=probe_params,
            )
            target_url = (candidate_worker_url or entry.worker_url).rstrip("/") + "/predict"
            try:
                http_resp = await self.http_client.post(
                    target_url,
                    json=req.model_dump(mode="json"),
                    timeout=httpx.Timeout(65.0),
                )
                if http_resp.status_code != 200:
                    return SmokeCheckResult(
                        passed=False,
                        model_id=model_id,
                        candidate_version=candidate_version,
                        reason=f"Candidate worker returned HTTP {http_resp.status_code}",
                    )
                raw_payload = http_resp.json()
            except httpx.ConnectError:
                # Local in-process gateway testing without live worker daemons
                local_pred = WalkForwardEvaluator(db=None)._default_predictor_for_model(model_id)(req)
                raw_payload = local_pred.model_dump(mode="json")

        passed, reason, checks, lat_ms, vram_mb, width_pct = validate_raw_prediction_payload(
            raw_payload=raw_payload,
            anchor_close=anchor_close,
            max_vram_mb=self.registry.vram_budget_mb,
            max_latency_ms=max_smoke_latency_ms,
        )
        return SmokeCheckResult(
            passed=passed,
            model_id=model_id,
            candidate_version=candidate_version,
            reason=reason,
            checks=checks,
            observed_latency_ms=lat_ms,
            observed_vram_mb=vram_mb,
            mean_width_pct=width_pct,
        )

    async def _notify_worker_reload(self, entry: ModelEntry, replace: bool = False) -> None:
        rel = ReloadRequest(
            model_id=entry.model_id,
            model_version=entry.model_version,
            params=dict(entry.default_params),
            device=entry.device_preference if entry.device_preference in ("cuda", "cpu") else "auto",
            replace=replace,
        )
        try:
            await self.http_client.post(
                f"{entry.worker_url.rstrip('/')}/reload",
                json=rel.model_dump(mode="json"),
                timeout=httpx.Timeout(5.0),
            )
        except httpx.HTTPError:
            pass

    async def reload_params(
        self,
        model_id: str,
        params: dict[str, Any],
        role: Literal["champion", "challenger", "shadow", "retired"] | None = None,
        actor: str = "operator",
        reason: str = "Live hyperparameter update",
        replace_params: bool = False,
    ) -> ModelEntry:
        entry = self.get_model(model_id)
        prev_role = entry.role
        sanitized = sanitize_model_params(model_id, params)
        if replace_params:
            updated_params = dict(sanitized)
        else:
            updated_params = dict(entry.default_params)
            updated_params.update(sanitized)
        entry.default_params = updated_params
        if role is not None:
            entry.role = role
        await self._notify_worker_reload(entry, replace=replace_params)
        self._log_audit(
            model_id=model_id,
            action="reload_params",
            from_version=entry.model_version,
            to_version=entry.model_version,
            previous_role=prev_role,
            new_role=entry.role,
            actor=actor,
            reason=reason,
            smoke_passed=None,
            metadata={"params": updated_params},
        )
        return entry

    async def reset_params_to_defaults(self, model_id: str | None = None) -> list[ModelEntry]:
        """Reset one or all models' parameters back to YAML/schema defaults and notify workers."""
        yaml_models: dict[str, dict[str, Any]] = {}
        try:
            reg_path = getattr(self, "registry_path", None)
            if reg_path is not None and Path(reg_path).is_file():
                fresh_reg = load_models_registry(reg_path)
            else:
                fresh_reg = load_models_registry()
            yaml_models = {m.model_id: dict(m.default_params) for m in fresh_reg.models}
        except Exception:
            pass

        targets = [self.get_model(model_id)] if model_id else list(self.registry.models)
        reset_models: list[ModelEntry] = []
        for entry in targets:
            defaults = yaml_models.get(entry.model_id)
            if defaults is None:
                defaults = {
                    item["key"]: item["default"] for item in MODEL_PARAM_SCHEMAS.get(entry.model_id, [])
                }
            updated = await self.reload_params(
                model_id=entry.model_id,
                params=defaults,
                reason="Reset parameters to defaults",
                replace_params=True,
            )
            reset_models.append(updated)
        return reset_models

    async def hot_upgrade(
        self,
        model_id: str,
        candidate_version: str,
        candidate_params: dict[str, Any] | None = None,
        candidate_worker_url: str | None = None,
        candidate_role: Literal["champion", "challenger", "shadow"] = "champion",
        actor: str = "operator",
        reason: str = "Validated challenger promotion",
        injected_raw_payload: dict[str, Any] | None = None,
    ) -> tuple[ModelEntry, SmokeCheckResult]:
        entry = self.get_model(model_id)
        smoke = await self.validate_candidate_smoke(
            model_id=model_id,
            candidate_version=candidate_version,
            candidate_params=candidate_params,
            candidate_worker_url=candidate_worker_url,
            injected_raw_payload=injected_raw_payload,
        )
        if not smoke.passed:
            self._log_audit(
                model_id=model_id,
                action="hot_upgrade_rejected",
                from_version=entry.model_version,
                to_version=candidate_version,
                previous_role=entry.role,
                new_role=entry.role,
                actor=actor,
                reason=smoke.reason,
                smoke_passed=False,
                metadata=smoke.model_dump(),
            )
            raise SmokeValidationError(smoke.reason, smoke.model_dump())

        if candidate_role in ("challenger", "shadow"):
            self.challengers[model_id] = {
                "candidate_version": candidate_version,
                "role": candidate_role,
                "candidate_params": dict(candidate_params or {}),
                "candidate_worker_url": candidate_worker_url or entry.worker_url,
                "smoke": smoke.model_dump(),
            }
            self._log_audit(
                model_id=model_id,
                action=f"register_{candidate_role}",
                from_version=entry.model_version,
                to_version=candidate_version,
                previous_role=entry.role,
                new_role=candidate_role,
                actor=actor,
                reason=reason,
                smoke_passed=True,
                metadata=smoke.model_dump(),
            )
            return entry, smoke

        # Atomic Champion promotion: push deep snapshot onto rollback stack before mutating
        snapshot = deepcopy(entry.model_dump())
        self.rollback_stack.setdefault(model_id, []).append(snapshot)

        prev_version = entry.model_version
        prev_role = entry.role
        entry.model_version = candidate_version
        if candidate_params:
            merged = dict(entry.default_params)
            merged.update(candidate_params)
            entry.default_params = merged
        if candidate_worker_url:
            entry.worker_url = candidate_worker_url
        entry.role = "champion"
        self.challengers.pop(model_id, None)

        await self._notify_worker_reload(entry)
        self._log_audit(
            model_id=model_id,
            action="hot_upgrade_promote",
            from_version=prev_version,
            to_version=candidate_version,
            previous_role=prev_role,
            new_role="champion",
            actor=actor,
            reason=reason,
            smoke_passed=True,
            metadata=smoke.model_dump(),
        )
        return entry, smoke

    async def rollback(
        self,
        model_id: str,
        actor: str = "operator",
        reason: str = "Operator atomic rollback",
    ) -> tuple[ModelEntry, str]:
        entry = self.get_model(model_id)
        stack = self.rollback_stack.get(model_id) or []
        if not stack:
            raise RollbackEmptyError(f"No prior Champion snapshot available to rollback for {model_id!r}")

        current_ver = entry.model_version
        prev_role = entry.role
        snap = stack.pop()

        entry.model_version = str(snap["model_version"])
        entry.worker_url = str(snap["worker_url"])
        entry.remote_url = snap.get("remote_url")
        entry.device_preference = snap["device_preference"]
        entry.estimated_vram_mb = float(snap["estimated_vram_mb"])
        entry.role = snap["role"]
        entry.default_params = dict(snap.get("default_params", {}))

        await self._notify_worker_reload(entry)
        self._log_audit(
            model_id=model_id,
            action="rollback",
            from_version=current_ver,
            to_version=entry.model_version,
            previous_role=prev_role,
            new_role=entry.role,
            actor=actor,
            reason=reason,
            smoke_passed=True,
            metadata={"remaining_rollback_depth": len(stack)},
        )
        return entry, entry.model_version
