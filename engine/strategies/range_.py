"""
Range strategies (9–11) and market-participation strategies (12–14).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.strategies.base import Strategy, in_window

RANGE_REGIMES = ("RANGE_BOUND", "UNCERTAIN")


class ValueAreaRejection(Strategy):
    id = "VALUE_AREA_REJECTION"
    name = "Value area rejection"
    family = "range"
    hypothesis = ("When the session opens inside yesterday's value area, a test of its edge (VAH/VAL) that closes "
                  "back inside rotates price toward the point of control.")
    regimes = RANGE_REGIMES + ("REVERSAL_TRANSITION",)
    entry_rule = "open inside prior value; a 15m candle trades beyond VAH (VAL) and closes back inside, lower (upper) 40%"
    stop_rule = "beyond the probe extreme + buffer"

    def evaluate(self, ctx):
        va = ctx.prev_va or {}
        vah, val, poc = va.get("vah"), va.get("val"), va.get("poc")
        b15, b5 = ctx.today15, ctx.today5
        if not (vah and val and poc) or len(b15) < 2 or not len(b5):
            return []
        o = float(b5["Open"].iloc[0])
        if not (val <= o <= vah):
            return []
        out = []
        rng = (b15["High"] - b15["Low"]).clip(lower=1e-9)
        loc = (b15["Close"] - b15["Low"]) / rng
        for g, edge in ((-1, vah), (1, val)):
            if g < 0:
                probe = b15[(b15["High"] > edge) & (b15["Close"] < edge) & (loc <= 0.4)]
            else:
                probe = b15[(b15["Low"] < edge) & (b15["Close"] > edge) & (loc >= 0.6)]
            if not len(probe):
                continue
            pt = probe.index[-1]
            c5 = pt + pd.Timedelta(minutes=10)
            if c5 not in b5.index or not in_window(c5):
                continue
            ext = float(probe["High"].iloc[-1]) if g < 0 else float(probe["Low"].iloc[-1])
            d = "BULLISH" if g > 0 else "BEARISH"
            out.append(self.setup(ctx, d, "CONFIRMED", f"rejected at {'VAH' if g < 0 else 'VAL'} {edge:,.0f}", min(edge, ext),
                                  max(edge, ext), entry=float(b5.loc[c5, "Close"]), confirm_bar=c5,
                                  stop=ext + ctx.buf() if g < 0 else ext - ctx.buf(),
                                  stop_basis=f"beyond the probe {ext:,.0f}",
                                  confirmation=[{"item": "opened inside prior value", "done": True},
                                                {"item": f"15m probe beyond {'VAH' if g < 0 else 'VAL'} closed back inside", "done": True}],
                                  invalidation=[f"15m close back beyond {edge:,.0f}"],
                                  reasons=[f"prior value {val:,.0f}–{vah:,.0f}, POC {poc:,.0f}"], key_extra=str(pt)))
        return out


class VwapMeanReversion(Strategy):
    id = "VWAP_MEAN_REVERSION"
    name = "VWAP mean reversion"
    family = "range"
    hypothesis = ("In a range-bound session, a stretch of ≥ 2 volume-weighted standard deviations from VWAP that is "
                  "followed by a 5m reversal candle reverts toward VWAP.")
    regimes = ("RANGE_BOUND",)
    blocked_volatility = ("HIGH",)
    entry_rule = "price beyond VWAP ± 2σ, then a 5m close beyond the previous candle's opposite extreme"
    stop_rule = "beyond the stretch extreme + buffer"
    target_rule = "VWAP (T1), the opposite band (T2) — capped by zones in the way"

    def evaluate(self, ctx):
        b5 = ctx.today5
        if len(b5) < 12 or not ctx.vwap_sd or ctx.vwap_now is None:
            return []
        v, sd = ctx.vwap_now, ctx.vwap_sd
        last, prev = b5.iloc[-1], b5.iloc[-2]
        out = []
        recent = b5.tail(4)
        if float(recent["High"].max()) >= v + 2 * sd and float(last["Close"]) < float(prev["Low"]):
            ext = float(recent["High"].max())
            d, g = "BEARISH", -1
        elif float(recent["Low"].min()) <= v - 2 * sd and float(last["Close"]) > float(prev["High"]):
            ext = float(recent["Low"].min())
            d, g = "BULLISH", 1
        else:
            return out
        if not in_window(b5.index[-1]):
            return out
        s = self.setup(ctx, d, "CONFIRMED", f"stretch beyond VWAP ±2σ ({sd:,.0f}) reversed", min(ext, v), max(ext, v),
                       entry=float(last["Close"]), confirm_bar=b5.index[-1],
                       stop=ext - ctx.buf() if g > 0 else ext + ctx.buf(), stop_basis=f"beyond the stretch extreme {ext:,.0f}",
                       confirmation=[{"item": "≥ 2σ from VWAP", "done": True}, {"item": "5m reversal close", "done": True}],
                       invalidation=[f"new extreme beyond {ext:,.0f}"],
                       reasons=[f"VWAP {v:,.0f}, σ {sd:,.0f}"], key_extra=str(b5.index[-1]))
        # VWAP is the natural target; keep the nearer of VWAP and the first zone
        if s.entry is not None and s.risk_pts:
            vt = {"price": round(v, 2), "basis": "session VWAP"}
            if not s.targets or abs(v - s.entry) < abs(s.targets[0]["price"] - s.entry):
                s.targets = [vt] + s.targets[:1]
                s.rr = round(abs(v - s.entry) / s.risk_pts, 2)
                s.notes = [n for n in s.notes if "R:R" not in n]
                if s.rr < self.min_rr:
                    s.notes.append(f"R:R to VWAP is 1:{s.rr} (< 1:{self.min_rr:g}) — no trade")
        return [s]


class CprRangeExpansion(Strategy):
    id = "CPR_RANGE_EXPANSION"
    name = "CPR range expansion"
    family = "range"
    hypothesis = ("A narrow central pivot range (bottom 30% of the last 60 sessions) marks compression; a 15m close "
                  "beyond it on the VWAP side expands the range in that direction.")
    regimes = ("BREAKOUT_TRANSITION", "TRENDING", "STRONG_TRENDING", "UNCERTAIN")
    entry_rule = "narrow-CPR day; 15m close beyond TC (BC) + buffer with price on the same side of VWAP"
    stop_rule = "beyond the other side of the CPR + buffer"

    def evaluate(self, ctx):
        d1 = ctx.frames.df("1d")
        cpr = ctx.cpr or {}
        b15, b5 = ctx.today15, ctx.today5
        if len(d1) < 61 or not cpr.get("TC") or len(b15) < 2 or ctx.vwap_now is None:
            return []
        h, l, c = d1["High"], d1["Low"], d1["Close"]
        p = (h + l + c) / 3
        width = ((2 * p - (h + l) / 2) - (h + l) / 2).abs() / p
        today_w = float(width.iloc[-1])
        pct = float((width.tail(60) < today_w).mean())
        if pct > 0.3:
            return []
        tc, bc = max(cpr["TC"], cpr["BC"]), min(cpr["TC"], cpr["BC"])
        buf = ctx.buf()
        out = []
        prev_c = b15["Close"].shift(1)
        for g in (1, -1):
            brk = b15[(b15["Close"] > tc + buf) & (prev_c <= tc + buf)] if g > 0 else b15[(b15["Close"] < bc - buf) & (prev_c >= bc - buf)]
            if not len(brk):
                continue
            bt = brk.index[-1]
            c5 = bt + pd.Timedelta(minutes=10)
            if c5 not in b5.index or not in_window(c5):
                continue
            vw_at = float(ctx.vwap.reindex([c5]).iloc[0]) if c5 in ctx.vwap.index else ctx.vwap_now
            entry = float(b5.loc[c5, "Close"])
            if (g > 0 and entry < vw_at) or (g < 0 and entry > vw_at):
                continue
            d = "BULLISH" if g > 0 else "BEARISH"
            out.append(self.setup(ctx, d, "CONFIRMED", f"15m close {'above TC' if g > 0 else 'below BC'} on a narrow-CPR day",
                                  bc, tc, entry=entry, confirm_bar=c5, stop=(bc - buf) if g > 0 else (tc + buf),
                                  stop_basis=f"other side of the CPR {bc if g > 0 else tc:,.0f}",
                                  confirmation=[{"item": f"CPR width in the bottom {pct:.0%} of 60 sessions", "done": True},
                                                {"item": "15m close beyond the CPR on the VWAP side", "done": True}],
                                  invalidation=[f"15m close back inside the CPR {bc:,.0f}–{tc:,.0f}"],
                                  reasons=[f"CPR {bc:,.0f}–{tc:,.0f} ({today_w * 100:.3f}% wide)"], key_extra=str(bt)))
        return out


# ── market participation ──────────────────────────────────────────────────────

def _oi_change(ctx, minutes: int = 30) -> tuple[float, float] | None:
    s = ctx.futures_oi or []
    if len(s) < 2:
        return None
    end = pd.Timestamp(s[-1]["t"])
    base = next((x for x in s if pd.Timestamp(x["t"]) >= end - pd.Timedelta(minutes=minutes)), s[0])
    if not base.get("oi") or not s[-1].get("oi") or not base.get("price"):
        return None
    return ((s[-1]["oi"] - base["oi"]) / base["oi"] * 100, (s[-1]["price"] - base["price"]) / base["price"] * 100)


class PriceOiConfirmation(Strategy):
    id = "PRICE_OI_CONFIRMATION"
    name = "Price and OI confirmation"
    family = "participation"
    hypothesis = ("A 15m break of structure accompanied by rising futures open interest in the same direction "
                  "(long build-up on an up-break, short build-up on a down-break) reflects new positions, not "
                  "covering, and is more likely to follow through.")
    regimes = ("TRENDING", "STRONG_TRENDING", "BREAKOUT_TRANSITION")
    needs = ("futures_oi",)
    entry_rule = "15m BOS on the last closed 15m candle with futures OI +0.5% or more over 30 min in the break direction"
    stop_rule = "back beyond the broken swing + buffer"

    def evaluate(self, ctx):
        s15 = ctx.struct.get("15m")
        b5 = ctx.today5
        ch = _oi_change(ctx)
        if not s15 or not s15.events or ch is None or not len(b5):
            return []
        ev = s15.events[-1]
        if ev["t"] != ctx.today15.index[-1] if len(ctx.today15) else True:
            return []
        oi, px = ch
        g = 1 if ev["dir"] == "up" else -1
        if oi < 0.5 or px * g <= 0:
            return []
        c5 = b5.index[-1]
        if not in_window(c5):
            return []
        d = "BULLISH" if g > 0 else "BEARISH"
        lvl = float(ev["level"])
        return [self.setup(ctx, d, "CONFIRMED", f"15m {ev['kind']} {ev['dir']} through {lvl:,.0f} with OI +{oi:.2f}%",
                           min(lvl, ctx.price), max(lvl, ctx.price), entry=float(b5["Close"].iloc[-1]), confirm_bar=c5,
                           stop=lvl - g * ctx.buf() - g * 0.0, stop_basis=f"back beyond the broken swing {lvl:,.0f}",
                           confirmation=[{"item": "15m break of structure", "done": True},
                                         {"item": f"futures OI {oi:+.2f}% / price {px:+.2f}% (30 min)", "done": True}],
                           invalidation=[f"15m close back {'below' if g > 0 else 'above'} {lvl:,.0f}"],
                           reasons=[f"{'long' if g > 0 else 'short'} build-up in futures"], key_extra=str(ev["t"]))]


class OiUnwindingReversal(Strategy):
    id = "OI_UNWINDING_REVERSAL"
    name = "OI unwinding and reversal"
    family = "participation"
    hypothesis = ("After a directional move into a valid zone, falling futures OI with price turning back (short "
                  "covering after a decline, long unwinding after a rally) shows the move's participants leaving; "
                  "a 5m structure flip confirms the reversal.")
    regimes = ("REVERSAL_TRANSITION", "RANGE_BOUND", "UNCERTAIN")
    needs = ("futures_oi",)
    entry_rule = "price at a valid zone, futures OI −0.5% or more over 30 min, 5m CHoCH away from the zone"
    stop_rule = "beyond the zone extreme + buffer"

    def evaluate(self, ctx):
        s5 = ctx.struct.get("5m")
        ch = _oi_change(ctx)
        b5 = ctx.today5
        if not s5 or not s5.events or ch is None or not len(b5):
            return []
        ev = s5.events[-1]
        if ev["kind"] != "CHoCH" or ev["t"] != b5.index[-1]:
            return []
        oi, px = ch
        if oi > -0.5:
            return []
        g = 1 if ev["dir"] == "up" else -1
        zs = ctx.zones["support"] if g > 0 else ctx.zones["resistance"]
        if not zs or zs[0].distance_atr > 0.15:
            return []
        z = zs[0]
        ext = float(b5.tail(12)["Low"].min()) if g > 0 else float(b5.tail(12)["High"].max())
        if not in_window(b5.index[-1]):
            return []
        d = "BULLISH" if g > 0 else "BEARISH"
        return [self.setup(ctx, d, "CONFIRMED", f"5m CHoCH {ev['dir']} at {z.lo:,.0f}–{z.hi:,.0f} with OI {oi:+.2f}%",
                           z.lo, z.hi, entry=float(b5["Close"].iloc[-1]), confirm_bar=b5.index[-1],
                           stop=ext - ctx.buf() if g > 0 else ext + ctx.buf(), stop_basis=f"beyond the extreme {ext:,.0f}",
                           confirmation=[{"item": "at a valid zone", "done": True},
                                         {"item": f"futures OI {oi:+.2f}% (positions closing)", "done": True},
                                         {"item": "5m change of character", "done": True}],
                           invalidation=[f"5m close beyond {ext:,.0f}"],
                           reasons=[("short covering" if g > 0 else "long unwinding") + f", price {px:+.2f}%"],
                           key_extra=str(ev["t"]))]


class VolumeExpansionBreakout(Strategy):
    id = "VOLUME_EXPANSION_BREAKOUT"
    name = "Volume expansion breakout"
    family = "participation"
    hypothesis = ("A 15m close beyond a valid zone on at least 1.5× the usual volume for that time of day shows "
                  "participation behind the break; entering on the close (no retest) captures the follow-through.")
    regimes = ("BREAKOUT_TRANSITION", "TRENDING", "STRONG_TRENDING")
    needs = ("real_volume",)
    entry_rule = "15m close beyond a valid zone with relative volume ≥ 1.5 (same clock time, last 10 sessions)"
    stop_rule = "back inside the zone: beyond its far edge + buffer"

    def evaluate(self, ctx):
        from engine.context import rvol
        b15, b5 = ctx.today15, ctx.today5
        if len(b15) < 2 or not len(b5):
            return []
        last = b15.iloc[-1]
        lt = b15.index[-1]
        c5 = lt + pd.Timedelta(minutes=10)
        if c5 != b5.index[-1] or not in_window(c5):
            return []
        rv = rvol(ctx, b15, -1)
        if rv is None or rv < 1.5:
            return []
        prev_c = float(b15["Close"].iloc[-2])
        buf = ctx.buf()
        for z in [z for z in ctx.zones["zones"] if z.score >= 35 and z.distance_atr <= 0.6]:
            for g in (1, -1):
                if (g > 0 and float(last["Close"]) > z.hi + buf and prev_c <= z.hi) or \
                        (g < 0 and float(last["Close"]) < z.lo - buf and prev_c >= z.lo):
                    d = "BULLISH" if g > 0 else "BEARISH"
                    return [self.setup(ctx, d, "CONFIRMED", f"15m close beyond {z.lo:,.0f}–{z.hi:,.0f} on {rv}× volume",
                                       z.lo, z.hi, entry=float(b5.loc[c5, "Close"]), confirm_bar=c5,
                                       stop=(z.lo - buf) if g > 0 else (z.hi + buf),
                                       stop_basis="back through the zone's far edge",
                                       confirmation=[{"item": "15m close beyond the zone", "done": True},
                                                     {"item": f"relative volume {rv} ≥ 1.5", "done": True}],
                                       invalidation=[f"15m close back inside {z.lo:,.0f}–{z.hi:,.0f}"],
                                       reasons=[z.why, "volume = tracking-ETF proxy" if ctx.instrument == "NIFTY" else "volume"],
                                       key_extra=str(lt))]
        return []
