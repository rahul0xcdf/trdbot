"""
Trend-following strategies (1–4). All enter WITH an established direction
after a pause, on a closed 5-min candle, never on the impulse candle itself.
"""

from __future__ import annotations

import pandas as pd

from engine.strategies.base import Strategy, in_window, sgn
from modules import indicators

TREND_REGIMES = ("TRENDING", "STRONG_TRENDING")


def _dir(trend: int) -> str | None:
    return "BULLISH" if trend == 1 else "BEARISH" if trend == -1 else None


class HtfTrendContinuation(Strategy):
    id = "HTF_TREND_CONTINUATION"
    name = "Higher-timeframe trend continuation"
    family = "trend"
    hypothesis = ("When 4H and 1H structure agree, a 15m pullback into the nearest valid zone on the trend side "
                  "that is then reclaimed resumes the higher-timeframe trend more often than it reverses.")
    regimes = TREND_REGIMES + ("REVERSAL_TRANSITION",)
    entry_rule = "after a 15m candle touches the trend-side zone, a 5m close beyond that 15m candle's extreme"
    stop_rule = "beyond the pullback extreme (and the zone) + buffer"

    def evaluate(self, ctx):
        s4, s1 = ctx.struct.get("4h"), ctx.struct.get("1h")
        if not s4 or not s1 or s4.trend == 0 or s4.trend != s1.trend:
            return []
        d = _dir(s4.trend)
        g = sgn(d)
        zs = ctx.zones["support"] if g > 0 else ctx.zones["resistance"]
        if not zs:
            return []
        z = zs[0]
        b15, b5 = ctx.today15, ctx.today5
        if not len(b15) or not len(b5):
            return []
        touch = b15[(b15["Low"] <= z.hi) & (b15["High"] >= z.lo - 0.1 * ctx.atr_d)] if g > 0 else \
            b15[(b15["High"] >= z.lo) & (b15["Low"] <= z.hi + 0.1 * ctx.atr_d)]
        reasons = [f"4H and 1H both {d.lower()}", f"trend-side zone {z.lo:,.0f}–{z.hi:,.0f} ({z.why})"]
        if not len(touch):
            if z.distance_atr <= 0.3:
                return [self.setup(ctx, d, "OPPORTUNITY", f"pullback into {z.lo:,.0f}–{z.hi:,.0f}", z.lo, z.hi,
                                   reasons=reasons + [f"price {z.distance:,.0f} pts from the zone"],
                                   confirmation=[{"item": "15m candle touches the zone", "done": False},
                                                 {"item": "5m close beyond that candle's extreme", "done": False}])]
            return []
        tb = touch.index[-1]
        tbar = touch.iloc[-1]
        ref = float(tbar["High"]) if g > 0 else float(tbar["Low"])
        after = b5[b5.index >= tb + pd.Timedelta(minutes=15)]
        since = b5[b5.index >= tb]
        ext = float(since["Low"].min()) if g > 0 else float(since["High"].max())
        if (g > 0 and ext < z.lo - ctx.buf()) or (g < 0 and ext > z.hi + ctx.buf()):
            # pulled through the zone: not this setup any more
            return [self.setup(ctx, d, "INVALIDATED", f"pullback broke through {z.lo:,.0f}–{z.hi:,.0f}", z.lo, z.hi,
                               reasons=reasons, key_extra=str(tb))]
        hit = after[after["Close"] > ref] if g > 0 else after[after["Close"] < ref]
        conf = [{"item": f"15m candle {tb:%H:%M} touched the zone", "done": True},
                {"item": f"5m close {'above' if g > 0 else 'below'} {ref:,.0f}", "done": bool(len(hit))}]
        inv = [f"15m close {'below' if g > 0 else 'above'} {z.lo if g > 0 else z.hi:,.0f}",
               f"1H structure flips (protected {s1.protected:,.0f})" if s1.protected else "1H structure flips"]
        if not len(hit) or not in_window(hit.index[0]):
            return [self.setup(ctx, d, "DEVELOPING", f"5m close {'above' if g > 0 else 'below'} {ref:,.0f}", z.lo, z.hi,
                               confirmation=conf, invalidation=inv, reasons=reasons, key_extra=str(tb))]
        cb = hit.index[0]
        stop = (min(ext, z.lo) - ctx.buf()) if g > 0 else (max(ext, z.hi) + ctx.buf())
        return [self.setup(ctx, d, "CONFIRMED", f"reclaimed {ref:,.0f} after the zone touch", z.lo, z.hi,
                           entry=float(hit["Close"].iloc[0]), confirm_bar=cb, stop=stop,
                           stop_basis=f"beyond the pullback extreme {ext:,.0f} / zone edge", confirmation=conf,
                           invalidation=inv, reasons=reasons, key_extra=str(tb))]


class EmaPullback(Strategy):
    id = "EMA_PULLBACK"
    name = "EMA pullback continuation"
    family = "trend"
    hypothesis = ("In a 15m trend (EMA20 above/below a sloping EMA50), a pullback to EMA20 that holds above EMA50 "
                  "and is followed by a 5m close beyond the pullback candle resumes the trend.")
    regimes = TREND_REGIMES
    entry_rule = "5m close beyond the high (low) of the candle that touched the 15m EMA20"
    stop_rule = "beyond the pullback extreme + buffer"

    def evaluate(self, ctx):
        f15 = ctx.frames.df("15m")
        b5 = ctx.today5
        if len(f15) < 60 or len(b5) < 3:
            return []
        e20, e50 = indicators.ema(f15["Close"], 20), indicators.ema(f15["Close"], 50)
        up = e20.iloc[-1] > e50.iloc[-1] and e20.iloc[-1] > e20.iloc[-4] and e50.iloc[-1] >= e50.iloc[-4]
        dn = e20.iloc[-1] < e50.iloc[-1] and e20.iloc[-1] < e20.iloc[-4] and e50.iloc[-1] <= e50.iloc[-4]
        if not (up or dn):
            return []
        d = "BULLISH" if up else "BEARISH"
        g = sgn(d)
        v20, v50 = float(e20.iloc[-1]), float(e50.iloc[-1])
        recent = b5.tail(8)
        touch = recent[recent["Low"] <= v20] if g > 0 else recent[recent["High"] >= v20]
        reasons = [f"15m EMA20 {v20:,.0f} {'above' if g > 0 else 'below'} EMA50 {v50:,.0f}, both sloping {'up' if g > 0 else 'down'}"]
        if not len(touch):
            dist = (ctx.price - v20) * g
            if 0 <= dist <= 0.15 * ctx.atr_d:
                return [self.setup(ctx, d, "OPPORTUNITY", f"pullback to EMA20 {v20:,.0f}", min(v20, v50), max(v20, v50),
                                   reasons=reasons)]
            return []
        tb = touch.index[-1]
        tbar = touch.iloc[-1]
        if (g > 0 and float(tbar["Close"]) < v50) or (g < 0 and float(tbar["Close"]) > v50):
            return [self.setup(ctx, d, "INVALIDATED", f"closed through EMA50 {v50:,.0f}", min(v20, v50), max(v20, v50),
                               reasons=reasons, key_extra=str(tb))]
        ref = float(tbar["High"]) if g > 0 else float(tbar["Low"])
        after = b5[b5.index > tb]
        hit = after[after["Close"] > ref] if g > 0 else after[after["Close"] < ref]
        conf = [{"item": f"5m candle {tb:%H:%M} touched EMA20", "done": True},
                {"item": f"5m close {'above' if g > 0 else 'below'} {ref:,.0f}", "done": bool(len(hit))}]
        inv = [f"5m close {'below' if g > 0 else 'above'} EMA50 {v50:,.0f}"]
        if not len(hit) or not in_window(hit.index[0]):
            return [self.setup(ctx, d, "DEVELOPING", f"5m close beyond {ref:,.0f}", min(v20, v50), max(v20, v50),
                               confirmation=conf, invalidation=inv, reasons=reasons, key_extra=str(tb))]
        since = b5[b5.index >= tb]
        ext = float(since["Low"].min()) if g > 0 else float(since["High"].max())
        stop = ext - g * ctx.buf()
        return [self.setup(ctx, d, "CONFIRMED", f"resumed beyond {ref:,.0f}", min(v20, v50), max(v20, v50),
                           entry=float(hit["Close"].iloc[0]), confirm_bar=hit.index[0], stop=stop,
                           stop_basis=f"beyond the pullback extreme {ext:,.0f}", confirmation=conf, invalidation=inv,
                           reasons=reasons, key_extra=str(tb))]


class VwapPullback(Strategy):
    id = "VWAP_PULLBACK_CONTINUATION"
    name = "VWAP pullback continuation"
    family = "trend"
    hypothesis = ("On a day that has held one side of a sloping session VWAP, the first pullbacks to VWAP that "
                  "close back on the trend side continue the intraday trend.")
    regimes = TREND_REGIMES
    entry_rule = "5m candle tags VWAP, then a 5m close beyond the tagging candle's extreme on the trend side"
    stop_rule = "beyond the pullback extreme and VWAP + buffer"

    def evaluate(self, ctx):
        b5, vw = ctx.today5, ctx.vwap
        if len(b5) < 8 or ctx.vwap_now is None:
            return []
        c = b5["Close"]
        above = float((c > vw).mean())
        slope = float(vw.iloc[-1] - vw.iloc[-7]) if len(vw) >= 7 else 0.0
        if above >= 0.7 and slope > 0:
            d = "BULLISH"
        elif above <= 0.3 and slope < 0:
            d = "BEARISH"
        else:
            return []
        g = sgn(d)
        tol = 0.1 * max(ctx.atr_15m, 1.0)
        recent = b5.tail(6)
        rv = vw.reindex(recent.index)
        touch = recent[recent["Low"] <= rv + tol] if g > 0 else recent[recent["High"] >= rv - tol]
        v = ctx.vwap_now
        reasons = [f"{max(above, 1 - above):.0%} of 5m closes {'above' if g > 0 else 'below'} VWAP, VWAP sloping {'up' if g > 0 else 'down'}"]
        if not len(touch):
            if 0 <= (ctx.price - v) * g <= 0.12 * ctx.atr_d:
                return [self.setup(ctx, d, "OPPORTUNITY", f"pullback to VWAP {v:,.0f}", v - tol, v + tol, reasons=reasons)]
            return []
        tb = touch.index[-1]
        tbar = touch.iloc[-1]
        if (g > 0 and float(tbar["Close"]) < float(rv.loc[tb]) - tol) or (g < 0 and float(tbar["Close"]) > float(rv.loc[tb]) + tol):
            return [self.setup(ctx, d, "INVALIDATED", f"closed through VWAP {v:,.0f}", v - tol, v + tol, reasons=reasons,
                               key_extra=str(tb))]
        ref = float(tbar["High"]) if g > 0 else float(tbar["Low"])
        after = b5[b5.index > tb]
        hit = after[(after["Close"] > ref) & (after["Close"] > vw.reindex(after.index))] if g > 0 else \
            after[(after["Close"] < ref) & (after["Close"] < vw.reindex(after.index))]
        conf = [{"item": f"5m {tb:%H:%M} tagged VWAP", "done": True},
                {"item": f"5m close {'above' if g > 0 else 'below'} {ref:,.0f}", "done": bool(len(hit))}]
        inv = [f"5m close {'below' if g > 0 else 'above'} VWAP by more than {tol:,.0f} pts"]
        if not len(hit) or not in_window(hit.index[0]):
            return [self.setup(ctx, d, "DEVELOPING", f"5m close beyond {ref:,.0f}", v - tol, v + tol, confirmation=conf,
                               invalidation=inv, reasons=reasons, key_extra=str(tb))]
        since = b5[b5.index >= tb]
        ext = float(since["Low"].min()) if g > 0 else float(since["High"].max())
        stop = (min(ext, float(rv.loc[tb])) - ctx.buf()) if g > 0 else (max(ext, float(rv.loc[tb])) + ctx.buf())
        return [self.setup(ctx, d, "CONFIRMED", f"held VWAP and resumed beyond {ref:,.0f}", v - tol, v + tol,
                           entry=float(hit["Close"].iloc[0]), confirm_bar=hit.index[0], stop=stop,
                           stop_basis=f"beyond the VWAP tag extreme {ext:,.0f}", confirmation=conf, invalidation=inv,
                           reasons=reasons, key_extra=str(tb))]


class BreakoutRetest(Strategy):
    id = "BREAKOUT_RETEST"
    name = "Breakout and successful retest"
    family = "trend"
    hypothesis = ("A 15m close beyond a valid zone, followed by a 5m retest of that zone which closes back beyond "
                  "it, marks acceptance outside the zone; the move continues to the next zone.")
    regimes = TREND_REGIMES + ("BREAKOUT_TRANSITION",)
    entry_rule = "15m close beyond the zone; later a 5m candle returns to the zone edge and closes back beyond it"
    stop_rule = "beyond the retest extreme (inside the zone) + buffer"

    def evaluate(self, ctx):
        b15, b5 = ctx.today15, ctx.today5
        if len(b15) < 2:
            return []
        out = []
        buf = ctx.buf()
        cands = [z for z in ctx.zones["zones"] if z.score >= 35 and z.distance_atr <= 1.0]
        best = None
        for z in cands:
            for g in (1, -1):
                edge = z.hi if g > 0 else z.lo
                prev_c = b15["Close"].shift(1)
                brk = b15[(b15["Close"] > edge + buf) & (prev_c <= edge)] if g > 0 else b15[(b15["Close"] < edge - buf) & (prev_c >= edge)]
                if not len(brk):
                    continue
                bt = brk.index[-1]
                if best is None or bt > best[0]:
                    best = (bt, z, g)
        if best is None:
            return out
        bt, z, g = best
        d = "BULLISH" if g > 0 else "BEARISH"
        edge = z.hi if g > 0 else z.lo
        reasons = [f"15m close {'above' if g > 0 else 'below'} {z.lo:,.0f}–{z.hi:,.0f} ({z.why}) at {bt:%H:%M}"]
        after15 = b15[b15.index > bt]
        failed = after15[after15["Close"] < z.lo - buf] if g > 0 else after15[after15["Close"] > z.hi + buf]
        if len(failed):
            return [self.setup(ctx, d, "INVALIDATED", f"15m close back through the zone at {failed.index[0]:%H:%M}",
                               z.lo, z.hi, reasons=reasons, key_extra=str(bt))]
        after5 = b5[b5.index >= bt + pd.Timedelta(minutes=15)]
        tol = 0.1 * max(ctx.atr_15m, 1.0)
        retest = after5[after5["Low"] <= edge + tol] if g > 0 else after5[after5["High"] >= edge - tol]
        conf = [{"item": f"15m close beyond the zone ({bt:%H:%M})", "done": True},
                {"item": f"5m retest of {edge:,.0f}", "done": bool(len(retest))},
                {"item": "5m close back beyond the zone edge", "done": False}]
        inv = [f"15m close back {'below' if g > 0 else 'above'} {z.lo if g > 0 else z.hi:,.0f}"]
        if not len(retest):
            return [self.setup(ctx, d, "DEVELOPING", f"retest of {edge:,.0f} that holds", z.lo, z.hi, confirmation=conf,
                               invalidation=inv, reasons=reasons, key_extra=str(bt))]
        rt = retest.index[0]
        post = after5[after5.index >= rt]
        hold = post[post["Close"] > edge] if g > 0 else post[post["Close"] < edge]
        if not len(hold) or not in_window(hold.index[0]):
            return [self.setup(ctx, d, "DEVELOPING", f"5m close back {'above' if g > 0 else 'below'} {edge:,.0f}", z.lo, z.hi,
                               confirmation=conf, invalidation=inv, reasons=reasons, key_extra=str(bt))]
        conf[2]["done"] = True
        hb = hold.index[0]
        seg = after5[(after5.index >= rt) & (after5.index <= hb)]
        ext = float(seg["Low"].min()) if g > 0 else float(seg["High"].max())
        stop = ext - g * buf
        return [self.setup(ctx, d, "CONFIRMED", f"retest of {edge:,.0f} held", z.lo, z.hi, entry=float(hold["Close"].iloc[0]),
                           confirm_bar=hb, stop=stop, stop_basis=f"beyond the retest extreme {ext:,.0f}",
                           confirmation=conf, invalidation=inv, reasons=reasons, key_extra=str(bt))]
