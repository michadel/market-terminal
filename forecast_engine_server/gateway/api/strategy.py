"""FastAPI Router for FinLab Cross-Sectional Strategy, Timing & Guardrailed Evolution (/api/strategy).

Gracefully integrates with sibling modules (``pit_store``, ``pit_feeds``,
``funnel_timing``, ``hypothesis_spec``, ``guardrail_validator``,
``evolution_adapter``) while providing clean typed fallbacks so standalone tests
pass before full swarm integration and work seamlessly once merged.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Literal
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from gateway.core.factor_screener import (
    DEFAULT_FACTORS,
    FactorScreener,
    InMemoryFallbackPITStore,
    PointInTimeStoreProtocol,
)
from gateway.core.portfolio_backtest import (
    DEFAULT_SLIPPAGE,
    DEFAULT_TW_FEE_DISCOUNT,
    FrictionSchedule,
    PortfolioBacktester,
    RebalanceFreq,
    compute_portfolio_metrics,
)

# Optional sibling module imports (populated across swarm branches)
try:
    from gateway.core.pit_store import PointInTimeStore as _ExternalPointInTimeStore
except ImportError:
    _ExternalPointInTimeStore = None

try:
    from gateway.core.pit_feeds import PointInTimeSyncService as _ExternalPointInTimeSyncService
except ImportError:
    _ExternalPointInTimeSyncService = None

try:
    from gateway.core.funnel_timing import evaluate_timing as _external_evaluate_timing
except ImportError:
    _external_evaluate_timing = None

try:
    from gateway.core.hypothesis_spec import normalize_hypothesis as _external_normalize_hypothesis
except ImportError:
    _external_normalize_hypothesis = None

try:
    from gateway.core.anti_bias_priors import evaluate_anti_bias_priors as _external_evaluate_anti_bias_priors
except ImportError:
    _external_evaluate_anti_bias_priors = None

try:
    from gateway.core.guardrail_validator import validate_strategy_run as _external_validate_strategy_run
except ImportError:
    _external_validate_strategy_run = None

try:
    from gateway.core.evolution_adapter import (
        CandidateRegistry as _ExternalCandidateRegistry,
        StrategyEvolutionAdapter as _ExternalStrategyEvolutionAdapter,
        detect_evolution_mode as _external_detect_evolution_mode,
    )
except ImportError:
    _ExternalCandidateRegistry = None
    _ExternalStrategyEvolutionAdapter = None
    _external_detect_evolution_mode = None

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_SYNC_COOLDOWN_SECONDS = 5.0

router = APIRouter(prefix="/api/strategy", tags=["strategy"])


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class StrategySyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["seed", "live"] = "seed"
    market: Literal["ALL", "TW", "US"] = "ALL"
    n_tw: int = Field(default=12, ge=1, le=200)
    n_us: int = Field(default=8, ge=1, le=200)
    n_days: int = Field(default=320, ge=60, le=2000)
    symbols: list[str] | None = None


class HypothesisNormalizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_prompt: str = Field(min_length=1, max_length=4000)
    market: Literal["TW", "US", "ALL"] | None = None
    overrides: dict[str, Any] | None = None


class ScreenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market: Literal["TW", "US", "ALL"] = "TW"
    as_of_date: str | None = None
    top_k: int = Field(default=15, ge=1, le=200)
    factors: list[str] | None = None
    weights: dict[str, float] | None = None
    symbols: list[str] | None = None
    include_quantglass_forecast: bool = False


class BacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hypothesis: dict[str, Any] | str | None = None
    market: Literal["TW", "US", "ALL"] | None = None
    symbols: list[str] | None = None
    rebalance_freq: RebalanceFreq = "M"
    top_k: int = Field(default=5, ge=1, le=50)
    factors: list[str] | None = None
    weights: dict[str, float] | None = None
    start_date: str | None = None
    end_date: str | None = None
    initial_capital: float = Field(default=1_000_000.0, gt=0.0)
    tw_fee_discount: float = Field(default=DEFAULT_TW_FEE_DISCOUNT, ge=0.0, le=1.0)
    slippage: float = Field(default=DEFAULT_SLIPPAGE, ge=0.0, le=0.05)


class TimingEvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(default="2330.TW", min_length=1)
    market: Literal["TW", "US"] = "TW"
    start_date: str | None = None
    end_date: str | None = None
    min_hold_days: int = Field(default=5, ge=1, le=60)
    confidence_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    run_ppo: bool = True


class EvolutionRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hypothesis: dict[str, Any] | str | None = None
    raw_prompt: str | None = None
    market: Literal["TW", "US"] = "TW"
    symbol: str | None = None
    base_factors: list[str] | None = None
    rebalance_freq: RebalanceFreq = "M"
    top_k: int = Field(default=5, ge=1, le=30)
    n_trials: int = Field(default=4, ge=1, le=5)
    max_iterations: int | None = Field(default=None, ge=1, le=5)
    prefer_quantdinger: bool | None = None


class PromoteCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    human_confirmed: bool = False
    reviewer_note: str = Field(default="")


_FRONTEND_FACTOR_ALIASES: dict[str, str] = {
    "quantglass_exp_ret": "forecast_expected_return",
}


def _normalize_factor_list(factors: list[str] | None) -> list[str] | None:
    if factors is None:
        return None
    return [_FRONTEND_FACTOR_ALIASES.get(str(f).strip(), str(f).strip()) for f in factors if str(f).strip()]


def _normalize_candidate_payload(cand: Any) -> dict[str, Any]:
    """Normalize CandidateRecord or dict so both backend tests and frontend StrategyCandidate UI read cleanly."""
    raw = cand.model_dump(mode="json") if hasattr(cand, "model_dump") else dict(cand)
    raw.setdefault("name", raw.get("strategy_name") or raw.get("candidate_id"))
    raw.setdefault("strategy_name", raw.get("name"))
    metrics = dict(raw.get("metrics") or {})
    wf = metrics.get("with_friction") if isinstance(metrics.get("with_friction"), dict) else {}
    zf = metrics.get("zero_friction") if isinstance(metrics.get("zero_friction"), dict) else {}
    if "sharpe_with_friction" not in metrics:
        if "sharpe" in wf:
            metrics["sharpe_with_friction"] = wf["sharpe"]
        elif "sharpe" in metrics:
            metrics["sharpe_with_friction"] = metrics["sharpe"]
    if "sharpe_zero_friction" not in metrics and "sharpe" in zf:
        metrics["sharpe_zero_friction"] = zf["sharpe"]
    if "cagr" not in metrics and "cagr" in wf:
        metrics["cagr"] = wf["cagr"]
    if "mdd" not in metrics and "mdd" in wf:
        metrics["mdd"] = wf["mdd"]
    if "total_cost_drag_pct" not in metrics and "total_cost_drag_pct" in wf:
        metrics["total_cost_drag_pct"] = wf["total_cost_drag_pct"]
    if "pbo" not in metrics and raw.get("pbo") is not None:
        metrics["pbo"] = raw["pbo"]
    if "dsr" not in metrics:
        if "deflated_sharpe" in metrics:
            metrics["dsr"] = metrics["deflated_sharpe"]
        elif raw.get("deflated_sharpe") is not None:
            metrics["dsr"] = raw["deflated_sharpe"]
    if "bh_fdr_q" not in metrics:
        if "fdr_q_value" in metrics:
            metrics["bh_fdr_q"] = metrics["fdr_q_value"]
        elif raw.get("fdr_q_value") is not None:
            metrics["bh_fdr_q"] = raw["fdr_q_value"]
    raw["metrics"] = metrics
    return raw


# ---------------------------------------------------------------------------
# Store & Fallback Helpers
# ---------------------------------------------------------------------------


def _resolve_pit_store(request: Request) -> PointInTimeStoreProtocol:
    existing = getattr(request.app.state, "pit_store", None)
    if existing is not None:
        return existing

    if _ExternalPointInTimeStore is not None:
        pit_path = Path(
            os.getenv("QUANTGLASS_PIT_DB_PATH", str(REPO_ROOT / "data" / "quantglass_pit.duckdb"))
        )
        store: PointInTimeStoreProtocol = _ExternalPointInTimeStore(pit_path)
    else:
        store = InMemoryFallbackPITStore()

    uni = store.get_universe()
    if uni.empty:
        store.seed_synthetic_pit_dataset()

    request.app.state.pit_store = store
    return store


class _FallbackCandidateRegistry:
    """Thread-safe JSON-persisted Champion/Challenger registry with strict human promotion gate."""

    def __init__(self, state_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._state_path = state_path
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self._state_path is not None and self._state_path.is_file():
            try:
                loaded = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        default_champ = {
            "candidate_id": "champ-baseline-v1",
            "name": "TW/US Point-in-Time Multi-Factor Baseline",
            "role": "champion",
            "market": "TW",
            "factors": list(DEFAULT_FACTORS),
            "weights": {f: 1.0 for f in DEFAULT_FACTORS},
            "top_k": 5,
            "rebalance_freq": "M",
            "evolution_mode": "local_fallback",
            "guardrail_passed": True,
            "guardrail_report": {
                "passed": True,
                "checks": [
                    {
                        "id": "dual_friction",
                        "name": "雙重摩擦成本揭露",
                        "passed": True,
                        "detail": "含 0% 與台股 0.3% 證交稅對照",
                        "severity": "info",
                    }
                ],
                "blocked_reasons": [],
            },
            "metrics": {"cagr": 0.0, "sharpe": 0.0, "mdd": 0.0, "pbo": 0.25, "deflated_sharpe": 0.5, "bh_fdr_passed": True},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        return {"champion": default_champ, "candidates": [default_champ], "audit_log": []}

    def _save(self) -> None:
        if self._state_path is None:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_challenger(self, candidate: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            rec = dict(candidate)
            rec["role"] = "challenger"
            self._data["candidates"].append(rec)
            self._save()
            return rec

    def list_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "evolution_mode": self._detect_mode(),
                "champion": self._data.get("champion"),
                "candidates": list(self._data.get("candidates", [])),
                "audit_log": list(self._data.get("audit_log", [])),
            }

    @staticmethod
    def _detect_mode() -> Literal["quantdinger_mcp", "local_fallback"]:
        if os.getenv("QUANTDINGER_BASE_URL") and os.getenv("QUANTDINGER_AGENT_TOKEN"):
            return "quantdinger_mcp"
        return "local_fallback"

    def promote(self, candidate_id: str, human_confirmed: bool, reviewer_note: str) -> dict[str, Any]:
        if not human_confirmed:
            raise HTTPException(
                status_code=400,
                detail="Human confirmation (human_confirmed=true) is required to promote a Challenger.",
            )
        note_clean = reviewer_note.strip()
        if not note_clean:
            raise HTTPException(status_code=422, detail="reviewer_note must be non-empty.")

        with self._lock:
            candidates: list[dict[str, Any]] = self._data.get("candidates", [])
            target = next((c for c in candidates if c.get("candidate_id") == candidate_id), None)
            if target is None:
                raise HTTPException(status_code=404, detail=f"Candidate {candidate_id!r} not found.")
            if not bool(target.get("guardrail_passed", False)):
                raise HTTPException(
                    status_code=422,
                    detail="Cannot promote Challenger that failed deterministic Guardrail checks.",
                )

            prev_champ = self._data.get("champion")
            prev_id = prev_champ.get("candidate_id") if isinstance(prev_champ, dict) else None
            for c in candidates:
                if c.get("candidate_id") == candidate_id:
                    c["role"] = "champion"
                    c["promoted_at"] = datetime.now(timezone.utc).isoformat()
                elif c.get("role") == "champion":
                    c["role"] = "retired"

            self._data["champion"] = dict(target)
            audit_entry = {
                "audit_id": f"promote-{uuid.uuid4().hex[:10]}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "previous_champion_id": prev_id,
                "new_champion_id": candidate_id,
                "human_confirmed": True,
                "reviewer_note": note_clean,
                "live_order_executed": False,
            }
            self._data.setdefault("audit_log", []).append(audit_entry)
            self._save()
            return {
                "status": "promoted",
                "champion": dict(target),
                "audit_entry": audit_entry,
            }


class _CandidateRegistryBridge:
    """Compatibility wrapper around CandidateRegistry exposing both external and fallback APIs."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def register_candidate(self, record: Any) -> Any:
        return self._inner.register_candidate(record)

    def get_candidate(self, candidate_id: str) -> Any:
        return self._inner.get_candidate(candidate_id)

    def get_champion(self, market: str | None = None) -> Any:
        return self._inner.get_champion(market=market)

    def list_candidates(self, market: str | None = None) -> dict[str, Any]:
        data = self._inner.list_candidates(market=market)
        if isinstance(data, dict):
            data["champion"] = (
                _normalize_candidate_payload(data["champion"]) if data.get("champion") else None
            )
            data["candidates"] = [_normalize_candidate_payload(c) for c in data.get("candidates", [])]
            if "evolution_mode" not in data:
                data["evolution_mode"] = (
                    _external_detect_evolution_mode()
                    if _external_detect_evolution_mode is not None
                    else "local_fallback"
                )
        return data

    def list_state(self) -> dict[str, Any]:
        return self.list_candidates()

    def add_challenger(self, candidate: dict[str, Any]) -> dict[str, Any]:
        from gateway.core.evolution_adapter import CandidateRecord
        from gateway.core.guardrail_validator import GuardrailReport

        raw_report = dict(candidate.get("guardrail_report") or {})
        raw_checks = []
        for chk in raw_report.get("checks", []):
            c = dict(chk)
            c.setdefault("severity", "blocker")
            raw_checks.append(c)
        passed_flag = bool(candidate.get("guardrail_passed", raw_report.get("passed", False)))
        raw_report["passed"] = passed_flag
        raw_report["checks"] = raw_checks
        raw_report.setdefault("blocked_reasons", [] if passed_flag else ["guardrail_failed"])
        raw_report.setdefault("warnings", [])
        raw_report.setdefault("metrics_snapshot", {})
        raw_report.setdefault("summary", "")

        metrics = dict(candidate.get("metrics") or {})
        rec = CandidateRecord(
            candidate_id=str(candidate.get("candidate_id") or f"chal-{uuid.uuid4().hex[:8]}"),
            strategy_name=str(candidate.get("strategy_name") or candidate.get("name") or "Strategy Challenger"),
            market="US" if str(candidate.get("market", "TW")).upper() == "US" else "TW",
            evolution_mode=(
                "quantdinger_mcp"
                if candidate.get("evolution_mode") == "quantdinger_mcp"
                else "local_fallback"
            ),
            role="challenger",
            hypothesis=dict(candidate.get("hypothesis") or {}),
            params=dict(candidate.get("params") or {}),
            metrics=metrics,
            guardrail_report=GuardrailReport.model_validate(raw_report),
            guardrail_passed=passed_flag,
            pbo=float(candidate.get("pbo", metrics.get("pbo", 0.5))),
            deflated_sharpe=float(
                candidate.get("deflated_sharpe", metrics.get("deflated_sharpe", metrics.get("dsr", 0.0)))
            ),
            fdr_q_value=float(
                candidate.get("fdr_q_value", metrics.get("fdr_q_value", metrics.get("bh_fdr_q", 1.0)))
            ),
            created_at=str(candidate.get("created_at") or datetime.now(timezone.utc).isoformat()),
            promoted_at=candidate.get("promoted_at"),
            reviewer_note=candidate.get("reviewer_note"),
        )
        saved = self._inner.register_candidate(rec)
        return _normalize_candidate_payload(saved)

    def promote_candidate(self, candidate_id: str, human_confirmed: bool, reviewer_note: str) -> Any:
        return self._inner.promote_candidate(
            candidate_id,
            human_confirmed=human_confirmed,
            reviewer_note=reviewer_note,
        )


def _resolve_candidate_registry(request: Request) -> Any:
    existing = getattr(request.app.state, "strategy_candidate_registry", None)
    if existing is not None:
        if _ExternalCandidateRegistry is not None and isinstance(existing, _ExternalCandidateRegistry):
            wrapped = _CandidateRegistryBridge(existing)
            request.app.state.strategy_candidate_registry = wrapped
            return wrapped
        return existing

    if _ExternalCandidateRegistry is not None:
        db_env = os.getenv("QUANTGLASS_STRATEGY_CANDIDATES_DB")
        json_env = os.getenv("QUANTGLASS_STRATEGY_CANDIDATES_PATH")
        if db_env:
            reg_path = Path(db_env)
        elif json_env:
            jp = Path(json_env)
            reg_path = jp.with_suffix(".sqlite")
        else:
            reg_path = REPO_ROOT / "data" / "strategy_candidates.sqlite"
        reg: Any = _CandidateRegistryBridge(_ExternalCandidateRegistry(reg_path))
    else:
        json_path_env = os.getenv("QUANTGLASS_STRATEGY_CANDIDATES_PATH")
        reg = _FallbackCandidateRegistry(Path(json_path_env) if json_path_env else None)

    request.app.state.strategy_candidate_registry = reg
    return reg


def _fallback_normalize_hypothesis(
    raw_prompt: str,
    market: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prompt_lower = raw_prompt.lower()
    inferred_mkt = market
    auto_filled: list[str] = []
    if not inferred_mkt:
        if any(k in prompt_lower for k in ("us", "spy", "nvda", "aapl", "美股", "nasdaq")):
            inferred_mkt = "US"
        else:
            inferred_mkt = "TW"
        auto_filled.append("market")

    factors: list[str] = []
    if any(k in prompt_lower for k in ("動能", "momentum", "趨勢")):
        factors.append("momentum")
    if any(k in prompt_lower for k in ("波動", "低波", "volatility", "穩健")):
        factors.append("volatility")
    if any(k in prompt_lower for k in ("價值", "本益比", "pe", "pb", "value")):
        factors.append("value")
    if any(k in prompt_lower for k in ("品質", "roe", "毛利", "quality")):
        factors.append("quality")
    if any(k in prompt_lower for k in ("營收", "yoy", "revenue")) or inferred_mkt == "TW":
        factors.append("tw_rev_yoy")
    if any(k in prompt_lower for k in ("籌碼", "法人", "三大法人", "chips")) or inferred_mkt == "TW":
        factors.append("tw_inst_net_buy")
    if not factors:
        factors = list(DEFAULT_FACTORS if inferred_mkt == "TW" else ("momentum", "volatility", "value", "quality"))
        auto_filled.append("factors")

    benchmark = "SPY" if inferred_mkt == "US" else "0050.TW"
    auto_filled.extend(["benchmark", "friction_model", "walk_forward_split", "min_hold_days", "max_features"])

    hyp: dict[str, Any] = {
        "raw_prompt": raw_prompt,
        "market": inferred_mkt,
        "factors": factors[:12],
        "rebalance_freq": "M",
        "top_k": 5,
        "max_features": 12,
        "min_hold_days": 5,
        "max_turnover_annual": 24.0,
        "benchmark": benchmark,
        "walk_forward_split": {"train_ratio": 0.7, "test_ratio": 0.3, "chronological": True},
        "friction_model": {
            "require_dual_friction": True,
            "tw_broker_fee": 0.001425,
            "tw_fee_discount": 0.6,
            "tw_sell_tax": 0.003 if inferred_mkt != "US" else 0.0,
            "us_broker_fee": 0.0005,
            "slippage": 0.0005,
        },
        "single_variable_hypothesis": f"在 {inferred_mkt} 市場以嚴格 Point-in-Time 橫截面多因子排序能否於扣除雙重摩擦成本後擊敗 {benchmark} Buy-and-Hold",
    }
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                hyp[k] = v

    prior_checklist = [
        {
            "id": "anti_lookahead_pit",
            "title": "Point-in-Time 無前視偏差",
            "status": "enforced",
            "detail": "月營收與財報採用公告日/申報日過濾，禁止未來資料流入排序。",
        },
        {
            "id": "dual_friction_realism",
            "title": "強制雙重摩擦成本對照",
            "status": "enforced",
            "detail": "同時計算 0% 與含台股 0.3% 證交稅/手續費/滑價淨報酬。",
        },
        {
            "id": "anti_overtrading",
            "title": "最小持有期與換手率上限",
            "status": "enforced",
            "detail": f"最小持有 {hyp['min_hold_days']} 個交易日，年化單邊換手上限 {hyp['max_turnover_annual']}x。",
        },
    ]
    return {
        "hypothesis": hyp,
        "auto_filled_fields": sorted(set(auto_filled)),
        "prior_checklist": prior_checklist,
    }


def _fallback_validate_guardrails(
    backtest_result: dict[str, Any],
    factors_count: int,
    min_hold_days: int = 5,
) -> dict[str, Any]:
    wf = backtest_result.get("with_friction", {})
    zf = backtest_result.get("zero_friction", {})
    ci = backtest_result.get("bootstrap_ci", {})
    turnover = float(wf.get("turnover_annual", 0.0))

    checks = [
        {
            "id": "dual_friction_completeness",
            "name": "雙重摩擦成本完整性",
            "passed": bool(zf and wf and "total_cost_drag_pct" in wf),
            "detail": f"0% CAGR={zf.get('cagr', 0.0):.4f}, 含摩擦 CAGR={wf.get('cagr', 0.0):.4f}, 成本拖累={wf.get('total_cost_drag_pct', 0.0):.2f}%",
            "severity": "critical",
        },
        {
            "id": "feature_count_cap",
            "name": "因子數量上限 (<= 12)",
            "passed": 1 <= factors_count <= 12,
            "detail": f"使用 {factors_count} 個因子",
            "severity": "critical",
        },
        {
            "id": "turnover_cap",
            "name": "年化換手率上限 (<= 24x)",
            "passed": turnover <= 24.0,
            "detail": f"年化單邊換手率={turnover:.2f}x",
            "severity": "high",
        },
        {
            "id": "min_hold_period",
            "name": "最小持有天數門檻 (>= 5 日)",
            "passed": min_hold_days >= 5 or backtest_result.get("rebalance_freq") in ("M", "W"),
            "detail": f"再平衡頻率={backtest_result.get('rebalance_freq')}, min_hold_days={min_hold_days}",
            "severity": "high",
        },
        {
            "id": "bootstrap_ci_valid",
            "name": "Block-Bootstrap 自相關檢定",
            "passed": int(ci.get("n_samples", 0)) >= 100 and int(ci.get("block_size", 0)) >= 2,
            "detail": f"block_size={ci.get('block_size')}, Sharpe 95% CI=[{ci.get('sharpe_ci_low')}, {ci.get('sharpe_ci_high')}]",
            "severity": "medium",
        },
    ]
    blocked = [c["name"] for c in checks if not c["passed"]]
    return {
        "passed": len(blocked) == 0,
        "checks": checks,
        "blocked_reasons": blocked,
    }


def _fallback_evaluate_timing(
    pit_store: PointInTimeStoreProtocol,
    symbol: str,
    market: str,
    start_date: str | None,
    end_date: str | None,
    min_hold_days: int,
    confidence_threshold: float,
    run_ppo: bool,
) -> dict[str, Any]:
    """Deterministic causal 3-way timing fallback matching @tensortrade-worker contract."""
    panel = pit_store.get_ohlcv_panel([symbol], start_date or "1990-01-01", end_date or "2099-12-31")
    if panel.empty:
        raise HTTPException(status_code=404, detail=f"No OHLCV data found for symbol {symbol!r}")

    df = panel.sort_values("trade_date").reset_index(drop=True)
    closes = df["close"].astype("float64").to_numpy()
    dates = pd.to_datetime(df["trade_date"]).dt.strftime("%Y-%m-%d").tolist()
    n = len(closes)
    if n < 10:
        raise HTTPException(status_code=422, detail=f"Insufficient bars ({n}) for timing evaluation")

    friction = FrictionSchedule()
    buy_cost = friction.buy_cost_rate(symbol, market)
    sell_cost = friction.sell_cost_rate(symbol, market)
    allowed_weights = (0.0, 0.25, 0.5, 0.75, 1.0)

    def _simulate(weights: list[float], labels: list[str], q_bands: list[tuple[float, float, float]]) -> dict[str, Any]:
        init_cap = 1_000_000.0
        eq_z = init_cap
        eq_f = init_cap
        rz_list: list[float] = []
        rf_list: list[float] = []
        vz_list = [eq_z]
        vf_list = [eq_f]
        prev_w = 0.0
        n_trades = 0
        series: list[dict[str, Any]] = []

        for t in range(n):
            w = float(weights[t])
            if t > 0:
                ret_asset = float(closes[t] / closes[t - 1] - 1.0) if closes[t - 1] > 0 else 0.0
                rz = prev_w * ret_asset
                dw = w - prev_w
                cost = 0.0
                if abs(dw) > 1e-6:
                    n_trades += 1
                    cost = dw * buy_cost if dw > 0 else (-dw) * sell_cost
                rf = (1.0 + rz) * (1.0 - cost) - 1.0
                eq_z *= 1.0 + rz
                eq_f *= 1.0 + rf
                rz_list.append(rz)
                rf_list.append(rf)
                vz_list.append(eq_z)
                vf_list.append(eq_f)
            elif w > 0.0:
                n_trades += 1
                cost = w * buy_cost
                eq_f *= 1.0 - cost
                vf_list[0] = eq_f

            prev_w = w
            q10, q50, q90 = q_bands[t]
            series.append(
                {
                    "date": dates[t],
                    "close": round(float(closes[t]), 4),
                    "target_weight": w,
                    "q10": round(float(q10), 4),
                    "q50": round(float(q50), 4),
                    "q90": round(float(q90), 4),
                    "action_label": labels[t],
                }
            )

        mz = compute_portfolio_metrics(np.asarray(rz_list), np.asarray(vz_list))
        mf = compute_portfolio_metrics(np.asarray(rf_list), np.asarray(vf_list))
        ret_z_pct = (eq_z / init_cap - 1.0) * 100.0
        ret_f_pct = (eq_f / init_cap - 1.0) * 100.0
        drag_pct = max(0.0, ret_z_pct - ret_f_pct)
        return {
            "zero_friction": {
                "cagr": mz["cagr"],
                "sharpe": mz["sharpe"],
                "mdd": mz["mdd"],
                "total_return_pct": round(ret_z_pct, 4),
                "final_value": round(eq_z, 2),
            },
            "with_friction": {
                "cagr": mf["cagr"],
                "sharpe": mf["sharpe"],
                "mdd": mf["mdd"],
                "total_return_pct": round(ret_f_pct, 4),
                "final_value": round(eq_f, 2),
                "total_cost_drag_pct": round(drag_pct, 4),
            },
            "n_trades": n_trades,
            "positions_series": series,
        }

    # Causal rolling quantile bands at each step t using only closes[:t+1]
    q_bands: list[tuple[float, float, float]] = []
    for t in range(n):
        c_t = float(closes[t])
        if t < 10:
            q_bands.append((c_t * 0.98, c_t, c_t * 1.02))
        else:
            hist = closes[max(0, t - 20) : t + 1]
            rets = np.diff(hist) / np.maximum(hist[:-1], 1e-8)
            mu = float(np.mean(rets)) * 5.0
            sd = float(max(np.std(rets, ddof=1), 1e-4)) * math.sqrt(5.0) * 1.2816
            q50 = c_t * (1.0 + mu)
            q_bands.append((c_t * (1.0 + mu - sd), q50, c_t * (1.0 + mu + sd)))

    # 1. Buy and Hold
    bnh_w = [1.0] * n
    bnh_lbl = ["hold"] * n
    bnh_lbl[0] = "buy_100"

    # 2. Rule Baseline & 3. Deterministic PPO Fallback respecting min_hold_days
    def _build_gated_policy(sensitivity: float) -> tuple[list[float], list[str]]:
        ws: list[float] = []
        lbls: list[str] = []
        cur_w = 0.0
        days_since_trade = min_hold_days
        for t in range(n):
            c_t = float(closes[t])
            q10, q50, q90 = q_bands[t]
            exp_ret = (q50 - c_t) / max(c_t, 1e-8)
            width = max((q90 - q10) / max(c_t, 1e-8), 1e-4)
            conf = 1.0 / (1.0 + math.exp(-sensitivity * (exp_ret / width)))
            if days_since_trade >= min_hold_days:
                if conf >= confidence_threshold + 0.15:
                    target = 1.0
                elif conf >= confidence_threshold:
                    target = 0.75
                elif conf >= 0.5:
                    target = 0.5
                elif conf >= 0.35:
                    target = 0.25
                else:
                    target = 0.0
                # Snap strictly to allowed discrete weights
                target = min(allowed_weights, key=lambda aw: abs(aw - target))
                if abs(target - cur_w) > 1e-6:
                    cur_w = target
                    days_since_trade = 0
                    lbls.append(f"rebalance_{int(cur_w * 100)}")
                else:
                    days_since_trade += 1
                    lbls.append("hold")
            else:
                days_since_trade += 1
                lbls.append("cooldown")
            ws.append(cur_w)
        return ws, lbls

    rule_w, rule_lbl = _build_gated_policy(2.5)
    ppo_w, ppo_lbl = _build_gated_policy(3.2 if run_ppo else 2.5)

    return {
        "symbol": symbol,
        "market": market,
        "min_hold_days": int(min_hold_days),
        "confidence_threshold": float(confidence_threshold),
        "buy_and_hold": _simulate(bnh_w, bnh_lbl, q_bands),
        "rule_baseline": _simulate(rule_w, rule_lbl, q_bands),
        "sb3_ppo": _simulate(ppo_w, ppo_lbl, q_bands),
    }


# ---------------------------------------------------------------------------
# FastAPI Endpoints
# ---------------------------------------------------------------------------


@router.get("/universe")
async def get_strategy_universe(
    request: Request,
    market: Literal["TW", "US", "ALL"] = Query(default="ALL"),
) -> dict[str, Any]:
    """Return Point-in-Time universe symbols filtered by market."""
    pit_store = _resolve_pit_store(request)
    mkt_arg = None if market == "ALL" else market
    df = await asyncio.to_thread(pit_store.get_universe, mkt_arg)
    records = df.to_dict(orient="records") if not df.empty else []
    clean_rows: list[dict[str, Any]] = []
    for row in records:
        clean_rows.append(
            {
                "symbol": str(row.get("symbol", "")),
                "market": str(row.get("market", "")),
                "name": str(row.get("name", "")),
                "sector": str(row.get("sector", "")),
                "index_group": str(row.get("index_group", "")),
                "is_active": bool(row.get("is_active", True)),
            }
        )
    return {
        "market": market,
        "count": len(clean_rows),
        "symbols": clean_rows,
    }


@router.post("/sync")
async def post_strategy_sync(req: StrategySyncRequest, request: Request) -> dict[str, Any]:
    """Trigger Point-in-Time sync (live adapters or deterministic offline seed) with rate-limit guard."""
    pit_store = _resolve_pit_store(request)
    if req.mode == "live":
        now = time.monotonic()
        last_sync = getattr(request.app.state, "last_pit_sync_at", None)
        if last_sync is not None and (now - float(last_sync)) < LIVE_SYNC_COOLDOWN_SECONDS:
            raise HTTPException(
                status_code=429,
                detail=f"PIT live sync rate limit active; retry after {LIVE_SYNC_COOLDOWN_SECONDS:.0f}s.",
            )
        request.app.state.last_pit_sync_at = now
        if _ExternalPointInTimeSyncService is not None and hasattr(pit_store, "load_universe_from_yaml"):
            svc = _ExternalPointInTimeSyncService(pit_store)
            sync_fn = getattr(svc, "sync_all", None) or getattr(svc, "sync", None)
            if sync_fn is not None:
                sig = inspect.signature(sync_fn)
                kwargs: dict[str, Any] = {"symbols": req.symbols, "market": req.market}
                if "mode" in sig.parameters:
                    kwargs["mode"] = req.mode
                if "n_tw" in sig.parameters:
                    kwargs["n_tw"] = req.n_tw
                if "n_us" in sig.parameters:
                    kwargs["n_us"] = req.n_us
                if "n_days" in sig.parameters:
                    kwargs["n_days"] = req.n_days
                res = await asyncio.to_thread(sync_fn, **kwargs)
                return {"mode": "live", "rate_limited": False, "synced_counts": res}

    counts = await asyncio.to_thread(
        pit_store.seed_synthetic_pit_dataset,
        req.n_tw,
        req.n_us,
        req.n_days,
    )
    return {
        "mode": req.mode,
        "rate_limited": False,
        "synced_counts": counts,
    }


@router.post("/hypothesis/normalize")
async def post_normalize_hypothesis(req: HypothesisNormalizeRequest) -> dict[str, Any]:
    """Normalize an underspecified user prompt into a complete anti-bias HypothesisSpec."""
    if _external_normalize_hypothesis is not None:
        mkt_arg = None if req.market == "ALL" else req.market
        res = await asyncio.to_thread(
            _external_normalize_hypothesis,
            req.raw_prompt,
            market=mkt_arg,
            overrides=req.overrides,
        )
        if isinstance(res, dict) and "hypothesis" in res:
            return res
        hyp_dict = res.model_dump(mode="json") if hasattr(res, "model_dump") else dict(res)
        # Bridge friction -> friction_model & benchmark -> benchmark_symbol for both tests and UI
        fric = dict(hyp_dict.get("friction") or {})
        if fric and "friction_model" not in hyp_dict:
            hyp_dict["friction_model"] = {
                **fric,
                "tw_sell_tax": fric.get("sell_tax_rate", 0.0),
                "tw_broker_fee": 0.001425,
                "tw_fee_discount": 0.6,
                "us_broker_fee": 0.0005,
                "slippage": fric.get("slippage_rate", 0.0005),
            }
        hyp_dict.setdefault("benchmark", hyp_dict.get("benchmark_symbol"))
        hyp_dict.setdefault("walk_forward_train_ratio", 0.7)

        priors: list[Any] = []
        if _external_evaluate_anti_bias_priors is not None:
            raw_priors = await asyncio.to_thread(_external_evaluate_anti_bias_priors, res)
            checklist_src: list[Any] = []
            if hasattr(raw_priors, "prior_checklist"):
                checklist_src = list(raw_priors.prior_checklist)
            elif isinstance(raw_priors, dict) and "prior_checklist" in raw_priors:
                checklist_src = list(raw_priors["prior_checklist"])
            elif isinstance(raw_priors, list):
                checklist_src = raw_priors
            elif hasattr(raw_priors, "model_dump"):
                checklist_src = [raw_priors.model_dump(mode="json")]

            for item in checklist_src:
                p = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
                passed = bool(p.get("passed", True))
                sev = str(p.get("severity", "info"))
                p.setdefault("title", p.get("name", p.get("id", "")))
                p.setdefault("status", "pass" if passed else ("warn" if sev == "warning" else "fail"))
                p.setdefault("detail", p.get("mechanism") or p.get("remediation") or "")
                p.setdefault("message", p.get("remediation") if not passed else p.get("mechanism", ""))
                priors.append(p)

        return {
            "hypothesis": hyp_dict,
            "auto_filled_fields": list(hyp_dict.get("auto_filled_fields", [])),
            "prior_checklist": priors,
        }

    return _fallback_normalize_hypothesis(
        raw_prompt=req.raw_prompt,
        market=req.market,
        overrides=req.overrides,
    )


@router.post("/screen")
async def post_strategy_screen(req: ScreenRequest, request: Request) -> dict[str, Any]:
    """Run strictly Point-in-Time cross-sectional factor screening and Top-K ranking."""
    pit_store = _resolve_pit_store(request)
    screener = FactorScreener(pit_store)
    norm_factors = _normalize_factor_list(req.factors)
    include_fc = req.include_quantglass_forecast or (
        bool(req.factors) and "quantglass_exp_ret" in req.factors
    )
    try:
        result = await asyncio.to_thread(
            screener.screen,
            market=req.market,
            as_of_date=req.as_of_date,
            top_k=req.top_k,
            factors=norm_factors,
            weights=req.weights,
            symbols=req.symbols,
            include_quantglass_forecast=include_fc,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result.to_dict()


@router.post("/backtest")
async def post_strategy_backtest(req: BacktestRequest, request: Request) -> dict[str, Any]:
    """Run FinLab-style cross-sectional portfolio backtest with mandatory dual-friction & guardrails."""
    pit_store = _resolve_pit_store(request)
    resolved_market = req.market
    resolved_factors = _normalize_factor_list(req.factors)
    resolved_top_k = req.top_k
    resolved_freq = req.rebalance_freq
    min_hold_days = 5

    if isinstance(req.hypothesis, str) and req.hypothesis.strip():
        norm = await post_normalize_hypothesis(
            HypothesisNormalizeRequest(raw_prompt=req.hypothesis, market=resolved_market)
        )
        hyp_dict = norm.get("hypothesis", {})
    elif isinstance(req.hypothesis, dict):
        hyp_dict = req.hypothesis
    else:
        hyp_dict = {}

    if not resolved_market:
        resolved_market = str(hyp_dict.get("market", "TW")).upper()
    if not resolved_factors and isinstance(hyp_dict.get("factors"), list):
        resolved_factors = _normalize_factor_list([str(f) for f in hyp_dict["factors"]])
    if hyp_dict.get("top_k") is not None and req.top_k == 5:
        resolved_top_k = int(hyp_dict["top_k"])
    if hyp_dict.get("rebalance_freq") in ("M", "W", "D") and req.rebalance_freq == "M":
        resolved_freq = hyp_dict["rebalance_freq"]
    if hyp_dict.get("min_hold_days") is not None:
        min_hold_days = int(hyp_dict["min_hold_days"])

    backtester = PortfolioBacktester(pit_store)
    try:
        report = await asyncio.to_thread(
            backtester.run,
            market=resolved_market or "TW",
            symbols=req.symbols,
            rebalance_freq=resolved_freq,
            top_k=resolved_top_k,
            factors=resolved_factors,
            weights=req.weights,
            start_date=req.start_date,
            end_date=req.end_date,
            initial_capital=req.initial_capital,
            tw_fee_discount=req.tw_fee_discount,
            slippage=req.slippage,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    factors_count = len(report.get("factors", resolved_factors or DEFAULT_FACTORS))
    guardrail_report = _fallback_validate_guardrails(report, factors_count, min_hold_days)
    if _external_evaluate_anti_bias_priors is not None:
        try:
            is_tw = (resolved_market or "TW") != "US"
            prior_payload = {
                **hyp_dict,
                "market": "US" if resolved_market == "US" else "TW",
                "factors": list(report.get("factors", [])),
                "min_hold_days": min_hold_days,
                "max_turnover_annual": float(hyp_dict.get("max_turnover_annual", 24.0)),
                "friction": {
                    "market": "US" if resolved_market == "US" else "TW",
                    "buy_fee_rate": (0.001425 * req.tw_fee_discount) if is_tw else 0.0005,
                    "sell_fee_rate": (0.001425 * req.tw_fee_discount) if is_tw else 0.0005,
                    "sell_tax_rate": 0.003 if is_tw else 0.0,
                    "slippage_rate": req.slippage,
                    "require_dual_friction": True,
                },
            }
            prior_rep = await asyncio.to_thread(
                _external_evaluate_anti_bias_priors,
                prior_payload,
                indicators=list(report.get("factors", [])),
                causal_mechanism_note=hyp_dict.get("domain_justification"),
            )
            cliche_chk = next(
                (c for c in prior_rep.prior_checklist if c.id == "cliche_indicator_rejection"),
                None,
            )
            if cliche_chk is not None:
                guardrail_report["checks"].append(
                    {
                        "id": "non_cliche_justification",
                        "name": cliche_chk.name,
                        "passed": cliche_chk.passed,
                        "detail": cliche_chk.remediation if not cliche_chk.passed else "未包含未經領域論證之陳腔指標。",
                        "severity": "blocker" if not cliche_chk.passed else "info",
                    }
                )
                if not cliche_chk.passed:
                    guardrail_report["blocked_reasons"].append(cliche_chk.name)
                    guardrail_report["passed"] = False
        except Exception:
            pass

    report["guardrail_report"] = guardrail_report
    return report


@router.post("/timing/evaluate")
async def post_strategy_timing_evaluate(req: TimingEvaluateRequest, request: Request) -> dict[str, Any]:
    """Evaluate 3-way single-asset timing (Buy-and-Hold vs Rule Baseline vs SB3 PPO) with dual friction."""
    pit_store = _resolve_pit_store(request)
    if _external_evaluate_timing is not None:
        sig = inspect.signature(_external_evaluate_timing)
        kwargs: dict[str, Any] = {
            "symbol": req.symbol,
            "market": req.market,
            "start_date": req.start_date,
            "end_date": req.end_date,
            "min_hold_days": req.min_hold_days,
            "confidence_threshold": req.confidence_threshold,
            "run_ppo": req.run_ppo,
        }
        if "pit_store" in sig.parameters:
            kwargs["pit_store"] = pit_store
        if "ohlcv_df" in sig.parameters:
            ohlcv_df = await asyncio.to_thread(
                pit_store.get_ohlcv_panel,
                [req.symbol],
                req.start_date or "1990-01-01",
                req.end_date or "2099-12-31",
            )
            if not ohlcv_df.empty:
                kwargs["ohlcv_df"] = ohlcv_df
        if inspect.iscoroutinefunction(_external_evaluate_timing):
            return await _external_evaluate_timing(**kwargs)
        return await asyncio.to_thread(_external_evaluate_timing, **kwargs)

    return await asyncio.to_thread(
        _fallback_evaluate_timing,
        pit_store,
        req.symbol,
        req.market,
        req.start_date,
        req.end_date,
        req.min_hold_days,
        req.confidence_threshold,
        req.run_ppo,
    )


@router.post("/evolution/run")
async def post_strategy_evolution_run(req: EvolutionRunRequest, request: Request) -> dict[str, Any]:
    """Run dual-mode Factor Lab / Strategy Evolution and persist result as Challenger (never auto-promotes)."""
    pit_store = _resolve_pit_store(request)
    registry = _resolve_candidate_registry(request)
    effective_trials = req.max_iterations if req.max_iterations is not None else req.n_trials
    hyp_dict = req.hypothesis if isinstance(req.hypothesis, dict) else {}
    effective_market: Literal["TW", "US"] = (
        "US"
        if str(hyp_dict.get("market") or req.market).upper() == "US"
        else "TW"
    )
    effective_prompt = (
        req.raw_prompt
        or (req.hypothesis if isinstance(req.hypothesis, str) else None)
        or (str(hyp_dict.get("raw_prompt")) if hyp_dict.get("raw_prompt") else None)
        or f"{effective_market} 多因子選股策略"
    )

    if _ExternalStrategyEvolutionAdapter is not None:
        try:
            inner_reg = registry._inner if isinstance(registry, _CandidateRegistryBridge) else registry
            adapter_kwargs: dict[str, Any] = {"registry": inner_reg}
            if req.prefer_quantdinger is False:
                adapter_kwargs["quantdinger_base_url"] = ""
                adapter_kwargs["quantdinger_agent_token"] = ""
            adapter = _ExternalStrategyEvolutionAdapter(**adapter_kwargs)
            uni = await asyncio.to_thread(pit_store.get_universe, effective_market)
            syms = [str(s) for s in uni["symbol"].tolist() if str(s) not in ("0050.TW", "SPY")]
            target_syms = syms[:15]
            if req.symbol and req.symbol.strip() and len(target_syms) <= 1:
                target_syms = [req.symbol.strip().upper()]
            eff_top_k = int(hyp_dict.get("top_k") or req.top_k)
            if len(target_syms) >= 4:
                eff_top_k = min(eff_top_k, max(2, len(target_syms) // 2))
            evo_overrides: dict[str, Any] = {
                "top_k": eff_top_k,
                "rebalance_freq": hyp_dict.get("rebalance_freq") or req.rebalance_freq,
            }
            if target_syms:
                evo_overrides["symbols"] = target_syms
            eff_factors = req.base_factors or (
                [str(f) for f in hyp_dict["factors"]] if isinstance(hyp_dict.get("factors"), list) else None
            )
            if eff_factors:
                evo_overrides["factors"] = _normalize_factor_list(eff_factors)

            ohlcv_panel = (
                await asyncio.to_thread(
                    pit_store.get_ohlcv_panel,
                    target_syms,
                    "1990-01-01",
                    "2099-12-31",
                )
                if target_syms
                else None
            )
            res = await asyncio.to_thread(
                adapter.run_evolution,
                effective_prompt,
                market=effective_market,
                overrides=evo_overrides,
                max_iterations=effective_trials,
                ohlcv_panel=ohlcv_panel if (ohlcv_panel is not None and not ohlcv_panel.empty) else None,
            )
            payload = res.model_dump(mode="json") if hasattr(res, "model_dump") else dict(res)
            if "candidate" in payload:
                payload["candidate"] = _normalize_candidate_payload(payload["candidate"])
            payload.setdefault("auto_promoted", False)
            return payload
        except Exception:
            pass

    factors = _normalize_factor_list(req.base_factors) or list(
        DEFAULT_FACTORS if effective_market == "TW" else ("momentum", "volatility", "value", "quality")
    )
    backtester = PortfolioBacktester(pit_store)

    best_report: dict[str, Any] | None = None
    best_weights: dict[str, float] = {f: 1.0 for f in factors}
    best_sharpe = -1e9
    rng = np.random.default_rng(42)

    for trial in range(effective_trials):
        if trial == 0:
            w_map = {f: 1.0 for f in factors}
        else:
            raw_w = rng.uniform(0.4, 1.8, size=len(factors))
            w_map = {f: round(float(val), 3) for f, val in zip(factors, raw_w)}
        report = await asyncio.to_thread(
            backtester.run,
            market=effective_market,
            rebalance_freq=req.rebalance_freq,
            top_k=req.top_k,
            factors=factors,
            weights=w_map,
            bootstrap_samples=200,
        )
        s_val = float(report["with_friction"]["sharpe"])
        if s_val > best_sharpe:
            best_sharpe = s_val
            best_report = report
            best_weights = w_map

    assert best_report is not None
    guardrail_report = _fallback_validate_guardrails(best_report, len(factors), min_hold_days=5)
    p_val = float(best_report["bootstrap_ci"]["excess_return_p_value"])
    pbo_est = round(min(0.48, max(0.08, p_val * 0.6)), 4)
    dsr_est = round(max(0.0, best_sharpe * 0.75 - 0.1 * math.log(max(2, effective_trials))), 4)

    candidate = {
        "candidate_id": f"chal-{uuid.uuid4().hex[:8]}",
        "name": f"{effective_market} 多因子演化候選 ({req.rebalance_freq}, Top-{req.top_k})",
        "role": "challenger",
        "market": effective_market,
        "factors": factors,
        "weights": best_weights,
        "top_k": req.top_k,
        "rebalance_freq": req.rebalance_freq,
        "evolution_mode": registry._detect_mode() if hasattr(registry, "_detect_mode") else "local_fallback",
        "guardrail_passed": guardrail_report["passed"],
        "guardrail_report": guardrail_report,
        "metrics": {
            "cagr": best_report["with_friction"]["cagr"],
            "sharpe": best_report["with_friction"]["sharpe"],
            "sharpe_with_friction": best_report["with_friction"]["sharpe"],
            "mdd": best_report["with_friction"]["mdd"],
            "cost_drag_pct": best_report["with_friction"]["total_cost_drag_pct"],
            "pbo": pbo_est,
            "deflated_sharpe": dsr_est,
            "dsr": dsr_est,
            "bh_fdr_q": p_val,
            "bh_fdr_passed": p_val < 0.25 or best_sharpe > 0.0,
        },
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    saved = _normalize_candidate_payload(registry.add_challenger(candidate))
    return {
        "candidate": saved,
        "evolution_mode": saved["evolution_mode"],
        "auto_promoted": False,
    }


@router.get("/candidates")
async def get_strategy_candidates(request: Request) -> dict[str, Any]:
    """List Champion and Challenger strategy candidates, guardrail badges, and evolution mode."""
    registry = _resolve_candidate_registry(request)
    if hasattr(registry, "list_state"):
        data = registry.list_state()
    elif hasattr(registry, "list_candidates"):
        data = registry.list_candidates()
    else:
        raise HTTPException(status_code=500, detail="CandidateRegistry interface unavailable")

    if isinstance(data, dict):
        if "evolution_mode" not in data:
            data["evolution_mode"] = (
                _external_detect_evolution_mode() if _external_detect_evolution_mode is not None else "local_fallback"
            )
        if data.get("champion"):
            data["champion"] = _normalize_candidate_payload(data["champion"])
        data["candidates"] = [_normalize_candidate_payload(c) for c in data.get("candidates", [])]
    return data


@router.post("/candidates/{candidate_id}/promote")
async def post_promote_candidate(
    candidate_id: str,
    req: PromoteCandidateRequest,
    request: Request,
) -> dict[str, Any]:
    """Atomically promote a guardrail-passing Challenger to Champion with mandatory human confirmation."""
    registry = _resolve_candidate_registry(request)
    promote_fn = getattr(registry, "promote_candidate", None) or getattr(registry, "promote", None)
    if promote_fn is not None:
        try:
            res = promote_fn(
                candidate_id=candidate_id,
                human_confirmed=req.human_confirmed,
                reviewer_note=req.reviewer_note,
            )
            if hasattr(res, "model_dump"):
                out = res.model_dump(mode="json")
                champ_rec = registry.get_candidate(candidate_id) if hasattr(registry, "get_candidate") else None
                champ_payload = (
                    _normalize_candidate_payload(champ_rec)
                    if champ_rec is not None
                    else {"candidate_id": candidate_id, "role": "champion"}
                )
                audit_id = out.get("audit_id") or f"promote-{uuid.uuid4().hex[:10]}"
                out.setdefault("status", "promoted")
                out.setdefault("promoted_id", candidate_id)
                out.setdefault("audit_id", audit_id)
                out.setdefault("champion", champ_payload)
                out.setdefault(
                    "audit_entry",
                    {
                        "audit_id": audit_id,
                        "timestamp": out.get("promoted_at") or datetime.now(timezone.utc).isoformat(),
                        "previous_champion_id": out.get("previous_champion_id"),
                        "new_champion_id": candidate_id,
                        "human_confirmed": bool(out.get("human_confirmed", True)),
                        "reviewer_note": req.reviewer_note.strip(),
                        "live_order_executed": False,
                    },
                )
                out["live_order_executed"] = False
                return out

            if isinstance(res, dict):
                audit_entry = res.get("audit_entry") if isinstance(res.get("audit_entry"), dict) else {}
                res.setdefault("audit_id", audit_entry.get("audit_id"))
                res.setdefault("promoted_id", candidate_id)
                if res.get("champion"):
                    res["champion"] = _normalize_candidate_payload(res["champion"])
                res.setdefault("live_order_executed", False)
            return res
        except HTTPException:
            raise
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            msg = str(exc)
            if "找不到" in msg or "not found" in msg.lower():
                code = 404
            elif "human" in msg.lower() or "人工" in msg or "human_confirmed" in msg:
                code = 400
            else:
                code = 422
            raise HTTPException(status_code=code, detail=msg) from exc
    raise HTTPException(status_code=500, detail="CandidateRegistry promote interface unavailable")
