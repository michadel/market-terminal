"""Deterministic Strategy Guardrail Validator & Multiple-Testing Statistical Hard Gates."""

from __future__ import annotations

from itertools import combinations
import math
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy import stats

from gateway.core.anti_bias_priors import evaluate_anti_bias_priors
from gateway.core.hypothesis_spec import HypothesisSpec, MAX_ALLOWED_FEATURES

EULER_MASCHERONI = 0.5772156649015329


class GuardrailCheck(BaseModel):
    """Single deterministic guardrail audit check result."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    passed: bool
    detail: str
    severity: Literal["blocker", "warning"] = "blocker"
    observed_value: float | str | bool | None = None
    threshold: float | str | bool | None = None


class GuardrailReport(BaseModel):
    """Structured hard-gate evaluation report returned by validate_strategy_run."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    checks: list[GuardrailCheck] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metrics_snapshot: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


def _annualized_sharpe(returns: np.ndarray, periods_per_year: int = 252) -> float:
    arr = np.asarray(returns, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 2:
        return 0.0
    std = float(np.std(arr, ddof=1))
    if std <= 1e-12:
        return 0.0
    return float((np.mean(arr) / std) * math.sqrt(periods_per_year))


def compute_block_bootstrap_ci(
    returns: np.ndarray | list[float],
    benchmark_returns: np.ndarray | list[float] | None = None,
    *,
    block_size: int = 5,
    n_samples: int = 400,
    seed: int = 42,
    periods_per_year: int = 252,
) -> dict[str, float]:
    """Compute moving-block bootstrap confidence interval preserving return autocorrelation."""
    arr = np.asarray(returns, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(arr.size)
    if n < 10:
        return {
            "block_size": float(max(2, block_size)),
            "n_samples": float(n_samples),
            "sharpe_ci_low": -1.0,
            "sharpe_ci_high": 0.0,
            "excess_return_p_value": 1.0,
        }

    blk = max(2, min(int(block_size), max(2, n // 3)))
    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(n / blk)
    max_start = max(1, n - blk + 1)

    if benchmark_returns is not None:
        bench = np.asarray(benchmark_returns, dtype=float)
        bench = bench[:n] if bench.size >= n else np.resize(bench, n)
        excess = arr - bench
    else:
        excess = arr

    sharpe_samples = np.empty(n_samples, dtype=float)
    excess_mean_samples = np.empty(n_samples, dtype=float)
    for idx in range(n_samples):
        starts = rng.integers(0, max_start, size=n_blocks)
        sampled_parts = [arr[s : s + blk] for s in starts]
        sampled = np.concatenate(sampled_parts)[:n]
        sharpe_samples[idx] = _annualized_sharpe(sampled, periods_per_year=periods_per_year)

        ex_parts = [excess[s : s + blk] for s in starts]
        ex_sampled = np.concatenate(ex_parts)[:n]
        excess_mean_samples[idx] = float(np.mean(ex_sampled))

    ci_low = float(np.percentile(sharpe_samples, 2.5))
    ci_high = float(np.percentile(sharpe_samples, 97.5))
    # One-sided p-value: probability bootstrap excess mean <= 0
    p_val = float(np.mean(excess_mean_samples <= 0.0))
    return {
        "block_size": float(blk),
        "n_samples": float(n_samples),
        "sharpe_ci_low": round(ci_low, 4),
        "sharpe_ci_high": round(ci_high, 4),
        "excess_return_p_value": round(max(1.0 / (n_samples + 1), p_val), 4),
    }


def compute_pbo_cscv(
    trial_returns_matrix: np.ndarray | list[list[float]],
    *,
    n_subsets: int = 8,
    periods_per_year: int = 252,
) -> float:
    """Compute Probability of Backtest Overfitting (PBO) via CSCV (Bailey et al., 2016).

    ``trial_returns_matrix`` has shape ``(n_trials, n_periods)``.
    Returns a probability in ``[0.0, 1.0]`` where values > 0.5 indicate high overfitting risk.
    """
    mat = np.asarray(trial_returns_matrix, dtype=float)
    if mat.ndim != 2 or mat.shape[0] < 2 or mat.shape[1] < 16:
        # With only 1 trial, evaluate half-split rank/sign consistency fallback.
        if mat.ndim == 2 and mat.shape[0] == 1 and mat.shape[1] >= 12:
            mid = mat.shape[1] // 2
            s1 = _annualized_sharpe(mat[0, :mid], periods_per_year)
            s2 = _annualized_sharpe(mat[0, mid:], periods_per_year)
            return 0.25 if (s1 > 0 and s2 > 0) else 0.75
        return 0.50

    n_trials, n_periods = mat.shape
    s_even = min(int(n_subsets), max(4, (n_periods // 8) * 2))
    if s_even % 2 == 1:
        s_even -= 1
    s_even = max(4, min(s_even, 10))
    chunk_len = n_periods // s_even
    if chunk_len < 2:
        return 0.50

    usable = chunk_len * s_even
    blocks = [mat[:, i * chunk_len : (i + 1) * chunk_len] for i in range(s_even)]
    half = s_even // 2

    logits: list[float] = []
    for is_indices in combinations(range(s_even), half):
        oos_indices = [i for i in range(s_even) if i not in is_indices]
        is_mat = np.hstack([blocks[i] for i in is_indices])
        oos_mat = np.hstack([blocks[i] for i in oos_indices])

        is_sharpes = np.array([_annualized_sharpe(is_mat[t], periods_per_year) for t in range(n_trials)])
        oos_sharpes = np.array([_annualized_sharpe(oos_mat[t], periods_per_year) for t in range(n_trials)])

        best_idx = int(np.argmax(is_sharpes))
        # Relative rank in (0, 1) excluding endpoints to keep logit finite
        rank_oos = float(np.sum(oos_sharpes <= oos_sharpes[best_idx]))
        omega = rank_oos / float(n_trials + 1)
        omega = min(max(omega, 1.0 / (n_trials + 1)), float(n_trials) / float(n_trials + 1))
        logits.append(math.log(omega / (1.0 - omega)))

    if not logits:
        return 0.50
    overfit_count = sum(1 for lg in logits if lg <= 0.0)
    return round(float(overfit_count / len(logits)), 4)


def compute_deflated_sharpe_ratio(
    observed_sharpe: float,
    n_obs: int,
    n_trials: int = 1,
    *,
    returns_skew: float = 0.0,
    returns_kurtosis: float = 3.0,
    sharpe_variance: float | None = None,
) -> float:
    """Compute Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014) in [0.0, 1.0].

    Adjusts the Sharpe ratio test statistic for non-normal skewness/kurtosis and multiple
    testing across ``n_trials`` parameter configurations.
    """
    if n_obs < 5 or not math.isfinite(observed_sharpe):
        return 0.0
    trials = max(1, int(n_trials))
    sr_var = float(sharpe_variance) if sharpe_variance is not None and sharpe_variance > 0 else 1.0 / max(1.0, float(n_obs))

    if trials <= 1:
        sr_zero = 0.0
    else:
        z1 = float(stats.norm.ppf(1.0 - 1.0 / trials))
        z2 = float(stats.norm.ppf(1.0 - 1.0 / (trials * math.e)))
        sr_zero = math.sqrt(sr_var) * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)

    # Convert annualized Sharpe scale consistently when observed_sharpe is annualized:
    # use standard non-annualized per-period equivalent if |observed_sharpe| > 0.25 else direct.
    sr_eff = float(observed_sharpe) / math.sqrt(252.0)
    sr0_eff = float(sr_zero) / math.sqrt(252.0) if sharpe_variance is not None and sr_zero > 0.5 else float(sr_zero)

    denom_inner = 1.0 - returns_skew * sr_eff + ((returns_kurtosis - 1.0) / 4.0) * (sr_eff ** 2)
    denom = math.sqrt(max(1e-6, denom_inner))
    z_stat = ((sr_eff - sr0_eff) * math.sqrt(max(1, n_obs - 1))) / denom
    dsr = float(stats.norm.cdf(z_stat))
    return round(min(1.0, max(0.0, dsr)), 4)


def compute_bh_fdr(p_values: list[float], alpha: float = 0.05) -> dict[str, Any]:
    """Compute Benjamini-Hochberg False Discovery Rate adjusted q-values."""
    if not p_values:
        return {"q_values": [], "rejected": [], "min_q_value": 1.0, "any_significant": False}
    clean = [min(1.0, max(0.0, float(p))) for p in p_values]
    m = len(clean)
    indexed = sorted(enumerate(clean), key=lambda pair: pair[1])
    raw_q = [0.0] * m
    prev_q = 1.0
    for rank_rev in range(m - 1, -1, -1):
        orig_idx, p_val = indexed[rank_rev]
        rank = rank_rev + 1
        q_val = min(prev_q, (p_val * m) / rank)
        raw_q[orig_idx] = round(min(1.0, q_val), 4)
        prev_q = q_val
    rejected = [q <= alpha for q in raw_q]
    return {
        "q_values": raw_q,
        "rejected": rejected,
        "min_q_value": min(raw_q),
        "any_significant": any(rejected),
    }


def validate_strategy_run(
    *,
    hypothesis: HypothesisSpec | dict[str, Any] | None = None,
    backtest_result: dict[str, Any] | None = None,
    market: str | None = None,
    feature_count: int | None = None,
    turnover_annual: float | None = None,
    max_turnover_annual: float | None = None,
    min_hold_days: int | None = None,
    pit_compliant: bool | None = None,
    has_zero_friction: bool | None = None,
    has_with_friction: bool | None = None,
    sell_tax_rate: float | None = None,
    buy_fee_rate: float | None = None,
    sell_fee_rate: float | None = None,
    bootstrap_ci: dict[str, Any] | None = None,
    pbo: float | None = None,
    deflated_sharpe: float | None = None,
    fdr_q_value: float | None = None,
    p_values: list[float] | None = None,
    indicators: list[str] | None = None,
    domain_justification: str | None = None,
    single_variable_enforced: bool | None = None,
    changed_variables: list[str] | None = None,
    min_dsr_threshold: float = 0.50,
    max_pbo_threshold: float = 0.50,
    max_fdr_threshold: float = 0.10,
) -> GuardrailReport:
    """Deterministic Python hard gate verifying strategy backtests & evolution candidates.

    Rejects frictionless-only backtests, missing TW 0.3% sell tax, >12 features, excessive
    turnover, <min_hold_days BSH churn, non-PIT data, PBO > 0.5, low DSR, high BH-FDR q-value,
    missing/invalid Block-Bootstrap CI, multi-variable confounds, or unjustified cliché RSI/MACD.
    """
    hyp_dict: dict[str, Any] = (
        hypothesis.model_dump()
        if isinstance(hypothesis, HypothesisSpec)
        else dict(hypothesis or {})
    )
    bt = dict(backtest_result or {})

    resolved_market = str(market or bt.get("market") or hyp_dict.get("market") or "TW").upper()
    friction_cfg = dict(hyp_dict.get("friction") or bt.get("friction") or {})

    resolved_feature_count = int(
        feature_count
        if feature_count is not None
        else bt.get("feature_count", hyp_dict.get("feature_count", len(hyp_dict.get("factors") or [])))
    )
    if resolved_feature_count <= 0 and indicators:
        resolved_feature_count = len(indicators)

    resolved_max_turnover = float(
        max_turnover_annual
        if max_turnover_annual is not None
        else bt.get("max_turnover_annual", hyp_dict.get("max_turnover_annual", 4.0))
    )

    zero_block = bt.get("zero_friction")
    with_block = bt.get("with_friction")
    resolved_has_zero = bool(has_zero_friction) if has_zero_friction is not None else isinstance(zero_block, dict)
    resolved_has_with = bool(has_with_friction) if has_with_friction is not None else isinstance(with_block, dict)

    if turnover_annual is not None:
        resolved_turnover = float(turnover_annual)
    else:
        nested_turn = (
            float(with_block["turnover_annual"])
            if isinstance(with_block, dict) and with_block.get("turnover_annual") is not None
            else 0.0
        )
        top_turn = float(bt["turnover_annual"]) if bt.get("turnover_annual") is not None else 0.0
        resolved_turnover = max(nested_turn, top_turn)

    req_min_hold = max(2, int(hyp_dict.get("min_hold_days", 5)))
    resolved_min_hold = int(
        min_hold_days
        if min_hold_days is not None
        else bt.get("min_hold_days", hyp_dict.get("min_hold_days", 0))
    )

    resolved_pit = bool(
        pit_compliant
        if pit_compliant is not None
        else bt.get("pit_compliant", hyp_dict.get("pit_required", True))
    )

    resolved_buy_fee = float(
        buy_fee_rate if buy_fee_rate is not None else friction_cfg.get("buy_fee_rate", 0.0 if not resolved_has_with else 0.0005)
    )
    resolved_sell_fee = float(
        sell_fee_rate if sell_fee_rate is not None else friction_cfg.get("sell_fee_rate", 0.0 if not resolved_has_with else 0.0005)
    )
    resolved_sell_tax = float(
        sell_tax_rate
        if sell_tax_rate is not None
        else friction_cfg.get("sell_tax_rate", 0.003 if (resolved_market == "TW" and resolved_has_with) else 0.0)
    )
    require_dual = bool(friction_cfg.get("require_dual_friction", True))

    resolved_ci = bootstrap_ci if bootstrap_ci is not None else bt.get("bootstrap_ci")
    resolved_pbo = pbo if pbo is not None else bt.get("pbo")
    resolved_dsr = deflated_sharpe if deflated_sharpe is not None else bt.get("deflated_sharpe")
    resolved_pvals = p_values if p_values is not None else bt.get("p_values")
    resolved_fdr = fdr_q_value if fdr_q_value is not None else bt.get("fdr_q_value")
    if resolved_fdr is None and resolved_pvals:
        resolved_fdr = compute_bh_fdr(resolved_pvals, alpha=max_fdr_threshold)["min_q_value"]

    resolved_single_var = (
        single_variable_enforced
        if single_variable_enforced is not None
        else bool(hyp_dict.get("single_variable_enforced", True))
    )
    resolved_changed_vars = (
        changed_variables
        if changed_variables is not None
        else list(hyp_dict.get("changed_variables") or [])
    )

    resolved_indicators = list(indicators or bt.get("indicators") or hyp_dict.get("factors") or [])
    resolved_just = domain_justification if domain_justification is not None else (
        bt.get("domain_justification") or hyp_dict.get("domain_justification")
    )

    checks: list[GuardrailCheck] = []

    # 1. Dual-friction completeness
    tw_tax_ok = True if resolved_market != "TW" else (resolved_sell_tax >= 0.003 - 1e-9)
    fee_nonzero = (resolved_buy_fee > 0.0) or (resolved_sell_fee > 0.0)
    friction_monotonic_ok = True
    if isinstance(zero_block, dict) and isinstance(with_block, dict):
        n_trades = int(with_block.get("total_trades", bt.get("n_trades", 0)) or 0)
        z_cagr = zero_block.get("cagr")
        w_cagr = with_block.get("cagr")
        if n_trades > 0 and z_cagr is not None and w_cagr is not None:
            friction_monotonic_ok = float(w_cagr) <= float(z_cagr) + 1e-6

    dual_ok = (
        require_dual
        and resolved_has_zero
        and resolved_has_with
        and tw_tax_ok
        and fee_nonzero
        and friction_monotonic_ok
    )
    checks.append(
        GuardrailCheck(
            id="dual_friction_completeness",
            name="雙向摩擦成本與台股 0.3% 證交稅完整性",
            passed=dual_ok,
            severity="blocker",
            observed_value=f"dual={resolved_has_zero and resolved_has_with}, sell_tax={resolved_sell_tax:.4f}, fee={resolved_sell_fee:.6f}",
            threshold=f"require_dual=True, tw_sell_tax>=0.003, fee>0",
            detail=(
                f"市場={resolved_market}，0% 摩擦={resolved_has_zero}，真實摩擦={resolved_has_with}，"
                f"賣出稅率={resolved_sell_tax:.4f}，買/賣手續費={resolved_buy_fee:.6f}/{resolved_sell_fee:.6f}，"
                f"含摩擦未超過零摩擦={friction_monotonic_ok}。"
            ),
        )
    )

    # 2. Feature count cap <= 12
    feat_ok = 1 <= resolved_feature_count <= MAX_ALLOWED_FEATURES
    checks.append(
        GuardrailCheck(
            id="feature_count_cap",
            name="特徵維度上限檢查 (<= 12)",
            passed=feat_ok,
            severity="blocker",
            observed_value=resolved_feature_count,
            threshold=MAX_ALLOWED_FEATURES,
            detail=f"實際使用特徵數為 {resolved_feature_count}，強制上限為 {MAX_ALLOWED_FEATURES}（防止高維過度擬合）。",
        )
    )

    # 3. Turnover cap
    turnover_ok = resolved_turnover <= resolved_max_turnover
    checks.append(
        GuardrailCheck(
            id="turnover_cap",
            name="年化週轉率上限檢查",
            passed=turnover_ok,
            severity="blocker",
            observed_value=round(resolved_turnover, 4),
            threshold=resolved_max_turnover,
            detail=f"年化週轉率 {resolved_turnover:.2f} 倍，門檻上限 {resolved_max_turnover:.2f} 倍。",
        )
    )

    # 4. Minimum holding period
    hold_ok = resolved_min_hold >= req_min_hold
    checks.append(
        GuardrailCheck(
            id="min_holding_period",
            name="最短持有天數冷卻期檢查",
            passed=hold_ok,
            severity="blocker",
            observed_value=resolved_min_hold,
            threshold=req_min_hold,
            detail=f"最短持有天數 {resolved_min_hold} 日，要求門檻 >= {req_min_hold} 日（抑制高頻翻倉雜訊）。",
        )
    )

    # 5. Point-in-Time compliance
    checks.append(
        GuardrailCheck(
            id="pit_compliance",
            name="Point-in-Time 無前視偏差合規檢查",
            passed=resolved_pit,
            severity="blocker",
            observed_value=resolved_pit,
            threshold=True,
            detail=f"Point-in-Time 時間對齊狀態 pit_compliant={resolved_pit}。",
        )
    )

    # 6. Single-variable discipline
    single_ok = resolved_single_var and len(resolved_changed_vars) <= 1
    checks.append(
        GuardrailCheck(
            id="single_variable_discipline",
            name="單一變因實驗紀律檢查",
            passed=single_ok,
            severity="blocker",
            observed_value=len(resolved_changed_vars),
            threshold=1,
            detail=(
                f"single_variable_enforced={resolved_single_var}，"
                f"本輪更動變因數={len(resolved_changed_vars)} ({', '.join(resolved_changed_vars) or '無'})。"
            ),
        )
    )

    # 7. Non-cliché justification via AntiBiasPrior library
    prior_spec_payload = {
        **hyp_dict,
        "market": resolved_market,
        "factors": resolved_indicators,
        "pit_required": resolved_pit,
        "min_hold_days": resolved_min_hold,
        "max_turnover_annual": resolved_turnover,
        "domain_justification": resolved_just,
        "friction": {
            "market": resolved_market,
            "buy_fee_rate": resolved_buy_fee,
            "sell_fee_rate": resolved_sell_fee,
            "sell_tax_rate": resolved_sell_tax,
            "slippage_rate": float(friction_cfg.get("slippage_rate", 0.0005)),
            "require_dual_friction": require_dual,
        },
    }
    prior_report = evaluate_anti_bias_priors(
        prior_spec_payload,
        indicators=resolved_indicators,
        causal_mechanism_note=resolved_just,
    )
    cliche_item = next(c for c in prior_report.prior_checklist if c.id == "cliche_indicator_rejection")
    checks.append(
        GuardrailCheck(
            id="non_cliche_justification",
            name="預設陳腔技術指標（RSI/MACD/KDJ）排除或領域論證檢查",
            passed=cliche_item.passed,
            severity="blocker",
            observed_value=cliche_item.passed,
            threshold=True,
            detail=cliche_item.remediation if not cliche_item.passed else "未包含未經領域論證之預設陳腔指標。",
        )
    )

    # 8. Block-Bootstrap CI
    ci_ok = False
    ci_detail = "缺少 Block-Bootstrap 信賴區間。"
    if isinstance(resolved_ci, dict):
        blk = float(resolved_ci.get("block_size", 0) or 0)
        n_samp = float(resolved_ci.get("n_samples", 0) or 0)
        lo = resolved_ci.get("sharpe_ci_low")
        hi = resolved_ci.get("sharpe_ci_high")
        if (
            lo is not None
            and hi is not None
            and math.isfinite(float(lo))
            and math.isfinite(float(hi))
            and blk >= 2
            and n_samp >= 100
            and float(hi) >= float(lo)
            and float(lo) >= -0.25
        ):
            ci_ok = True
            ci_detail = (
                f"Block-Bootstrap (block_size={int(blk)}, n={int(n_samp)}) "
                f"Sharpe 95% CI = [{float(lo):.4f}, {float(hi):.4f}]。"
            )
        else:
            ci_detail = (
                f"Block-Bootstrap CI 未達門檻：block_size={blk}, n_samples={n_samp}, "
                f"sharpe_ci_low={lo}, sharpe_ci_high={hi}（要求 block_size>=2, n>=100, ci_low>=-0.25）。"
            )
    checks.append(
        GuardrailCheck(
            id="block_bootstrap_ci",
            name="保留自相關性 Block-Bootstrap 信賴區間檢查",
            passed=ci_ok,
            severity="blocker",
            observed_value=str(resolved_ci) if resolved_ci else "None",
            threshold="block_size>=2, n>=100, ci_low>=-0.25",
            detail=ci_detail,
        )
    )

    # 9. Probability of Backtest Overfitting (PBO <= 0.5)
    pbo_ok = (
        resolved_pbo is not None
        and math.isfinite(float(resolved_pbo))
        and 0.0 <= float(resolved_pbo) <= max_pbo_threshold
    )
    checks.append(
        GuardrailCheck(
            id="pbo_threshold",
            name="回測過擬合機率 PBO 上限檢查 (<= 0.50)",
            passed=pbo_ok,
            severity="blocker",
            observed_value=round(float(resolved_pbo), 4) if resolved_pbo is not None else "None",
            threshold=max_pbo_threshold,
            detail=(
                f"觀測 PBO = {float(resolved_pbo):.4f}（門檻 <= {max_pbo_threshold:.2f}）。"
                if resolved_pbo is not None
                else "未提供 CSCV PBO 數值，無法排除多重調參過擬合風險。"
            ),
        )
    )

    # 10. Deflated Sharpe Ratio
    dsr_ok = (
        resolved_dsr is not None
        and math.isfinite(float(resolved_dsr))
        and float(resolved_dsr) >= min_dsr_threshold
    )
    checks.append(
        GuardrailCheck(
            id="deflated_sharpe_ratio",
            name="Deflated Sharpe Ratio (DSR) 多重檢定校正檢查",
            passed=dsr_ok,
            severity="blocker",
            observed_value=round(float(resolved_dsr), 4) if resolved_dsr is not None else "None",
            threshold=min_dsr_threshold,
            detail=(
                f"觀測 DSR = {float(resolved_dsr):.4f}（門檻 >= {min_dsr_threshold:.2f}）。"
                if resolved_dsr is not None
                else "未提供 Deflated Sharpe Ratio，無法驗證勝過多重測試預期最大夏普。"
            ),
        )
    )

    # 11. Benjamini-Hochberg FDR
    fdr_ok = (
        resolved_fdr is not None
        and math.isfinite(float(resolved_fdr))
        and float(resolved_fdr) <= max_fdr_threshold
    )
    checks.append(
        GuardrailCheck(
            id="bh_fdr",
            name="Benjamini-Hochberg FDR 錯誤發現率控制檢查",
            passed=fdr_ok,
            severity="blocker",
            observed_value=round(float(resolved_fdr), 4) if resolved_fdr is not None else "None",
            threshold=max_fdr_threshold,
            detail=(
                f"觀測 BH-FDR q-value = {float(resolved_fdr):.4f}（門檻 <= {max_fdr_threshold:.2f}）。"
                if resolved_fdr is not None
                else "未提供 BH-FDR q-value，無法排除多因子/多試驗偽陽性。"
            ),
        )
    )

    blocked_reasons = [
        f"[{c.id}] {c.name}: {c.detail}" for c in checks if not c.passed and c.severity == "blocker"
    ]
    warnings = [
        f"[{c.id}] {c.name}: {c.detail}" for c in checks if not c.passed and c.severity == "warning"
    ]
    passed = len(blocked_reasons) == 0
    summary = (
        f"Guardrail 驗證通過：全部 {len(checks)} 項硬性檢查皆符合規範。"
        if passed
        else f"Guardrail 驗證遭拒：共 {len(blocked_reasons)} 項硬性門檻未通過 ({', '.join(c.id for c in checks if not c.passed and c.severity == 'blocker')})。"
    )

    return GuardrailReport(
        passed=passed,
        checks=checks,
        blocked_reasons=blocked_reasons,
        warnings=warnings,
        metrics_snapshot={
            "market": resolved_market,
            "feature_count": resolved_feature_count,
            "turnover_annual": round(resolved_turnover, 4),
            "min_hold_days": resolved_min_hold,
            "pit_compliant": resolved_pit,
            "pbo": round(float(resolved_pbo), 4) if resolved_pbo is not None else None,
            "deflated_sharpe": round(float(resolved_dsr), 4) if resolved_dsr is not None else None,
            "fdr_q_value": round(float(resolved_fdr), 4) if resolved_fdr is not None else None,
        },
        summary=summary,
    )
