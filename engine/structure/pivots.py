"""
Swing points and market structure for one timeframe.

Confirmed pivot   a bar whose high (low) is the extreme of k bars on each side;
                  it becomes KNOWN only k bars later (`confirmed_t`) — before that
                  it cannot be used (no look-ahead). Implementation reused from
                  modules/structure.pivots (alternating H/L, outside-bar order).
Developing pivot  the most recent extreme that has its left side but not yet k
                  bars to its right; shown dashed, never used for BOS/CHoCH.
Labels            HH / LH / EQH and HL / LL / EQL against the previous confirmed
                  pivot of the same kind (equal = within 0.1 ATR).
BOS / CHoCH       a CLOSE beyond the last confirmed swing: BOS continues the
                  current trend, CHoCH flips it (modules/structure.structure_breaks).
Seeds             reference levels that act as swings from a given time — used
                  for the 9:15–9:45 opening range on intraday timeframes, because a
                  day that trends straight from the open forms no early swing
                  (validated in modules/replan.py: +3.1R NIFTY over 58 sessions).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from modules import indicators
from modules import structure as legacy

K_DEFAULT = {"1m": 3, "3m": 2, "5m": 2, "15m": 2, "30m": 2, "1h": 3, "4h": 2, "1d": 3, "1w": 2, "1mo": 2}


def atr(df: pd.DataFrame, n: int = 14) -> float:
    if len(df) < 2:
        return float((df["High"] - df["Low"]).mean()) if len(df) else 0.0
    a = indicators.atr(df, n)
    v = a.iloc[-1]
    return float(v) if not (v is None or math.isnan(v)) else float((df["High"] - df["Low"]).tail(n).mean())


@dataclass
class TFStructure:
    tf: str
    trend: int                       # +1 up, -1 down, 0 none yet
    label: str                       # BULLISH | BEARISH | RANGE
    strength: str                    # strong | moderate | weak
    pivots: list[dict]               # confirmed, oldest first: {t, price, kind, label, confirmed_t}
    developing: list[dict]           # unconfirmed candidates: {t, price, kind, needs_bars}
    events: list[dict]               # BOS/CHoCH: {t, kind, dir, level, swing_t}
    protected: float | None          # close beyond this flips the trend (invalidation)
    resume: float | None             # close beyond this continues the trend (BOS trigger)
    last_close: float | None
    atr: float
    as_of: pd.Timestamp | None
    words: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        def ts(x):
            return x.isoformat() if hasattr(x, "isoformat") else x
        return {
            "tf": self.tf, "trend": self.trend, "label": self.label, "strength": self.strength,
            "pivots": [{**{k: ts(v) for k, v in p.items() if k not in ("i", "confirmed_i")}} for p in self.pivots[-12:]],
            "developing": [{k: ts(v) for k, v in d.items() if k != "i"} for d in self.developing],
            "events": [{k: ts(v) for k, v in e.items() if k != "i"} for e in self.events[-6:]],
            "protected": self.protected, "resume": self.resume, "last_close": self.last_close,
            "atr": round(self.atr, 2), "as_of": ts(self.as_of), "words": self.words,
        }


def developing(df: pd.DataFrame, k: int) -> list[dict]:
    n = len(df)
    out = []
    if n < k + 2:
        return out
    hi, lo = df["High"].to_numpy(float), df["Low"].to_numpy(float)
    for kind, arr, better in (("H", hi, np.greater), ("L", lo, np.less)):
        for j in range(max(n - k, k), n):
            left = arr[j - k:j]
            right = arr[j + 1:n]
            if len(left) == k and better(arr[j], left).all() and (len(right) == 0 or (arr[j] >= right.max() if kind == "H" else arr[j] <= right.min())):
                out.append({"t": df.index[j], "i": j, "price": round(float(arr[j]), 2), "kind": kind,
                            "needs_bars": k - (n - 1 - j)})
    return out


def analyse(df: pd.DataFrame, tf: str, k: int | None = None, seeds: list[dict] | None = None) -> TFStructure:
    """Structure of one timeframe from CLOSED bars. seeds: [{price, kind: H|L, t (known from)}]."""
    k = k or K_DEFAULT.get(tf, 2)
    if df is None or len(df) < 2 * k + 3:
        return TFStructure(tf, 0, "RANGE", "weak", [], [], [], None, None,
                           float(df["Close"].iloc[-1]) if df is not None and len(df) else None,
                           atr(df) if df is not None and len(df) else 0.0,
                           df.index[-1] if df is not None and len(df) else None, words="not enough bars")
    piv = legacy.pivots(df, k)
    for p in piv:
        p["confirmed_t"] = df.index[p["confirmed_i"]]
    if seeds:
        idx = df.index
        for s in seeds:
            # a seed becomes usable on the first bar at/after its known-from time
            pos = int(idx.searchsorted(pd.Timestamp(s["t"])))
            if pos >= len(df):
                continue
            piv.append({"i": max(pos - 1, 0), "price": float(s["price"]), "kind": s["kind"], "label": "OR",
                        "t": idx[max(pos - 1, 0)], "confirmed_i": pos, "confirmed_t": idx[pos], "seed": True})
        piv.sort(key=lambda p: (p["confirmed_i"], p["i"]))
    events, trend = legacy.structure_breaks(df, piv)
    a = atr(df)
    highs = [p for p in piv if p["kind"] == "H" and not p.get("seed")]
    lows = [p for p in piv if p["kind"] == "L" and not p.get("seed")]
    last_labels = {p.get("label") for p in (highs[-1:] + lows[-1:])}
    agree_up = last_labels <= {"HH", "HL", "EQL", None} and bool(last_labels & {"HH", "HL"})
    agree_dn = last_labels <= {"LH", "LL", "EQH", None} and bool(last_labels & {"LH", "LL"})
    if trend == 1:
        label, strength = "BULLISH", "strong" if agree_up else "moderate"
    elif trend == -1:
        label, strength = "BEARISH", "strong" if agree_dn else "moderate"
    else:
        label, strength = "RANGE", "weak"
    all_h = [p for p in piv if p["kind"] == "H"]
    all_l = [p for p in piv if p["kind"] == "L"]
    last_h = all_h[-1]["price"] if all_h else None
    last_l = all_l[-1]["price"] if all_l else None
    protected = last_l if trend == 1 else last_h if trend == -1 else None
    resume = last_h if trend == 1 else last_l if trend == -1 else None
    close = float(df["Close"].iloc[-1])
    ev = events[-1] if events else None
    words = (f"{label.lower()} ({strength})" + (f"; last {ev['kind']} {ev['dir']} through {ev['level']:,.0f}" if ev else "")
             + (f"; flips below {protected:,.0f}" if trend == 1 and protected else
                f"; flips above {protected:,.0f}" if trend == -1 and protected else ""))
    return TFStructure(tf, trend, label, strength, piv, developing(df, k), events, protected, resume, close, a,
                       df.index[-1], words=words,
                       extra={"last_high": last_h, "last_low": last_l})
