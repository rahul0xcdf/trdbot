"""
Multi-timeframe structure: 4H (direction) · 1H (confirmation) · 15m (setup) ·
5m (timing) · 1m (optional refinement). Builds every TFStructure from closed
candles and says, in plain words, whether the timeframes agree or conflict.

Intraday timeframes (15m, 5m) are analysed over the last few sessions only and
use today's opening range as seed swings once 9:45 has passed.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from engine.clock import IST
from engine.structure.pivots import TFStructure, analyse

ROLE = {"1mo": "context", "1w": "context", "1d": "bias", "4h": "direction", "1h": "confirmation", "30m": "plan",
        "15m": "setup", "5m": "timing", "1m": "refinement"}
INTRADAY_SESSIONS = {"30m": 8, "15m": 4, "5m": 2, "1m": 1}
HTF_TAIL = {"1h": 240, "4h": 180, "1d": 250}


def tf_df(frames, tf: str) -> pd.DataFrame:
    """The exact candle slice each timeframe's structure is built from (pivot indexes refer to it)."""
    df = frames.df(tf)
    if not len(df):
        return df
    if tf in INTRADAY_SESSIONS:
        return _recent(df, INTRADAY_SESSIONS[tf])
    if tf in HTF_TAIL:
        return df.tail(HTF_TAIL[tf])
    return df


def _recent(df: pd.DataFrame, sessions: int) -> pd.DataFrame:
    if not len(df):
        return df
    days = sorted(set(df.index.date))[-sessions:]
    return df[df.index.date >= days[0]]


def or_seeds(b5: pd.DataFrame, t: datetime) -> list[dict]:
    t = pd.Timestamp(t)
    d = t.date()
    or_end = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 45), tz=IST)
    if t < or_end or not len(b5):
        return []
    first = b5[(b5.index.date == d) & (b5.index < or_end)]
    if not len(first):
        return []
    return [{"price": float(first["High"].max()), "kind": "H", "t": or_end},
            {"price": float(first["Low"].min()), "kind": "L", "t": or_end}]


_CACHE: dict = {}


def build(frames, t: datetime) -> dict[str, TFStructure]:
    """Higher timeframes (1d / 4h / 1h) are cached until their next bar closes; 15m / 5m are rebuilt every call."""
    out: dict[str, TFStructure] = {}
    if len(_CACHE) > 400:
        _CACHE.clear()
    seeds = or_seeds(frames.df("5m"), t)
    from engine.market_data import candles as cdl
    d1 = frames.df("1d")
    for tf in ("1mo", "1w"):
        df = cdl.higher(d1, tf)
        if len(df) >= 7:
            key = (frames.instrument, tf, df.index[-1], len(df), float(df["Close"].iloc[-1]))
            if key not in _CACHE:
                _CACHE[key] = analyse(df.tail(120), tf)
            out[tf] = _CACHE[key]
    for tf in ("1d", "4h", "1h", "30m", "15m", "5m", "1m"):
        if tf == "1m" and not len(frames.df(tf)):
            continue
        df = tf_df(frames, tf)
        if tf in ("1d", "4h", "1h", "30m") and len(df):
            key = (frames.instrument, tf, df.index[-1], len(df), float(df["Close"].iloc[-1]))
            if key not in _CACHE:
                _CACHE[key] = analyse(df, tf)
            out[tf] = _CACHE[key]
        else:
            out[tf] = analyse(df, tf, seeds=seeds if tf in ("15m", "5m") else None)
    return out


def summary(st: dict[str, TFStructure]) -> dict:
    rows = []
    for tf in ("1mo", "1w", "1d", "4h", "1h", "30m", "15m", "5m", "1m"):
        s = st.get(tf)
        if s is None:
            continue
        rows.append({"tf": tf, "role": ROLE[tf], "label": s.label, "strength": s.strength, "words": s.words,
                     "protected": s.protected, "resume": s.resume})
    dirs = {r["tf"]: r["label"] for r in rows}
    htf = [dirs.get("4h"), dirs.get("1h")]
    ltf = [dirs.get("15m"), dirs.get("5m")]
    if htf[0] == htf[1] == ltf[0] and htf[0] in ("BULLISH", "BEARISH"):
        agree = f"aligned {htf[0].lower()} from 4H to 15m"
    elif htf[0] == htf[1] and htf[0] in ("BULLISH", "BEARISH") and ltf[0] not in (htf[0],):
        agree = f"higher timeframes {htf[0].lower()}, 15m {str(ltf[0]).lower()} — pullback or early reversal"
    elif htf[0] != htf[1] and "RANGE" not in htf:
        agree = f"conflict: 4H {str(htf[0]).lower()} vs 1H {str(htf[1]).lower()}"
    else:
        agree = "no clear higher-timeframe direction"
    return {"rows": rows, "agreement": agree,
            "aligned": htf[0] == htf[1] == ltf[0] and htf[0] in ("BULLISH", "BEARISH")}
