"""
Day plan + chart map from multi-timeframe price structure.

This is the ONE plan the website (Today + Chart), Telegram and the PLAN_LEVEL strategy share.
It is computed by the engine from closed candles only; the browser never derives a level.

Bias        swing structure of 4H (weight 3), 1H (2) and 30m (1): BULLISH = +1, BEARISH = −1,
            RANGE = 0 → score −6…+6. ≥ +3 BULLISH, ≤ −3 BEARISH, otherwise RANGE (two-sided).
            The daily trend is shown as context only. (Replaces the old pre-open "mood", which
            read the daily/weekly trend and said bullish on 14 Dec while 4H and 1H were making
            lower highs and lower lows.)
Levels      support / resistance = clusters of CONFIRMED swing highs/lows on 4H, 1H and 30m
            (tolerance 0.3 × 1H ATR), plus the previous day's high/low. Nearest three each side.
Trendlines  per timeframe: the best unbroken rising line through higher lows and falling line
            through lower highs (modules/structure.trendlines), plus the most recent broken one.
Swings      the confirmed pivots of each timeframe with their HH / HL / LH / LL labels.
Scenarios   both sides, always (feedback 3 Dec: a map, not a one-sided call), ordered so the side
            WITH the bias comes first:
              break      15m close beyond the nearest level, entry on the close, stop back inside
                         (30m swing or 0.5 × 1H ATR), T1/T2 = the next levels
              pullback   with the bias only: a rejection candle at the nearest opposing level
            A side whose first target is closer than 1.2 R is shown as "no room".
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from engine.structure import mtf
from modules import structure as legacy

PLAN_TFS = ("4h", "1h", "30m")
CHART_TFS = ("4h", "1h", "30m", "15m", "5m")
WEIGHT = {"4h": 3, "1h": 2, "30m": 1}
PIVOTS_BACK = {"4h": 24, "1h": 36, "30m": 36}
MIN_RR = 1.2


def _r(x, nd=2):
    try:
        if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def _iso(t):
    return t.isoformat() if hasattr(t, "isoformat") else t


# ── chart map ────────────────────────────────────────────────────────────────

def trendlines(frames, struct: dict, tf: str) -> list[dict]:
    st = struct.get(tf)
    df = mtf.tf_df(frames, tf)
    if st is None or df is None or len(df) < 20 or not st.pivots:
        return []
    piv = [p for p in st.pivots if not p.get("seed") and "i" in p and p["i"] < len(df)]
    try:
        raw = legacy.trendlines(df, piv, st.atr or 1.0)
    except Exception:
        return []
    out = []
    last_t = df.index[-1]
    for key, v in raw.items():
        side = "support" if key.endswith("support") else "resistance"
        end_t = v.get("broken_t") if v.get("broken") and v.get("broken_t") is not None else last_t
        n_end = df.index.get_loc(end_t) if end_t in df.index else len(df) - 1
        slope = float(v["slope_per_bar"] or 0.0)
        end_px = float(v["p1"]["price"]) + slope * (n_end - v["i1"])
        out.append({"tf": tf, "side": side, "broken": bool(v.get("broken")), "touches": int(v.get("touches") or 0),
                    "p1": {"t": _iso(v["p1"]["t"]), "price": _r(v["p1"]["price"])},
                    "p2": {"t": _iso(v["p2"]["t"]), "price": _r(v["p2"]["price"])},
                    "end": {"t": _iso(end_t), "price": _r(end_px)},
                    "now": _r(v.get("now")), "slope_per_bar": _r(slope, 3)})
    return out


def swings(struct: dict, tf: str, n: int = 14) -> list[dict]:
    st = struct.get(tf)
    if st is None:
        return []
    return [{"t": _iso(p["t"]), "price": _r(p["price"]), "kind": p["kind"], "label": p.get("label") or ""}
            for p in st.pivots if not p.get("seed")][-n:]


def sr_levels(struct: dict, price: float, prev: dict | None, atr1: float, per_side: int = 3) -> list[dict]:
    """Horizontal support / resistance from clustered confirmed swings of 4H, 1H and 30m (+ PDH / PDL)."""
    pts: list[dict] = []
    for tf in PLAN_TFS:
        st = struct.get(tf)
        if st is None:
            continue
        for p in [q for q in st.pivots if not q.get("seed")][-PIVOTS_BACK[tf]:]:
            pts.append({"price": float(p["price"]), "kind": p["kind"], "tf": tf, "w": WEIGHT[tf], "t": p["t"],
                        "label": p.get("label")})
    prev = prev or {}
    for k, kind, why in (("high", "H", "PDH"), ("low", "L", "PDL")):
        if prev.get(k):
            pts.append({"price": float(prev[k]), "kind": kind, "tf": "1d", "w": 2, "t": None, "label": why})
    if not pts or not price:
        return []
    tol = max(0.3 * atr1, price * 0.0006)
    pts.sort(key=lambda p: p["price"])
    clusters: list[list[dict]] = []
    for p in pts:
        if clusters and abs(p["price"] - float(np.mean([q["price"] for q in clusters[-1]]))) <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    lv = []
    for cl in clusters:
        w = sum(q["w"] for q in cl)
        px = sum(q["price"] * q["w"] for q in cl) / w
        tfs = sorted({q["tf"] for q in cl}, key=lambda x: ["4h", "1h", "30m", "1d"].index(x))
        tags = sorted({q["label"] for q in cl if q["label"] in ("PDH", "PDL")})
        kinds = {q["kind"] for q in cl}
        lv.append({"price": _r(px), "touches": len(cl), "score": w, "tfs": tfs, "tags": tags,
                   "flip": len(kinds) == 2,
                   "why": " · ".join([f"{len([q for q in cl if q['tf'] == tf])}× {tf.upper()} swing" for tf in tfs if tf != "1d"]
                                     + tags + (["tested from both sides"] if len(kinds) == 2 else []))})
    # a level within 0.1 ATR of price is "at price": it belongs to neither side yet
    res = sorted([x for x in lv if x["price"] > price + 0.1 * atr1], key=lambda x: x["price"])
    sup = sorted([x for x in lv if x["price"] < price - 0.1 * atr1], key=lambda x: -x["price"])

    def pick(xs):
        """Nearest levels, but a single-touch 30m level gives way to a stronger one within 0.6 ATR."""
        out = []
        for x in xs:
            if out and abs(x["price"] - out[-1]["price"]) < 0.6 * atr1:
                if x["score"] > out[-1]["score"]:
                    out[-1] = x
                continue
            if x["score"] < 2 and len(out) < per_side and any(abs(y["price"] - x["price"]) < 0.8 * atr1 and y["score"] >= 2 for y in xs):
                continue
            out.append(x)
            if len(out) == per_side:
                break
        return out

    out = []
    for i, x in enumerate(pick(res)):
        out.append({**x, "role": "R", "name": f"R{i + 1}"})
    for i, x in enumerate(pick(sup)):
        out.append({**x, "role": "S", "name": f"S{i + 1}"})
    return out


# ── bias ─────────────────────────────────────────────────────────────────────

def _last_labels(st) -> str:
    if st is None:
        return ""
    hs = [p.get("label") for p in st.pivots if p["kind"] == "H" and not p.get("seed") and p.get("label")][-1:]
    ls = [p.get("label") for p in st.pivots if p["kind"] == "L" and not p.get("seed") and p.get("label")][-1:]
    return "/".join(hs + ls)


def bias(struct: dict) -> dict:
    rows, score = [], 0
    for tf in PLAN_TFS:
        st = struct.get(tf)
        lab = st.label if st is not None else "RANGE"
        v = 1 if lab == "BULLISH" else -1 if lab == "BEARISH" else 0
        score += WEIGHT[tf] * v
        ev = st.events[-1] if st is not None and st.events else None
        rows.append({"tf": tf, "label": lab, "strength": st.strength if st is not None else "weak",
                     "swings": _last_labels(st), "protected": _r(st.protected) if st is not None else None,
                     "event": (f"{ev['kind']} {'up' if ev['dir'] in (1, 'up', 'UP', 'BULLISH') else 'down'} "
                               f"{float(ev['level']):,.0f}") if ev else None})
    label = "BULLISH" if score >= 3 else "BEARISH" if score <= -3 else "RANGE"
    d = struct.get("1d")
    lead = {"BULLISH": "Bullish", "BEARISH": "Bearish", "RANGE": "Two-sided"}[label]
    parts = [f"{r['tf'].upper()} {r['label'].lower()}" + (f" (last {r['event']})" if r["event"] else "") for r in rows]
    against = [r["tf"].upper() for r in rows if label != "RANGE" and r["label"] not in (label, "RANGE")]
    words = f"{lead} — " + ", ".join(parts)
    if against:
        words += f"; {' and '.join(against)} against (pullback inside the bigger move)"
    flip = rows[1]["protected"] if label != "RANGE" else None
    return {"label": label, "score": score, "rows": rows, "words": words,
            "daily": d.label if d is not None else None,
            "flip": flip, "flip_words": (f"1H structure flips {'below' if label == 'BULLISH' else 'above'} {flip:,.0f}"
                                         if flip else None)}


# ── scenarios ────────────────────────────────────────────────────────────────

def _swing_beyond(struct: dict, tf: str, level: float, below: bool) -> float | None:
    st = struct.get(tf)
    if st is None:
        return None
    xs = [p["price"] for p in st.pivots if not p.get("seed") and p["kind"] == ("L" if below else "H")
          and ((p["price"] < level) if below else (p["price"] > level))]
    return (max(xs) if below else min(xs)) if xs else None


def stop_dist(struct: dict, level: float, atr1: float, below: bool, buf: float) -> float:
    """Stop distance from a broken level: back beyond the nearest 30m swing on the other side, clamped to
    0.4–0.5 × 1H ATR (a level that is reclaimed by more than that was not a real break)."""
    sw = _swing_beyond(struct, "30m", level, below=below)
    d = abs(level - sw) + buf if sw is not None else 0.5 * atr1
    return min(max(d, 0.4 * atr1), 0.5 * atr1)


def _scenario(kind: str, side: str, trigger: float, entry: float, stop: float, targets: list[float], words: str,
              with_bias: bool, cond: str) -> dict:
    g = 1 if side == "LONG" else -1
    risk = abs(entry - stop)
    # targets = the next levels in the way (the market's, not a fixed multiple); measured 2R/3R only when
    # fewer than two levels lie beyond the entry
    tg = sorted({round(t, 2) for t in targets if (t - entry) * g > 0.15 * risk}, key=lambda t: (t - entry) * g)[:2]
    for m in (2, 3):
        if len(tg) >= 2:
            break
        x = round(entry + g * m * risk, 2)
        if not tg or (x - tg[-1]) * g > 0.25 * risk:
            tg.append(x)
    while len(tg) < 2:                       # the only level is beyond 3R: T2 = T1 + 1R
        tg.append(round((tg[-1] if tg else entry) + g * risk, 2))
    rr = abs(tg[0] - entry) / risk if risk > 0 else None
    ok = rr is not None and rr >= MIN_RR
    return {"kind": kind, "side": side, "option": "CE" if side == "LONG" else "PE", "with_bias": with_bias,
            "trigger": _r(trigger), "condition": cond, "entry": _r(entry), "stop": _r(stop),
            "t1": _r(tg[0]), "t2": _r(tg[1]), "risk_pts": _r(risk), "rr": _r(rr), "ok": ok, "words": words,
            "why_not": None if ok else f"first target only 1:{rr:.1f} away — no room until the next level breaks"
            if rr is not None else "no stop distance"}


def scenarios(struct: dict, levels: list[dict], price: float, atr1: float, b: dict) -> list[dict]:
    R = [x["price"] for x in levels if x["role"] == "R"]
    S = [x["price"] for x in levels if x["role"] == "S"]
    buf = max(0.08 * atr1, price * 0.0002)
    out = []
    lab = b["label"]
    if R:
        r1 = R[0]
        stop = r1 - stop_dist(struct, r1, atr1, below=True, buf=buf)
        out.append(_scenario("break", "LONG", r1, r1 + buf, stop, R[1:],
                             f"15m close above R1 {r1:,.0f}, retest holds → CE side", lab == "BULLISH",
                             f"15m close > {r1 + buf:,.0f}"))
    if S:
        s1 = S[0]
        stop = s1 + stop_dist(struct, s1, atr1, below=False, buf=buf)
        out.append(_scenario("break", "SHORT", s1, s1 - buf, stop, S[1:],
                             f"15m close below S1 {s1:,.0f}, retest fails → PE side", lab == "BEARISH",
                             f"15m close < {s1 - buf:,.0f}"))
    # pullback with the bias: sell a rejection at resistance / buy a hold at support
    if lab == "BEARISH" and R and S:
        r1 = R[0]
        out.append(_scenario("pullback", "SHORT", r1, r1 - buf, r1 + 0.45 * atr1, S,
                             f"rally into R1 {r1:,.0f} gets rejected (15m wick above, close below) → PE side", True,
                             f"15m high ≥ {r1 - buf:,.0f} and close < {r1 - buf:,.0f}"))
    if lab == "BULLISH" and R and S:
        s1 = S[0]
        out.append(_scenario("pullback", "LONG", s1, s1 + buf, s1 - 0.45 * atr1, R,
                             f"dip into S1 {s1:,.0f} holds (15m wick below, close above) → CE side", True,
                             f"15m low ≤ {s1 + buf:,.0f} and close > {s1 + buf:,.0f}"))
    for s in out:                 # what the engine will actually enter (decision gate PLAN BIAS, mode "with")
        s["auto"] = bool(s["ok"] and (s["with_bias"] or lab == "RANGE"))
    out.sort(key=lambda s: (not s["with_bias"], not s["ok"], s["kind"] != "break"))
    return out


def telegram_lines(k: str, st: dict, esc, f0) -> list[str]:
    """The plan as the 8:45 / opening message shows it — the same numbers as the website's Plan panel."""
    p = st.get("plan") or {}
    b = p.get("bias") or {}
    if not b:
        return []
    arrow = {"BULLISH": "▲", "BEARISH": "▼"}
    tfs = " ".join(f"{r['tf'].upper()} {arrow.get(r['label'], '◆')}" for r in b.get("rows") or [])
    word = {"BULLISH": "bullish", "BEARISH": "bearish", "RANGE": "two-sided"}.get(b.get("label"), "—")
    out = [f"<b>{esc(k)}</b> {f0(st.get('price'))} · structure {esc(word)} ({esc(tfs)})"
           + (f" · daily {esc(str(b.get('daily')).lower())}" if b.get("daily") else "")]
    lv = p.get("levels") or []
    R = sorted([x for x in lv if x["role"] == "R"], key=lambda x: x["price"])
    S = sorted([x for x in lv if x["role"] == "S"], key=lambda x: -x["price"])
    rows = ["  ".join(f"{x['name']} {f0(x['price'])}" for x in reversed(R)),
            "  ".join(f"{x['name']} {f0(x['price'])}" for x in S)]
    sc = p.get("scenarios") or []
    up = next((x for x in sc if x["side"] == "LONG" and x["kind"] == "break"), None)
    dn = next((x for x in sc if x["side"] == "SHORT" and x["kind"] == "break"), None)

    def c(x, key, pre=""):
        return (pre + f0(x[key])) if x and x.get(key) is not None else "—"
    hdr_u = ("★Up" if up and up["with_bias"] else "Up")
    hdr_d = ("★Down" if dn and dn["with_bias"] else "Down")
    rows += ["", f"{'':8}{hdr_u:>9}{hdr_d:>9}",
             f"{'Trigger':8}{c(up, 'entry', '>'):>9}{c(dn, 'entry', '<'):>9}",
             f"{'Stop':8}{c(up, 'stop'):>9}{c(dn, 'stop'):>9}",
             f"{'T1':8}{c(up, 't1'):>9}{c(dn, 't1'):>9}",
             f"{'T2':8}{c(up, 't2'):>9}{c(dn, 't2'):>9}",
             f"{'R:R':8}{('1:' + str(up['rr'])) if up and up.get('rr') else '—':>9}{('1:' + str(dn['rr'])) if dn and dn.get('rr') else '—':>9}"]
    out.append("<pre>" + esc("\n".join(rows)) + "</pre>")
    for x in sc:
        if x["kind"] == "pullback" and x["ok"]:
            out.append(esc(f"★ with trend: {x['words']} (stop {f0(x['stop'])}, T1 {f0(x['t1'])})"))
    for x in (up, dn):
        if x and not x["ok"]:
            out.append(esc(f"{'up' if x is up else 'down'}: {x['why_not']}"))
    if p.get("no_trade"):
        out.append(esc(f"no trade between {f0(p['no_trade']['lo'])} and {f0(p['no_trade']['hi'])}"))
    if b.get("flip_words"):
        out.append(esc(f"structure is wrong if: {b['flip_words']}"))
    return out


def build(ctx, price: float | None = None, at=None) -> dict:
    """The plan as of ctx.t (closed candles only). `price` / `at`: re-plan against a live tick between candle
    closes — the structure and levels are the same, but which level is support or resistance, the nearest
    triggers and the no-trade band follow the price as it moves."""
    struct = ctx.struct
    s1 = struct.get("1h")
    atr1 = float(s1.atr) if s1 is not None and s1.atr else max(ctx.atr_15m * 2, 1.0)
    price = float(price if price is not None else ctx.price)
    b = bias(struct)
    levels = sr_levels(struct, price, ctx.prev, atr1)
    sc = scenarios(struct, levels, price, atr1, b)
    R = [x["price"] for x in levels if x["role"] == "R"]
    S = [x["price"] for x in levels if x["role"] == "S"]
    no_trade = {"lo": S[0], "hi": R[0]} if R and S else None
    best = next((s for s in sc if s["with_bias"] and s["ok"]), None)
    if b["label"] == "RANGE":
        headline = (f"Two-sided: no trade between {S[0]:,.0f} and {R[0]:,.0f}; trade the side that breaks and holds"
                    if no_trade else "Two-sided: wait for a level to break")
    elif best:
        headline = f"{b['label'].title()} bias — {best['words']}"
    else:
        headline = f"{b['label'].title()} bias — no with-trend setup has room yet; wait"
    return {"t": (at.isoformat() if at is not None else ctx.t.isoformat()), "price": _r(price), "atr_1h": _r(atr1),
            "candles_as_of": ctx.t.isoformat(), "bias": b, "levels": levels,
            "scenarios": sc, "no_trade": no_trade, "headline": headline,
            "note": "A map of where a trade would make sense, built from 4H/1H/30m swings. "
                    "The engine enters only when a trigger actually fires and every gate passes."}


def chart_map(ctx) -> dict:
    """Swings (HH/HL/LH/LL) and trendlines per chart timeframe; the S/R levels are the plan's."""
    out = {}
    for tf in CHART_TFS:
        out[tf] = {"swings": swings(ctx.struct, tf), "trendlines": trendlines(ctx.frames, ctx.struct, tf),
                   "trend": ctx.struct[tf].label if tf in ctx.struct else None}
    return out
