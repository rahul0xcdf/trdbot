"""
Opening analysis — what the market is doing after 09:15, measured, not guessed.

Metrics: prior H/L/C, gap (pts, %, × daily ATR), GIFT-implied gap when given,
where the open sits against yesterday's value area and VWAP, the first 5-min and
15-min candles, the 9:15–9:45 opening range, early relative volume (only with
real volume), price vs session VWAP, futures-OI change when a live series exists.

Behaviours (each reported with the evidence that triggered it; several can
apply): gap-up continuation / exhaustion, gap-down continuation / recovery,
opening-range breakout, opening-range false breakout, opening reversal, VWAP
reclaim, VWAP rejection, sideways opening, trend-day development, gap fill.
Nothing is labelled before there is evidence: until the 15-min candle after the
opening range closes (09:45 + 15) the decision is WAIT. A gap-up is never
called bearish, nor a gap-down bullish, by itself — repo research found the
pre-open inputs (gap, trend, prior close location) call the post-open
direction 45–58% of the time over ~1,200 sessions (docs/ENGINE_STATUS.md,
`python main.py opening-study` re-measures it).
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from engine.clock import IST
from modules import levels as lv

GAP_PCT = 0.25


def _candle(df: pd.DataFrame) -> dict | None:
    if not len(df):
        return None
    o, h, l, c = float(df["Open"].iloc[0]), float(df["High"].max()), float(df["Low"].min()), float(df["Close"].iloc[-1])
    rng = h - l
    return {"open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2),
            "dir": "up" if c > o else "down" if c < o else "flat",
            "body_pct": round(abs(c - o) / rng * 100) if rng else 0,
            "close_loc": round((c - l) / rng, 2) if rng else None}


def analyse(ctx, gift_gap_pct: float | None = None) -> dict:
    t = ctx.t
    d = t.date()
    prev = ctx.prev or {}
    pc = prev.get("close")
    day = ctx.today5
    out: dict = {"status": "PRE-OPEN", "metrics": {}, "behaviours": [], "playbook": [], "decision": "WAIT",
                 "next_observation": "09:15 open"}
    m = out["metrics"]
    m.update({"prev_high": prev.get("high"), "prev_low": prev.get("low"), "prev_close": pc,
              "gift_gap_pct": gift_gap_pct})
    if not len(day) or not pc:
        if gift_gap_pct is not None and pc:
            m["expected_open"] = round(pc * (1 + gift_gap_pct / 100), 2)
        out["playbook"] = _playbook(ctx, None, None)
        return out
    o = float(day["Open"].iloc[0])
    gap = o - pc
    gap_pct = gap / pc * 100
    gap_kind = "up" if gap_pct >= GAP_PCT else "down" if gap_pct <= -GAP_PCT else "flat"
    va = ctx.prev_va or {}
    loc_va = ("above value" if va.get("vah") and o > va["vah"] else "below value" if va.get("val") and o < va["val"]
              else "inside value" if va.get("vah") else None)
    first5 = day.iloc[:1]
    first15 = day[day.index < pd.Timestamp(datetime(d.year, d.month, d.day, 9, 30), tz=IST)]
    or30 = ctx.or30
    m.update({"open": round(o, 2), "gap_pts": round(gap, 1), "gap_pct": round(gap_pct, 2), "gap_kind": gap_kind,
              "gap_atr": round(gap / ctx.atr_d, 2) if ctx.atr_d else None, "open_vs_prev_value": loc_va,
              "prev_vah": va.get("vah"), "prev_val": va.get("val"), "prev_poc": va.get("poc"),
              "first_5m": _candle(first5), "first_15m": _candle(first15),
              "or_high": or30.get("high"), "or_low": or30.get("low"), "or_complete": or30.get("complete"),
              "vwap": round(ctx.vwap_now, 2) if ctx.vwap_now else None,
              "price_vs_vwap": (None if not ctx.vwap_now else "above" if ctx.price > ctx.vwap_now else "below"),
              "volume_source": "real" if ctx.real_volume else "none (index has no volume; ETF proxy or nothing)"})
    if ctx.futures_oi and len(ctx.futures_oi) >= 2:
        a, b = ctx.futures_oi[0], ctx.futures_oi[-1]
        if a.get("oi") and b.get("oi"):
            m["futures_oi_chg_pct"] = round((b["oi"] - a["oi"]) / a["oi"] * 100, 2)
    hi, lo = float(day["High"].max()), float(day["Low"].min())
    filled = (lo <= pc) if gap_kind == "up" else (hi >= pc) if gap_kind == "down" else None
    m["gap_filled"] = filled
    beh = out["behaviours"]

    def add(name, why):
        beh.append({"name": name, "evidence": why})

    or_end = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 45), tz=IST)
    if t < or_end + pd.Timedelta(minutes=15):
        out["status"] = "FORMING"
        out["next_observation"] = "close of the 09:45–10:00 15-min candle (first candle after the opening range)"
        if filled and gap_kind != "flat":
            add("GAP_FILL", f"gap {gap_pct:+.2f}% filled — prior close {pc:,.0f} traded")
        out["playbook"] = _playbook(ctx, gap_kind, or30)
        return out
    out["status"] = "CLASSIFIED"
    b15 = ctx.today15
    after = b15[b15.index >= or_end]
    ohi, olo = or30.get("high"), or30.get("low")
    closes_above = after[after["Close"] > ohi] if ohi else after.iloc[0:0]
    closes_below = after[after["Close"] < olo] if olo else after.iloc[0:0]
    last_c = float(b15["Close"].iloc[-1]) if len(b15) else ctx.price
    vw = ctx.vwap_now
    if filled and gap_kind != "flat":
        add("GAP_FILL", f"gap {gap_pct:+.2f}% filled — prior close {pc:,.0f} traded")
    if len(closes_above):
        if last_c > ohi:
            add("OPENING_RANGE_BREAKOUT", f"15m close above OR high {ohi:,.0f} at {closes_above.index[0]:%H:%M}, still above")
        else:
            add("OPENING_RANGE_FALSE_BREAKOUT", f"15m close above OR high {ohi:,.0f} at {closes_above.index[0]:%H:%M}, back inside now")
    if len(closes_below):
        if last_c < olo:
            add("OPENING_RANGE_BREAKOUT", f"15m close below OR low {olo:,.0f} at {closes_below.index[0]:%H:%M}, still below")
        else:
            add("OPENING_RANGE_FALSE_BREAKOUT", f"15m close below OR low {olo:,.0f} at {closes_below.index[0]:%H:%M}, back inside now")
    f15 = m["first_15m"] or {}
    if f15 and ((f15["dir"] == "up" and len(closes_below)) or (f15["dir"] == "down" and len(closes_above))):
        add("OPENING_REVERSAL", f"first 15m candle {f15['dir']}, then a 15m close through the opposite OR edge")
    if gap_kind == "up":
        if not filled and ohi and last_c > ohi and vw and ctx.price > vw:
            add("GAP_UP_CONTINUATION", f"gap +{gap_pct:.2f}% unfilled, above the OR high and VWAP")
        elif (olo and last_c < olo) or (vw and ctx.price < vw and filled):
            add("GAP_UP_EXHAUSTION", f"gap +{gap_pct:.2f}% {'filled' if filled else 'held'}, price "
                                     f"{'below the OR low' if olo and last_c < olo else 'below VWAP'}")
    elif gap_kind == "down":
        if not filled and olo and last_c < olo and vw and ctx.price < vw:
            add("GAP_DOWN_CONTINUATION", f"gap {gap_pct:.2f}% unfilled, below the OR low and VWAP")
        elif (ohi and last_c > ohi) or (vw and ctx.price > vw and filled):
            add("GAP_DOWN_RECOVERY", f"gap {gap_pct:.2f}% {'filled' if filled else 'held'}, price "
                                     f"{'above the OR high' if ohi and last_c > ohi else 'above VWAP'}")
    if len(ctx.vwap) >= 4:
        c5 = day["Close"].to_numpy(float)
        v5 = ctx.vwap.to_numpy(float)
        if len(c5) >= 4 and c5[-4] < v5[-4] and c5[-2] > v5[-2] and c5[-1] > v5[-1]:
            add("VWAP_RECLAIM", f"two 5m closes back above VWAP {v5[-1]:,.0f}")
        elif len(c5) >= 4 and c5[-4] > v5[-4] and c5[-2] < v5[-2] and c5[-1] < v5[-1]:
            add("VWAP_LOSS", f"two 5m closes back below VWAP {v5[-1]:,.0f}")
        hi3, lo3 = day["High"].to_numpy(float)[-3:], day["Low"].to_numpy(float)[-3:]
        if (hi3 >= v5[-3:]).any() and c5[-1] < v5[-1] and c5[-2] < v5[-2] and (c5[-6:] < v5[-6:]).sum() >= 5:
            add("VWAP_REJECTION", f"tagged VWAP {v5[-1]:,.0f} from below and closed back under")
        elif (lo3 <= v5[-3:]).any() and c5[-1] > v5[-1] and c5[-2] > v5[-2] and (c5[-6:] > v5[-6:]).sum() >= 5:
            add("VWAP_SUPPORT", f"tagged VWAP {v5[-1]:,.0f} from above and closed back over")
    from engine.context import vwap_crosses
    cr = vwap_crosses(ctx)
    inside = ohi and olo and olo <= ctx.price <= ohi
    if inside and ctx.minutes >= 10 * 60 + 30 and cr >= 3:
        add("SIDEWAYS_OPENING", f"inside the opening range after 10:30 with {cr} VWAP crosses")
    if vw is not None and len(day) >= 12:
        side = (day["Close"] > ctx.vwap).mean()
        rng_atr = (hi - lo) / ctx.atr_d if ctx.atr_d else 0
        if (side >= 0.85 or side <= 0.15) and rng_atr >= 0.6 and not inside:
            add("TREND_DAY_DEVELOPING", f"{'above' if side >= 0.85 else 'below'} VWAP on {max(side, 1 - side):.0%} of 5m closes, "
                                        f"range {rng_atr:.2f}× ATR, outside the opening range")
    out["decision"] = "WAIT" if not beh else "SEE SETUPS"
    out["next_observation"] = "next 15-min close"
    out["playbook"] = _playbook(ctx, gap_kind, or30)
    return out


def _playbook(ctx, gap_kind, or30) -> list[dict]:
    """Two-sided scenarios from measured levels — a map, never a call."""
    ohi = (or30 or {}).get("high")
    olo = (or30 or {}).get("low")
    res = ctx.zones["resistance"][0] if ctx.zones.get("resistance") else None
    sup = ctx.zones["support"][0] if ctx.zones.get("support") else None
    up_lvl = ohi or (res.hi if res else None)
    dn_lvl = olo or (sup.lo if sup else None)
    out = []
    if up_lvl:
        out.append({"name": "UPSIDE", "confirmation": f"15m close above {up_lvl:,.0f}"
                    + (" (opening-range high)" if ohi else f" (top of resistance {res.lo:,.0f}–{res.hi:,.0f})")
                    + ", then a retest that holds, price above VWAP",
                    "invalidation": f"15m close back below {up_lvl:,.0f}",
                    "next_zone": (f"{ctx.zones['resistance'][1].lo:,.0f}–{ctx.zones['resistance'][1].hi:,.0f}"
                                  if len(ctx.zones.get("resistance", [])) > 1 else ctx.zones.get("far", {}).get("resistance"))})
    if dn_lvl:
        out.append({"name": "DOWNSIDE", "confirmation": f"15m close below {dn_lvl:,.0f}"
                    + (" (opening-range low)" if olo else f" (bottom of support {sup.lo:,.0f}–{sup.hi:,.0f})")
                    + ", then a retest that holds, price below VWAP",
                    "invalidation": f"15m close back above {dn_lvl:,.0f}",
                    "next_zone": (f"{ctx.zones['support'][1].lo:,.0f}–{ctx.zones['support'][1].hi:,.0f}"
                                  if len(ctx.zones.get("support", [])) > 1 else ctx.zones.get("far", {}).get("support"))})
    if up_lvl and dn_lvl:
        out.append({"name": "NO TRADE", "confirmation": f"price stays between {dn_lvl:,.0f} and {up_lvl:,.0f}",
                    "invalidation": "—", "next_zone": None})
    return out
