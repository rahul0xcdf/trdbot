"""
Deterministic synthetic market data for engine unit tests. NEVER used as
market evidence: only to make each scenario (gap-up reversal, ORB, VWAP
reject, sideways …) reproducible.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from engine.clock import IST


def sessions(n: int, end: date = date(2026, 12, 10)) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def day_path(d: date, open_: float, path: list[tuple[int, float]], noise: float = 3.0, seed: int = 0,
             step_min: int = 5) -> pd.DataFrame:
    """5-min candles for one session following piecewise-linear anchors [(minute_from_open, price)]."""
    rng = np.random.default_rng(seed)
    times = pd.date_range(datetime(d.year, d.month, d.day, 9, 15), periods=375 // step_min, freq=f"{step_min}min", tz=IST)
    xs = [p[0] for p in path]
    ys = [p[1] for p in path]
    mids = np.interp(np.arange(len(times)) * step_min, xs, ys)
    rows = []
    prev = open_
    for i, t in enumerate(times):
        c = float(mids[i] + rng.normal(0, noise * 0.3))
        o = prev if i else open_
        h = max(o, c) + abs(rng.normal(0, noise))
        l = min(o, c) - abs(rng.normal(0, noise))
        rows.append((t, o, h, l, c, 1000 + rng.integers(0, 500)))
        prev = c
    df = pd.DataFrame(rows, columns=["t", "Open", "High", "Low", "Close", "Volume"]).set_index("t")
    df.index.name = None
    return df


def history(n_sessions: int = 30, base: float = 25000.0, drift: float = 5.0, seed: int = 1,
            last_day: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(5m, 1h, 1d) frames: a gently trending series of sessions, optionally ending with `last_day`."""
    rng = np.random.default_rng(seed)
    ds = sessions(n_sessions)
    parts = []
    px = base
    for i, d in enumerate(ds[:-1] if last_day is not None else ds):
        swing = rng.normal(0, 60)
        path = [(0, px), (90, px + swing), (240, px + swing * 0.3 + drift * 4), (375, px + drift * 10)]
        df = day_path(d, px, path, seed=seed + i)
        parts.append(df)
        px = float(df["Close"].iloc[-1]) + rng.normal(0, 20)
    if last_day is not None:
        parts.append(last_day)
    b5 = pd.concat(parts)
    from engine.market_data import candles
    h1 = candles.resample(b5, "1h")
    d1 = candles.daily_from(b5)
    return b5, h1, d1
