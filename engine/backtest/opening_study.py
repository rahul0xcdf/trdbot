"""
Opening behaviour study — does the way a session opens predict the rest of it?

For each session, using only information available at the decision time:
  * gap class at 09:15 (up / down / flat, ±0.25%)
  * the first-hour behaviour at 10:15 (1-hour candles; ≈ 2 years):
      continuation  first hour closed beyond the open in the gap's direction
      reversal      first hour closed against the gap
      gap filled    the first hour traded back to the prior close
  * the 9:45 opening-range break at 10:00 (5-min candles; ≈ 40 sessions):
      ORB up / ORB down / inside
Outcome: the sign of (session close − price at the decision time), and the
share of sessions where the rest of the day moved ≥ 0.25 × daily ATR in the
classified direction. Reported with Wilson 95% intervals; 50% = coin flip.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import pandas as pd

from engine.backtest.data import History
from engine.backtest.levels_study import wilson
from engine.clock import IST
from modules import indicators


def _cell(rows: list[bool]) -> dict:
    n, k = len(rows), sum(rows)
    lo, hi = wilson(k, n)
    return {"n": n, "hit": round(k / n, 3) if n else None, "ci95": [round(lo, 3), round(hi, 3)]}


def run(hist: History) -> dict:
    d1 = hist.d1
    atr = indicators.atr(d1)
    out: dict = {"instrument": hist.instrument}
    # first hour, 1-hour candles
    h1 = hist.h1
    groups: dict[str, list[bool]] = defaultdict(list)
    sessions = sorted(set(h1.index.date))
    for d in sessions:
        prev = d1[d1.index.date < d]
        if len(prev) < 20:
            continue
        pc = float(prev["Close"].iloc[-1])
        a = float(atr[atr.index.date < d].iloc[-1])
        day = h1[h1.index.date == d]
        if len(day) < 5:
            continue
        o = float(day["Open"].iloc[0])
        first = day.iloc[0]
        c1 = float(first["Close"])
        close = float(day["Close"].iloc[-1])
        gap = (o - pc) / pc * 100
        gk = "gap_up" if gap >= 0.25 else "gap_down" if gap <= -0.25 else "flat"
        fh_dir = 1 if c1 > o else -1
        rest = close - c1
        filled = (float(first["Low"]) <= pc) if gk == "gap_up" else (float(first["High"]) >= pc) if gk == "gap_down" else None
        groups[f"{gk}|first_hour_{'up' if fh_dir > 0 else 'down'}"].append(rest * fh_dir > 0)
        groups[f"{gk}|first_hour_{'up' if fh_dir > 0 else 'down'}|big_follow"].append(rest * fh_dir >= 0.25 * a)
        if gk != "flat":
            g = 1 if gk == "gap_up" else -1
            groups[f"{gk}|gap_direction_rest_of_day"].append(rest * g > 0)
            groups[f"{gk}|{'filled' if filled else 'not_filled'}_first_hour|gap_direction_rest_of_day"].append(rest * g > 0)
    out["first_hour"] = {k: _cell(v) for k, v in sorted(groups.items())}
    out["first_hour_sessions"] = len(sessions)
    # 9:45 opening-range breaks on 5-min candles
    b5 = hist.b5
    g2: dict[str, list[bool]] = defaultdict(list)
    for d in sorted(set(b5.index.date)):
        day = b5[b5.index.date == d]
        if len(day) < 60:
            continue
        or_end = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 45), tz=IST)
        t10 = pd.Timestamp(datetime(d.year, d.month, d.day, 10, 0), tz=IST)
        orr = day[day.index < or_end]
        after = day[(day.index >= or_end) & (day.index < t10)]
        if not len(orr) or not len(after):
            continue
        hi, lo = float(orr["High"].max()), float(orr["Low"].min())
        px = float(after["Close"].iloc[-1])
        close = float(day["Close"].iloc[-1])
        k = "orb_up" if px > hi else "orb_down" if px < lo else "inside"
        if k != "inside":
            g = 1 if k == "orb_up" else -1
            g2[k].append((close - px) * g > 0)
    out["orb_10am"] = {k: _cell(v) for k, v in sorted(g2.items())}
    return out
