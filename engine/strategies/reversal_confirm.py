"""
REVERSAL_CONFIRMATION — an intraday reversal is only CONFIRMED when price action proves it.

Bullish (bearish is the mirror image). Example: 10:15, NIFTY falling into a demand zone.
  1 zone        price traded into a VALID buyer zone (score ≥ 35) that existed before the move
  2 sweep       sell-side liquidity below a pool (PDL / swing low / equal lows / PWL) was swept, or a
                breakdown failed (engine/analytics/liquidity)
  3 rejection   the sweep bar (or the next) rejected lower prices: close in the upper half of its range
  4 structure   a 5-min or 15-min CHoCH / BOS UP after the sweep
  5 candle      the last closed 5-min candle is bullish (close > open, upper third of its range)
  6 VWAP        that close is above session VWAP (VWAP reclaim)
  evidence, never required because the data is often missing or unreliable:
  7 volume      relative volume on the confirming bar (real traded volume only)
  8 futures OI  OI change during the reversal (short covering / long build-up) when a live series exists
  9 options     put writing at / below the zone (PE change in OI) when a chain exists
 10 contract    a liquid ATM / 1-ITM call — checked by the decision engine, then the risk gate

RSI being oversold or price touching support is NOT a reversal here. A confirmed reversal that later
closes back beyond the sweep extreme is reported as INVALIDATED ("false reversal").

Stages: OPPORTUNITY (falling into a valid zone, nothing proven), DEVELOPING (zone + sweep, waiting for
structure / candle / VWAP), CONFIRMED (1–6 on the last closed bar), INVALIDATED (false reversal).
Stop: beyond the sweep extreme + buffer. Targets: first obstacles (engine/strategies/base.targets).
"""

from __future__ import annotations

import pandas as pd

from engine.strategies.base import Strategy, in_window

LOOKBACK_BARS = 9          # the sweep must be within the last 45 minutes


class ReversalConfirmation(Strategy):
    id = "REVERSAL_CONFIRMATION"
    name = "Reversal confirmation (zone + sweep + structure)"
    family = "reversal"
    hypothesis = ("When price runs the liquidity beyond a valid buyer/seller zone, is rejected there, and then "
                  "changes 5/15-min structure with a strong close on the right side of VWAP, the move that swept "
                  "the stops has failed and price rotates away from the zone.")
    regimes = ()               # any regime; the decision engine lists the higher-timeframe context as evidence
    entry_rule = "all of: valid zone touched, liquidity sweep, rejection, CHoCH/BOS back, strong 5m close, VWAP reclaim"
    stop_rule = "beyond the sweep extreme + buffer"

    def evaluate(self, ctx):
        today = ctx.today5
        if len(today) < 6 or not ctx.liquidity:
            return []
        out = []
        for direction in ("BULLISH", "BEARISH"):
            s = self._one(ctx, direction)
            if s is not None:
                out.append(s)
        return out

    def _one(self, ctx, direction: str):
        g = 1 if direction == "BULLISH" else -1
        today = ctx.today5
        last_t = today.index[-1]
        atr = ctx.atr_d or 1.0
        buf = ctx.buf()
        zones = [z for z in ctx.zones.get("zones", []) if z.score >= 35 and pd.Timestamp(z.created_at) < today.index[0]]
        lo_day, hi_day = float(today["Low"].min()), float(today["High"].max())
        tol, open_ = 0.1 * atr, float(today["Open"].iloc[0])
        # the session traded INTO the zone (its range overlaps it) and the zone sits on the right side of the open:
        # below it for a bullish reversal, above it for a bearish one (a later run through the zone still counts,
        # so a failed reversal can be reported as INVALIDATED)
        overlap = [z for z in zones if lo_day <= z.hi + tol and hi_day >= z.lo - tol]
        touched = [z for z in overlap if (z.mid <= open_ + tol if g > 0 else z.mid >= open_ - tol)]
        side = "sell_side" if g > 0 else "buy_side"
        recent_t = today.index[max(0, len(today) - LOOKBACK_BARS)].isoformat()
        sweeps = [e for e in ctx.liquidity.get("events", []) if e["side"] == side and e["t"] >= recent_t
                  and e["event"] in ("sweep", "failed_breakdown" if g > 0 else "failed_breakout")]
        near = [z for z in zones if (g > 0 and 0 <= ctx.price - z.hi <= 0.3 * atr) or (g < 0 and 0 <= z.lo - ctx.price <= 0.3 * atr)]
        if not touched and not sweeps:
            if near:
                z = near[0]
                return self.setup(ctx, direction, "OPPORTUNITY",
                                  f"price near the {'buyer' if g > 0 else 'seller'} zone {z.lo:,.0f}–{z.hi:,.0f}: "
                                  "needs a sweep, rejection, structure change and a close beyond VWAP",
                                  z.lo, z.hi, reasons=[f"zone score {z.score} ({z.why})"], key_extra=z.id)
            return None
        z = max(touched, key=lambda z: z.score) if touched else None
        sw = sweeps[-1] if sweeps else None
        conf = [{"item": "valid zone touched", "done": bool(z)}, {"item": "liquidity sweep / failed break", "done": bool(sw)}]
        if not (z and sw):
            if z or sw:
                what = f"zone {z.lo:,.0f}–{z.hi:,.0f}" if z else sw["words"]
                return self.setup(ctx, direction, "DEVELOPING", f"{what}; waiting for "
                                  + ("a liquidity sweep" if not sw else "price to reach a valid zone"),
                                  (z.lo if z else sw["level"]), (z.hi if z else sw["level"]), confirmation=conf,
                                  reasons=[what], key_extra=(z.id if z else str(sw["level"])))
            return None
        sweep_t = pd.Timestamp(sw["t"])
        after = today[today.index >= sweep_t]
        bar = after.iloc[0]
        rng = float(bar["High"] - bar["Low"]) or 1e-9
        pos = (float(bar["Close"]) - float(bar["Low"])) / rng
        rejected = pos >= 0.5 if g > 0 else pos <= 0.5
        if not rejected and len(after) > 1:
            b2 = after.iloc[1]
            r2 = float(b2["High"] - b2["Low"]) or 1e-9
            p2 = (float(b2["Close"]) - float(b2["Low"])) / r2
            rejected = p2 >= 0.5 if g > 0 else p2 <= 0.5
        want = "up" if g > 0 else "down"
        brk = None
        for tf in ("5m", "15m"):
            st = ctx.struct.get(tf)
            for e in (st.events if st else []):
                if pd.Timestamp(e["t"]) >= sweep_t and e["dir"] == want:
                    brk = (tf, e)
        last = today.iloc[-1]
        lr = float(last["High"] - last["Low"]) or 1e-9
        lpos = (float(last["Close"]) - float(last["Low"])) / lr
        strong = (float(last["Close"]) > float(last["Open"]) and lpos >= 0.66) if g > 0 else \
                 (float(last["Close"]) < float(last["Open"]) and lpos <= 0.34)
        vw = ctx.vwap_now
        vwap_ok = vw is not None and ((float(last["Close"]) > vw) if g > 0 else (float(last["Close"]) < vw))
        # the sweep extreme comes from the sweep bar and the one after it only — later bars must not move it,
        # otherwise a breakdown that undoes the reversal would drag the extreme along and never invalidate it
        form = after.iloc[:2]
        ext = float(form["Low"].min()) if g > 0 else float(form["High"].max())
        ext = min(ext, sw.get("extreme", ext)) if g > 0 else max(ext, sw.get("extreme", ext))
        stop = ext - buf if g > 0 else ext + buf
        conf += [{"item": "rejection of the sweep", "done": bool(rejected)},
                 {"item": f"5m/15m structure break {want}" + (f" ({brk[0]} {brk[1]['kind']} {brk[1]['level']:,.0f})" if brk else ""),
                  "done": bool(brk)},
                 {"item": f"strong {'bullish' if g > 0 else 'bearish'} 5m close", "done": bool(strong)},
                 {"item": f"close {'above' if g > 0 else 'below'} VWAP" + (f" {vw:,.0f}" if vw else ""), "done": bool(vwap_ok)}]
        ev_notes = self._evidence(ctx, g, z)
        reasons = [f"{'buyer' if g > 0 else 'seller'} zone {z.lo:,.0f}–{z.hi:,.0f} (score {z.score}: {z.why})", sw["words"]] + ev_notes
        inv = [f"5m close {'below' if g > 0 else 'above'} {stop:,.0f} (beyond the sweep extreme) — false reversal"]
        # false reversal: confirmed earlier, now closed back beyond the extreme
        closes = after["Close"].to_numpy(float)
        if (g > 0 and (closes < ext - buf).any()) or (g < 0 and (closes > ext + buf).any()):
            return self.setup(ctx, direction, "INVALIDATED", "false reversal: price closed back beyond the sweep extreme",
                              z.lo, z.hi, confirmation=conf, invalidation=inv, reasons=reasons, key_extra=f"{z.id}|{sw['t']}")
        all_ok = rejected and brk and strong and vwap_ok
        if not all_ok:
            missing = [c["item"] for c in conf if not c["done"]]
            return self.setup(ctx, direction, "DEVELOPING", "waiting for: " + "; ".join(missing), z.lo, z.hi,
                              confirmation=conf, invalidation=inv, reasons=reasons, key_extra=f"{z.id}|{sw['t']}")
        if not in_window(last_t):
            return None
        return self.setup(ctx, direction, "CONFIRMED",
                          f"{'bullish' if g > 0 else 'bearish'} reversal confirmed at {last_t + pd.Timedelta(minutes=5):%H:%M}",
                          z.lo, z.hi, entry=float(last["Close"]), confirm_bar=last_t, stop=stop,
                          stop_basis=f"beyond the sweep extreme {ext:,.0f}", confirmation=conf, invalidation=inv,
                          reasons=reasons, key_extra=f"{z.id}|{sw['t']}")

    @staticmethod
    def _evidence(ctx, g: int, z) -> list[str]:
        out = []
        rv = (ctx.indicators or {}).get("rvol_5m")
        out.append(f"volume {rv:.1f}× usual" if rv is not None else "volume: unavailable for the index")
        fo = ctx.futures_oi or []
        if len(fo) >= 6:
            d_px, d_oi = fo[-1]["price"] - fo[-6]["price"], fo[-1]["oi"] - fo[-6]["oi"]
            kind = ("short covering" if d_px > 0 and d_oi < 0 else "long build-up" if d_px > 0 and d_oi > 0 else
                    "long unwinding" if d_px < 0 and d_oi < 0 else "short build-up")
            out.append(f"futures OI: {kind} over the last samples")
        else:
            out.append("futures OI: no live series")
        oa = ctx.options or {}
        moves = [m for m in oa.get("oi_moves", []) if m["kind"] == ("PE" if g > 0 else "CE") and (m.get("chg_oi") or 0) > 0
                 and ((g > 0 and m["strike"] <= z.hi) or (g < 0 and m["strike"] >= z.lo))]
        if moves:
            out.append(f"{'put' if g > 0 else 'call'} writing at {moves[0]['strike']:,.0f} (+{moves[0]['chg_oi']:,.0f} OI)")
        elif oa:
            out.append("option chain: no supportive writing at the zone")
        return out
