"""Dual-Mode Strategy Evolution Adapter (QuantDinger MCP / Local Factor Lab Fallback) & Candidate Registry."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
import math
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Literal
import uuid

import duckdb
import httpx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from scipy import stats

from gateway.core.guardrail_validator import (
    GuardrailReport,
    compute_bh_fdr,
    compute_block_bootstrap_ci,
    compute_deflated_sharpe_ratio,
    compute_pbo_cscv,
    validate_strategy_run,
)
from gateway.core.hypothesis_spec import HypothesisSpec, normalize_hypothesis

LIVE_ORDER_EXECUTION_ENABLED = False
DEFAULT_MAX_EVOLUTION_ITERATIONS = 5


class PromotionGateError(ValueError):
    """Raised when Challenger -> Champion promotion violates human_confirmed or guardrail gates."""


class CandidateRecord(BaseModel):
    """Persisted strategy candidate (Champion, Challenger, or Retired) without live execution."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    strategy_name: str
    market: Literal["TW", "US"]
    evolution_mode: Literal["quantdinger_mcp", "local_fallback"]
    role: Literal["champion", "challenger", "retired"]
    hypothesis: dict[str, Any]
    params: dict[str, Any]
    metrics: dict[str, Any]
    guardrail_report: GuardrailReport
    guardrail_passed: bool
    pbo: float
    deflated_sharpe: float
    fdr_q_value: float
    created_at: str
    promoted_at: str | None = None
    reviewer_note: str | None = None
    live_order_execution_enabled: Literal[False] = False


class PromotionResult(BaseModel):
    """Result of an atomic Champion/Challenger promotion audit action."""

    model_config = ConfigDict(extra="forbid")

    promoted: bool
    candidate_id: str
    previous_champion_id: str | None = None
    human_confirmed: bool
    guardrail_passed: bool
    reviewer_note: str
    promoted_at: str
    live_order_execution_enabled: Literal[False] = False


class EvolutionRunResult(BaseModel):
    """Structured output from StrategyEvolutionAdapter.run_evolution."""

    model_config = ConfigDict(extra="forbid")

    evolution_mode: Literal["quantdinger_mcp", "local_fallback"]
    requested_mode: Literal["quantdinger_mcp", "local_fallback"]
    fallback_reason: str | None = None
    search_engine: str
    iterations_executed: int
    max_iterations_cap: int
    candidate: CandidateRecord
    trials_summary: list[dict[str, Any]] = Field(default_factory=list)
    live_order_execution_enabled: Literal[False] = False


class CandidateRegistry:
    """Thread-safe SQLite/DuckDB registry for Champion/Challenger versions & promotion audit logs.

    Enforces strict ``human_confirmed=True`` and ``guardrail_passed=True`` promotion gates
    and provides ZERO live-order execution capabilities.
    """

    def __init__(self, db_path: str | Path = "data/strategy_candidates.sqlite") -> None:
        self._db_path = str(db_path)
        self._backend: Literal["duckdb", "sqlite"] = (
            "duckdb" if self._db_path.lower().endswith(".duckdb") else "sqlite"
        )
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        if self._backend == "duckdb":
            self._conn: Any = duckdb.connect(self._db_path)
        else:
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def __enter__(self) -> CandidateRegistry:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        if self._backend == "duckdb":
            return self._conn.execute(sql, list(params))
        return self._conn.execute(sql, params)

    def _init_schema(self) -> None:
        with self._lock:
            self._execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_candidates (
                    candidate_id VARCHAR PRIMARY KEY,
                    strategy_name VARCHAR NOT NULL,
                    market VARCHAR NOT NULL,
                    evolution_mode VARCHAR NOT NULL,
                    role VARCHAR NOT NULL,
                    hypothesis_json VARCHAR NOT NULL,
                    params_json VARCHAR NOT NULL,
                    metrics_json VARCHAR NOT NULL,
                    guardrail_report_json VARCHAR NOT NULL,
                    guardrail_passed BOOLEAN NOT NULL,
                    pbo DOUBLE NOT NULL,
                    deflated_sharpe DOUBLE NOT NULL,
                    fdr_q_value DOUBLE NOT NULL,
                    created_at VARCHAR NOT NULL,
                    promoted_at VARCHAR,
                    reviewer_note VARCHAR
                )
                """
            )
            self._execute(
                """
                CREATE TABLE IF NOT EXISTS promotion_audit_log (
                    audit_id VARCHAR PRIMARY KEY,
                    candidate_id VARCHAR NOT NULL,
                    previous_champion_id VARCHAR,
                    human_confirmed BOOLEAN NOT NULL,
                    guardrail_passed BOOLEAN NOT NULL,
                    reviewer_note VARCHAR NOT NULL,
                    action VARCHAR NOT NULL,
                    reason VARCHAR NOT NULL,
                    created_at VARCHAR NOT NULL
                )
                """
            )
            if self._backend == "sqlite":
                self._conn.commit()

    def _row_to_candidate(self, row: Any) -> CandidateRecord:
        if isinstance(row, sqlite3.Row):
            data = dict(row)
        else:
            cols = [
                "candidate_id",
                "strategy_name",
                "market",
                "evolution_mode",
                "role",
                "hypothesis_json",
                "params_json",
                "metrics_json",
                "guardrail_report_json",
                "guardrail_passed",
                "pbo",
                "deflated_sharpe",
                "fdr_q_value",
                "created_at",
                "promoted_at",
                "reviewer_note",
            ]
            data = dict(zip(cols, row))

        return CandidateRecord(
            candidate_id=str(data["candidate_id"]),
            strategy_name=str(data["strategy_name"]),
            market=data["market"],
            evolution_mode=data["evolution_mode"],
            role=data["role"],
            hypothesis=json.loads(data["hypothesis_json"]),
            params=json.loads(data["params_json"]),
            metrics=json.loads(data["metrics_json"]),
            guardrail_report=GuardrailReport.model_validate_json(data["guardrail_report_json"]),
            guardrail_passed=bool(data["guardrail_passed"]),
            pbo=float(data["pbo"]),
            deflated_sharpe=float(data["deflated_sharpe"]),
            fdr_q_value=float(data["fdr_q_value"]),
            created_at=str(data["created_at"]),
            promoted_at=data["promoted_at"],
            reviewer_note=data["reviewer_note"],
        )

    def register_candidate(self, record: CandidateRecord) -> CandidateRecord:
        """Persist a new strategy candidate strictly as ``challenger`` (never auto-promoted)."""
        enforced = record.model_copy(update={"role": "challenger", "promoted_at": None})
        ph = "?"
        with self._lock:
            self._execute(
                f"""
                INSERT INTO strategy_candidates (
                    candidate_id, strategy_name, market, evolution_mode, role,
                    hypothesis_json, params_json, metrics_json, guardrail_report_json,
                    guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                    created_at, promoted_at, reviewer_note
                ) VALUES ({', '.join([ph] * 16)})
                """,
                (
                    enforced.candidate_id,
                    enforced.strategy_name,
                    enforced.market,
                    enforced.evolution_mode,
                    enforced.role,
                    json.dumps(enforced.hypothesis, ensure_ascii=False),
                    json.dumps(enforced.params, ensure_ascii=False),
                    json.dumps(enforced.metrics, ensure_ascii=False),
                    enforced.guardrail_report.model_dump_json(),
                    bool(enforced.guardrail_passed),
                    float(enforced.pbo),
                    float(enforced.deflated_sharpe),
                    float(enforced.fdr_q_value),
                    enforced.created_at,
                    enforced.promoted_at,
                    enforced.reviewer_note,
                ),
            )
            if self._backend == "sqlite":
                self._conn.commit()
        return enforced

    def get_candidate(self, candidate_id: str) -> CandidateRecord | None:
        with self._lock:
            cur = self._execute(
                """
                SELECT candidate_id, strategy_name, market, evolution_mode, role,
                       hypothesis_json, params_json, metrics_json, guardrail_report_json,
                       guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                       created_at, promoted_at, reviewer_note
                FROM strategy_candidates WHERE candidate_id = ?
                """,
                (candidate_id,),
            )
            row = cur.fetchone()
            return self._row_to_candidate(row) if row is not None else None

    def get_champion(self, market: str | None = None) -> CandidateRecord | None:
        with self._lock:
            if market:
                cur = self._execute(
                    """
                    SELECT candidate_id, strategy_name, market, evolution_mode, role,
                           hypothesis_json, params_json, metrics_json, guardrail_report_json,
                           guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                           created_at, promoted_at, reviewer_note
                    FROM strategy_candidates
                    WHERE role = 'champion' AND market = ?
                    ORDER BY promoted_at DESC LIMIT 1
                    """,
                    (market.upper(),),
                )
            else:
                cur = self._execute(
                    """
                    SELECT candidate_id, strategy_name, market, evolution_mode, role,
                           hypothesis_json, params_json, metrics_json, guardrail_report_json,
                           guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                           created_at, promoted_at, reviewer_note
                    FROM strategy_candidates
                    WHERE role = 'champion'
                    ORDER BY promoted_at DESC LIMIT 1
                    """
                )
            row = cur.fetchone()
            return self._row_to_candidate(row) if row is not None else None

    def list_candidates(self, market: str | None = None) -> dict[str, Any]:
        with self._lock:
            if market:
                cur = self._execute(
                    """
                    SELECT candidate_id, strategy_name, market, evolution_mode, role,
                           hypothesis_json, params_json, metrics_json, guardrail_report_json,
                           guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                           created_at, promoted_at, reviewer_note
                    FROM strategy_candidates
                    WHERE market = ?
                    ORDER BY created_at DESC
                    """,
                    (market.upper(),),
                )
            else:
                cur = self._execute(
                    """
                    SELECT candidate_id, strategy_name, market, evolution_mode, role,
                           hypothesis_json, params_json, metrics_json, guardrail_report_json,
                           guardrail_passed, pbo, deflated_sharpe, fdr_q_value,
                           created_at, promoted_at, reviewer_note
                    FROM strategy_candidates
                    ORDER BY created_at DESC
                    """
                )
            rows = cur.fetchall()
            items = [self._row_to_candidate(r) for r in rows]
            champion = next((c for c in items if c.role == "champion"), None)

            audit_cur = self._execute(
                """
                SELECT audit_id, candidate_id, previous_champion_id, human_confirmed,
                       guardrail_passed, reviewer_note, action, reason, created_at
                FROM promotion_audit_log
                ORDER BY created_at DESC LIMIT 50
                """
            )
            audit_rows = audit_cur.fetchall()
            audit_cols = [
                "audit_id",
                "candidate_id",
                "previous_champion_id",
                "human_confirmed",
                "guardrail_passed",
                "reviewer_note",
                "action",
                "reason",
                "created_at",
            ]
            audit_log = [
                dict(r) if isinstance(r, sqlite3.Row) else dict(zip(audit_cols, r))
                for r in audit_rows
            ]

        return {
            "evolution_mode": detect_evolution_mode(),
            "champion": champion.model_dump() if champion else None,
            "candidates": [c.model_dump() for c in items],
            "audit_log": audit_log,
            "live_order_execution_enabled": LIVE_ORDER_EXECUTION_ENABLED,
        }

    def _record_audit(
        self,
        *,
        candidate_id: str,
        previous_champion_id: str | None,
        human_confirmed: bool,
        guardrail_passed: bool,
        reviewer_note: str,
        action: str,
        reason: str,
        timestamp: str,
    ) -> None:
        self._execute(
            """
            INSERT INTO promotion_audit_log (
                audit_id, candidate_id, previous_champion_id, human_confirmed,
                guardrail_passed, reviewer_note, action, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"aud-{uuid.uuid4().hex[:12]}",
                candidate_id,
                previous_champion_id,
                bool(human_confirmed),
                bool(guardrail_passed),
                reviewer_note,
                action,
                reason,
                timestamp,
            ),
        )

    def promote_candidate(
        self,
        candidate_id: str,
        *,
        human_confirmed: bool,
        reviewer_note: str,
    ) -> PromotionResult:
        """Promote a Challenger to Champion ONLY if human_confirmed=True and guardrail_passed=True."""
        now_iso = datetime.now(timezone.utc).isoformat()
        note = (reviewer_note or "").strip()

        with self._lock:
            candidate = self.get_candidate(candidate_id)
            if candidate is None:
                raise PromotionGateError(f"找不到候選策略 {candidate_id}。")

            prev_champ = self.get_champion(market=candidate.market)
            prev_id = prev_champ.candidate_id if prev_champ else None

            if human_confirmed is not True:
                reason = "晉升遭拒：必須由人工明確確認 human_confirmed=True，嚴禁自動晉升。"
                self._record_audit(
                    candidate_id=candidate_id,
                    previous_champion_id=prev_id,
                    human_confirmed=False,
                    guardrail_passed=candidate.guardrail_passed,
                    reviewer_note=note,
                    action="rejected",
                    reason=reason,
                    timestamp=now_iso,
                )
                if self._backend == "sqlite":
                    self._conn.commit()
                raise PromotionGateError(reason)

            if not note:
                reason = "晉升遭拒：reviewer_note 審核意見不可為空白。"
                self._record_audit(
                    candidate_id=candidate_id,
                    previous_champion_id=prev_id,
                    human_confirmed=True,
                    guardrail_passed=candidate.guardrail_passed,
                    reviewer_note="",
                    action="rejected",
                    reason=reason,
                    timestamp=now_iso,
                )
                if self._backend == "sqlite":
                    self._conn.commit()
                raise PromotionGateError(reason)

            if not candidate.guardrail_passed or not candidate.guardrail_report.passed:
                reason = (
                    "晉升遭拒：候選策略未通過 GuardrailValidator 硬性門檻："
                    + "; ".join(candidate.guardrail_report.blocked_reasons)
                )
                self._record_audit(
                    candidate_id=candidate_id,
                    previous_champion_id=prev_id,
                    human_confirmed=True,
                    guardrail_passed=False,
                    reviewer_note=note,
                    action="rejected",
                    reason=reason,
                    timestamp=now_iso,
                )
                if self._backend == "sqlite":
                    self._conn.commit()
                raise PromotionGateError(reason)

            if prev_id and prev_id != candidate_id:
                self._execute(
                    "UPDATE strategy_candidates SET role = 'retired' WHERE candidate_id = ?",
                    (prev_id,),
                )
            self._execute(
                """
                UPDATE strategy_candidates
                SET role = 'champion', promoted_at = ?, reviewer_note = ?
                WHERE candidate_id = ?
                """,
                (now_iso, note, candidate_id),
            )
            self._record_audit(
                candidate_id=candidate_id,
                previous_champion_id=prev_id,
                human_confirmed=True,
                guardrail_passed=True,
                reviewer_note=note,
                action="promoted",
                reason="人工審核通過且 Guardrail 全數合格，完成原子性 Champion 切換（無實盤下單）。",
                timestamp=now_iso,
            )
            if self._backend == "sqlite":
                self._conn.commit()

        return PromotionResult(
            promoted=True,
            candidate_id=candidate_id,
            previous_champion_id=prev_id,
            human_confirmed=True,
            guardrail_passed=True,
            reviewer_note=note,
            promoted_at=now_iso,
        )


def detect_evolution_mode(
    quantdinger_base_url: str | None = None,
    quantdinger_agent_token: str | None = None,
) -> Literal["quantdinger_mcp", "local_fallback"]:
    """Determine whether external QuantDinger MCP credentials are configured."""
    url = (quantdinger_base_url if quantdinger_base_url is not None else os.environ.get("QUANTDINGER_BASE_URL", "")).strip()
    token = (quantdinger_agent_token if quantdinger_agent_token is not None else os.environ.get("QUANTDINGER_AGENT_TOKEN", "")).strip()
    if url and token:
        return "quantdinger_mcp"
    return "local_fallback"


def seed_local_factor_lab_panel(
    symbols: list[str],
    benchmark_symbol: str,
    n_days: int = 360,
    seed: int = 2026,
) -> pd.DataFrame:
    """Generate deterministic multi-symbol daily OHLCV panel with realistic momentum & jump tails."""
    rng = np.random.default_rng(seed)
    all_syms = list(dict.fromkeys([*symbols, benchmark_symbol]))
    start = datetime(2025, 1, 2, tzinfo=timezone.utc)
    dates = [start + timedelta(days=i) for i in range(n_days)]
    # Common market factor + idiosyncratic persistent drift
    market_shock = rng.normal(0.0004, 0.011, size=n_days)

    rows: list[dict[str, Any]] = []
    for s_idx, sym in enumerate(all_syms):
        price = 100.0 + s_idx * 45.0
        # Inject mild cyclical alpha regime so cross-sectional factor ranking varies meaningfully
        regime_phase = (s_idx + 1) * 0.7
        for t in range(n_days):
            cyclical_drift = 0.0008 * math.sin(2.0 * math.pi * (t / 63.0) + regime_phase)
            idio = float(rng.normal(0.0, 0.012))
            jump = float(rng.normal(0.0, 0.025)) if (t % 29 == 0 and s_idx % 2 == 0) else 0.0
            ret = market_shock[t] + cyclical_drift + idio + jump
            open_p = price * (1.0 + float(rng.normal(0.0, 0.003)))
            close_p = max(1.0, price * math.exp(ret))
            high_p = max(open_p, close_p) * (1.0 + abs(float(rng.normal(0.0, 0.005))))
            low_p = min(open_p, close_p) * max(0.90, 1.0 - abs(float(rng.normal(0.0, 0.005))))
            rows.append(
                {
                    "symbol": sym,
                    "trade_date": dates[t].strftime("%Y-%m-%d"),
                    "open": round(open_p, 4),
                    "high": round(high_p, 4),
                    "low": round(low_p, 4),
                    "close": round(close_p, 4),
                    "volume": float(1_000_000 + rng.integers(0, 500_000)),
                }
            )
            price = close_p
    return pd.DataFrame(rows)


def _compute_equity_metrics(
    returns: np.ndarray,
    *,
    turnover_annual: float,
    total_trades: int,
    dates: list[str],
    initial_capital: float = 1_000_000.0,
) -> dict[str, Any]:
    arr = np.asarray(returns, dtype=float)
    n = max(1, arr.size)
    equity = initial_capital * np.cumprod(1.0 + arr)
    total_ret = float((equity[-1] / initial_capital) - 1.0) if arr.size > 0 else 0.0
    years = max(n / 252.0, 1.0 / 252.0)
    cagr = float((max(1e-6, equity[-1] / initial_capital) ** (1.0 / years)) - 1.0)
    std = float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0
    sharpe = float((np.mean(arr) / std) * math.sqrt(252.0)) if std > 1e-12 else 0.0
    downside = arr[arr < 0.0]
    down_std = float(np.std(downside, ddof=1)) if downside.size > 1 else max(std, 1e-6)
    sortino = float((np.mean(arr) / down_std) * math.sqrt(252.0)) if down_std > 1e-12 else 0.0

    running_max = np.maximum.accumulate(np.insert(equity, 0, initial_capital))[1:]
    drawdown = (equity / np.maximum(1e-9, running_max)) - 1.0
    mdd = float(np.min(drawdown)) if drawdown.size > 0 else 0.0
    win_rate = float(np.mean(arr > 0.0)) if arr.size > 0 else 0.0

    curve = [{"date": d, "value": round(float(v), 2)} for d, v in zip(dates, equity)]
    return {
        "cagr": round(cagr, 4),
        "sharpe": round(sharpe, 4),
        "sortino": round(sortino, 4),
        "mdd": round(mdd, 4),
        "win_rate": round(win_rate, 4),
        "total_return_pct": round(total_ret * 100.0, 4),
        "turnover_annual": round(float(turnover_annual), 4),
        "total_trades": int(total_trades),
        "equity_curve": curve,
    }


def _simulate_single_trial_walk_forward(
    close_wide: pd.DataFrame,
    symbols: list[str],
    benchmark_symbol: str,
    spec: HypothesisSpec,
    *,
    lookback_days: int,
    min_hold_days: int,
    top_k: int,
    vol_penalty: float,
    warmup_bars: int | None = None,
) -> dict[str, Any]:
    """Run strictly causal Walk-Forward simulation for one parameter tuple under dual friction."""
    avail_syms = [s for s in symbols if s in close_wide.columns]
    if not avail_syms:
        avail_syms = [c for c in close_wide.columns if c != benchmark_symbol][:5]
    if benchmark_symbol not in close_wide.columns:
        bench_series = close_wide[avail_syms].mean(axis=1)
    else:
        bench_series = close_wide[benchmark_symbol]

    prices = close_wide[avail_syms].ffill().dropna()
    bench = bench_series.reindex(prices.index).ffill()
    dates = [str(d) for d in prices.index]
    n_days = len(prices)

    # Strictly causal: signal computed from prices[t - lookback : t + 1] applies to return from t -> t+1
    daily_rets = prices.pct_change().fillna(0.0).to_numpy(dtype=float)
    bench_rets = bench.pct_change().fillna(0.0).to_numpy(dtype=float)
    price_arr = prices.to_numpy(dtype=float)

    n_syms = len(avail_syms)
    k_pick = max(1, min(int(top_k), n_syms))
    hold_gap = max(2, int(min_hold_days))

    warmup = int(warmup_bars) if warmup_bars is not None else max(lookback_days + 5, 30)
    if warmup >= n_days - 20:
        warmup = max(15, n_days // 3)

    weights = np.zeros((n_days, n_syms), dtype=float)
    current_w = np.zeros(n_syms, dtype=float)
    days_since_trade = hold_gap
    total_trades = 0

    for t in range(warmup, n_days - 1):
        if days_since_trade >= hold_gap:
            # Causal lookback strictly <= t
            hist_window = price_arr[max(0, t - lookback_days) : t + 1]
            ret_window = daily_rets[max(1, t - lookback_days) : t + 1]
            mom_score = (hist_window[-1] / np.maximum(1e-9, hist_window[0])) - 1.0
            vol_score = np.std(ret_window, axis=0) if ret_window.shape[0] > 2 else np.zeros(n_syms)
            score = mom_score - vol_penalty * vol_score
            target_w = np.zeros(n_syms, dtype=float)
            if n_syms == 1:
                if float(score[0]) > 0.01:
                    target_w[0] = 1.0
                elif float(score[0]) > -0.01:
                    target_w[0] = 0.5
                else:
                    target_w[0] = 0.0
            else:
                top_idx = np.argsort(score)[-k_pick:]
                target_w[top_idx] = 1.0 / float(k_pick)
            if not np.allclose(target_w, current_w, atol=1e-6):
                total_trades += int(np.sum(np.abs(target_w - current_w) > 1e-6))
                current_w = target_w
                days_since_trade = 0
            else:
                days_since_trade += 1
        else:
            days_since_trade += 1
        weights[t + 1] = current_w

    # OOS slice after warmup
    oos_slice = slice(warmup + 1, n_days)
    oos_dates = dates[oos_slice]
    oos_w = weights[oos_slice]
    oos_asset_rets = daily_rets[oos_slice]
    oos_bench_rets = bench_rets[oos_slice]

    gross_port_rets = np.sum(oos_w * oos_asset_rets, axis=1)

    # Turnover & Dual Friction calculation
    prev_w = np.vstack([np.zeros((1, n_syms)), oos_w[:-1]])
    delta_w = oos_w - prev_w
    buy_turnover = np.sum(np.maximum(delta_w, 0.0), axis=1)
    sell_turnover = np.sum(np.maximum(-delta_w, 0.0), axis=1)

    fric = spec.friction
    buy_cost = buy_turnover * (fric.buy_fee_rate + fric.slippage_rate)
    sell_cost = sell_turnover * (fric.sell_fee_rate + fric.sell_tax_rate + fric.slippage_rate)
    net_port_rets = gross_port_rets - (buy_cost + sell_cost)

    n_oos = max(1, gross_port_rets.size)
    turnover_annual = float(np.sum(buy_turnover + sell_turnover) * (252.0 / n_oos) * 0.5)

    zero_metrics = _compute_equity_metrics(
        gross_port_rets,
        turnover_annual=turnover_annual,
        total_trades=total_trades,
        dates=oos_dates,
    )
    with_metrics = _compute_equity_metrics(
        net_port_rets,
        turnover_annual=turnover_annual,
        total_trades=total_trades,
        dates=oos_dates,
    )
    with_metrics["total_cost_drag_pct"] = round(
        zero_metrics["total_return_pct"] - with_metrics["total_return_pct"], 4
    )
    bench_metrics = _compute_equity_metrics(
        oos_bench_rets,
        turnover_annual=0.0,
        total_trades=1,
        dates=oos_dates,
    )

    excess = net_port_rets - oos_bench_rets
    if excess.size >= 5 and np.std(excess, ddof=1) > 1e-12:
        _, p_two = stats.ttest_1samp(excess, 0.0)
        p_val = float(p_two / 2.0) if float(np.mean(excess)) > 0 else float(1.0 - p_two / 2.0)
    else:
        p_val = 0.50

    return {
        "params": {
            "lookback_days": int(lookback_days),
            "min_hold_days": int(hold_gap),
            "top_k": int(k_pick),
            "vol_penalty": round(float(vol_penalty), 3),
        },
        "zero_friction": zero_metrics,
        "with_friction": with_metrics,
        "benchmark": {"symbol": benchmark_symbol, **bench_metrics},
        "net_returns": net_port_rets,
        "bench_returns": oos_bench_rets,
        "turnover_annual": round(turnover_annual, 4),
        "p_value": round(min(1.0, max(1e-4, p_val)), 4),
    }


def _halton_sequence(index: int, base: int) -> float:
    f = 1.0
    r = 0.0
    i = index + 1
    while i > 0:
        f /= base
        r += f * (i % base)
        i //= base
    return r


class StrategyEvolutionAdapter:
    """Dual-mode strategy optimizer: Mode A (QuantDinger MCP/REST) vs Mode B (Local Fallback)."""

    def __init__(
        self,
        *,
        registry: CandidateRegistry | None = None,
        quantdinger_base_url: str | None = None,
        quantdinger_agent_token: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.registry = registry
        self.quantdinger_base_url = (
            quantdinger_base_url
            if quantdinger_base_url is not None
            else os.environ.get("QUANTDINGER_BASE_URL", "")
        ).strip()
        self.quantdinger_agent_token = (
            quantdinger_agent_token
            if quantdinger_agent_token is not None
            else os.environ.get("QUANTDINGER_AGENT_TOKEN", "")
        ).strip()
        self._http_client = http_client

    @property
    def mode(self) -> Literal["quantdinger_mcp", "local_fallback"]:
        return detect_evolution_mode(self.quantdinger_base_url, self.quantdinger_agent_token)

    def _call_quantdinger_remote(
        self,
        spec: HypothesisSpec,
        max_iterations: int,
    ) -> dict[str, Any]:
        url = f"{self.quantdinger_base_url.rstrip('/')}/api/agent/evolution/run"
        headers = {
            "Authorization": f"Bearer {self.quantdinger_agent_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "hypothesis": spec.model_dump(),
            "max_iterations": max_iterations,
            "require_dual_friction": True,
            "strict_pit": True,
            "live_order_execution_enabled": False,
        }
        if self._http_client is not None:
            resp = self._http_client.post(url, json=payload, headers=headers, timeout=15.0)
        else:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("QuantDinger endpoint returned non-dict JSON payload")
        return data

    def _run_local_fallback_evolution(
        self,
        spec: HypothesisSpec,
        *,
        max_iterations: int,
        ohlcv_panel: pd.DataFrame | None = None,
        seed: int = 42,
    ) -> tuple[CandidateRecord, list[dict[str, Any]], str]:
        if ohlcv_panel is None or ohlcv_panel.empty:
            panel = seed_local_factor_lab_panel(spec.symbols, spec.benchmark_symbol, n_days=360, seed=seed)
        else:
            panel = ohlcv_panel.copy()

        date_col = "trade_date" if "trade_date" in panel.columns else "timestamp"
        panel[date_col] = panel[date_col].astype(str).str.slice(0, 10)
        close_wide = panel.pivot_table(index=date_col, columns="symbol", values="close", aggfunc="last").sort_index()

        has_optuna = importlib.util.find_spec("optuna") is not None
        search_engine = "optuna_tpe_walk_forward" if has_optuna else "deterministic_halton_tpe_walk_forward"

        # Single-variable controlled search space around hypothesis defaults (fixed OOS warmup for fair CSCV PBO)
        fixed_warmup = 45
        trials_raw: list[dict[str, Any]] = []
        if has_optuna:
            import optuna  # pragma: no cover

            optuna.logging.set_verbosity(optuna.logging.WARNING)
            sampler = optuna.samplers.TPESampler(seed=seed)
            study = optuna.create_study(direction="maximize", sampler=sampler)

            def _objective(trial: Any) -> float:
                lb = trial.suggest_int("lookback_days", 10, 40, step=5)
                mh = trial.suggest_int("min_hold_days", max(2, spec.min_hold_days), max(5, spec.min_hold_days + 10), step=5)
                vp = trial.suggest_float("vol_penalty", 0.0, 1.0, step=0.25)
                res = _simulate_single_trial_walk_forward(
                    close_wide,
                    spec.symbols,
                    spec.benchmark_symbol,
                    spec,
                    lookback_days=lb,
                    min_hold_days=mh,
                    top_k=spec.top_k,
                    vol_penalty=vp,
                    warmup_bars=fixed_warmup,
                )
                trials_raw.append(res)
                return float(res["with_friction"]["sharpe"])

            study.optimize(_objective, n_trials=max_iterations)
        else:
            lookback_grid = [10, 15, 20, 30, 40]
            hold_base = max(5, spec.min_hold_days)
            hold_grid = [hold_base, hold_base + 5, hold_base + 10]
            vol_grid = [0.0, 0.25, 0.5, 0.75, 1.0]

            for idx in range(max_iterations):
                u1 = _halton_sequence(idx, 2)
                u2 = _halton_sequence(idx, 3)
                u3 = _halton_sequence(idx, 5)
                lb = lookback_grid[min(len(lookback_grid) - 1, int(u1 * len(lookback_grid)))]
                mh = hold_grid[min(len(hold_grid) - 1, int(u2 * len(hold_grid)))]
                vp = vol_grid[min(len(vol_grid) - 1, int(u3 * len(vol_grid)))]
                res = _simulate_single_trial_walk_forward(
                    close_wide,
                    spec.symbols,
                    spec.benchmark_symbol,
                    spec,
                    lookback_days=lb,
                    min_hold_days=mh,
                    top_k=spec.top_k,
                    vol_penalty=vp,
                    warmup_bars=fixed_warmup,
                )
                trials_raw.append(res)

        best_trial = max(trials_raw, key=lambda r: float(r["with_friction"]["sharpe"]))
        trial_matrix = np.vstack([t["net_returns"] for t in trials_raw])

        pbo_val = compute_pbo_cscv(trial_matrix, n_subsets=8)
        best_rets = best_trial["net_returns"]
        bench_rets = best_trial["bench_returns"]
        skew_val = float(stats.skew(best_rets)) if best_rets.size > 5 else 0.0
        kurt_val = float(stats.kurtosis(best_rets, fisher=False)) if best_rets.size > 5 else 3.0
        dsr_val = compute_deflated_sharpe_ratio(
            float(best_trial["with_friction"]["sharpe"]),
            n_obs=int(best_rets.size),
            n_trials=len(trials_raw),
            returns_skew=skew_val,
            returns_kurtosis=kurt_val,
        )
        fdr_res = compute_bh_fdr([float(t["p_value"]) for t in trials_raw], alpha=0.10)
        fdr_q = float(fdr_res["min_q_value"])
        boot_ci = compute_block_bootstrap_ci(best_rets, bench_rets, block_size=5, n_samples=400, seed=seed)

        backtest_payload = {
            "market": spec.market,
            "feature_count": spec.feature_count,
            "turnover_annual": best_trial["turnover_annual"],
            "max_turnover_annual": spec.max_turnover_annual,
            "min_hold_days": best_trial["params"]["min_hold_days"],
            "pit_compliant": spec.pit_required,
            "zero_friction": best_trial["zero_friction"],
            "with_friction": best_trial["with_friction"],
            "benchmark": best_trial["benchmark"],
            "bootstrap_ci": boot_ci,
            "pbo": pbo_val,
            "deflated_sharpe": dsr_val,
            "fdr_q_value": fdr_q,
            "indicators": spec.factors,
            "domain_justification": spec.domain_justification,
        }
        guardrail_report = validate_strategy_run(hypothesis=spec, backtest_result=backtest_payload)

        cand_id = f"cand-{spec.market.lower()}-{uuid.uuid4().hex[:10]}"
        candidate = CandidateRecord(
            candidate_id=cand_id,
            strategy_name=f"{spec.market}_{spec.single_variable_target}_challenger",
            market=spec.market,
            evolution_mode="local_fallback",
            role="challenger",
            hypothesis=spec.model_dump(),
            params=best_trial["params"],
            metrics={
                "zero_friction": best_trial["zero_friction"],
                "with_friction": best_trial["with_friction"],
                "benchmark": best_trial["benchmark"],
                "bootstrap_ci": boot_ci,
                "pbo": pbo_val,
                "deflated_sharpe": dsr_val,
                "fdr_q_value": fdr_q,
            },
            guardrail_report=guardrail_report,
            guardrail_passed=guardrail_report.passed,
            pbo=pbo_val,
            deflated_sharpe=dsr_val,
            fdr_q_value=fdr_q,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        trials_summary = [
            {
                "trial": i + 1,
                "params": t["params"],
                "zero_friction_sharpe": t["zero_friction"]["sharpe"],
                "with_friction_sharpe": t["with_friction"]["sharpe"],
                "with_friction_cagr": t["with_friction"]["cagr"],
                "turnover_annual": t["turnover_annual"],
                "p_value": t["p_value"],
            }
            for i, t in enumerate(trials_raw)
        ]
        return candidate, trials_summary, search_engine

    def run_evolution(
        self,
        prompt_or_spec: str | HypothesisSpec,
        *,
        market: Literal["TW", "US"] | None = None,
        overrides: dict[str, Any] | None = None,
        max_iterations: int = DEFAULT_MAX_EVOLUTION_ITERATIONS,
        ohlcv_panel: pd.DataFrame | None = None,
        seed: int = 42,
    ) -> EvolutionRunResult:
        """Execute dual-mode strategy evolution and register result strictly as Challenger."""
        spec = (
            prompt_or_spec
            if isinstance(prompt_or_spec, HypothesisSpec)
            else normalize_hypothesis(prompt_or_spec, market=market, overrides=overrides)
        )
        capped_iters = min(max(1, int(max_iterations)), DEFAULT_MAX_EVOLUTION_ITERATIONS)
        requested_mode = self.mode
        fallback_reason: str | None = None

        if requested_mode == "quantdinger_mcp":
            try:
                remote = self._call_quantdinger_remote(spec, capped_iters)
                remote_metrics = dict(remote.get("metrics") or remote)
                guardrail_report = validate_strategy_run(hypothesis=spec, backtest_result=remote_metrics)
                pbo_val = float(remote_metrics.get("pbo", 0.5))
                dsr_val = float(remote_metrics.get("deflated_sharpe", 0.0))
                fdr_val = float(remote_metrics.get("fdr_q_value", 1.0))
                cand = CandidateRecord(
                    candidate_id=str(remote.get("candidate_id") or f"cand-qd-{uuid.uuid4().hex[:10]}"),
                    strategy_name=str(remote.get("strategy_name") or f"{spec.market}_{spec.single_variable_target}_qd"),
                    market=spec.market,
                    evolution_mode="quantdinger_mcp",
                    role="challenger",
                    hypothesis=spec.model_dump(),
                    params=dict(remote.get("params") or {}),
                    metrics=remote_metrics,
                    guardrail_report=guardrail_report,
                    guardrail_passed=guardrail_report.passed,
                    pbo=pbo_val,
                    deflated_sharpe=dsr_val,
                    fdr_q_value=fdr_val,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
                if self.registry is not None:
                    cand = self.registry.register_candidate(cand)
                return EvolutionRunResult(
                    evolution_mode="quantdinger_mcp",
                    requested_mode="quantdinger_mcp",
                    search_engine="quantdinger_mcp_remote",
                    iterations_executed=int(remote.get("iterations_executed", capped_iters)),
                    max_iterations_cap=DEFAULT_MAX_EVOLUTION_ITERATIONS,
                    candidate=cand,
                    trials_summary=list(remote.get("trials_summary") or []),
                )
            except Exception as exc:
                fallback_reason = f"QuantDinger MCP 無法連線或回傳異常，已安全降級至本機 Factor Lab：{exc}"

        cand, trials_summary, engine = self._run_local_fallback_evolution(
            spec,
            max_iterations=capped_iters,
            ohlcv_panel=ohlcv_panel,
            seed=seed,
        )
        if self.registry is not None:
            cand = self.registry.register_candidate(cand)

        return EvolutionRunResult(
            evolution_mode="local_fallback",
            requested_mode=requested_mode,
            fallback_reason=fallback_reason,
            search_engine=engine,
            iterations_executed=len(trials_summary),
            max_iterations_cap=DEFAULT_MAX_EVOLUTION_ITERATIONS,
            candidate=cand,
            trials_summary=trials_summary,
        )
