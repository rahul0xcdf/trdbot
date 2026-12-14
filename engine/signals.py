"""
The Signal object — the ONE structure Telegram, the web desk, the journal and
the backtester all read. Built only by engine/decision.py; never recomputed.

Required fields and enums are checked by `validate()` (tests and the service
call it before anything is published). The JSON Schema in
docs/signal.schema.json mirrors this for the website (zod in web/src/lib/engine-types.ts).
"""

from __future__ import annotations

import math

DECISIONS = ("BUY CE", "BUY PE", "WAIT", "NO TRADE", "EXIT", "INVALIDATED")
# What the terminal and Telegram show (one per signal at a time; history is kept in analytics.signals):
#   WATCH       the context fits and price is near where the pattern could form
#   DEVELOPING  part of the pattern is in place
#   CONFIRMED   the underlying trigger fired, but the decision is not final (data not LIVE / waiting)
#   BUY CE / BUY PE   every gate passed — a PAPER trade (never a broker order)
#   WAIT / NO TRADE   confirmed but blocked, with the gate that blocked it
#   INVALIDATED the pattern failed;  CLOSED  its paper position was closed
STATES = ("WATCH", "DEVELOPING", "CONFIRMED", "BUY CE", "BUY PE", "WAIT", "NO TRADE", "INVALIDATED", "CLOSED")
VALIDATION = ("PROMOTED", "UNVALIDATED", "INSUFFICIENT EVIDENCE", "REJECTED")
STAGES = ("OPPORTUNITY", "DEVELOPING", "CONFIRMED", "CONTRACT_OK", "RISK_APPROVED", "INVALIDATED")
DIRECTIONS = ("BULLISH", "BEARISH")
REQUIRED = ("id", "instrument", "strategy", "direction", "market_regime", "timeframe_context", "entry_zone",
            "confirmation", "stop_loss", "targets", "invalidation", "risk_reward", "confidence", "status", "stage",
            "reasons", "gates", "data_quality", "generated_at")


class SignalError(ValueError):
    pass


def _finite(x) -> bool:
    return x is None or (isinstance(x, (int, float)) and math.isfinite(x))


def validate(sig: dict) -> dict:
    miss = [k for k in REQUIRED if k not in sig]
    if miss:
        raise SignalError(f"signal missing {miss}")
    if sig["status"] not in DECISIONS:
        raise SignalError(f"bad status {sig['status']!r}")
    if sig["stage"] not in STAGES:
        raise SignalError(f"bad stage {sig['stage']!r}")
    if "state" in sig and sig["state"] not in STATES:
        raise SignalError(f"bad state {sig['state']!r}")
    if sig.get("validation") is not None and sig["validation"] not in VALIDATION:
        raise SignalError(f"bad validation {sig['validation']!r}")
    if sig["status"] in ("BUY CE", "BUY PE") and sig.get("validation") == "REJECTED":
        raise SignalError("a strategy the backtest REJECTED can never produce a BUY")
    if sig["direction"] not in DIRECTIONS:
        raise SignalError(f"bad direction {sig['direction']!r}")
    if sig["instrument"] not in ("NIFTY", "SENSEX"):
        raise SignalError(f"instrument {sig['instrument']!r} out of scope")
    for k in ("risk_reward",):
        if not _finite(sig[k]):
            raise SignalError(f"{k} not finite")
    for t in sig["targets"]:
        if not _finite(t.get("price")):
            raise SignalError("target price not finite")
    if sig["status"] in ("BUY CE", "BUY PE"):
        if sig["stage"] != "RISK_APPROVED":
            raise SignalError("a BUY must be RISK_APPROVED")
        if not (sig.get("contract") and sig.get("risk", {}).get("ok")):
            raise SignalError("a BUY needs an approved contract and risk check")
        if sig["data_quality"].get("status") != "LIVE":
            raise SignalError("a BUY needs LIVE data")
        if sig.get("entry") is None or not sig["stop_loss"].get("price"):
            raise SignalError("a BUY needs an entry and a stop")
    return sig
