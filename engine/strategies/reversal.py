"""
Reversal strategies (5–8): trade AGAINST a move that has just failed — a break
that could not hold, or a sweep of resting stops that is immediately reclaimed.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from engine.clock import IST
from engine.strategies.base import Strategy, in_window

REVERSAL_REGIMES = ("RANGE_BOUND", "REVERSAL_TRANSITION", "UNCERTAIN", "BREAKOUT_TRANSITION")


class OpeningRangeFailure(Strategy):
    id = "OPENING_RANGE_FAILURE"
    name = "Opening range failure"
    family = "reversal"
    hypothesis = ("A move beyond the 9:15–9:45 opening range that cannot hold — the next 15m candle closes back "
                  "inside — traps the breakout traders; price rotates back across the range.")
    regimes = REVERSAL_REGIMES
    entry_rule = "price trades beyond the OR edge after 9:45, then a 15m close back inside the range (by 11:30)"
    stop_rule = "beyond the failed-break extreme + buffer"

    def evaluate(self, ctx):
        hi, lo, ok = ctx.or30.get("high"), ctx.or30.get("low"), ctx.or30.get("complete")
        b15, b5 = ctx.today15, ctx.today5
        if not ok or not hi or not lo or len(b15) < 3:
            return []
        d0 = ctx.t.date()
        or_end = pd.Timestamp(datetime(d0.year, d0.month, d0.day, 9, 45), tz=IST)
        cutoff = pd.Timestamp(datetime(d0.year, d0.month, d0.day, 11, 30), tz=IST)
        after = b15[(b15.index >= or_end) & (b15.index < cutoff)]
        out = []
        for g, edge in ((1, hi), (-1, lo)):
            poke = after[after["High"] > edge + ctx.buf() * 0.5] if g > 0 else after[after["Low"] < edge - ctx.buf() * 0.5]
            if not len(poke):
                continue
            pt = poke.index[0]
            post = after[after.index >= pt]
            back = post[post["Close"] < edge] if g > 0 else post[post["Close"] > edge]
            d = "BEARISH" if g > 0 else "BULLISH"
            reasons = [f"opening range {lo:,.0f}–{hi:,.0f}; traded {'above' if g > 0 else 'below'} {edge:,.0f} at {pt:%H:%M}"]
            conf = [{"item": f"trade beyond {edge:,.0f}", "done": True},
                    {"item": f"15m close back {'below' if g > 0 else 'above'} {edge:,.0f}", "done": bool(len(back))}]
            if not len(back):
                out.append(self.setup(ctx, d, "DEVELOPING", f"15m close back inside below {edge:,.0f}" if g > 0 else
                                      f"15m close back inside above {edge:,.0f}", min(edge, ctx.price), max(edge, ctx.price),
                                      confirmation=conf, reasons=reasons, key_extra=str(pt)))
                continue
            bt = back.index[0]
            confirm_5m = bt + pd.Timedelta(minutes=10)      # last 5m bar of that 15m candle
            if confirm_5m not in b5.index or not in_window(confirm_5m):
                continue
            seg = b15[(b15.index >= pt) & (b15.index <= bt)]
            ext = float(seg["High"].max()) if g > 0 else float(seg["Low"].min())
            stop = ext + ctx.buf() if g > 0 else ext - ctx.buf()
            out.append(self.setup(ctx, d, "CONFIRMED", f"failed {'breakout' if g > 0 else 'breakdown'} of the opening range",
                                  lo, hi, entry=float(back["Close"].iloc[0]), confirm_bar=confirm_5m, stop=stop,
                                  stop_basis=f"beyond the failed-break extreme {ext:,.0f}", confirmation=conf,
                                  invalidation=[f"15m close back {'above' if g > 0 else 'below'} {edge:,.0f}"],
                                  reasons=reasons, key_extra=str(pt)))
        return out


def _pools(ctx) -> list[tuple[str, float]]:
    """Where stops rest: prior day high/low, opening range edges, recent confirmed 15m swings."""
    p = []
    if ctx.prev:
        p += [("PDH", ctx.prev["high"]), ("PDL", ctx.prev["low"])]
    if ctx.or30.get("complete"):
        p += [("OR high", ctx.or30["high"]), ("OR low", ctx.or30["low"])]
    s15 = ctx.struct.get("15m")
    if s15:
        for pv in [x for x in s15.pivots if not x.get("seed")][-6:]:
            p.append((f"15m swing {'high' if pv['kind'] == 'H' else 'low'} {pv['t']:%d %b %H:%M}", float(pv["price"])))
    return p


class LiquiditySweepReclaim(Strategy):
    id = "LIQUIDITY_SWEEP_RECLAIM"
    name = "Liquidity sweep and reclaim"
    family = "reversal"
    hypothesis = ("A quick run through an obvious stop pool (prior day high/low, opening-range edge, recent swing) "
                  "that closes back on the other side within three 5m candles exhausts that side; price reverses.")
    regimes = REVERSAL_REGIMES + ("TRENDING",)
    entry_rule = "5m low (high) beyond the pool by ≤ 0.25 × daily ATR, then a 5m close back beyond the pool within 3 candles"
    stop_rule = "beyond the sweep extreme + buffer"

    def evaluate(self, ctx):
        b5 = ctx.today5
        if len(b5) < 4:
            return []
        out = []
        recent = b5.tail(4)
        for name, lvl in _pools(ctx):
            for g in (1, -1):    # g=+1: sweep BELOW a low pool, reclaim up (bullish)
                if g > 0:
                    sw = recent[(recent["Low"] < lvl - 0.02 * ctx.atr_d) & (recent["Low"] > lvl - 0.25 * ctx.atr_d)]
                else:
                    sw = recent[(recent["High"] > lvl + 0.02 * ctx.atr_d) & (recent["High"] < lvl + 0.25 * ctx.atr_d)]
                if not len(sw):
                    continue
                # price must have come from the pool's side (not already living beyond it)
                st = sw.index[0]
                before = b5[b5.index < st].tail(3)
                if not len(before) or (g > 0 and float(before["Close"].min()) < lvl) or (g < 0 and float(before["Close"].max()) > lvl):
                    continue
                post = b5[b5.index >= st].head(4)
                rec = post[post["Close"] > lvl] if g > 0 else post[post["Close"] < lvl]
                if not len(rec) or rec.index[0] != b5.index[-1] or not in_window(rec.index[0]):
                    continue
                seg = b5[(b5.index >= st) & (b5.index <= rec.index[0])]
                ext = float(seg["Low"].min()) if g > 0 else float(seg["High"].max())
                d = "BULLISH" if g > 0 else "BEARISH"
                out.append(self.setup(ctx, d, "CONFIRMED", f"swept {name} {lvl:,.0f} and reclaimed it", min(lvl, ext), max(lvl, ext),
                                      entry=float(rec["Close"].iloc[0]), confirm_bar=rec.index[0],
                                      stop=ext - ctx.buf() if g > 0 else ext + ctx.buf(),
                                      stop_basis=f"beyond the sweep extreme {ext:,.0f}",
                                      confirmation=[{"item": f"sweep of {name}", "done": True},
                                                    {"item": "5m close back beyond it", "done": True}],
                                      invalidation=[f"5m close back {'below' if g > 0 else 'above'} {ext:,.0f}"],
                                      reasons=[f"{name} {lvl:,.0f} swept by {abs(ext - lvl):,.0f} pts"], key_extra=f"{name}|{st}"))
        return out[:2]


class _FailedBreak(Strategy):
    side = 1   # +1 → failed breakdown of support (bullish); −1 → failed breakout of resistance (bearish)

    def evaluate(self, ctx):
        b15, b5 = ctx.today15, ctx.today5
        if len(b15) < 2:
            return []
        g = self.side
        buf = ctx.buf()
        out = []
        cands = [z for z in ctx.zones["zones"] if z.score >= 35 and z.distance_atr <= 1.0]
        best = None
        for z in cands:
            if g > 0:   # closed below support, then back above it
                brk = b15[b15["Close"] < z.lo - buf]
                rej = b15[(b15["Low"] <= z.lo) & (b15["Close"] > z.hi) & (b15["Open"] > z.lo)]
            else:       # closed above resistance (or pierced it and closed back below with weakness)
                brk = b15[b15["Close"] > z.hi + buf]
                rej = b15[(b15["High"] >= z.mid) & (b15["Close"] < z.lo) & (b15["Open"] < z.hi)
                          & (((b15["Close"] - b15["Low"]) / (b15["High"] - b15["Low"]).clip(lower=1e-9)) <= 0.4)]
            for kind, df in (("close", brk), ("wick", rej)):
                if len(df):
                    t0 = df.index[-1]
                    if best is None or t0 > best[0]:
                        best = (t0, z, kind)
        if best is None:
            return out
        t0, z, kind = best
        d = "BULLISH" if g > 0 else "BEARISH"
        word = "breakdown" if g > 0 else "breakout"
        reasons = [f"{'support' if g > 0 else 'resistance'} {z.lo:,.0f}–{z.hi:,.0f} ({z.why})"]
        if kind == "wick":
            back_bar = t0
            reasons.append(f"15m candle {t0:%H:%M} pushed into the zone and closed {'above' if g > 0 else 'below'} it")
        else:
            post = b15[(b15.index > t0)].head(3)
            back = post[post["Close"] > z.hi] if g > 0 else post[post["Close"] < z.lo]
            reasons.append(f"15m close {'below' if g > 0 else 'above'} the zone at {t0:%H:%M}")
            if not len(back):
                return [self.setup(ctx, d, "DEVELOPING", f"15m close back {'above' if g > 0 else 'below'} "
                                   f"{z.hi if g > 0 else z.lo:,.0f} within 3 candles", z.lo, z.hi, reasons=reasons,
                                   key_extra=str(t0))]
            back_bar = back.index[0]
        c5 = back_bar + pd.Timedelta(minutes=10)
        if c5 not in b5.index or not in_window(c5):
            return out
        seg = b15[(b15.index >= t0) & (b15.index <= back_bar)]
        ext = float(seg["Low"].min()) if g > 0 else float(seg["High"].max())
        stop = ext - buf if g > 0 else ext + buf
        entry = float(b5.loc[c5, "Close"])
        return [self.setup(ctx, d, "CONFIRMED", f"failed {word} of {z.lo:,.0f}–{z.hi:,.0f}", z.lo, z.hi, entry=entry,
                           confirm_bar=c5, stop=stop, stop_basis=f"beyond the failed {word} extreme {ext:,.0f}",
                           confirmation=[{"item": f"{word} attempt", "done": True},
                                         {"item": f"15m close back {'above' if g > 0 else 'below'} the zone", "done": True}],
                           invalidation=[f"15m close {'below' if g > 0 else 'above'} {ext:,.0f}"],
                           reasons=reasons, key_extra=str(t0))]


class FailedBreakdownRecovery(_FailedBreak):
    id = "FAILED_BREAKDOWN_RECOVERY"
    name = "Failed breakdown and recovery"
    family = "reversal"
    side = 1
    hypothesis = ("A 15m close below a valid support zone that is reversed by a 15m close back above the zone within "
                  "three candles (or a hammer-like rejection from inside it) leaves trapped sellers; price recovers.")
    regimes = REVERSAL_REGIMES
    entry_rule = "15m close back above the zone after a breakdown (≤ 3 candles), entry on that close"
    stop_rule = "below the breakdown low + buffer"


class FailedBreakoutRejection(_FailedBreak):
    id = "FAILED_BREAKOUT_REJECTION"
    name = "Failed breakout and rejection"
    family = "reversal"
    side = -1
    hypothesis = ("A push into or above a valid resistance zone that closes back below it — within three 15m candles, "
                  "or in one candle closing in its lower 40% — traps buyers; price rotates down.")
    regimes = REVERSAL_REGIMES
    entry_rule = "15m close back below the zone after a breakout (≤ 3 candles) or a rejection candle; entry on that close"
    stop_rule = "above the failed-breakout high + buffer"
