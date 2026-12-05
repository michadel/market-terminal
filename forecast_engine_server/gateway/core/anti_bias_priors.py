"""Structured Quant-Trading & TensorTrade Anti-Bias Prior Library."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gateway.core.hypothesis_spec import HypothesisSpec

CLICHE_INDICATOR_TOKENS: tuple[str, ...] = (
    "rsi",
    "macd",
    "kdj",
    "kd",
    "stochastic",
    "cci",
    "williams",
)


class PriorCheckItem(BaseModel):
    """Single structured quant-trading anti-bias check outcome."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    passed: bool
    severity: Literal["blocker", "warning", "info"]
    mechanism: str
    remediation: str


class AntiBiasPriorReport(BaseModel):
    """Structured report of all quant-trading & TensorTrade anti-bias checks."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    prior_checklist: list[PriorCheckItem] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def detect_cliche_indicators(
    factors: list[str] | None = None,
    indicators: list[str] | None = None,
    raw_prompt: str = "",
) -> list[str]:
    """Identify standard textbook technical indicators that require explicit domain justification."""
    detected: list[str] = []
    candidates = [*(factors or []), *(indicators or [])]
    for item in candidates:
        low = str(item).strip().lower()
        if not low:
            continue
        for token in CLICHE_INDICATOR_TOKENS:
            if (low == token or low.startswith(f"{token}_") or f"_{token}" in low) and item not in detected:
                detected.append(str(item))
                break

    prompt_low = raw_prompt.lower()
    for token in ("rsi", "macd", "kdj", "stochastic"):
        if token in prompt_low and token not in [d.lower() for d in detected]:
            detected.append(token.upper())
    return detected


def evaluate_anti_bias_priors(
    spec: HypothesisSpec | dict[str, Any],
    *,
    indicators: list[str] | None = None,
    uses_cointegration: bool | None = None,
    rolling_cointegration_enabled: bool = True,
    action_space_type: str = "discrete_target_weight_cooldown",
    has_overnight_gap_model: bool = True,
    causal_mechanism_note: str | None = None,
) -> AntiBiasPriorReport:
    """Evaluate a strategy hypothesis against 6 core quant-trading & TensorTrade anti-bias priors.

    Checks covered:
    1. Correlation vs causality & Point-in-Time lag discipline.
    2. Overnight gap / fat-tail / non-Wiener price diffusion assumption.
    3. Rolling cointegration structural decay check.
    4. Frictionless backtest fallacy (dual-friction + TW 0.3% sell tax).
    5. TensorTrade binary Buy/Sell/Hold (BSH) overtrading failure mode.
    6. Default RSI/MACD/KDJ cliché rejection unless domain-justified.
    """
    if isinstance(spec, HypothesisSpec):
        spec_dict = spec.model_dump()
    else:
        spec_dict = dict(spec)

    market = str(spec_dict.get("market", "TW")).upper()
    raw_prompt = str(spec_dict.get("raw_prompt", ""))
    factors = [str(f) for f in (spec_dict.get("factors") or [])]
    pit_required = bool(spec_dict.get("pit_required", True))
    min_hold_days = int(spec_dict.get("min_hold_days", 0))
    max_turnover = float(spec_dict.get("max_turnover_annual", 99.0))
    friction = dict(spec_dict.get("friction") or {})
    require_dual = bool(friction.get("require_dual_friction", False))
    buy_fee = float(friction.get("buy_fee_rate", 0.0))
    sell_fee = float(friction.get("sell_fee_rate", 0.0))
    sell_tax = float(friction.get("sell_tax_rate", 0.0))
    justification = (causal_mechanism_note or spec_dict.get("domain_justification") or "").strip()

    checks: list[PriorCheckItem] = []

    # 1. Correlation vs Causality & Point-in-Time discipline
    corr_passed = pit_required
    checks.append(
        PriorCheckItem(
            id="correlation_vs_causality",
            name="相關性與因果性檢查（Point-in-Time 滯後紀律）",
            passed=corr_passed,
            severity="blocker" if not corr_passed else "info",
            mechanism=(
                "純價格共變關係在樣本外會因市場結構改變而失效；唯有強制使用公告日/取得日 <= 決策日之 Point-in-Time 資料，"
                "才能避免將未來財報或當日收盤後資訊混入特徵。"
            ),
            remediation="啟用 pit_required=True，並明確陳述單一核心變因之經濟或市場微結構因果機制。",
        )
    )

    # 2. Overnight Gap / Non-Wiener diffusion check
    gap_passed = bool(has_overnight_gap_model)
    checks.append(
        PriorCheckItem(
            id="overnight_gap_non_wiener",
            name="隔夜跳空與非 Wiener 擴散檢查",
            passed=gap_passed,
            severity="blocker" if not gap_passed else "info",
            mechanism=(
                "股市日報酬具備厚尾、波動叢聚與隔夜開盤跳空（跳躍過程），台股亦受 10% 漲跌幅限制截斷，"
                "不可假設為連續無跳空之幾何布朗運動，否則會系統性低估下檔風險與停損滑價。"
            ),
            remediation="回測與部位控管必須納入開盤跳空與厚尾分位數區間，禁止以常態連續擴散假設計算保證金或停損價。",
        )
    )

    # 3. Rolling Cointegration Decay check
    inferred_coint = uses_cointegration if uses_cointegration is not None else any(
        kw in (raw_prompt.lower() + " " + " ".join(factors).lower())
        for kw in ("coint", "共整合", "配對", "pair", "spread")
    )
    coint_passed = (not inferred_coint) or rolling_cointegration_enabled
    checks.append(
        PriorCheckItem(
            id="rolling_cointegration_decay",
            name="滾動共整合結構衰減檢查",
            passed=coint_passed,
            severity="blocker" if not coint_passed else ("warning" if inferred_coint else "info"),
            mechanism=(
                "跨標的共整合關係會隨產業競爭與總經利率政體轉移而退化；若以全樣本靜態共整合檢定決定價差均值，"
                "將引入前視偏差並於結構斷裂時承受單邊擴張虧損。"
            ),
            remediation="改採滾動視窗重估共整合向量與半衰期，並設定結構斷裂停損門檻。",
        )
    )

    # 4. Frictionless Fallacy check
    tw_tax_ok = True if market != "TW" else (sell_tax >= 0.003 - 1e-9)
    friction_ok = require_dual and (buy_fee > 0.0) and (sell_fee > 0.0) and tw_tax_ok
    checks.append(
        PriorCheckItem(
            id="frictionless_fallacy",
            name="零摩擦謬誤與台股 0.3% 證交稅檢查",
            passed=friction_ok,
            severity="blocker",
            mechanism=(
                "忽略雙向手續費、滑價與台股賣出 0.3% 證券交易稅會使高頻換股策略呈現虛假正期望值；"
                "必須同時並列 0% 摩擦與真實摩擦報酬率以量化交易成本拖累。"
            ),
            remediation="設定 require_dual_friction=True，並補齊買賣手續費、滑價與台股 0.003 賣出證交稅。",
        )
    )

    # 5. TensorTrade BSH Overtrading Warning
    bsh_ok = (min_hold_days >= 2) and (max_turnover <= 12.0) and (action_space_type != "unconstrained_binary_bsh")
    checks.append(
        PriorCheckItem(
            id="bsh_overtrading",
            name="TensorTrade BSH 過度交易抑制檢查",
            passed=bsh_ok,
            severity="blocker",
            mechanism=(
                "無冷卻期限制的二元 Buy/Sell/Hold 動作空間在日頻雜訊下會頻繁翻倉，"
                "導致台股單邊 0.3% 證交稅與手續費迅速侵蝕本金；改採離散目標權重與最短持有天數冷卻期可強制限制換手率。"
            ),
            remediation="設定 min_hold_days >= 5、年化週轉率上限 <= 4.0~12.0，並使用離散目標倉位動作空間。",
        )
    )

    # 6. Default RSI/MACD/KDJ Cliché Rejection unless domain-justified
    cliche_found = detect_cliche_indicators(factors=factors, indicators=indicators, raw_prompt=raw_prompt)
    has_valid_justification = len(justification) >= 15 and not any(
        generic in justification.lower() for generic in ("因為常用", "大家都在用", "試試看", "just test")
    )
    cliche_ok = (len(cliche_found) == 0) or has_valid_justification
    checks.append(
        PriorCheckItem(
            id="cliche_indicator_rejection",
            name="預設陳腔技術指標（RSI/MACD/KDJ）排除檢查",
            passed=cliche_ok,
            severity="blocker",
            mechanism=(
                "未經政體條件化或微結構假設支撐的預設 RSI、MACD、KDJ 指標屬於公開擁擠訊號，"
                "在計入交易成本後缺乏穩定樣本外超額報酬，僅會增加多重檢定過擬合風險。"
            ),
            remediation=(
                f"移除預設指標 ({', '.join(cliche_found) or 'RSI/MACD'})，改用基本面/籌碼/波動率因子，"
                "或提供具體且可驗證之市場微結構領域依據（至少 15 字說明因果機制）。"
            ),
        )
    )

    blocked_reasons = [
        f"[{c.id}] {c.name}: {c.remediation}" for c in checks if not c.passed and c.severity == "blocker"
    ]
    warnings = [
        f"[{c.id}] {c.name}: {c.mechanism}" for c in checks if (not c.passed and c.severity == "warning") or (c.passed and c.severity == "warning")
    ]
    return AntiBiasPriorReport(
        passed=len(blocked_reasons) == 0,
        prior_checklist=checks,
        blocked_reasons=blocked_reasons,
        warnings=warnings,
    )
