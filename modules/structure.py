"""
Higher-timeframe price action for NIFTY 50 / BANK NIFTY: the 4-hour map.

What a discretionary price-action trader draws on a 4H chart, done by fixed
rules so the same chart always gives the same drawing:

  * 4H candles aligned to NSE hours (09:15–13:15 and 13:15–15:30 — the split
    TradingView uses), built from Yahoo 60-min bars, last candle of each
    session closed at the official NSE close;
  * swing points (fractals) labelled HH / HL / LH / LL;
  * structure breaks: BOS (break of structure — the trend continues) and
    CHoCH (change of character — the first break against the trend);
  * the trend (up / down / range), how strong it is and what phase it is in;
  * trendlines through rising swing lows / falling swing highs, with touch
    counts, and whether price has broken them;
  * supply / demand zones: the quiet "base" a strong move left from, where
    unfilled orders tend to sit — fresh (untested) zones are the strongest;
  * support / resistance: clustered swing levels with touch counts, plus
    round numbers.

Pure pandas / numpy, no network. Every timestamp is an IST pandas Timestamp;
modules/publish.clean() turns the result into JSON.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from modules import indicators, levels as lv

SPLIT_MIN = 13 * 60 + 15        # 4H candles: 09:15–13:15 and 13:15–15:30
OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30
ROUND_STEP = {"NIFTY": 500, "BANKNIFTY": 1000}


def _r(x, nd=2):
    return lv._r(x, nd)


# ── Candles ───────────────────────────────────────────────────────────────────

def bars_4h(h1: pd.DataFrame | None, daily: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    NSE-aligned 4-hour candles from 60-min bars. The last 4H candle of each
    session is closed at the official daily close when Yahoo's intraday feed
    disagrees with it (NSE's closing price can differ from the last trade).
    """
    df = lv.clean(h1)
    if not len(df):
        return df
    mins = df.index.hour * 60 + df.index.minute
    df = df[(mins >= OPEN_MIN) & (mins < CLOSE_MIN)].copy()
    if not len(df):
        return df
    mins = df.index.hour * 60 + df.index.minute
    df["_d"] = df.index.date
    df["_h"] = (mins >= SPLIT_MIN).astype(int)
    df["_t"] = df.index
    out = df.groupby(["_d", "_h"], sort=True).agg(
        Open=("Open", "first"), High=("High", "max"), Low=("Low", "min"),
        Close=("Close", "last"), Volume=("Volume", "sum"), t=("_t", "first"))
    out = out.reset_index().set_index("t").sort_index()
    out.index.name = None
    if daily is not None and len(daily):
        dclose = {ts.date(): float(c) for ts, c in lv.clean(daily)["Close"].items()}
        last_of_day = out.groupby("_d").tail(1)
        for ts, row in last_of_day.iterrows():
            c = dclose.get(row["_d"])
            if c and abs(c - row["Close"]) / row["Close"] > 0.0005:
                out.at[ts, "Close"] = c
                out.at[ts, "High"] = max(row["High"], c)
                out.at[ts, "Low"] = min(row["Low"], c)
    return out[["Open", "High", "Low", "Close", "Volume"]]


# ── Swings ────────────────────────────────────────────────────────────────────

def pivots(df: pd.DataFrame, k: int = 2) -> list[dict]:
    """
    Swing highs / lows (fractals: the extreme of ±k bars), alternating H/L.
    Each: {i, t, price, kind: "H"|"L", label: HH|LH|EQH|HL|LL|EQL|None,
           confirmed_i: the bar on which the swing became known (i + k)}.
    Equal = within 0.1 ATR (double top / bottom).
    """
    n = len(df)
    if n < 2 * k + 1:
        return []
    hi, lo = df["High"].to_numpy(float), df["Low"].to_numpy(float)
    op, cl = df["Open"].to_numpy(float), df["Close"].to_numpy(float)
    raw = []
    for i in range(k, n - k):
        is_h = hi[i] >= hi[i - k:i + k + 1].max() and hi[i] > hi[i - k:i].max()
        is_l = lo[i] <= lo[i - k:i + k + 1].min() and lo[i] < lo[i - k:i].min()
        pair = []
        if is_h:
            pair.append({"i": i, "price": float(hi[i]), "kind": "H"})
        if is_l:
            pair.append({"i": i, "price": float(lo[i]), "kind": "L"})
        if len(pair) == 2:  # outside bar: an up bar made its low first, a down bar its high
            pair.sort(key=lambda p: (p["kind"] == "H") if cl[i] >= op[i] else (p["kind"] == "L"))
        raw += pair
    # Enforce alternation: of consecutive same-kind swings keep the extreme.
    alt: list[dict] = []
    for p in raw:
        if alt and alt[-1]["kind"] == p["kind"]:
            better = p["price"] > alt[-1]["price"] if p["kind"] == "H" else p["price"] < alt[-1]["price"]
            if better:
                alt[-1] = p
            continue
        alt.append(p)
    atr = indicators.atr(df).bfill().to_numpy(float) if n > 2 else np.full(n, np.nan)
    last = {"H": None, "L": None}
    for p in alt:
        prev = last[p["kind"]]
        tol = 0.1 * (atr[p["i"]] if not math.isnan(atr[p["i"]]) else p["price"] * 0.002)
        if prev is None:
            p["label"] = None
        elif abs(p["price"] - prev["price"]) <= tol:
            p["label"] = "EQH" if p["kind"] == "H" else "EQL"
        elif p["kind"] == "H":
            p["label"] = "HH" if p["price"] > prev["price"] else "LH"
        else:
            p["label"] = "HL" if p["price"] > prev["price"] else "LL"
        p["t"] = df.index[p["i"]]
        p["confirmed_i"] = min(p["i"] + k, n - 1)
        p["price"] = _r(p["price"])
        last[p["kind"]] = p
    return alt


def structure_breaks(df: pd.DataFrame, piv: list[dict]) -> tuple[list[dict], int]:
    """
    Walk the candles in time order (a swing is only usable once confirmed —
    no look-ahead). A CLOSE beyond the last confirmed swing high / low is a
    break: BOS if it is in the direction of the current trend, CHoCH if it
    flips it. Returns (events, trend) with trend +1 / -1 / 0.
    """
    closes = df["Close"].to_numpy(float)
    by_conf: dict[int, list[dict]] = {}
    for p in piv:
        by_conf.setdefault(p["confirmed_i"], []).append(p)
    ref = {"H": None, "L": None}
    used: set[int] = set()
    trend, events = 0, []
    for j in range(len(df)):
        for p in by_conf.get(j, []):
            ref[p["kind"]] = p
        c = closes[j]
        h, l_ = ref["H"], ref["L"]
        if h is not None and id(h) not in used and c > h["price"] and j > h["i"]:
            used.add(id(h))
            events.append({"t": df.index[j], "i": j, "kind": "CHoCH" if trend == -1 else "BOS",
                           "dir": "up", "level": h["price"], "swing_t": h["t"]})
            trend = 1
        if l_ is not None and id(l_) not in used and c < l_["price"] and j > l_["i"]:
            used.add(id(l_))
            events.append({"t": df.index[j], "i": j, "kind": "CHoCH" if trend == 1 else "BOS",
                           "dir": "down", "level": l_["price"], "swing_t": l_["t"]})
            trend = -1
    return events, trend


# ── Trendlines ────────────────────────────────────────────────────────────────

def _line(p1: dict, slope: float, i: int) -> float:
    return p1["price"] + slope * (i - p1["i"])


def trendlines(df: pd.DataFrame, piv: list[dict], atr: float) -> dict:
    """
    Best rising support line (through higher swing lows) and falling
    resistance line (through lower swing highs).

    A candidate joins two swings of the same kind; it is valid if no candle
    CLOSED through it between the anchors. Score = touches (swings within
    0.25 ATR of the line) + recency. Each side returns the best unbroken line
    and, separately, the most recent line price has broken (a broken trendline
    is information too: the trend is weakening).
    """
    n = len(df)
    closes = df["Close"].to_numpy(float)
    tol = 0.15 * atr
    out: dict = {}
    for side, kind in (("support", "L"), ("resistance", "H")):
        pts = [p for p in piv if p["kind"] == kind and p["i"] >= n - 140][-7:]
        best = broken_best = None
        for a in range(len(pts)):
            for b in range(a + 1, len(pts)):
                p1, p2 = pts[a], pts[b]
                rising = p2["price"] > p1["price"]
                if (side == "support") != rising or p2["i"] == p1["i"]:
                    continue
                slope = (p2["price"] - p1["price"]) / (p2["i"] - p1["i"])
                seg = range(p1["i"], p2["i"] + 1)
                if side == "support" and any(closes[i] < _line(p1, slope, i) - tol for i in seg):
                    continue
                if side == "resistance" and any(closes[i] > _line(p1, slope, i) + tol for i in seg):
                    continue
                touches = sum(1 for p in piv if p["kind"] == kind and p["i"] >= p1["i"]
                              and abs(p["price"] - _line(p1, slope, p["i"])) <= 0.25 * atr)
                broken_at = None
                for j in range(p2["i"] + 1, n):
                    v = _line(p1, slope, j)
                    if (side == "support" and closes[j] < v - tol) or (side == "resistance" and closes[j] > v + tol):
                        broken_at = j
                        break
                cand = {
                    "side": side, "p1": {"t": p1["t"], "price": p1["price"]},
                    "p2": {"t": p2["t"], "price": p2["price"]}, "i1": p1["i"], "i2": p2["i"],
                    "slope_per_bar": _r(slope), "touches": touches,
                    "now": _r(_line(p1, slope, n - 1)), "next": _r(_line(p1, slope, n)),
                    "broken": broken_at is not None,
                    "broken_t": df.index[broken_at] if broken_at is not None else None,
                    "score": touches + p2["i"] / max(n, 1),
                }
                if abs(closes[-1] - cand["now"]) > 3.5 * atr:
                    continue  # too far from price to matter now
                if broken_at is None:
                    if best is None or cand["score"] > best["score"]:
                        best = cand
                elif broken_at >= n - 30 and \
                        ((side == "support" and closes[-1] < cand["now"]) or (side == "resistance" and closes[-1] > cand["now"])) \
                        and (broken_best is None or broken_at > broken_best["_b"]):  # still broken now
                    cand["_b"] = broken_at
                    broken_best = cand
        if best:
            best["dist_atr"] = _r((closes[-1] - best["now"]) / atr, 2) if atr else None
            out[side] = best
        if broken_best:
            broken_best.pop("_b", None)
            out[f"broken_{side}"] = broken_best
    return out


# ── Supply / demand ───────────────────────────────────────────────────────────

def sd_zones(df: pd.DataFrame, atr_s: pd.Series, max_each: int = 3) -> list[dict]:
    """
    Supply / demand zones: 1–3 quiet candles (the base) followed by a strong
    candle leaving it (range ≥ 1.2 ATR, body ≥ 55% of range) — or two strong
    same-direction candles together worth ≥ 1.6 ATR.

      demand: base before a strong UP move   → zone = base body-top .. base low
      supply: base before a strong DOWN move → zone = base high .. base body-bottom
      pattern: RBR / DBR (demand), DBD / RBD (supply) — the move INTO the base
               (Rally or Drop) and the move out of it.

    A zone is "fresh" until price returns into it; "tested" after 1 visit;
    "weak" after more; and gone once a candle CLOSES beyond its far edge.
    Only live zones are returned: the nearest `max_each` demand zones at or
    below price and supply zones at or above it.
    """
    n = len(df)
    if n < 10:
        return []
    o, h, l, c = (df[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))
    atr = atr_s.bfill().to_numpy(float)
    body, rng = np.abs(c - o), h - l
    zones = []
    for i in range(3, n):
        a = atr[i - 1] if not math.isnan(atr[i - 1]) else rng[:i].mean()
        if not a:
            continue
        up = c[i] > o[i]
        strong = rng[i] >= 1.2 * a and body[i] >= 0.55 * rng[i]
        if not strong and i + 1 < n:
            same = (c[i + 1] > o[i + 1]) == up
            strong = same and body[i] + body[i + 1] >= 1.6 * a and body[i] >= 0.5 * rng[i]
        if not strong:
            continue
        base = []
        for j in range(i - 1, max(i - 4, 0), -1):
            if rng[j] <= 0.8 * a or body[j] <= 0.5 * rng[j]:
                base.append(j)
            else:
                break
        if not base:
            if rng[i - 1] <= 0.6 * rng[i]:
                base = [i - 1]
            else:
                continue
        base.sort()
        bo, bc = o[base], c[base]
        if up:
            proximal, distal = float(max(np.maximum(bo, bc))), float(min(l[base]))
        else:
            proximal, distal = float(min(np.minimum(bo, bc))), float(max(h[base]))
        if abs(proximal - distal) > 1.3 * a:  # a sprawling base is not a precise zone
            proximal = distal + (1.3 * a if up else -1.3 * a)
        if abs(proximal - distal) < 0.15 * a:
            proximal = distal + (0.15 * a if up else -0.15 * a)
        j0 = base[0] - 1
        leg_in_up = j0 >= 0 and c[base[0]] - c[max(j0 - 2, 0)] > 0
        pattern = ("R" if leg_in_up else "D") + "B" + ("R" if up else "D")
        leg_end = min(i + 3, n - 1)
        departure = (max(h[i:leg_end + 1]) - proximal) / a if up else (proximal - min(l[i:leg_end + 1])) / a
        # Life after formation
        visits, inside, broken_i = 0, False, None
        for k in range(i + 1, n):
            touch = l[k] <= proximal if up else h[k] >= proximal
            if (up and c[k] < distal) or (not up and c[k] > distal):
                broken_i = k
                break
            if touch and not inside and k > i + 1:
                visits += 1
            inside = touch
        if broken_i is not None:
            continue
        lo_, hi_ = sorted((proximal, distal))
        zones.append({
            "type": "demand" if up else "supply", "pattern": pattern,
            "low": _r(lo_), "high": _r(hi_), "proximal": _r(proximal), "distal": _r(distal),
            "t": df.index[base[0]], "i": base[0], "formed_t": df.index[i],
            "departure_atr": _r(departure, 1), "visits": visits,
            "freshness": "fresh" if visits == 0 else "tested" if visits == 1 else "weak",
        })
    # Overlapping zones of one type: keep the stronger, more recent one.
    zones.sort(key=lambda z: (-z["departure_atr"], -z["i"]))
    kept: list[dict] = []
    for z in zones:
        if any(k["type"] == z["type"] and z["low"] <= k["high"] and z["high"] >= k["low"] for k in kept):
            continue
        kept.append(z)
    price = float(c[-1])
    demand = sorted([z for z in kept if z["type"] == "demand" and z["low"] <= price],
                    key=lambda z: price - z["high"])[:max_each]
    supply = sorted([z for z in kept if z["type"] == "supply" and z["high"] >= price],
                    key=lambda z: z["low"] - price)[:max_each]
    for z in demand + supply:
        z["inside"] = z["low"] <= price <= z["high"]
        z["dist_pts"] = _r(0 if z["inside"] else (price - z["high"] if z["type"] == "demand" else z["low"] - price))
        z["strength"] = _zone_strength(z)
    return demand + supply


def _zone_strength(z: dict) -> str:
    s = (2 if z["freshness"] == "fresh" else 1 if z["freshness"] == "tested" else 0) + \
        (2 if z["departure_atr"] >= 2.5 else 1 if z["departure_atr"] >= 1.5 else 0) + \
        (1 if z["pattern"] in ("DBR", "RBD") else 0)  # reversal bases are stronger than continuation
    return "strong" if s >= 4 else "medium" if s >= 2 else "weak"


# ── Support / resistance ──────────────────────────────────────────────────────

def sr_levels(df: pd.DataFrame, piv: list[dict], atr: float, key: str, per_side: int = 4,
              lookback: int = 160) -> list[dict]:
    """
    Horizontal levels from clustered swing points (tolerance 0.3 ATR).
    A level touched from both sides (a swing high AND a swing low) is a
    "flip" level — old resistance that became support or vice versa.
    Adds the nearest round numbers (500s on NIFTY, 1000s on BANK NIFTY).
    """
    price = float(df["Close"].iloc[-1])
    n = len(df)
    pts = sorted((p for p in piv if p["i"] >= n - lookback), key=lambda p: p["price"])
    clusters: list[list[dict]] = []
    for p in pts:  # join a cluster only while within 0.35 ATR of its centre
        if clusters and abs(p["price"] - np.mean([q["price"] for q in clusters[-1]])) <= 0.35 * atr:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    out = []
    for cl in clusters:
        lvl = float(np.mean([p["price"] for p in cl]))
        kinds = {p["kind"] for p in cl}
        last_i = max(p["i"] for p in cl)
        touches = len(cl)
        role = "support" if lvl < price else "resistance"
        # Role reversal: a level made only of swing highs that price is now
        # above is old resistance acting as support (and vice versa).
        note = ("old resistance → now support" if role == "support" and kinds == {"H"} else
                "old support → now resistance" if role == "resistance" and kinds == {"L"} else
                "tested from both sides" if len(kinds) == 2 else None)
        score = touches + (1 if note else 0) + 2 * last_i / max(n, 1)
        out.append({"price": _r(lvl), "touches": touches, "flip": note is not None and len(kinds) == 1,
                    "note": note, "last_t": df.index[last_i], "kind": "swing", "score": round(score, 2),
                    "role": role})
    step = ROUND_STEP.get(key, 500)
    base = math.floor(price / step) * step
    for rn in (base, base + step):
        if not any(abs(x["price"] - rn) <= 0.3 * atr for x in out):
            out.append({"price": float(rn), "touches": 0, "flip": False, "note": "round number", "last_t": None, "kind": "round",
                        "score": 0.8, "role": "support" if rn < price else "resistance"})
    sup = sorted([x for x in out if x["role"] == "support"], key=lambda x: -x["price"])
    res = sorted([x for x in out if x["role"] == "resistance"], key=lambda x: x["price"])
    # Nearest first, but drop the weakest single touches when stronger ones exist.
    def pick(xs):
        # Nearest levels within 6 ATR (further away they don't matter for the
        # next few sessions); if none are that close, the nearest two.
        near = [x for x in xs if abs(x["price"] - price) <= 6 * atr] or xs[:2]
        for x in near:
            x["major"] = x["touches"] >= 2 or bool(x["note"] and x["kind"] == "swing")
        return sorted(near, key=lambda x: abs(x["price"] - price))[:per_side]
    return pick(sup) + pick(res)


# ── Trend read ────────────────────────────────────────────────────────────────

def trend_read(df: pd.DataFrame, piv: list[dict], events: list[dict], bos_trend: int,
               zones: list[dict], atr: float) -> dict:
    """Trend direction, strength and phase in words + a −3..+3 score."""
    close = df["Close"]
    price = float(close.iloc[-1])
    e20 = indicators.ema(close, 20)
    e50 = indicators.ema(close, 50)
    adx = indicators.adx(df) if len(df) > 30 else pd.Series([np.nan])
    adx_v = _r(adx.iloc[-1], 1)
    ema_s = 1 if price > e20.iloc[-1] > e50.iloc[-1] else -1 if price < e20.iloc[-1] < e50.iloc[-1] else 0
    hs = [p for p in piv if p["kind"] == "H"][-2:]
    ls = [p for p in piv if p["kind"] == "L"][-2:]
    lab = {p["label"] for p in hs[-1:] + ls[-1:]}
    swing_s = 1 if lab <= {"HH", "HL", "EQL"} and lab & {"HH", "HL"} else \
        -1 if lab <= {"LH", "LL", "EQH"} and lab & {"LH", "LL"} else 0
    score = bos_trend + ema_s + swing_s
    if score >= 2:
        direction = "up"
    elif score <= -2:
        direction = "down"
    else:
        direction = "range"
    trending = adx_v is not None and adx_v >= 22
    strength = ("strong" if abs(score) == 3 and trending else "moderate" if abs(score) >= 2 else "weak")
    last_h = hs[-1] if hs else None
    last_l = ls[-1] if ls else None
    last_ev = events[-1] if events else None
    # The level that, if CLOSED through, flips the trend (CHoCH trigger).
    protected = (last_l["price"] if direction == "up" and last_l else
                 last_h["price"] if direction == "down" and last_h else None)
    # Where the trend resumes (BOS trigger).
    resume = (last_h["price"] if direction == "up" and last_h else
              last_l["price"] if direction == "down" and last_l else None)
    in_zone = next((z for z in zones if z.get("inside")), None)
    if direction == "up":
        if last_h and price >= last_h["price"] - 0.3 * atr:
            phase = "impulse — pressing the highs"
        elif in_zone and in_zone["type"] == "demand":
            phase = "pullback into 4H demand"
        else:
            phase = "pullback within the uptrend"
    elif direction == "down":
        if last_l and price <= last_l["price"] + 0.3 * atr:
            phase = "impulse — pressing the lows"
        elif in_zone and in_zone["type"] == "supply":
            phase = "bounce into 4H supply"
        else:
            phase = "bounce within the downtrend"
    else:
        rng_hi = max((p["price"] for p in hs), default=None)
        rng_lo = min((p["price"] for p in ls), default=None)
        if rng_hi and rng_lo and rng_hi > rng_lo:
            pos = (price - rng_lo) / (rng_hi - rng_lo)
            phase = ("at the top of the range" if pos >= 0.8 else "at the bottom of the range" if pos <= 0.2
                     else "middle of the range — no edge")
        else:
            phase = "no clear swings yet"
    words = {"up": "Uptrend", "down": "Downtrend", "range": "Range / transition"}[direction]
    return {
        "direction": direction, "label": words, "strength": strength, "score": score, "phase": phase,
        "adx": adx_v, "trending": trending, "ema20": _r(e20.iloc[-1]), "ema50": _r(e50.iloc[-1]),
        "ema_words": ("price above the rising 20 & 50 EMA" if ema_s == 1 else
                      "price below the 20 & 50 EMA" if ema_s == -1 else "price tangled with the 20 / 50 EMA"),
        "swing_words": " / ".join(p["label"] for p in (hs[-1:] + ls[-1:]) if p.get("label")) or "—",
        "last_break": last_ev, "protected": _r(protected), "resume": _r(resume),
        "last_high": last_h, "last_low": last_l,
        "parts": {"structure": bos_trend, "ema": ema_s, "swings": swing_s},
    }


# ── Everything for one timeframe ─────────────────────────────────────────────

def analyse(key: str, bars: pd.DataFrame, k: int = 2, tf: str = "4H", keep: int = 180) -> dict | None:
    """Full read of one timeframe. `bars` = OHLC candles (4H or daily)."""
    df = lv.clean(bars)
    if len(df) < 30:
        return None
    atr_s = indicators.atr(df)
    atr = float(atr_s.iloc[-1]) if not math.isnan(atr_s.iloc[-1]) else float((df["High"] - df["Low"]).mean())
    piv = pivots(df, k)
    events, bos_trend = structure_breaks(df, piv)
    zones = sd_zones(df, atr_s)
    tl = trendlines(df, piv, atr)
    levels = sr_levels(df, piv, atr, key)
    tr = trend_read(df, piv, events, bos_trend, zones, atr)
    first = max(len(df) - keep, 0)
    view = df.iloc[first:]
    e20 = indicators.ema(df["Close"], 20).iloc[first:]
    e50 = indicators.ema(df["Close"], 50).iloc[first:]
    price = float(df["Close"].iloc[-1])
    return {
        "tf": tf, "key": key, "price": _r(price), "atr": _r(atr), "as_of": df.index[-1],
        "trend": tr,
        "pivots": [p for p in piv if p["i"] >= first][-24:],
        "events": [e for e in events if e["i"] >= first][-8:],
        "trendlines": tl, "zones": zones, "levels": levels,
        "bars": [{"t": t, "o": _r(r.Open), "h": _r(r.High), "l": _r(r.Low), "c": _r(r.Close)}
                 for t, r in view.iterrows()],
        "ema20": [_r(v) for v in e20], "ema50": [_r(v) for v in e50],
    }


def multi_tf(key: str, daily: pd.DataFrame | None, h1: pd.DataFrame | None) -> dict:
    """4H (main), 1D (context) and 1H (timing) reads for one index."""
    b4 = bars_4h(h1, daily)
    out = {"4H": analyse(key, b4, k=2, tf="4H") if len(b4) else None,
           "1D": analyse(key, lv.clean(daily), k=3, tf="1D", keep=120) if daily is not None else None,
           "1H": None}
    h = lv.clean(h1)
    if len(h):
        mins = h.index.hour * 60 + h.index.minute
        h = h[(mins >= OPEN_MIN) & (mins < CLOSE_MIN)]
        out["1H"] = analyse(key, h.tail(240), k=2, tf="1H", keep=0)
        if out["1H"]:  # timing only: no need to ship its candles twice
            out["1H"].update(bars=[], ema20=[], ema50=[], pivots=out["1H"]["pivots"][-6:])
    return out
