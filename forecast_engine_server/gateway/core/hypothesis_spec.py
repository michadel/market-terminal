"""Structured Hypothesis Specification & Auto-Normalizer for QuantGlass Strategy Workbench."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

MarketLiteral = Literal["TW", "US"]
RebalanceFreqLiteral = Literal["D", "W", "M"]

TW_DEFAULT_BUY_FEE = 0.001425 * 0.6  # 0.000855
TW_DEFAULT_SELL_FEE = 0.001425 * 0.6  # 0.000855
TW_DEFAULT_SELL_TAX = 0.003  # 0.3% Taiwan securities transaction tax
TW_DEFAULT_SLIPPAGE = 0.0005

US_DEFAULT_BUY_FEE = 0.0005
US_DEFAULT_SELL_FEE = 0.0005
US_DEFAULT_SELL_TAX = 0.0
US_DEFAULT_SLIPPAGE = 0.0005

MAX_ALLOWED_FEATURES = 12
DEFAULT_MAX_TURNOVER_ANNUAL = 4.0
DEFAULT_MIN_HOLD_DAYS = 5

TW_SYMBOL_ALIASES: dict[str, str] = {
    "台積電": "2330.TW",
    "tsmc": "2330.TW",
    "聯發科": "2454.TW",
    "鴻海": "2317.TW",
    "台達電": "2308.TW",
    "富邦金": "2881.TW",
    "國泰金": "2882.TW",
    "中華電": "2412.TW",
    "廣達": "2382.TW",
    "元大台灣50": "0050.TW",
    "0050": "0050.TW",
}

US_SYMBOL_ALIASES: dict[str, str] = {
    "apple": "AAPL",
    "蘋果": "AAPL",
    "nvidia": "NVDA",
    "輝達": "NVDA",
    "microsoft": "MSFT",
    "微軟": "MSFT",
    "tesla": "TSLA",
    "特斯拉": "TSLA",
    "spy": "SPY",
    "qqq": "QQQ",
}

FACTOR_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("動能", "momentum", "mom", "趨勢"), "momentum_20d"),
    (("波動", "volatility", "vol", "atr"), "volatility_20d"),
    (("價值", "本益比", "pe", "pb", "淨值比", "value"), "value_pe"),
    (("品質", "roe", "毛利", "quality", "gross_margin"), "quality_roe"),
    (("營收", "revenue", "yoy"), "revenue_yoy"),
    (("法人", "外資", "投信", "籌碼", "institutional"), "institutional_net_buy"),
    (("rsi",), "rsi_14"),
    (("macd",), "macd_signal"),
    (("kd", "kdj", "stochastic"), "stochastic_kd"),
]


class FrictionConfig(BaseModel):
    """Explicit dual-friction specification covering buy/sell fees, TW 0.3% tax, and slippage."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    market: MarketLiteral
    buy_fee_rate: float = Field(ge=0.0, le=0.05)
    sell_fee_rate: float = Field(ge=0.0, le=0.05)
    sell_tax_rate: float = Field(ge=0.0, le=0.05)
    slippage_rate: float = Field(ge=0.0, le=0.05)
    require_dual_friction: bool = True


class WalkForwardSplitConfig(BaseModel):
    """Chronological Walk-Forward evaluation split configuration with embargo gap."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    train_window_days: int = Field(default=252, ge=30)
    test_window_days: int = Field(default=63, ge=5)
    step_days: int = Field(default=21, ge=5)
    embargo_days: int = Field(default=5, ge=0)
    n_splits: int = Field(default=4, ge=2)


class HypothesisSpec(BaseModel):
    """Complete, falsifiable quantitative strategy hypothesis specification."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    hypothesis_id: str = Field(min_length=1)
    raw_prompt: str = Field(min_length=1)
    market: MarketLiteral
    symbols: list[str] = Field(min_length=1)
    benchmark_symbol: str = Field(min_length=1)
    single_variable_target: str = Field(min_length=1)
    changed_variables: list[str] = Field(default_factory=list)
    single_variable_enforced: bool = True
    factors: list[str] = Field(min_length=1)
    feature_count: int = Field(ge=1)
    max_features: int = Field(default=MAX_ALLOWED_FEATURES, ge=1, le=MAX_ALLOWED_FEATURES)
    max_turnover_annual: float = Field(default=DEFAULT_MAX_TURNOVER_ANNUAL, gt=0.0, le=50.0)
    min_hold_days: int = Field(default=DEFAULT_MIN_HOLD_DAYS, ge=0)
    rebalance_freq: RebalanceFreqLiteral = "M"
    top_k: int = Field(default=10, ge=1, le=50)
    friction: FrictionConfig
    walk_forward: WalkForwardSplitConfig = Field(default_factory=WalkForwardSplitConfig)
    pit_required: bool = True
    domain_justification: str | None = None
    null_hypothesis: str = Field(min_length=1)
    alternative_hypothesis: str = Field(min_length=1)
    auto_filled_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def default_friction_for_market(market: MarketLiteral) -> FrictionConfig:
    """Return canonical market friction parameters including Taiwan 0.3% securities transaction tax."""
    if market == "TW":
        return FrictionConfig(
            market="TW",
            buy_fee_rate=TW_DEFAULT_BUY_FEE,
            sell_fee_rate=TW_DEFAULT_SELL_FEE,
            sell_tax_rate=TW_DEFAULT_SELL_TAX,
            slippage_rate=TW_DEFAULT_SLIPPAGE,
            require_dual_friction=True,
        )
    return FrictionConfig(
        market="US",
        buy_fee_rate=US_DEFAULT_BUY_FEE,
        sell_fee_rate=US_DEFAULT_SELL_FEE,
        sell_tax_rate=US_DEFAULT_SELL_TAX,
        slippage_rate=US_DEFAULT_SLIPPAGE,
        require_dual_friction=True,
    )


def default_benchmark_for_market(market: MarketLiteral) -> str:
    """Return the mandatory Buy-and-Hold benchmark symbol for the target market."""
    return "0050.TW" if market == "TW" else "SPY"


def _detect_market(raw_prompt: str, explicit_market: str | None) -> tuple[MarketLiteral, bool]:
    if explicit_market in ("TW", "US"):
        return explicit_market, False  # type: ignore[return-value]
    lower = raw_prompt.lower()
    tw_hits = any(
        tok in lower
        for tok in ("台積電", "台股", "台灣", "0050", ".tw", "加權", "聯發科", "鴻海", "營收", "三大法人")
    ) or bool(re.search(r"\b\d{4}\b", raw_prompt))
    us_hits = any(
        tok in lower for tok in ("spy", "qqq", "aapl", "nvda", "msft", "tsla", "美股", "nasdaq", "s&p")
    )
    if tw_hits and not us_hits:
        return "TW", True
    if us_hits and not tw_hits:
        return "US", True
    return "TW", True


def _extract_symbols(raw_prompt: str, market: MarketLiteral) -> tuple[list[str], bool]:
    lower = raw_prompt.lower()
    found: list[str] = []

    if market == "TW":
        for alias, sym in TW_SYMBOL_ALIASES.items():
            if alias in lower and sym not in found:
                found.append(sym)
        for match in re.findall(r"\b(\d{4})(?:\.TW)?\b", raw_prompt, flags=re.IGNORECASE):
            cand = f"{match}.TW"
            if cand not in found:
                found.append(cand)
        if not found:
            return ["2330.TW", "2317.TW", "2454.TW", "2308.TW", "2881.TW"], True
        return found, False

    for alias, sym in US_SYMBOL_ALIASES.items():
        if alias in lower and sym not in found:
            found.append(sym)
    for match in re.findall(r"\b([A-Z]{2,5})\b", raw_prompt):
        if match not in {"TW", "US", "PE", "PB", "ROE", "RSI", "MACD", "KDJ", "ETF", "PPO"}:
            if match not in found:
                found.append(match)
    if not found:
        return ["AAPL", "MSFT", "NVDA", "AMZN", "META"], True
    return found, False


def _extract_factors(raw_prompt: str, market: MarketLiteral) -> tuple[list[str], bool]:
    lower = raw_prompt.lower()
    extracted: list[str] = []
    for keywords, canonical in FACTOR_KEYWORDS:
        if any(kw in lower for kw in keywords) and canonical not in extracted:
            extracted.append(canonical)
    if extracted:
        return extracted, False
    defaults = (
        ["momentum_20d", "volatility_20d", "revenue_yoy"]
        if market == "TW"
        else ["momentum_20d", "volatility_20d", "quality_roe"]
    )
    return defaults, True


def normalize_hypothesis(
    raw_prompt: str,
    market: MarketLiteral | None = None,
    overrides: dict[str, Any] | None = None,
) -> HypothesisSpec:
    """Expand an arbitrary or underspecified prompt into a complete, auditable HypothesisSpec.

    Every missing constraint (friction model, TW 0.3% sell tax, Buy-and-Hold baseline 0050.TW/SPY,
    Walk-Forward chronological split, single-variable target, max_features <= 12,
    max_turnover_annual, min_hold_days) is populated deterministically and recorded in
    ``auto_filled_fields``.
    """
    prompt = (raw_prompt or "").strip()
    if not prompt:
        raise ValueError("raw_prompt 不可為空白字串。")

    ovr = dict(overrides or {})
    explicit_market = ovr.get("market") or market
    resolved_market, market_inferred = _detect_market(prompt, explicit_market)

    auto_filled: list[str] = []
    warnings: list[str] = []

    if market_inferred and "market" not in ovr and market is None:
        auto_filled.append("market")

    if "symbols" in ovr and ovr["symbols"]:
        symbols = [str(s).strip() for s in ovr["symbols"] if str(s).strip()]
    else:
        symbols, sym_defaulted = _extract_symbols(prompt, resolved_market)
        if sym_defaulted:
            auto_filled.append("symbols")

    if "benchmark_symbol" in ovr and ovr["benchmark_symbol"]:
        benchmark_symbol = str(ovr["benchmark_symbol"]).strip()
    else:
        benchmark_symbol = default_benchmark_for_market(resolved_market)
        auto_filled.append("benchmark_symbol")

    if "factors" in ovr and ovr["factors"]:
        factors = [str(f).strip() for f in ovr["factors"] if str(f).strip()]
    else:
        factors, fac_defaulted = _extract_factors(prompt, resolved_market)
        if fac_defaulted:
            auto_filled.append("factors")

    feature_count = int(ovr["feature_count"]) if "feature_count" in ovr else len(factors)
    if "feature_count" not in ovr:
        auto_filled.append("feature_count")

    max_features = int(ovr.get("max_features", MAX_ALLOWED_FEATURES))
    if "max_features" not in ovr:
        auto_filled.append("max_features")

    if "single_variable_target" in ovr and ovr["single_variable_target"]:
        single_variable_target = str(ovr["single_variable_target"]).strip()
    else:
        single_variable_target = factors[0]
        auto_filled.append("single_variable_target")

    if "changed_variables" in ovr and ovr["changed_variables"] is not None:
        changed_variables = [str(v).strip() for v in ovr["changed_variables"] if str(v).strip()]
    else:
        changed_variables = [single_variable_target]
        auto_filled.append("changed_variables")

    single_variable_enforced = bool(ovr.get("single_variable_enforced", True))
    if "single_variable_enforced" not in ovr:
        auto_filled.append("single_variable_enforced")

    if "friction" in ovr and isinstance(ovr["friction"], (dict, FrictionConfig)):
        raw_fric = ovr["friction"]
        friction = (
            raw_fric
            if isinstance(raw_fric, FrictionConfig)
            else FrictionConfig.model_validate({"market": resolved_market, **raw_fric})
        )
    else:
        friction = default_friction_for_market(resolved_market)
        auto_filled.append("friction")
        if resolved_market == "TW":
            auto_filled.append("friction.tw_sell_tax_0.003")

    if "walk_forward" in ovr and isinstance(ovr["walk_forward"], (dict, WalkForwardSplitConfig)):
        raw_wf = ovr["walk_forward"]
        walk_forward = (
            raw_wf
            if isinstance(raw_wf, WalkForwardSplitConfig)
            else WalkForwardSplitConfig.model_validate(raw_wf)
        )
    else:
        walk_forward = WalkForwardSplitConfig()
        auto_filled.append("walk_forward")

    max_turnover_annual = float(ovr.get("max_turnover_annual", DEFAULT_MAX_TURNOVER_ANNUAL))
    if "max_turnover_annual" not in ovr:
        auto_filled.append("max_turnover_annual")

    min_hold_days = int(ovr.get("min_hold_days", DEFAULT_MIN_HOLD_DAYS))
    if "min_hold_days" not in ovr:
        auto_filled.append("min_hold_days")

    rebalance_freq: RebalanceFreqLiteral = ovr.get("rebalance_freq", "M")
    if "rebalance_freq" not in ovr:
        auto_filled.append("rebalance_freq")

    top_k = int(ovr.get("top_k", min(10, max(1, len(symbols)))))
    if "top_k" not in ovr:
        auto_filled.append("top_k")

    pit_required = bool(ovr.get("pit_required", True))
    if "pit_required" not in ovr:
        auto_filled.append("pit_required")

    domain_justification = ovr.get("domain_justification")
    if domain_justification is not None:
        domain_justification = str(domain_justification).strip() or None

    target_desc = ", ".join(symbols[:3]) + (" 等標的" if len(symbols) > 3 else "")
    if "null_hypothesis" in ovr and ovr["null_hypothesis"]:
        null_hypothesis = str(ovr["null_hypothesis"]).strip()
    else:
        null_hypothesis = (
            f"H0（虛無假設）：在計入雙向手續費、滑價與"
            f"{'台股 0.3% 證交稅' if resolved_market == 'TW' else '美股交易成本'}後，"
            f"以單一核心變因 {single_variable_target} 篩選 {target_desc} 之樣本外風險調整後報酬"
            f"未優於買進持有基準 {benchmark_symbol}。"
        )
        auto_filled.append("null_hypothesis")

    if "alternative_hypothesis" in ovr and ovr["alternative_hypothesis"]:
        alternative_hypothesis = str(ovr["alternative_hypothesis"]).strip()
    else:
        alternative_hypothesis = (
            f"H1（對立假設）：在嚴格 Point-in-Time 無前視資料切分、最短持有 {min_hold_days} 日"
            f"與年化週轉率上限 {max_turnover_annual:.1f} 倍條件下，單一核心變因 {single_variable_target} "
            f"於 Walk-Forward 樣本外測試能取得優於 {benchmark_symbol} 之淨夏普值，且 PBO <= 0.50。"
        )
        auto_filled.append("alternative_hypothesis")

    if feature_count > max_features:
        warnings.append(
            f"特徵數量 {feature_count} 超過上限 {max_features}，送交 GuardrailValidator 時將被阻擋。"
        )
    if len(changed_variables) > 1:
        warnings.append(
            f"同時更動 {len(changed_variables)} 個變因 ({', '.join(changed_variables)})，違反單一變因控制原則。"
        )

    digest = hashlib.sha1(f"{prompt}|{resolved_market}|{','.join(symbols)}".encode("utf-8")).hexdigest()[:8]
    hypothesis_id = str(ovr.get("hypothesis_id") or f"hyp-{resolved_market.lower()}-{digest}-{uuid.uuid4().hex[:6]}")

    return HypothesisSpec(
        hypothesis_id=hypothesis_id,
        raw_prompt=prompt,
        market=resolved_market,
        symbols=symbols,
        benchmark_symbol=benchmark_symbol,
        single_variable_target=single_variable_target,
        changed_variables=changed_variables,
        single_variable_enforced=single_variable_enforced,
        factors=factors,
        feature_count=feature_count,
        max_features=max_features,
        max_turnover_annual=max_turnover_annual,
        min_hold_days=min_hold_days,
        rebalance_freq=rebalance_freq,
        top_k=top_k,
        friction=friction,
        walk_forward=walk_forward,
        pit_required=pit_required,
        domain_justification=domain_justification,
        null_hypothesis=null_hypothesis,
        alternative_hypothesis=alternative_hypothesis,
        auto_filled_fields=auto_filled,
        warnings=warnings,
    )
