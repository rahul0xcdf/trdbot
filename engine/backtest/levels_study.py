"""
Level validation study — do the engine's zones mark places where price
actually reacts, and are they closer to the action than the old planner's
triggers?

For every session D (after a warm-up), using only data known before 09:15 on D:

  new engine   nearest valid resistance zone above / support zone below the
               previous close (engine/structure/zones.py)
  old planner  the 8:45 plan's bull / bear trigger (modules/planner.py, with the
               actual opening gap standing in for GIFT Nifty) — NIFTY only
  random       prices at the same distances as the engine's zones, drawn on
               random sessions (seeded), with the engine's median zone width

Outcomes on session D's candles:
  touched      price traded into the level
  held         after the first touch, price closed ≥ 0.2 × daily ATR back on
               the side it came from BEFORE a close beyond the far edge (+buffer)
  broke        a close beyond the far edge came first
Reported: distance from the open (pts and ×ATR), touch rate, hold rate given a
touch, and hold rate by zone grade (does the score mean anything?), with a
Wilson 95% interval. Two horizons: "5m" (≈40 recent sessions, full engine) and
"1h" (≈2 years, higher-timeframe evidence only, outcomes on 1-hour candles).
"""

from __future__ import annotations

import math
import random
from datetime import datetime

import numpy as np
import pandas as pd

from engine.backtest.data import History, ReplayHub
from engine.clock import IST
from engine.structure import mtf, zones


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(c - h, 0.0), min(c + h, 1.0))


def outcome(day: pd.DataFrame, lo: float, hi: float, side: str, react: float, buf: float) -> dict:
    """side = 'resistance' (approached from below) or 'support' (from above)."""
    h, l, c = day["High"].to_numpy(float), day["Low"].to_numpy(float), day["Close"].to_numpy(float)
    o = float(day["Open"].iloc[0])
    if side == "resistance" and o > hi or side == "support" and o < lo:
        return {"touched": True, "held": False, "broke": True, "gapped": True}
    first = None
    for i in range(len(day)):
        if (side == "resistance" and h[i] >= lo) or (side == "support" and l[i] <= hi):
            first = i
            break
    if first is None:
        return {"touched": False, "held": False, "broke": False, "gapped": False}
    for i in range(first, len(day)):
        if side == "resistance":
            if c[i] > hi + buf:
                return {"touched": True, "held": False, "broke": True, "gapped": False}
            if c[i] <= lo - react:
                return {"touched": True, "held": True, "broke": False, "gapped": False}
        else:
            if c[i] < lo - buf:
                return {"touched": True, "held": False, "broke": True, "gapped": False}
            if c[i] >= hi + react:
                return {"touched": True, "held": True, "broke": False, "gapped": False}
    return {"touched": True, "held": False, "broke": False, "gapped": False}


def _summ(rows: list[dict]) -> dict:
    n = len(rows)
    t = [r for r in rows if r["touched"]]
    held = sum(r["held"] for r in t)
    lo, hi = wilson(held, len(t))
    d = [r["dist_atr"] for r in rows if r.get("dist_atr") is not None]
    return {"levels": n, "touch_rate": round(len(t) / n, 3) if n else None, "touched": len(t), "held": held,
            "hold_rate": round(held / len(t), 3) if t else None, "hold_ci95": [round(lo, 3), round(hi, 3)],
            "median_dist_pts": round(float(np.median([r["dist_pts"] for r in rows])), 1) if rows else None,
            "median_dist_atr": round(float(np.median(d)), 2) if d else None}


def run(hist: History, horizon: str = "5m", warmup: int = 8, seed: int = 7, legacy_planner: bool = True,
        round_step: float = 100.0, max_atr: float = 1.0) -> dict:
    """
    Levels are taken relative to the session's actual OPEN (what a trader watches
    after 9:15), so engine levels and random levels are measured identically.
    Every zone within `max_atr` daily ATRs of the open is scored (not only the
    nearest), each with a random price at the same distance and width.
    """
    rh = ReplayHub(hist)
    bars = hist.b5 if horizon == "5m" else hist.h1
    sessions = sorted(set(bars.index.date))[warmup:]
    rng = random.Random(seed)
    rows, rnd_rows, old_rows, nearest = [], [], [], []
    for d in sessions:
        day = bars[bars.index.date == d]
        if len(day) < (40 if horizon == "5m" else 5):
            continue
        t = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 15), tz=IST)
        f = rh.frames(t)
        if horizon == "1h":
            for tf in ("5m", "15m", "30m"):
                f.sets[tf].bars = f.sets[tf].bars.iloc[0:0]
        if len(f.df("1d")) < 30:
            continue
        st = mtf.build(f, t)
        o = float(day["Open"].iloc[0])
        zb = zones.build(hist.instrument, f, t, st, round_step=round_step, price=o)
        atr_d = zb["atr_d"]
        react, buf = 0.2 * atr_d, 0.03 * atr_d
        near_ids = {z.id for z in zb["support"][:1] + zb["resistance"][:1]}
        for z in zb["zones"]:
            if z.role not in ("support", "resistance") or z.distance_atr > max_atr:
                continue
            r = outcome(day, z.lo, z.hi, z.role, react, buf)
            row = {**r, "date": d, "side": z.role, "dist_pts": z.distance, "dist_atr": z.distance_atr,
                   "score": z.score, "grade": z.grade, "sources": sorted({e.source for e in z.evidence}),
                   "reactions": len(z.reactions), "respect": z.respect, "width": z.hi - z.lo, "nearest": z.id in near_ids}
            rows.append(row)
            # matched random price: same side, distance and width, on a random session's open
            for _ in range(3):
                dd = sessions[rng.randrange(len(sessions))]
                rday = bars[bars.index.date == dd]
                if len(rday) < 5:
                    continue
                ro = float(rday["Open"].iloc[0])
                w = z.hi - z.lo
                lo, hi = (ro + z.distance, ro + z.distance + w) if z.role == "resistance" else (ro - z.distance - w, ro - z.distance)
                rnd_rows.append({**outcome(rday, lo, hi, z.role, react, buf), "dist_pts": z.distance,
                                 "dist_atr": z.distance_atr, "date": d})
        if legacy_planner and horizon == "5m" and hist.instrument == "NIFTY":
            try:
                old_rows += _legacy(hist, d, day, atr_d, react, buf)
            except Exception as e:
                print(f"[WARN] legacy plan {d}: {e}")
    half = sessions[len(sessions) // 2] if sessions else None
    near = [r for r in rows if r["nearest"]]
    src_types = sorted({s for r in rows for s in r["sources"]})
    by_source = {s: _summ([r for r in rows if s in r["sources"]]) for s in src_types}
    def bucket(r):
        return "0" if r["reactions"] == 0 else "1-2" if r["reactions"] <= 2 else "3+"
    by_reactions = {b: _summ([r for r in rows if bucket(r) == b]) for b in ("0", "1-2", "3+")}
    by_grade = {g: _summ([r for r in rows if r["grade"] == g]) for g in ("strong", "medium", "weak")}
    halves = {"first_half": {"engine": _summ([r for r in rows if r["date"] < half]),
                             "random": _summ([r for r in rnd_rows if r["date"] < half])},
              "second_half": {"engine": _summ([r for r in rows if r["date"] >= half]),
                              "random": _summ([r for r in rnd_rows if r["date"] >= half])}}
    return {"instrument": hist.instrument, "horizon": horizon, "sessions": len({r["date"] for r in rows}),
            "from": str(sessions[0]) if sessions else None, "to": str(sessions[-1]) if sessions else None,
            "engine_all_within_1atr": _summ(rows), "engine_nearest": _summ(near),
            "random_matched": _summ(rnd_rows), "old_planner_triggers": _summ(old_rows) if old_rows else None,
            "by_grade": by_grade, "by_reactions": by_reactions, "by_source": by_source, "halves": halves,
            "_rows": rows}


def _legacy(hist: History, d, day: pd.DataFrame, atr_d: float, react: float, buf: float) -> list[dict]:
    """The old 8:45 planner's triggers for session d (gap = actual open, as tools/replan_backtest does)."""
    from modules import planner
    daily = hist.d1.rename_axis(None)
    raw = hist.b5[hist.b5.index.date < d]
    prx = None
    if "W" in raw.columns:
        prx = raw[["Open", "High", "Low", "Close"]].assign(Volume=raw["W"])
    now = datetime.combine(d, datetime.min.time()).replace(hour=8, minute=45, tzinfo=IST)
    dprev = daily[daily.index.date < d]
    snap = planner.snapshot("NIFTY", dprev, raw.drop(columns=[c for c in ("W",) if c in raw.columns]), prx, now, "pre")
    pc = float(dprev["Close"].iloc[-1])
    o = float(day["Open"].iloc[0])
    acct = {"capital": 20000, "risk_pct": 5, "daily_loss_pct": 10, "max_capital_pct": 80, "costs_per_lot": 100}
    mp = planner.premarket_plan(snap, (o - pc) / pc * 100, now, acct)
    rows = []
    if not mp.get("ok"):
        return rows
    for s, side in (("bull", "resistance"), ("bear", "support")):
        e = mp["scenarios"][s].get("entry")
        if e is None:
            continue
        r = outcome(day, e, e, side, react, buf)
        rows.append({**r, "date": d, "side": side, "dist_pts": abs(e - o), "dist_atr": abs(e - o) / atr_d})
    return rows
