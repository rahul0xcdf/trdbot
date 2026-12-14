"""
Support / resistance ZONES built from evidence — the replacement for the
planner's list of named points.

1. Evidence  Every reference the market data actually produced, each with its
             source, timeframe, price band and formation time:
               prior day high / low / close, prior week high / low,
               confirmed 4H / 1H / 15m swing pivots, 4H / 1H supply-demand bases,
               prior-session POC / VAH / VAL, today's CPR, today's opening range
               (once complete), session VWAP, VWAP anchored at the last 1H swing,
               today's high / low (after 10:00), unbroken trendlines with ≥ 3
               touches (projected to now), option OI walls (positioning only),
               round numbers (weakest; never a zone on their own).
2. Cluster   Evidence whose bands lie within `cluster_atr × daily ATR` merge into
             one zone, as long as the zone stays narrower than `max_width_atr ×
             daily ATR` (a sprawling cluster is two zones, not one).
3. History   Each zone is checked against past candles: a REACTION is a visit
             into the zone followed by a move of ≥ `react_atr × ATR` away on the
             side it came from, before any close through the far edge. Touches
             during one continuous move count once (a new reaction needs the
             previous visit to have resolved). A close through the far edge is a
             BREAK (the zone flips role).
4. Score     0–100 = source weights (each source type counted once, capped) +
             9 per independent reaction (cap 36) + recency − breaks since the last
             reaction. strong ≥ 55, medium ≥ 35, weak < 35 (weak zones are kept
             in the ledger but not drawn or used for trades).
5. Select    Nearest valid support below and resistance above current price (max
             3 a side). If the nearest valid zone is far (> `far_atr × ATR`), the
             map says so — no nearer level is invented.

Weights are priors; `python main.py levels-study` measures, out of sample,
whether price actually reacts more at higher-scored zones (docs/ENGINE_STATUS.md
records the result). Every zone carries its full evidence list, reaction
history and invalidation rule, and a stable id; the service stores each zone
the first time it is created and never edits it (engine/storage.record_zone).
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from modules import levels as lv
from modules import structure as legacy
from engine.clock import IST
from engine.structure.pivots import TFStructure, atr

WEIGHTS = {
    "PDH": 14, "PDL": 14, "PDC": 8, "PWH": 14, "PWL": 14,
    "swing_4h": 18, "swing_1h": 10, "swing_15m": 5,
    "sd_4h": 16, "sd_1h": 8,
    "POC": 8, "VAH": 7, "VAL": 7, "CPR": 4,
    "OR_high": 10, "OR_low": 10, "VWAP": 6, "AVWAP": 6, "day_high": 6, "day_low": 6,
    "trendline": 10, "OI_wall": 6, "round": 3,
}
SOURCE_CAP = 55
REACTION_PTS, REACTION_CAP = 9, 36
STRONG, MEDIUM = 55, 35


@dataclass
class ZoneConfig:
    cluster_atr: float = 0.06       # evidence within 6% of daily ATR merges (≈ 15 pts on NIFTY)
    max_width_atr: float = 0.25     # widest a single zone may be
    min_width_atr: float = 0.03     # narrowest (a single price gets ± half of this)
    react_atr: float = 0.20         # a reaction must travel 20% of daily ATR away from the zone
    break_buf_atr: float = 0.03     # a close beyond the far edge by this much = break
    far_atr: float = 0.60           # nearest valid zone further than this → "far" note
    lookback_sessions_15m: int = 25
    lookback_sessions_1h: int = 60
    per_side: int = 3
    min_strength: int = MEDIUM


@dataclass
class Evidence:
    source: str
    tf: str
    lo: float
    hi: float
    t: pd.Timestamp | None
    detail: str
    dynamic: bool = False           # VWAP / AVWAP / trendline: value moves with time

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2

    def as_dict(self) -> dict:
        return {"source": self.source, "tf": self.tf, "lo": round(self.lo, 2), "hi": round(self.hi, 2),
                "t": self.t.isoformat() if self.t is not None else None, "detail": self.detail, "dynamic": self.dynamic}


@dataclass
class Zone:
    id: str
    instrument: str
    lo: float
    hi: float
    evidence: list[Evidence]
    reactions: list[dict] = field(default_factory=list)
    breaks: list[dict] = field(default_factory=list)
    score: int = 0
    grade: str = "weak"
    role: str = "support"           # relative to the price at evaluation: support | resistance | inside
    status: str = "fresh"           # fresh | tested | flipped | broken
    distance: float = 0.0           # points from price to the nearest edge (0 when inside)
    distance_atr: float = 0.0
    respect: float = 0.0            # reactions / (reactions + breaks) over the lookback
    timeframe: str = ""
    created_at: str = ""
    invalidation: str = ""
    why: str = ""

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2

    def as_dict(self) -> dict:
        return {
            "id": self.id, "instrument": self.instrument, "lo": round(self.lo, 2), "hi": round(self.hi, 2),
            "mid": round(self.mid, 2), "timeframe": self.timeframe, "role": self.role, "status": self.status,
            "score": self.score, "grade": self.grade, "distance": round(self.distance, 1),
            "distance_atr": round(self.distance_atr, 2),
            "sources": sorted({e.source for e in self.evidence}),
            "evidence": [e.as_dict() for e in self.evidence],
            "reactions": [{**r, "t": r["t"].isoformat()} for r in self.reactions[-6:]],
            "reaction_count": len(self.reactions), "break_count": len(self.breaks), "respect": self.respect, "breaks": [{**b, "t": b["t"].isoformat()} for b in self.breaks[-4:]],
            "tested": bool(self.reactions or self.breaks),
            "last_reaction": self.reactions[-1]["t"].isoformat() if self.reactions else None,
            "created_at": self.created_at, "invalidation": self.invalidation, "why": self.why,
        }


# ── 1. Evidence ───────────────────────────────────────────────────────────────

_CACHE: dict = {}      # HTF evidence and old-history reactions only change when an hourly bar closes


def _cached(key, fn):
    if len(_CACHE) > 20000:
        _CACHE.clear()
    if key not in _CACHE:
        _CACHE[key] = fn()
    return _CACHE[key]


def _band(price: float, w: float) -> tuple[float, float]:
    return price - w / 2, price + w / 2


def prior_week(d1: pd.DataFrame, t: datetime) -> tuple[float, float] | None:
    if not len(d1):
        return None
    wk = pd.Timestamp(t).isocalendar()
    prev = d1[[(x.isocalendar()[0], x.isocalendar()[1]) < (wk[0], wk[1]) for x in d1.index]]
    if not len(prev):
        return None
    last = prev.index[-1].isocalendar()
    w = prev[[(x.isocalendar()[0], x.isocalendar()[1]) == (last[0], last[1]) for x in prev.index]]
    return float(w["High"].max()), float(w["Low"].min())


def collect(frames, t: datetime, struct: dict[str, TFStructure], atr_d: float, cfg: ZoneConfig,
            chain=None, round_step: float = 100.0) -> list[Evidence]:
    """Everything that can justify a level at time t, from data known at t."""
    ev: list[Evidence] = []
    mw = cfg.min_width_atr * atr_d
    t = pd.Timestamp(t)
    today = t.date()
    d1 = frames.df("1d")
    if len(d1):
        p = d1.iloc[-1]
        pt = d1.index[-1]
        for src, v in (("PDH", p["High"]), ("PDL", p["Low"]), ("PDC", p["Close"])):
            ev.append(Evidence(src, "1d", *_band(float(v), mw), pt, f"prior session {src[2:]} {pt:%d %b}"))
        pw = prior_week(d1, t)
        if pw:
            ev.append(Evidence("PWH", "1w", *_band(pw[0], mw), None, "prior week high"))
            ev.append(Evidence("PWL", "1w", *_band(pw[1], mw), None, "prior week low"))
        pv = lv.floor_pivots(float(p["High"]), float(p["Low"]), float(p["Close"]))
        if pv.get("TC") and pv.get("BC"):
            lo, hi = sorted((pv["BC"], pv["TC"]))
            if hi - lo < mw:
                lo, hi = _band((lo + hi) / 2, mw)
            ev.append(Evidence("CPR", "1d", lo, hi, pt, f"central pivot range {pv['BC']:,.0f}–{pv['TC']:,.0f}"))

    # swing pivots (confirmed only)
    for tf, src, n_last in (("4h", "swing_4h", 16), ("1h", "swing_1h", 14), ("15m", "swing_15m", 10)):
        s = struct.get(tf)
        if not s:
            continue
        for pv_ in [p for p in s.pivots if not p.get("seed")][-n_last:]:
            ev.append(Evidence(src, tf, *_band(float(pv_["price"]), mw), pv_["t"],
                               f"{tf} swing {'high' if pv_['kind'] == 'H' else 'low'}"
                               + (f" ({pv_['label']})" if pv_.get("label") else "") + f" {pv_['t']:%d %b %H:%M}"))

    # supply / demand bases
    for tf, src in (("4h", "sd_4h"), ("1h", "sd_1h")):
        df = frames.df(tf)
        if len(df) >= 30:
            try:
                from modules import indicators
                sdz = _cached(("sd", frames.instrument, tf, df.index[-1], len(df), round(atr_d, 2)),
                              lambda df=df: legacy.sd_zones(df, indicators.atr(df), max_each=3))
                for z in sdz:
                    lo_, hi_ = float(z["low"]), float(z["high"])
                    cap = cfg.max_width_atr * atr_d
                    if hi_ - lo_ > cap:  # keep the proximal part of a sprawling base
                        if z["type"] == "demand":
                            lo_ = hi_ - cap
                        else:
                            hi_ = lo_ + cap
                    ev.append(Evidence(src, tf, lo_, hi_, z["t"],
                                       f"{tf} {z['type']} base ({z['pattern']}, {z['freshness']}, left at {z['departure_atr']}× ATR)"))
            except Exception:
                pass

    # prior-session volume profile + today's intraday references
    b5 = frames.df("5m")
    if len(b5):
        days = sorted(set(b5.index.date))
        prev_days = [d for d in days if d < today]
        if prev_days:
            pdf = b5[b5.index.date == prev_days[-1]]
            step = max(round(atr_d * 0.04 / 5) * 5, 5)
            va = lv.value_area(pdf, step)
            prof = "volume" if "W" in pdf.columns and pdf["W"].nunique() > 1 else "time (no volume)"
            for src in ("POC", "VAH", "VAL"):
                v = va.get(src.lower())
                if v:
                    ev.append(Evidence(src, "1d", *_band(float(v), mw), None,
                                       f"prior session {src} ({prof} profile)"))
        tdf = b5[b5.index.date == today]
        if len(tdf):
            or_end = pd.Timestamp(datetime(today.year, today.month, today.day, 9, 45), tz=IST)
            if t >= or_end:
                first = tdf[tdf.index < or_end]
                if len(first):
                    ev.append(Evidence("OR_high", "5m", *_band(float(first["High"].max()), mw), or_end, "today's 9:15–9:45 range high"))
                    ev.append(Evidence("OR_low", "5m", *_band(float(first["Low"].min()), mw), or_end, "today's 9:15–9:45 range low"))
            vw = lv.vwap_series(tdf)
            if len(vw) and not math.isnan(vw.iloc[-1]):
                ev.append(Evidence("VWAP", "5m", *_band(float(vw.iloc[-1]), mw), t, "session VWAP (now)", dynamic=True))
            if t >= pd.Timestamp(datetime(today.year, today.month, today.day, 10, 0), tz=IST):
                ev.append(Evidence("day_high", "5m", *_band(float(tdf["High"].max()), mw), tdf["High"].idxmax(), "today's high so far"))
                ev.append(Evidence("day_low", "5m", *_band(float(tdf["Low"].min()), mw), tdf["Low"].idxmin(), "today's low so far"))
        # VWAP anchored at the last confirmed 1H swing
        s1 = struct.get("1h")
        if s1 and s1.pivots:
            anchor = s1.pivots[-1]
            seg = b5[b5.index >= anchor["t"]]
            if len(seg) >= 6:
                av = lv.vwap_series(seg)
                if not math.isnan(av.iloc[-1]):
                    ev.append(Evidence("AVWAP", "1h", *_band(float(av.iloc[-1]), mw), anchor["t"],
                                       f"VWAP anchored at the 1h swing {'high' if anchor['kind'] == 'H' else 'low'} {anchor['t']:%d %b %H:%M}",
                                       dynamic=True))

    # trendlines (4H, ≥ 3 touches, unbroken)
    s4 = struct.get("4h")
    df4 = frames.df("4h")
    if s4 and len(df4) >= 30:
        try:
            tl = _cached(("tl", frames.instrument, df4.index[-1], len(df4)),
                         lambda: legacy.trendlines(df4, [p for p in s4.pivots if not p.get("seed")], s4.atr))
            for side in ("support", "resistance"):
                ln = tl.get(side)
                if ln and ln.get("touches", 0) >= 3 and ln.get("next") is not None:
                    ev.append(Evidence("trendline", "4h", *_band(float(ln["next"]), mw), None,
                                       f"4h {'rising support' if side == 'support' else 'falling resistance'} trendline, "
                                       f"{ln['touches']} touches", dynamic=True))
        except Exception:
            pass

    # option OI walls (positioning, not direction)
    if chain is not None and getattr(chain, "legs", None):
        spot = chain.spot
        ce = [x for x in chain.legs if x.kind == "CE" and x.oi and spot and x.strike > spot]
        pe = [x for x in chain.legs if x.kind == "PE" and x.oi and spot and x.strike < spot]
        if ce:
            w = max(ce, key=lambda x: x.oi)
            ev.append(Evidence("OI_wall", "chain", *_band(w.strike, mw), None, f"largest call OI {w.oi:,.0f} at {w.strike:,.0f} ({chain.status.value})"))
        if pe:
            w = max(pe, key=lambda x: x.oi)
            ev.append(Evidence("OI_wall", "chain", *_band(w.strike, mw), None, f"largest put OI {w.oi:,.0f} at {w.strike:,.0f} ({chain.status.value})"))

    # round numbers near price (weakest evidence; they only add to other evidence)
    last = float(b5["Close"].iloc[-1]) if len(b5) else (float(d1["Close"].iloc[-1]) if len(d1) else None)
    if last:
        base = math.floor(last / round_step) * round_step
        for k in range(-3, 4):
            rn = base + k * round_step
            ev.append(Evidence("round", "-", *_band(rn, mw), None, f"round number {rn:,.0f}"))
    return ev


# ── 2. Cluster ────────────────────────────────────────────────────────────────

def cluster(ev: list[Evidence], atr_d: float, cfg: ZoneConfig) -> list[list[Evidence]]:
    tol, maxw = cfg.cluster_atr * atr_d, cfg.max_width_atr * atr_d
    groups: list[list[Evidence]] = []
    for e in sorted(ev, key=lambda e: e.mid):
        if groups:
            g = groups[-1]
            g_lo, g_hi = min(x.lo for x in g), max(x.hi for x in g)
            if e.lo - g_hi <= tol and max(g_hi, e.hi) - min(g_lo, e.lo) <= maxw:
                g.append(e)
                continue
        groups.append([e])
    return groups


# ── 3. History ────────────────────────────────────────────────────────────────

def reactions(df: pd.DataFrame, lo: float, hi: float, move: float, buf: float, until: pd.Timestamp | None = None,
              since: pd.Timestamp | None = None) -> tuple[list[dict], list[dict], pd.Timestamp | None]:
    """
    Independent reactions and breaks of [lo, hi] on closed bars of df.
    A visit starts when a bar trades into the zone from one side; it resolves as a
    reaction when a later close is ≥ move away on the same side, or as a break
    when a close lands beyond the far edge by > buf. Unresolved visits are pending.
    """
    if df is None or not len(df):
        return [], [], None
    d = df
    if since is not None:
        d = d[d.index >= since]
    if until is not None:
        d = d[d.index < until]
    h, l, c = d["High"].to_numpy(float), d["Low"].to_numpy(float), d["Close"].to_numpy(float)
    idx = d.index
    reacts, brks = [], []
    side = None          # "above" | "below": where price last closed outside the zone
    visit = None         # {"from": side, "i": start, "ext": extreme}
    last_touch = None
    for i in range(len(d)):
        if visit is None:
            if side is None:
                side = "above" if c[i] > hi else "below" if c[i] < lo else None
                continue
            touched = (l[i] <= hi) if side == "above" else (h[i] >= lo)
            if touched:
                visit = {"from": side, "i": i}
                last_touch = idx[i]
            else:
                # a gap straight through the zone (no bar traded inside it) is still a break
                if side == "above" and c[i] < lo - buf:
                    brks.append({"t": idx[i], "dir": "down"})
                    side = "below"
                elif side == "below" and c[i] > hi + buf:
                    brks.append({"t": idx[i], "dir": "up"})
                    side = "above"
                continue
        # resolve the open visit on this bar's close
        if visit["from"] == "above":
            if c[i] < lo - buf:
                brks.append({"t": idx[i], "dir": "down"})
                visit, side = None, "below"
            elif c[i] >= hi + move:
                reacts.append({"t": idx[visit["i"]], "side": "support", "move": round(float(c[i] - hi), 1)})
                visit, side = None, "above"
        else:
            if c[i] > hi + buf:
                brks.append({"t": idx[i], "dir": "up"})
                visit, side = None, "above"
            elif c[i] <= lo - move:
                reacts.append({"t": idx[visit["i"]], "side": "resistance", "move": round(float(lo - c[i]), 1)})
                visit, side = None, "below"
        if visit is not None and ((visit["from"] == "above" and l[i] <= hi) or (visit["from"] == "below" and h[i] >= lo)):
            last_touch = idx[i]
    return reacts, brks, last_touch


# ── 4. Score + 5. select ──────────────────────────────────────────────────────

def _zid(instrument: str, lo: float, hi: float, sources: list[str], day) -> str:
    key = f"{instrument}|{day}|{round(lo)}|{round(hi)}|{','.join(sorted(set(sources)))}"
    return f"{instrument[:3]}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


def score_zone(z: Zone, t: pd.Timestamp, session_days: list) -> None:
    by_src: dict[str, int] = {}
    for e in z.evidence:
        by_src[e.source] = by_src.get(e.source, 0) + 1
    src_pts = 0
    for s, n in by_src.items():
        src_pts += WEIGHTS.get(s, 3) + min(n - 1, 2) * 2
    src_pts = min(src_pts, SOURCE_CAP)
    if set(by_src) <= {"round"}:
        src_pts = 0                    # a round number alone is not a level
    # reactions count by recency, scaled by how often the zone was respected rather than run through:
    # a price crossed 9 times and "held" 7 times is a busy price, not a level.
    w = 0.0
    for r in z.reactions:
        ago = sum(1 for d in session_days if d > r["t"].date())
        w += 1.0 if ago <= 10 else 0.6 if ago <= 30 else 0.3
    n_r, n_b = len(z.reactions), len(z.breaks)
    respect = n_r / (n_r + n_b) if (n_r + n_b) else 0.0
    rx = min(w * REACTION_PTS, REACTION_CAP) * max(respect, 0.3) if n_r else 0.0
    rec = 0
    if z.reactions:
        last = z.reactions[-1]["t"].date()
        sess_ago = sum(1 for d in session_days if d > last)
        rec = 9 if sess_ago <= 5 else 4 if sess_ago <= 15 else 0
    last_r = z.reactions[-1]["t"] if z.reactions else None
    brk_after = [b for b in z.breaks if last_r is None or b["t"] > last_r]
    pen = 10 * len(brk_after[-2:])
    z.respect = round(respect, 2)
    z.score = int(max(min(src_pts + rx + rec - pen, 100), 0))
    z.grade = "strong" if z.score >= STRONG else "medium" if z.score >= MEDIUM else "weak"


def build(instrument: str, frames, t: datetime, struct: dict[str, TFStructure], cfg: ZoneConfig | None = None,
          chain=None, round_step: float = 100.0, price: float | None = None) -> dict:
    """
    Zones as of time t. Returns {"atr_d", "price", "zones": [Zone…] (all, scored),
    "support": [...], "resistance": [...], "far": {...}, "evidence_count"}.
    """
    cfg = cfg or ZoneConfig()
    t = pd.Timestamp(t)
    d1 = frames.df("1d")
    atr_d = atr(d1) if len(d1) >= 15 else max(float((d1["High"] - d1["Low"]).mean()) if len(d1) else 0.0, 1.0)
    b5, b15, h1 = frames.df("5m"), frames.df("15m"), frames.df("1h")
    if price is None:
        price = float(b5["Close"].iloc[-1]) if len(b5) else float(d1["Close"].iloc[-1])
    ev = collect(frames, t, struct, atr_d, cfg, chain=chain, round_step=round_step)
    groups = cluster(ev, atr_d, cfg)
    days15 = sorted(set(b15.index.date))
    since15 = pd.Timestamp(datetime.combine(days15[-cfg.lookback_sessions_15m], datetime.min.time()), tz=IST) \
        if len(days15) > cfg.lookback_sessions_15m else None
    hdays = sorted(set(h1.index.date))
    since1h = pd.Timestamp(datetime.combine(hdays[-cfg.lookback_sessions_1h], datetime.min.time()), tz=IST) \
        if len(hdays) > cfg.lookback_sessions_1h else None
    first15 = b15.index[0] if len(b15) else None
    all_days = sorted(set(days15) | set(hdays))
    move15, move1h, buf = cfg.react_atr * atr_d, cfg.react_atr * 1.5 * atr_d, cfg.break_buf_atr * atr_d
    zones: list[Zone] = []
    for g in groups:
        lo, hi = min(e.lo for e in g), max(e.hi for e in g)
        mw = cfg.min_width_atr * atr_d
        if hi - lo < mw:
            m = (lo + hi) / 2
            lo, hi = m - mw / 2, m + mw / 2
        # reactions: 15m where it exists, 1h for the older history before it (no double counting)
        r15, b15_, lt15 = reactions(b15, lo, hi, move15, buf, since=since15)
        r1h, b1h, lt1h = _cached(("rx1h", instrument, round(lo, 2), round(hi, 2), since1h, first15, round(move1h, 2),
                                  h1.index[-1] if len(h1) else None),
                                 lambda: reactions(h1, lo, hi, move1h, buf, since=since1h, until=first15))
        tfs = {e.tf for e in g}
        tf = "4h" if "4h" in tfs else "1d" if "1d" in tfs or "1w" in tfs else "1h" if "1h" in tfs else sorted(tfs)[0]
        z = Zone(id="", instrument=instrument, lo=float(lo), hi=float(hi), evidence=g,
                 reactions=r1h + r15, breaks=b1h + b15_, timeframe=tf)
        score_zone(z, t, all_days)
        if price > hi:
            z.role, z.distance = "support", price - hi
        elif price < lo:
            z.role, z.distance = "resistance", lo - price
        else:
            z.role, z.distance = "inside", 0.0
        z.distance_atr = z.distance / atr_d if atr_d else 0.0
        last_r = z.reactions[-1]["t"] if z.reactions else None
        brk_after = [b for b in z.breaks if last_r is None or b["t"] > last_r]
        z.status = ("broken" if len(brk_after) >= 2 else "flipped" if brk_after else
                    "tested" if z.reactions else "fresh")
        formed = [e.t for e in g if e.t is not None]
        z.created_at = (max(formed) if formed else t).isoformat()
        z.id = _zid(instrument, lo, hi, [e.source for e in g if not e.dynamic], t.date())
        b = buf
        z.invalidation = (f"15m close below {lo - b:,.0f}" if z.role == "support" else
                          f"15m close above {hi + b:,.0f}" if z.role == "resistance" else
                          f"15m close outside {lo - b:,.0f}–{hi + b:,.0f} decides the side")
        srcs = sorted({e.source for e in g}, key=lambda s: -WEIGHTS.get(s, 0))
        z.why = (", ".join(srcs[:4]) + (f"; {len(z.reactions)} reactions" if z.reactions else "; untested")
                 + (f"; broken {len(z.breaks)}×" if z.breaks else ""))
        zones.append(z)
    valid = [z for z in zones if z.score >= cfg.min_strength]
    def pick(xs):
        out: list[Zone] = []
        for z in sorted(xs, key=lambda z: (z.distance, -z.score)):
            clash = next((o for o in out if z.lo <= o.hi and z.hi >= o.lo), None)
            if clash is None:
                out.append(z)
            if len(out) >= cfg.per_side:
                break
        return out

    sup = pick([z for z in valid if z.role == "support" or (z.role == "inside" and z.mid <= price)])
    res = pick([z for z in valid if z.role == "resistance" or (z.role == "inside" and z.mid > price)])
    far = {}
    for name, xs in (("support", sup), ("resistance", res)):
        if not xs:
            far[name] = "no valid zone found in the data"
        elif xs[0].distance_atr > cfg.far_atr:
            far[name] = f"nearest valid {name} is {xs[0].distance:,.0f} pts away ({xs[0].distance_atr:.1f}× daily ATR)"
    return {"atr_d": round(atr_d, 2), "price": round(price, 2), "zones": zones, "support": sup, "resistance": res,
            "far": far, "evidence_count": len(ev)}
