"""
Strategy registry — 17 independently testable strategies.

  trend          HTF_TREND_CONTINUATION, EMA_PULLBACK, VWAP_PULLBACK_CONTINUATION, BREAKOUT_RETEST
  reversal       OPENING_RANGE_FAILURE, LIQUIDITY_SWEEP_RECLAIM, FAILED_BREAKDOWN_RECOVERY, FAILED_BREAKOUT_REJECTION
  range          VALUE_AREA_REJECTION, VWAP_MEAN_REVERSION, CPR_RANGE_EXPANSION
  participation  PRICE_OI_CONFIRMATION, OI_UNWINDING_REVERSAL (need a live futures-OI series),
                 VOLUME_EXPANSION_BREAKOUT, VOLUME_ZONE_REVERSAL (need index-futures volume)
  composite      REVERSAL_CONFIRMATION (zone + liquidity sweep + rejection + structure change + candle +
                 VWAP reclaim, with volume / futures OI / option chain as evidence when available)
  plan           PLAN_LEVEL (15m break of / rejection at the 4H·1H·30m plan levels — engine/plan.py)

`evaluate_all(ctx, enabled)` returns, per strategy, its eligibility and setups.
A strategy that is not eligible returns no setups and says why.
"""

from __future__ import annotations

from engine.strategies.base import STAGES, Setup, Strategy
from engine.strategies.range_ import (CprRangeExpansion, OiUnwindingReversal, PriceOiConfirmation, ValueAreaRejection,
                                      VolumeExpansionBreakout, VwapMeanReversion)
from engine.strategies.reversal import (FailedBreakdownRecovery, FailedBreakoutRejection, LiquiditySweepReclaim,
                                        OpeningRangeFailure)
from engine.strategies.reversal_confirm import ReversalConfirmation
from engine.strategies.trend import BreakoutRetest, EmaPullback, HtfTrendContinuation, VwapPullback
from engine.strategies.plan_level import PlanLevel
from engine.strategies.volume import VolumeZoneReversal

ALL: list[Strategy] = [
    HtfTrendContinuation(), EmaPullback(), VwapPullback(), BreakoutRetest(),
    OpeningRangeFailure(), LiquiditySweepReclaim(), FailedBreakdownRecovery(), FailedBreakoutRejection(),
    ValueAreaRejection(), VwapMeanReversion(), CprRangeExpansion(),
    PriceOiConfirmation(), OiUnwindingReversal(), VolumeExpansionBreakout(), VolumeZoneReversal(),
    ReversalConfirmation(), PlanLevel(),
]
BY_ID = {s.id: s for s in ALL}


def configure(min_rr: float | None = None, overrides: dict | None = None):
    """Apply config: a global min R:R and per-strategy overrides {id: {min_rr: …}}."""
    for s in ALL:
        if min_rr is not None:
            s.min_rr = float(min_rr)
        for k, v in ((overrides or {}).get(s.id) or {}).items():
            if hasattr(s, k):
                setattr(s, k, v)


def evaluate_all(ctx, enabled: set[str] | None = None) -> list[dict]:
    out = []
    for s in ALL:
        if enabled is not None and s.id not in enabled:
            out.append({"strategy": s.id, "family": s.family, "eligible": False, "why": "disabled in settings", "setups": []})
            continue
        ok, why = s.eligible(ctx)
        setups: list[Setup] = []
        if ok:
            try:
                setups = s.evaluate(ctx)
            except Exception as e:  # one broken strategy must not stop the others
                why = f"error: {type(e).__name__}: {e}"
                ok = False
        out.append({"strategy": s.id, "family": s.family, "eligible": ok, "why": why, "setups": setups})
    return out


__all__ = ["ALL", "BY_ID", "STAGES", "Setup", "Strategy", "configure", "evaluate_all"]
