"""
PLAN_LEVEL — trade the day plan's levels (engine/plan.py) when price actually acts on them.

  break     a 15-min candle CLOSES through a plan level (previous 15m close on the other side) in a
            direction the plan allows: with the 4H/1H/30m bias, or either way when the bias is
            two-sided. Entry = that close. Stop = back beyond the level (30m swing, 0.4–0.5 × 1H ATR).
  rejection with the bias only: a 15-min candle trades into the nearest opposing level and closes
            back away from it with a wick of ≥ 40 % of its range. Stop beyond the wick.

Targets are the next plan levels in the way, merged with the engine's zone / order-flow obstacles
(whichever comes first) — never a fixed multiple unless nothing is in the way. Everything still
goes through the 13 decision gates (higher timeframe, order flow, R:R, option liquidity, risk).
"""

from __future__ import annotations

import pandas as pd

from engine.strategies.base import Setup, Strategy, in_window, targets


class PlanLevel(Strategy):
    id = "PLAN_LEVEL"
    name = "Plan level break / rejection (4H·1H·30m)"
    family = "trend"
    hypothesis = ("With the 4H/1H/30m swing structure, a 15-min close through the nearest support/resistance — "
                  "or a rejection at it in the trend's direction — carries price to the next level.")
    entry_rule = ("break: 15m close through a plan level in the bias direction (both ways when two-sided); "
                  "rejection: 15m wick into the nearest opposing level and close back (bias direction only)")
    stop_rule = "back beyond the level: the 30m swing, clamped to 0.4–0.5 × 1H ATR; rejection: beyond the wick"
    target_rule = "the next plan levels / zones / volume obstacles in the way (measured 2R/3R only when none)"
    exit_rule = "stop, T1 (half) → trail to T2, a 15m close back through the level, or 15:15"

    def evaluate(self, ctx) -> list[Setup]:
        plan = getattr(ctx, "plan", None) or {}
        if not plan.get("levels") or not plan.get("bias"):
            return []
        f15 = ctx.today15
        b5 = ctx.today5
        if len(f15) < 2 or not len(b5):
            return []
        last_t = f15.index[-1]
        # act only on the 5-min close that completes a 15-min candle (fresh), never on a forming one
        if b5.index[-1] != last_t + pd.Timedelta(minutes=10):
            return []
        confirm_bar = b5.index[-1]
        if not in_window(confirm_bar):
            return []
        bar, prev = f15.iloc[-1], f15.iloc[-2]
        o, h, l, c, pc = (float(bar["Open"]), float(bar["High"]), float(bar["Low"]), float(bar["Close"]),
                          float(prev["Close"]))
        atr1 = float(plan.get("atr_1h") or 0) or max(ctx.atr_15m * 2, 1.0)
        buf = max(0.08 * atr1, c * 0.0002)
        bias = plan["bias"]["label"]
        levels = sorted(float(x["price"]) for x in plan["levels"])
        from engine.plan import stop_dist
        out: list[Setup] = []

        def finish(direction: str, entry: float, stop: float, level: float, trigger: str, kind: str, why: str):
            s = self.setup(ctx, direction, "CONFIRMED", trigger, level - buf, level + buf, entry=entry,
                           confirm_bar=confirm_bar, stop=stop, stop_basis=why,
                           confirmation=[{"item": trigger, "done": True}],
                           invalidation=[f"15m close back {'below' if direction == 'BULLISH' else 'above'} {level:,.0f}"],
                           reasons=[plan["bias"]["words"]], key_extra=f"{kind}{round(level)}")
            self._plan_targets(ctx, s, levels, level)
            out.append(s)

        # 1) break: previous 15m close on one side, this close beyond the level by the buffer
        for L in levels:
            if pc <= L + buf * 0.25 and c > L + buf and bias in ("BULLISH", "RANGE"):
                d = stop_dist(ctx.struct, L, atr1, below=True, buf=buf)
                finish("BULLISH", c, L - d, L, f"15m close {c:,.0f} above plan level {L:,.0f}", "B",
                       f"back below {L:,.0f} by 0.4–0.5 × 1H ATR / the 30m swing")
            elif pc >= L - buf * 0.25 and c < L - buf and bias in ("BEARISH", "RANGE"):
                d = stop_dist(ctx.struct, L, atr1, below=False, buf=buf)
                finish("BEARISH", c, L + d, L, f"15m close {c:,.0f} below plan level {L:,.0f}", "B",
                       f"back above {L:,.0f} by 0.4–0.5 × 1H ATR / the 30m swing")
        # 2) rejection with the bias
        rng = max(h - l, 1e-9)
        if bias == "BEARISH":
            above = [L for L in levels if h >= L - buf and c < L - buf and L - c <= 0.6 * atr1]
            if above and c < o and (h - max(o, c)) / rng >= 0.4:
                L = min(above, key=lambda x: abs(x - h))
                stop = max(h, L) + buf
                stop = max(stop, c + 0.35 * atr1)
                finish("BEARISH", c, stop, L, f"15m rejected at {L:,.0f} (high {h:,.0f}, close {c:,.0f})", "R",
                       f"above the rejection wick {h:,.0f}")
        elif bias == "BULLISH":
            below = [L for L in levels if l <= L + buf and c > L + buf and c - L <= 0.6 * atr1]
            if below and c > o and (min(o, c) - l) / rng >= 0.4:
                L = min(below, key=lambda x: abs(x - l))
                stop = min(l, L) - buf
                stop = min(stop, c - 0.35 * atr1)
                finish("BULLISH", c, stop, L, f"15m held {L:,.0f} (low {l:,.0f}, close {c:,.0f})", "R",
                       f"below the rejection wick {l:,.0f}")
        # one setup per direction: the nearest level wins
        best: dict[str, Setup] = {}
        for s in out:
            k = s.direction
            if k not in best or abs(s.entry - (s.entry_zone["lo"] + s.entry_zone["hi"]) / 2) < \
                    abs(best[k].entry - (best[k].entry_zone["lo"] + best[k].entry_zone["hi"]) / 2):
                best[k] = s
        return list(best.values())

    def _plan_targets(self, ctx, s: Setup, levels: list[float], level: float):
        """T1/T2 = the first two of: the next plan levels and the engine's zone / volume obstacles."""
        if s.entry is None or not s.risk_pts:
            return
        from engine.analytics import orderflow as of
        g = 1 if s.direction == "BULLISH" else -1
        risk = s.risk_pts
        need, why = of.required_rr(getattr(ctx, "flow", None), s.direction, self.min_rr)
        base, _, _ = targets(ctx, s.direction, s.entry, risk, need)
        cand = [(p, f"plan level {p:,.0f}") for p in levels if p != level and (p - s.entry) * g > 0.15 * risk]
        cand += [(t["price"], t["basis"]) for t in base if "measured" not in t["basis"] and "T1 + 1R" not in t["basis"]]
        cand.sort(key=lambda x: (x[0] - s.entry) * g)
        tg: list[dict] = []
        for p, basis in cand:
            if (p - s.entry) * g <= 0.15 * risk:
                continue
            if tg and abs(p - tg[-1]["price"]) < 0.25 * risk:
                continue
            tg.append({"price": round(p, 2), "basis": basis})
            if len(tg) == 2:
                break
        for m in (2, 3):
            if len(tg) >= 2:
                break
            x = round(s.entry + g * m * risk, 2)
            if not tg or (x - tg[-1]["price"]) * g > 0.25 * risk:
                tg.append({"price": x, "basis": f"measured {m}R (no level in the way)"})
        if len(tg) == 1:
            tg.append({"price": round(tg[0]["price"] + g * risk, 2), "basis": "T1 + 1R (no second level)"})
        s.targets = tg
        s.min_rr = need
        s.rr = round(abs(tg[0]["price"] - s.entry) / risk, 2) if tg else None
        s.notes = [n for n in s.notes if "R:R to the first obstacle" not in n and "no zone in the way" not in n]
        if s.rr is not None and s.rr < need:
            s.notes.append(f"R:R to the first obstacle is 1:{s.rr} (< 1:{need:g}; {why}) — no trade")
