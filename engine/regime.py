"""
Market regime classification (intraday, per instrument).

Primary regime (one of):
  STRONG_TRENDING      1H and 15m trend agree (4H not against), 1H ADX ≥ 25, price
                       beyond the opening range on the trend side, ≤ 2 VWAP crosses
  TRENDING             1H and 15m agree with 1H ADX ≥ 18, or 15m trend with price on
                       its side of VWAP and ≤ 3 VWAP crosses
  REVERSAL_TRANSITION  a 15m / 1H CHoCH in the last 4 bars against the higher trend
  BREAKOUT_TRANSITION  a fresh 15m BOS out of a range (1H range or inside the OR before)
  RANGE_BOUND          15m without trend, ≥ 4 VWAP crosses, or still inside the opening
                       range after 11:00
  UNCERTAIN            none of the above / not enough data
Detailed state (`detail`, what the terminal shows; strategies keep using the family above):
  STRONG_BULLISH_TREND / STRONG_BEARISH_TREND, BULLISH_TREND / BEARISH_TREND (direction from the
  15m trend, or 1H before the open), RANGE_BOUND, HIGH_VOLATILITY_RANGE (range-bound with the
  HIGH volatility flag), BREAKOUT_TRANSITION, REVERSAL_TRANSITION, UNCERTAIN.
Volatility flag: HIGH (daily ATR in its top 20% of the last year, today's range
≥ 1.2 × ATR, or India VIX ≥ 20), LOW (ATR in its bottom 20% and today's range
< 0.4 × ATR after 11:00), else NORMAL.

These are descriptive rules, not forecasts; strategies declare which regimes
they may trade in (engine/strategies). Their value is measured per regime in
the backtest report.
"""

from __future__ import annotations

import math

from modules import indicators

PRIMARY = ("STRONG_TRENDING", "TRENDING", "RANGE_BOUND", "BREAKOUT_TRANSITION", "REVERSAL_TRANSITION", "UNCERTAIN")


def _adx(df) -> float | None:
    if len(df) < 30:
        return None
    v = indicators.adx(df).iloc[-1]
    return None if v is None or math.isnan(v) else round(float(v), 1)


def classify(ctx) -> dict:
    from engine.context import vwap_crosses
    s4, s1, s15 = ctx.struct.get("4h"), ctx.struct.get("1h"), ctx.struct.get("15m")
    h1 = ctx.frames.df("1h")
    adx1 = _adx(h1.tail(200))
    d1 = ctx.frames.df("1d")
    atr_pct = None
    if len(d1) > 60:
        a = indicators.atr(d1).dropna().tail(250)
        if len(a) > 20:
            atr_pct = round(float((a < a.iloc[-1]).mean()), 2)
    crosses = vwap_crosses(ctx)
    today = ctx.today5
    rng = float(today["High"].max() - today["Low"].min()) if len(today) else 0.0
    rng_atr = rng / ctx.atr_d if ctx.atr_d else 0.0
    t1, t15, t4 = (s1.trend if s1 else 0), (s15.trend if s15 else 0), (s4.trend if s4 else 0)
    vw = ctx.vwap_now
    or_hi, or_lo, or_ok = ctx.or30.get("high"), ctx.or30.get("low"), ctx.or30.get("complete")
    reasons = []

    vol = "NORMAL"
    if (atr_pct is not None and atr_pct >= 0.8) or rng_atr >= 1.2 or (ctx.vix is not None and ctx.vix >= 20):
        vol = "HIGH"
        reasons.append(f"volatility high (ATR pct {atr_pct}, range {rng_atr:.2f}× ATR"
                       + (f", VIX {ctx.vix}" if ctx.vix else "") + ")")
    elif atr_pct is not None and atr_pct <= 0.2 and ctx.minutes >= 11 * 60 and rng_atr < 0.4:
        vol = "LOW"
        reasons.append(f"volatility low (ATR pct {atr_pct}, range {rng_atr:.2f}× ATR)")

    def recent(s, n):
        if not s or not s.events:
            return None
        ev = s.events[-1]
        return ev if (s.as_of is not None and (s.as_of - ev["t"]).total_seconds() <= n * _tf_sec(s.tf)) else None

    ch15, ch1 = recent(s15, 4), recent(s1, 4)
    bos15 = recent(s15, 3)
    trend_side_ok = vw is not None and ((t15 == 1 and ctx.price > vw) or (t15 == -1 and ctx.price < vw))
    beyond_or = or_ok and or_hi and or_lo and ((t15 == 1 and ctx.price > or_hi) or (t15 == -1 and ctx.price < or_lo))
    inside_or = or_ok and or_hi and or_lo and or_lo <= ctx.price <= or_hi

    primary = "UNCERTAIN"
    if len(today) < 3:
        # before / at the open: higher timeframes only
        if t1 and t1 == t4:
            primary = "TRENDING"
            reasons.append(f"pre-open: 4H and 1H both {'up' if t1 == 1 else 'down'}")
        elif not t1:
            primary = "RANGE_BOUND"
            reasons.append("pre-open: 1H has no trend")
        else:
            reasons.append("pre-open: 4H and 1H disagree")
    elif t1 and t1 == t15 and t4 != -t1 and (adx1 or 0) >= 25 and beyond_or and crosses <= 2:
        primary = "STRONG_TRENDING"
        reasons.append(f"1H and 15m {'up' if t1 == 1 else 'down'}, 1H ADX {adx1}, beyond the opening range, {crosses} VWAP crosses")
    elif ch15 and ch15["kind"] == "CHoCH" and (t1 and (1 if ch15["dir"] == "up" else -1) != t1) or \
            (ch1 and ch1["kind"] == "CHoCH" and t4 and (1 if ch1["dir"] == "up" else -1) != t4):
        primary = "REVERSAL_TRANSITION"
        ev = ch15 if (ch15 and ch15["kind"] == "CHoCH") else ch1
        reasons.append(f"recent {ev['kind']} {ev['dir']} through {ev['level']:,.0f} against the higher trend")
    elif t15 and trend_side_ok and ((t1 == t15 and (adx1 or 0) >= 18) or crosses <= 3):
        primary = "TRENDING"
        reasons.append(f"15m {'up' if t15 == 1 else 'down'}" + (f" with 1H, ADX {adx1}" if t1 == t15 else "")
                       + f", price {'above' if ctx.price > (vw or 0) else 'below'} VWAP, {crosses} crosses")
    elif bos15 and bos15["kind"] == "BOS" and (t1 == 0 or (or_ok and not inside_or)):
        primary = "BREAKOUT_TRANSITION"
        reasons.append(f"fresh 15m BOS {bos15['dir']} through {bos15['level']:,.0f} out of a range")
    elif t15 == 0 or crosses >= 4 or (inside_or and ctx.minutes >= 11 * 60):
        primary = "RANGE_BOUND"
        reasons.append(f"15m {'no trend' if t15 == 0 else 'trend weak'}, {crosses} VWAP crosses"
                       + (", inside the opening range" if inside_or else ""))
    else:
        reasons.append("signals mixed")
    labels = [primary] + (["HIGH_VOLATILITY"] if vol == "HIGH" else ["LOW_VOLATILITY"] if vol == "LOW" else [])
    tdir = t15 if len(today) >= 3 else t1
    direction = "BULLISH" if tdir == 1 else "BEARISH" if tdir == -1 else None
    if primary in ("STRONG_TRENDING", "TRENDING") and direction:
        detail = f"{'STRONG_' if primary == 'STRONG_TRENDING' else ''}{direction}_TREND"
    elif primary == "RANGE_BOUND" and vol == "HIGH":
        detail = "HIGH_VOLATILITY_RANGE"
    else:
        detail = primary
    return {"regime": primary, "detail": detail, "direction": direction if primary in ("STRONG_TRENDING", "TRENDING") else None,
            "volatility": vol, "labels": labels, "reasons": reasons, "adx_1h": adx1,
            "atr_percentile": atr_pct, "vwap_crosses": crosses, "range_atr": round(rng_atr, 2)}


def _tf_sec(tf: str) -> int:
    return {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}.get(tf, 900)
