"""
Indicators as CONTEXT, never as trade generators.

`snapshot(df, tf)` returns the latest values and short series of EMA 9/20/50/200,
RSI 14, ATR 14, ADX 14, Bollinger (20, 2), Supertrend (10, 3) on closed candles,
each with the inputs it was computed from. `pivots(prev)` gives CPR + floor
pivots from the previous session. One implementation each: EMA / RSI / ATR / ADX /
Bollinger come from modules/indicators (shared with the old reports); Supertrend
is computed here as a full series (the old module only returned the direction).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from modules import indicators as ind
from modules import levels as lv

EMAS = (9, 20, 50, 200)


def _last(s: pd.Series | None):
    if s is None or not len(s):
        return None
    v = s.iloc[-1]
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), 2)


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> tuple[pd.Series, pd.Series]:
    """(line, direction) — direction +1 when price is above the line (uptrend), −1 below."""
    if len(df) < n + 2:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    a = ind.atr(df, n)
    hl2 = (df["High"] + df["Low"]) / 2
    up = (hl2 - mult * a).to_numpy(float)
    dn = (hl2 + mult * a).to_numpy(float)
    c = df["Close"].to_numpy(float)
    line = np.full(len(df), np.nan)
    dirn = np.zeros(len(df))
    fu, fd = up.copy(), dn.copy()
    for i in range(1, len(df)):
        if np.isnan(up[i]) or np.isnan(dn[i]):
            continue
        fu[i] = max(up[i], fu[i - 1]) if not np.isnan(fu[i - 1]) and c[i - 1] > fu[i - 1] else up[i]
        fd[i] = min(dn[i], fd[i - 1]) if not np.isnan(fd[i - 1]) and c[i - 1] < fd[i - 1] else dn[i]
        prev = dirn[i - 1] if dirn[i - 1] != 0 else 1
        if prev > 0 and c[i] < fu[i]:
            dirn[i] = -1
        elif prev < 0 and c[i] > fd[i]:
            dirn[i] = 1
        else:
            dirn[i] = prev
        line[i] = fu[i] if dirn[i] > 0 else fd[i]
    return pd.Series(line, index=df.index), pd.Series(dirn, index=df.index)


def snapshot(df: pd.DataFrame, tf: str, series_tail: int = 0) -> dict:
    """Latest indicator values on closed candles of one timeframe (+ optional series for charts)."""
    if df is None or len(df) < 3:
        return {"tf": tf, "bars": 0 if df is None else len(df), "note": "not enough candles"}
    c = df["Close"]
    out: dict = {"tf": tf, "bars": len(df), "close": _last(c), "t": df.index[-1].isoformat()}
    for n in EMAS:
        out[f"ema{n}"] = _last(ind.ema(c, n)) if len(df) >= n else None
    out["rsi14"] = _last(ind.rsi(c, 14)) if len(df) > 15 else None
    out["atr14"] = _last(ind.atr(df, 14)) if len(df) > 15 else None
    out["adx14"] = _last(ind.adx(df, 14)) if len(df) > 30 else None
    if len(df) >= 20:
        upper, lower, _pct_b = ind.bollinger(c, 20, 2.0)
        mid = c.rolling(20).mean()
        u, lo_, m = _last(upper), _last(lower), _last(mid)
        out["bb"] = {"mid": m, "upper": u, "lower": lo_,
                     "width_pct": round((u - lo_) / m * 100, 2) if m and u is not None and lo_ is not None else None}
    line, dirn = supertrend(df)
    out["supertrend"] = {"line": _last(line), "dir": int(dirn.iloc[-1]) if len(dirn) and dirn.iloc[-1] else None}
    # plain-words context (evidence, not a call)
    words = []
    e20, e50 = out.get("ema20"), out.get("ema50")
    if e20 and e50 and out["close"]:
        if out["close"] > e20 > e50:
            words.append("price above rising-order EMA 20 > 50")
        elif out["close"] < e20 < e50:
            words.append("price below EMA 20 < 50")
    if out["rsi14"] is not None:
        if out["rsi14"] >= 70:
            words.append(f"RSI {out['rsi14']:.0f} stretched (not a sell signal on its own)")
        elif out["rsi14"] <= 30:
            words.append(f"RSI {out['rsi14']:.0f} stretched (not a buy signal on its own)")
    if out["adx14"] is not None:
        words.append(f"ADX {out['adx14']:.0f} ({'trending' if out['adx14'] >= 25 else 'weak trend' if out['adx14'] >= 18 else 'no trend'})")
    out["words"] = words
    if series_tail:
        tail = df.tail(series_tail)
        ser = {}
        for n in EMAS:
            if len(df) >= n:
                e = ind.ema(c, n).tail(series_tail)
                ser[f"ema{n}"] = [[int(t.timestamp()), round(float(v), 2)] for t, v in e.items() if not math.isnan(v)]
        ln = line.tail(series_tail)
        ser["supertrend"] = [[int(t.timestamp()), round(float(v), 2), int(d)] for (t, v), d in zip(ln.items(), dirn.tail(series_tail))
                             if not math.isnan(v)]
        if len(df) > 15:
            r = ind.rsi(c, 14).tail(series_tail)
            ser["rsi14"] = [[int(t.timestamp()), round(float(v), 1)] for t, v in r.items() if not math.isnan(v)]
        out["series"] = ser
        out["series_from"] = tail.index[0].isoformat()
    return out


def pivots(prev: dict) -> dict:
    """CPR + floor pivots from the previous session's H/L/C (inputs returned with the result)."""
    if not prev or prev.get("high") is None:
        return {}
    p = lv.floor_pivots(prev["high"], prev["low"], prev["close"])
    return {**{k: (round(v, 2) if isinstance(v, (int, float)) else v) for k, v in p.items()},
            "inputs": {"high": prev["high"], "low": prev["low"], "close": prev["close"], "date": str(prev.get("date"))}}


def relative_volume(df: pd.DataFrame, col: str = "Volume", sessions: int = 10) -> float | None:
    """Last bar's volume vs the same clock bar over prior sessions (None when there is no real volume)."""
    if df is None or len(df) < 2 or col not in df.columns or float(df[col].sum()) <= 0:
        return None
    t = df.index[-1]
    same = df[(df.index.time == t.time()) & (df.index.date < t.date())]
    # skip thin sessions (index-futures volume before that contract became the front month)
    tot = df[df.index.date < t.date()].groupby(df[df.index.date < t.date()].index.date)[col].sum()
    tot = tot[tot > 0]
    if len(tot):
        ok = set(tot[tot >= 0.35 * float(tot.median())].index)
        same = same[[d in ok for d in same.index.date]]
    same = same[col].tail(sessions)
    if len(same) < 3 or float(same.mean()) <= 0:
        return None
    return round(float(df[col].iloc[-1]) / float(same.mean()), 2)
