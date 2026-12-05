"""Short-Term Entry Signal Synthesizer translating multi-model quantiles & GARCH sigma into entry setups (EVAL-01)."""

from __future__ import annotations

from typing import Literal
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from workers.common.umac_schema import FiniteFloat, PredictResponse

TriggerConditionLiteral = Literal["Pullback Limit", "Breakout Confirmation", "Wait / No-Trade"]
DirectionLiteral = Literal["Long", "Short", "Neutral"]


class EntrySignal(BaseModel):
    """Structured short-term entry signal synthesized from multi-model quantile intervals and GARCH volatility."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    symbol: str = Field(min_length=1)
    timeframe: str = Field(min_length=1)
    current_price: FiniteFloat = Field(gt=0.0)
    direction: DirectionLiteral
    trigger_condition: TriggerConditionLiteral
    entry_timing_window: str
    entry_zone: tuple[FiniteFloat, FiniteFloat]
    target_zone: tuple[FiniteFloat, FiniteFloat]
    invalidation_stop: FiniteFloat = Field(gt=0.0)
    risk_reward_ratio: FiniteFloat = Field(ge=0.0)
    consensus_score: FiniteFloat = Field(ge=0.0, le=1.0)
    garch_volatility_pct: FiniteFloat = Field(ge=0.0)
    contributing_models: list[str]
    rationale: str
    disclaimer: str = (
        "QuantGlass Statistical Decision-Support Output Only — Not Financial Advice; No Automated Order Execution."
    )


class EntrySignalSynthesizer:
    """Translate multi-model UMAC quantile forecasts and GARCH volatility envelopes into short-term entry zones."""

    def __init__(
        self,
        min_consensus: float = 0.55,
        breakout_consensus: float = 0.72,
        min_rrr: float = 1.15,
    ) -> None:
        self.min_consensus = float(min_consensus)
        self.breakout_consensus = float(breakout_consensus)
        self.min_rrr = float(min_rrr)

    def synthesize(
        self,
        symbol: str,
        timeframe: str,
        current_price: float,
        predictions: list[PredictResponse],
    ) -> EntrySignal:
        if current_price <= 0.0 or not np.isfinite(current_price):
            raise ValueError(f"current_price must be positive and finite, got {current_price}")
        if not predictions:
            raise ValueError("At least one PredictResponse is required to synthesize an EntrySignal")

        p0 = float(current_price)
        model_ids = [p.model_id for p in predictions]

        # Extract step-1 and target-step (min(3, horizon)) quantiles across directional & probabilistic models
        step1_q10s: list[float] = []
        step1_q25s: list[float] = []
        step1_q50s: list[float] = []
        step1_q75s: list[float] = []
        step1_q90s: list[float] = []

        target_q10s: list[float] = []
        target_q25s: list[float] = []
        target_q50s: list[float] = []
        target_q75s: list[float] = []
        target_q90s: list[float] = []

        garch_sigmas: list[float] = []

        for pred in predictions:
            q_first = pred.quantiles[0]
            target_idx = min(2, len(pred.quantiles) - 1)
            q_target = pred.quantiles[target_idx]

            step1_q10s.append(float(q_first.q10))
            step1_q25s.append(float(q_first.q25))
            step1_q50s.append(float(q_first.q50))
            step1_q75s.append(float(q_first.q75))
            step1_q90s.append(float(q_first.q90))

            target_q10s.append(float(q_target.q10))
            target_q25s.append(float(q_target.q25))
            target_q50s.append(float(q_target.q50))
            target_q75s.append(float(q_target.q75))
            target_q90s.append(float(q_target.q90))

            if pred.volatility_forecast and len(pred.volatility_forecast) > 0:
                garch_sigmas.append(float(pred.volatility_forecast[0]))

        # Compute GARCH conditional 1-step return volatility sigma (fallback to empirical half-band / 1.2816)
        if garch_sigmas:
            sigma_ret = max(0.0015, float(np.median(garch_sigmas)))
        else:
            emp_spread = float(np.median(np.array(step1_q90s) - np.array(step1_q10s))) / max(1.0, p0)
            sigma_ret = max(0.0015, emp_spread / 2.5631)

        sigma_price = p0 * sigma_ret
        med_q50_target = float(np.median(target_q50s))
        expected_ret = (med_q50_target - p0) / p0

        # Directional agreement across models at target horizon
        model_rets = (np.asarray(target_q50s, dtype="float64") - p0) / p0
        if abs(expected_ret) < 1e-7:
            dir_agree = 0.5
        else:
            target_sign = 1.0 if expected_ret > 0 else -1.0
            agree_mask = np.sign(model_rets) == target_sign
            dir_agree = float(np.mean(agree_mask))

        # Interval pairwise overlap score (intersection over union of [q10, q90] at target step)
        inter_low = float(np.max(target_q10s))
        inter_high = float(np.min(target_q90s))
        union_low = float(np.min(target_q10s))
        union_high = float(np.max(target_q90s))
        union_span = max(1e-6, union_high - union_low)
        iou_score = max(0.0, (inter_high - inter_low) / union_span) if inter_high > inter_low else 0.25

        consensus_score = round(float(np.clip(0.65 * dir_agree + 0.35 * iou_score, 0.0, 1.0)), 4)

        med_q10_s1 = float(np.median(step1_q10s))
        med_q25_s1 = float(np.median(step1_q25s))
        med_q75_s1 = float(np.median(step1_q75s))
        med_q90_s1 = float(np.median(step1_q90s))

        med_q25_tgt = float(np.median(target_q25s))
        med_q75_tgt = float(np.median(target_q75s))
        med_q10_tgt = float(np.median(target_q10s))
        med_q90_tgt = float(np.median(target_q90s))

        # Evaluate long vs short vs wait
        if expected_ret >= 0.35 * sigma_ret and consensus_score >= self.min_consensus:
            direction: DirectionLiteral = "Long"
            if expected_ret >= 1.15 * sigma_ret and consensus_score >= self.breakout_consensus:
                trigger: TriggerConditionLiteral = "Breakout Confirmation"
                e_low = round(p0, 4)
                e_high = round(p0 + 0.25 * sigma_price, 4)
                window_str = "Step 1 (Immediate Breakout Bar Confirmation)"
                stop_lvl = round(max(0.01, min(e_low * 0.998, p0 - 1.10 * sigma_price)), 4)
            else:
                trigger = "Pullback Limit"
                e_low = round(max(0.01, min(p0 * 0.999, p0 - 0.45 * sigma_price)), 4)
                e_high = round(p0, 4)
                window_str = "Step 1..2 (Pullback Limit Window)"
                stop_lvl = round(max(0.01, min(e_low * 0.998, e_low - 0.55 * sigma_price)), 4)

            entry_mid = 0.5 * (e_low + e_high)
            t_low = round(max(e_high * 1.0005, med_q50_target), 4)
            t_high = round(max(t_low * 1.001, med_q90_tgt), 4)

            reward = 0.5 * (t_low + t_high) - entry_mid
            risk = max(1e-6, entry_mid - stop_lvl)
            rrr = round(max(0.0, reward / risk), 4)

            if rrr < self.min_rrr:
                direction = "Neutral"
                trigger = "Wait / No-Trade"
                window_str = "Hold / Wait for Higher RRR Setup"
        elif expected_ret <= -0.35 * sigma_ret and consensus_score >= self.min_consensus:
            direction = "Short"
            if abs(expected_ret) >= 1.15 * sigma_ret and consensus_score >= self.breakout_consensus:
                trigger = "Breakout Confirmation"
                e_low = round(max(0.01, p0 - 0.25 * sigma_price), 4)
                e_high = round(p0, 4)
                window_str = "Step 1 (Immediate Breakdown Bar Confirmation)"
                stop_lvl = round(max(e_high * 1.002, p0 + 1.10 * sigma_price), 4)
            else:
                trigger = "Pullback Limit"
                e_low = round(p0, 4)
                e_high = round(max(p0 * 1.001, p0 + 0.45 * sigma_price), 4)
                window_str = "Step 1..2 (Pullback Rally Limit Window)"
                stop_lvl = round(max(e_high * 1.002, e_high + 0.55 * sigma_price), 4)

            entry_mid = 0.5 * (e_low + e_high)
            t_high = round(min(e_low * 0.9995, med_q50_target), 4)
            t_low = round(max(0.01, min(t_high * 0.999, med_q10_tgt)), 4)

            reward = entry_mid - 0.5 * (t_low + t_high)
            risk = max(1e-6, stop_lvl - entry_mid)
            rrr = round(max(0.0, reward / risk), 4)

            if rrr < self.min_rrr:
                direction = "Neutral"
                trigger = "Wait / No-Trade"
                window_str = "Hold / Wait for Higher RRR Setup"
        else:
            direction = "Neutral"
            trigger = "Wait / No-Trade"
            window_str = "No-Trade (Insufficient Consensus or Edge vs Volatility)"
            e_low = round(max(0.01, p0 - 0.25 * sigma_price), 4)
            e_high = round(p0 + 0.25 * sigma_price, 4)
            t_low = round(max(0.01, min(med_q50_target, p0)), 4)
            t_high = round(max(t_low + 1e-4, max(med_q50_target, p0)), 4)
            stop_lvl = round(max(0.01, p0 - 1.35 * sigma_price), 4)
            rrr = round(abs(med_q50_target - p0) / max(1e-6, 1.35 * sigma_price), 4)

        rationale = (
            f"Across {len(predictions)} models ({', '.join(model_ids)}), median target q50 is {med_q50_target:.4f} "
            f"(expected return {expected_ret * 100.0:+.2f}%) against GARCH conditional 1-step volatility "
            f"{sigma_ret * 100.0:.2f}% (consensus={consensus_score:.2f}, RRR={rrr:.2f} -> {trigger})."
        )
        return EntrySignal(
            symbol=symbol,
            timeframe=timeframe,
            current_price=round(p0, 4),
            direction=direction,
            trigger_condition=trigger,
            entry_timing_window=window_str,
            entry_zone=(e_low, e_high),
            target_zone=(t_low, t_high),
            invalidation_stop=stop_lvl,
            risk_reward_ratio=rrr,
            consensus_score=consensus_score,
            garch_volatility_pct=round(sigma_ret * 100.0, 4),
            contributing_models=model_ids,
            rationale=rationale,
        )


def synthesize_entry_signal(
    symbol: str,
    timeframe: str,
    current_price: float,
    predictions: list[PredictResponse],
) -> EntrySignal:
    """Convenience functional entry point for EntrySignalSynthesizer."""
    return EntrySignalSynthesizer().synthesize(
        symbol=symbol,
        timeframe=timeframe,
        current_price=current_price,
        predictions=predictions,
    )
