"""
Strategy framework.

A strategy is a hypothesis with a mechanical test. It looks only at the
MarketContext (closed candles at time t) and returns Setups at one of four
stages:

  OPPORTUNITY  the context fits and price is near the area where the pattern
               could form (nothing has happened yet)
  DEVELOPING   part of the pattern is in place (e.g. the breakout candle closed,
               the retest has not happened)
  CONFIRMED    the trigger fired on the LAST closed 5-min candle (`fresh`); the
               underlying entry is that candle's close
  INVALIDATED  the pattern failed after forming

A CONFIRMED setup is still not a trade: the decision engine then checks the
option contract and the independent risk gate (engine/decision.py).

Stops sit beyond the structure that proves the idea wrong (plus a buffer),
never a fixed number of points. T1 is the FIRST valid zone in the way (the
nearest obstacle); T2 the next. If R:R to T1 is below the configured minimum
the setup is reported with a NO-TRADE reason — the entry is never moved further
away to manufacture R:R (the defect the audit found in modules/planner.py).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

import pandas as pd

from engine.clock import IST

STAGES = ("OPPORTUNITY", "DEVELOPING", "CONFIRMED", "INVALIDATED")
ENTRY_FROM = 9 * 60 + 45        # first bar CLOSE that may confirm an entry (after the opening range)
ENTRY_UNTIL = 14 * 60 + 45      # no new entries after this bar close


@dataclass
class Setup:
    instrument: str
    strategy: str
    direction: str                         # BULLISH | BEARISH
    stage: str
    t: str                                 # evaluation time (ISO)
    trigger: str                           # what has to / did happen, in words
    entry_zone: dict                       # {lo, hi}
    entry: float | None = None             # underlying price of the confirming close
    confirm_t: str | None = None           # open time of the confirming 5m bar
    fresh: bool = False                    # confirmed on the last closed bar
    stop: dict = field(default_factory=dict)        # {price, basis}
    targets: list[dict] = field(default_factory=list)  # [{price, basis}]
    risk_pts: float | None = None
    rr: float | None = None
    confirmation: list[dict] = field(default_factory=list)  # [{item, done}]
    invalidation: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    key: str = ""
    min_rr: float | None = None            # the R:R floor for THIS setup (scaled by the order flow)
    volume_x: float | None = None          # participation that proves THIS setup (× usual volume), when it is not
                                           # the trigger candle's own (absorption: the climax candles before it)

    def as_dict(self) -> dict:
        return asdict(self)


def closed_at(bar_open: pd.Timestamp, minutes: int = 5) -> pd.Timestamp:
    return bar_open + pd.Timedelta(minutes=minutes)


def in_window(bar_open: pd.Timestamp, minutes: int = 5) -> bool:
    c = closed_at(bar_open, minutes)
    m = c.hour * 60 + c.minute
    return ENTRY_FROM <= m <= ENTRY_UNTIL


def sgn(direction: str) -> int:
    return 1 if direction == "BULLISH" else -1


def targets(ctx, direction: str, entry: float, risk: float, min_rr: float) -> tuple[list[dict], float | None, str | None]:
    """T1 = the first obstacle in the way — a valid structure zone, or (with futures volume) a zone where the
    OPPOSITE side traded heavy volume and turned price, or a high-volume area; T2 = the next. Measured 2R/3R
    only when nothing is in the way. The reward therefore comes from the market, not from a fixed multiple."""
    from engine.analytics import orderflow as of
    s = sgn(direction)
    pool = ctx.zones["zones"]
    valid = [z for z in pool if z.score >= 35]
    if s > 0:
        obs = sorted([z for z in valid if z.lo > entry + 0.1 * risk], key=lambda z: z.lo)
        lv = [(z.lo, f"resistance {z.lo:,.0f}–{z.hi:,.0f} ({z.why})") for z in obs]
    else:
        obs = sorted([z for z in valid if z.hi < entry - 0.1 * risk], key=lambda z: -z.hi)
        lv = [(z.hi, f"support {z.lo:,.0f}–{z.hi:,.0f} ({z.why})") for z in obs]
    lv += [(p, why) for p, why in of.obstacles(getattr(ctx, "flow", None), direction, entry)
           if (p > entry + 0.1 * risk if s > 0 else p < entry - 0.1 * risk)]
    lv.sort(key=lambda x: x[0] if s > 0 else -x[0])
    # merge targets closer than 0.25R to each other
    out: list[dict] = []
    for p, why in lv:
        if out and abs(p - out[-1]["price"]) < 0.25 * risk:
            continue
        out.append({"price": round(p, 2), "basis": why})
        if len(out) == 2:
            break
    note = None
    if not out:
        out = [{"price": round(entry + s * 2 * risk, 2), "basis": "no valid zone in the way — measured 2R"},
               {"price": round(entry + s * 3 * risk, 2), "basis": "measured 3R"}]
        note = "no zone in the way: targets are measured multiples of risk"
    elif len(out) == 1:
        out.append({"price": round(out[0]["price"] + s * risk, 2), "basis": "T1 + 1R (no second zone)"})
    rr = abs(out[0]["price"] - entry) / risk if risk > 0 else None
    return out, (round(rr, 2) if rr is not None else None), note


class Strategy:
    id = "base"
    name = "Base"
    family = "trend"                      # trend | reversal | range | participation
    hypothesis = ""
    regimes: tuple[str, ...] = ()
    blocked_volatility: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()           # "real_volume" | "futures_oi" | "chain"
    entry_rule = ""
    stop_rule = ""
    target_rule = "T1 = first valid zone in the way, T2 = the next (measured 2R/3R when none)"
    exit_rule = "stop, T1, a 15m close back through the trigger level, or 15:15"
    min_rr = 1.5

    def meta(self) -> dict:
        return {"id": self.id, "name": self.name, "family": self.family, "hypothesis": self.hypothesis,
                "regimes": list(self.regimes), "blocked_volatility": list(self.blocked_volatility),
                "needs": list(self.needs), "entry": self.entry_rule, "stop": self.stop_rule,
                "targets": self.target_rule, "exit": self.exit_rule, "min_rr": self.min_rr}

    # eligibility ---------------------------------------------------------
    def missing(self, ctx) -> list[str]:
        out = []
        if "real_volume" in self.needs and not ctx.real_volume:
            out.append("no real volume for this instrument (index volume unavailable)")
        if "futures_oi" in self.needs and not (ctx.futures_oi and len(ctx.futures_oi) >= 6):
            out.append("no live futures-OI series (needs a broker feed)")
        if "chain" in self.needs and ctx.chain is None:
            out.append("no option chain")
        return out

    def eligible(self, ctx) -> tuple[bool, str]:
        miss = self.missing(ctx)
        if miss:
            return False, "UNAVAILABLE: " + "; ".join(miss)
        r = ctx.regime.get("regime")
        if self.regimes and r not in self.regimes:
            return False, f"regime {r} not in {', '.join(self.regimes)}"
        if ctx.regime.get("volatility") in self.blocked_volatility:
            return False, f"blocked in {ctx.regime.get('volatility')} volatility"
        return True, "eligible"

    def evaluate(self, ctx) -> list[Setup]:
        raise NotImplementedError

    # helpers -------------------------------------------------------------
    def setup(self, ctx, direction: str, stage: str, trigger: str, zone_lo: float, zone_hi: float,
              entry: float | None = None, confirm_bar: pd.Timestamp | None = None, stop: float | None = None,
              stop_basis: str = "", confirmation=None, invalidation=None, reasons=None, key_extra: str = "") -> Setup:
        s = Setup(instrument=ctx.instrument, strategy=self.id, direction=direction, stage=stage,
                  t=ctx.t.isoformat(), trigger=trigger, entry_zone={"lo": round(zone_lo, 2), "hi": round(zone_hi, 2)},
                  confirmation=confirmation or [], invalidation=invalidation or [], reasons=reasons or [])
        if entry is not None and stop is not None:
            risk = abs(entry - stop)
            s.entry, s.risk_pts = round(entry, 2), round(risk, 2)
            s.stop = {"price": round(stop, 2), "basis": stop_basis}
            if risk > 0:
                from engine.analytics import orderflow as of
                need, why = of.required_rr(getattr(ctx, "flow", None), direction, self.min_rr)
                s.min_rr = need
                tg, rr, note = targets(ctx, direction, entry, risk, need)
                s.targets, s.rr = tg, rr
                if note:
                    s.notes.append(note)
                if rr is not None and rr < need:
                    s.notes.append(f"R:R to the first obstacle is 1:{rr} (< 1:{need:g}; {why}) — no trade")
        if confirm_bar is not None:
            s.confirm_t = confirm_bar.isoformat()
            s.fresh = len(ctx.today5) > 0 and confirm_bar == ctx.today5.index[-1]
        day = ctx.t.date().isoformat()
        s.key = f"{ctx.instrument}|{self.id}|{direction}|{day}|{key_extra or round(zone_lo)}"
        return s


def day_bars_after(df: pd.DataFrame, t: pd.Timestamp) -> pd.DataFrame:
    return df[df.index > t]


def ist(y, m, d, hh, mm) -> pd.Timestamp:
    return pd.Timestamp(datetime(y, m, d, hh, mm), tz=IST)
