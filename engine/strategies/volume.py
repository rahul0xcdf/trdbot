"""
Volume-zone reversal — trade where the futures volume says one side is strong.

Two triggers, both on the LAST closed 5-min candle (needs futures volume joined to the index candles,
engine/analytics/orderflow.py):

  ZONE REJECTION   price trades into a SELLER zone (heavy volume already turned price down there) and the
                   candle closes in its lower 40 % with selling delta, below the zone's middle → BEARISH.
                   Mirror at a BUYER zone → BULLISH. Stop beyond the zone / the candle's extreme + buffer.
                   Also at a high-volume AREA where sellers (buyers) won — arrived at from below (above),
                   closing back in its first 30 %: stop beyond the candle's extreme + buffer.
  ABSORPTION       heavy volume (≥ 1.8 × usual over 3 candles) drives a NEW session low that price cannot
                   extend; the last candle holds near that low and closes in its upper 40 % without being
                   sold hard → BULLISH (buyers absorbed the selling). Mirror at a new high → BEARISH.
                   Stop beyond the extreme + buffer.

Target: the nearest zone where the OPPOSITE side is strong (or a high-volume area / structure zone) —
engine/strategies/base.targets. The R:R floor is scaled by the session flow (orderflow.required_rr), so a
trade against the side in control must offer more.
"""

from __future__ import annotations

from engine.strategies.base import Strategy, in_window


class VolumeZoneReversal(Strategy):
    id = "VOLUME_ZONE_REVERSAL"
    name = "Volume zone reversal"
    family = "reversal"
    needs = ("real_volume",)
    hypothesis = ("Where heavy futures volume already turned price, the same side defends that zone again; and heavy "
                  "volume at a new session extreme that cannot extend price means the other side is absorbing it. "
                  "Trade the rejection toward the next zone where the opposite side is strong.")
    regimes = ()
    entry_rule = ("5m candle into a seller (buyer) volume zone closing in its lower (upper) 40% with selling (buying) "
                  "delta; or a new session extreme on ≥ 1.8× volume that price cannot extend, last candle closing in "
                  "its upper (lower) 40%")
    stop_rule = "beyond the zone or the extreme + buffer"
    target_rule = "nearest opposite volume zone / high-volume area / structure zone (R:R floor scales with the flow)"

    def evaluate(self, ctx):
        fl = getattr(ctx, "flow", None) or {}
        b5 = ctx.today5
        if not fl.get("available") or len(b5) < 4:
            return []
        bt = b5.index[-1]
        if not in_window(bt):
            return []
        bar = b5.iloc[-1]
        o, h, l, c = (float(bar[k]) for k in ("Open", "High", "Low", "Close"))
        rng = h - l
        if rng <= 0:
            return []
        pos = (c - l) / rng
        dl = float(bar.get("Delta", 0.0) or 0.0)
        vol = float(bar["Volume"]) or 1.0
        buf = ctx.buf()
        out = []
        for z in fl.get("zones") or []:
            mid = (z["lo"] + z["hi"]) / 2
            if z["side"] == "SELLERS" and h >= z["lo"] and c < mid and pos <= 0.4 and dl < 0:
                stop = max(h, z["hi"]) + buf
                out.append(self.setup(
                    ctx, "BEARISH", "CONFIRMED", f"rejected at the seller volume zone {z['lo']:,.0f}–{z['hi']:,.0f}",
                    z["lo"], z["hi"], entry=c, confirm_bar=bt, stop=stop,
                    stop_basis=f"above the seller zone / candle high {max(h, z['hi']):,.0f}",
                    confirmation=[{"item": f"traded into sellers' zone {z['lo']:,.0f}–{z['hi']:,.0f}", "done": True},
                                  {"item": f"closed in the lower {pos * 100:.0f}% of the candle", "done": True},
                                  {"item": f"selling delta {dl / 1000:+,.1f}k ({dl / vol:+.0%} of volume)", "done": True}],
                    invalidation=[f"5m close above {max(h, z['hi']):,.0f}"],
                    reasons=[z["why"]], key_extra=f"zone|{round(z['lo'])}|{bt:%H%M}"))
            elif z["side"] == "BUYERS" and l <= z["hi"] and c > mid and pos >= 0.6 and dl > 0:
                stop = min(l, z["lo"]) - buf
                out.append(self.setup(
                    ctx, "BULLISH", "CONFIRMED", f"held the buyer volume zone {z['lo']:,.0f}–{z['hi']:,.0f}",
                    z["lo"], z["hi"], entry=c, confirm_bar=bt, stop=stop,
                    stop_basis=f"below the buyer zone / candle low {min(l, z['lo']):,.0f}",
                    confirmation=[{"item": f"traded into buyers' zone {z['lo']:,.0f}–{z['hi']:,.0f}", "done": True},
                                  {"item": f"closed in the upper {100 - pos * 100:.0f}% of the candle", "done": True},
                                  {"item": f"buying delta {dl / 1000:+,.1f}k ({dl / vol:+.0%} of volume)", "done": True}],
                    invalidation=[f"5m close below {min(l, z['lo']):,.0f}"],
                    reasons=[z["why"]], key_extra=f"zone|{round(z['lo'])}|{bt:%H%M}"))
        prev = b5.iloc[-2]
        for z in fl.get("hvn") or []:
            w = z["hi"] - z["lo"]
            if z.get("side") == "SELLERS" and float(prev["Low"]) < z["lo"] <= h and c < z["lo"] + 0.3 * w \
                    and pos <= 0.4 and dl < 0:
                out.append(self.setup(
                    ctx, "BEARISH", "CONFIRMED", f"rejected at the sellers' high-volume area {z['lo']:,.0f}–{z['hi']:,.0f}",
                    z["lo"], z["hi"], entry=c, confirm_bar=bt, stop=h + buf, stop_basis=f"above the rejection high {h:,.0f}",
                    confirmation=[{"item": f"rallied into {z['lo']:,.0f}–{z['hi']:,.0f} where sellers won", "done": True},
                                  {"item": f"closed in the lower {pos * 100:.0f}% of the candle", "done": True},
                                  {"item": f"selling delta {dl / 1000:+,.1f}k ({dl / vol:+.0%} of volume)", "done": True}],
                    invalidation=[f"5m close above {h:,.0f}"], reasons=[z["why"]],
                    key_extra=f"hvn|{round(z['lo'])}|{bt:%H%M}"))
            elif z.get("side") == "BUYERS" and float(prev["High"]) > z["hi"] >= l and c > z["hi"] - 0.3 * w \
                    and pos >= 0.6 and dl > 0:
                out.append(self.setup(
                    ctx, "BULLISH", "CONFIRMED", f"held the buyers' high-volume area {z['lo']:,.0f}–{z['hi']:,.0f}",
                    z["lo"], z["hi"], entry=c, confirm_bar=bt, stop=l - buf, stop_basis=f"below the rejection low {l:,.0f}",
                    confirmation=[{"item": f"dropped into {z['lo']:,.0f}–{z['hi']:,.0f} where buyers won", "done": True},
                                  {"item": f"closed in the upper {100 - pos * 100:.0f}% of the candle", "done": True},
                                  {"item": f"buying delta {dl / 1000:+,.1f}k ({dl / vol:+.0%} of volume)", "done": True}],
                    invalidation=[f"5m close below {l:,.0f}"], reasons=[z["why"]],
                    key_extra=f"hvn|{round(z['lo'])}|{bt:%H%M}"))
        ab = fl.get("absorption")
        if ab and ab["t"] == bt.isoformat():
            g = 1 if ab["side"] == "BUYERS" else -1
            ext = ab["extreme"]
            d = "BULLISH" if g > 0 else "BEARISH"
            out.append(self.setup(
                ctx, d, "CONFIRMED", f"absorption at the new session {'low' if g > 0 else 'high'} {ext:,.0f}",
                min(ext, c), max(ext, c), entry=c, confirm_bar=bt, stop=ext - buf if g > 0 else ext + buf,
                stop_basis=f"beyond the absorbed extreme {ext:,.0f}",
                confirmation=[{"item": f"new session {'low' if g > 0 else 'high'} on {ab['rvol']:.1f}× usual volume", "done": True},
                              {"item": "price could not extend it", "done": True},
                              {"item": f"closed in the {'upper' if g > 0 else 'lower'} part of the candle", "done": True}],
                invalidation=[f"5m close {'below' if g > 0 else 'above'} {ext:,.0f}"],
                reasons=[ab["why"]], key_extra=f"absorb|{round(ext)}"))
            out[-1].volume_x = ab["rvol"]       # the effort was in the climax candles; the holding candle is quiet
        # one idea per direction: the tightest stop
        best: dict[str, object] = {}
        for s in out:
            if s.direction not in best or (s.risk_pts or 1e9) < (best[s.direction].risk_pts or 1e9):
                best[s.direction] = s
        return list(best.values())
