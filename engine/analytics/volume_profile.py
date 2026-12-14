"""
Volume profile — POC, VAH, VAL, HVN, LVN, developing POC, session / previous /
anchored / composite profiles.

Volume source (always labelled, never upgraded):
  real   traded volume of the instrument itself (e.g. index futures volume from a broker feed)
  proxy  a labelled stand-in weight (NIFTYBEES ETF volume on Yahoo) — shape only, not index volume
  time   no volume at all: every 5-min bar weighs the same (a time / TPO-style profile)

Method: each bar's weight is spread evenly over the price bins its range covered
(the same rule as modules/levels.value_area, which computes POC / VAH / VAL here so
the zones and this module can never disagree). Value area = 70% of the weight
grown outwards from the POC.
  HVN  a bin that is a local maximum of the 3-bin smoothed profile with weight ≥ 1.25 × the
       mean bin weight (high-volume acceptance)
  LVN  a local minimum of the smoothed profile with weight ≤ 0.55 × the mean, between two
       HVNs or inside the value area (low-volume area price tends to move through)
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from modules import levels as lv

HVN_X, LVN_X = 1.25, 0.55


def volume_source(df: pd.DataFrame) -> tuple[str, pd.Series]:
    """(label, weights) for a candle frame."""
    if "Volume" in df.columns and float(df["Volume"].fillna(0).sum()) > 0 and df["Volume"].nunique() > 2:
        return "real", df["Volume"].fillna(0.0)
    if "W" in df.columns and df["W"].notna().any() and df["W"].nunique() > 2:
        return "proxy", df["W"].fillna(0.0)
    return "time", pd.Series(1.0, index=df.index)


def step_for(atr_d: float) -> float:
    """Bin size ≈ 4% of daily ATR, rounded to 5 points (≈ 10 pts on NIFTY, 30 on SENSEX)."""
    return float(max(round(atr_d * 0.04 / 5) * 5, 5))


def bins(df: pd.DataFrame, step: float, w: pd.Series) -> dict[int, float]:
    prof: dict[int, float] = {}
    for lo, hi, wt in zip(df["Low"].to_numpy(float), df["High"].to_numpy(float), w.to_numpy(float)):
        a = math.floor(lo / step)
        b = max(a, math.ceil(hi / step) - 1)
        n = b - a + 1
        for k in range(a, b + 1):
            prof[k] = prof.get(k, 0.0) + wt / n
    return prof


def nodes(prof: dict[int, float], step: float, val: float | None, vah: float | None) -> tuple[list[dict], list[dict]]:
    if len(prof) < 5:
        return [], []
    keys = list(range(min(prof), max(prof) + 1))
    raw = np.array([prof.get(k, 0.0) for k in keys])
    sm = np.convolve(raw, np.ones(3) / 3, mode="same")
    mean = float(raw.mean()) or 1.0
    hvn, lvn = [], []
    for i in range(1, len(keys) - 1):
        price = round((keys[i] + 0.5) * step, 2)
        if sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1] and raw[i] >= HVN_X * mean:
            hvn.append({"price": price, "lo": keys[i] * step, "hi": (keys[i] + 1) * step,
                        "weight_x": round(float(raw[i] / mean), 2)})
        elif sm[i] <= sm[i - 1] and sm[i] <= sm[i + 1] and raw[i] <= LVN_X * mean:
            inside_va = val is not None and vah is not None and val <= price <= vah
            between = any(h["price"] < price for h in hvn) and any((k + 0.5) * step > price and prof.get(k, 0) >= HVN_X * mean
                                                                for k in keys[i + 1:])
            if inside_va or between:
                lvn.append({"price": price, "lo": keys[i] * step, "hi": (keys[i] + 1) * step,
                            "weight_x": round(float(raw[i] / mean), 2)})
    # keep the strongest few, ordered by price
    hvn = sorted(sorted(hvn, key=lambda x: -x["weight_x"])[:5], key=lambda x: x["price"])
    lvn = sorted(sorted(lvn, key=lambda x: x["weight_x"])[:5], key=lambda x: x["price"])
    return hvn, lvn


def profile(df: pd.DataFrame, step: float, label: str = "") -> dict:
    """Full profile of a set of closed candles."""
    if df is None or not len(df):
        return {"label": label, "bars": 0, "poc": None, "vah": None, "val": None, "hvn": [], "lvn": [], "bins": [],
                "volume_source": "none"}
    src, w = volume_source(df)
    tmp = df.assign(W=w)
    va = lv.value_area(tmp, step)
    prof = bins(tmp, step, w)
    hvn, lvn = nodes(prof, step, va.get("val"), va.get("vah"))
    tot = sum(prof.values()) or 1.0
    return {"label": label, "bars": len(df), "from": df.index[0].isoformat(), "to": df.index[-1].isoformat(),
            "step": step, "poc": va.get("poc"), "vah": va.get("vah"), "val": va.get("val"), "hvn": hvn, "lvn": lvn,
            "bins": [[round(k * step, 2), round(v / tot, 5)] for k, v in sorted(prof.items())],
            "volume_source": src,
            "note": {"real": "traded volume", "proxy": "proxy weight (ETF volume) — shape only, not index volume",
                     "time": "no volume: time profile (each bar weighs the same)"}[src]}


def developing_poc(day: pd.DataFrame, step: float) -> list[list]:
    """POC after each closed bar of the session: [[unix, poc], …]."""
    out = []
    if day is None or not len(day):
        return out
    src, w = volume_source(day)
    tmp = day.assign(W=w)
    for i in range(1, len(tmp) + 1):
        va = lv.value_area(tmp.iloc[:i], step)
        if va.get("poc") is not None:
            out.append([int(tmp.index[i - 1].timestamp()), va["poc"]])
    return out


def build(b5: pd.DataFrame, t, atr_d: float, anchor_t=None, composite_sessions: int = 5) -> dict:
    """
    Profiles known at time t (closed candles only): previous session, today's session so far
    (developing, with the developing-POC path), anchored from `anchor_t` (e.g. the last 1H swing),
    and a composite of the last `composite_sessions` completed sessions.
    """
    t = pd.Timestamp(t)
    step = step_for(atr_d)
    if b5 is None or not len(b5):
        return {"step": step, "previous": profile(None, step, "previous"), "session": profile(None, step, "session"),
                "anchored": None, "composite": None, "developing_poc": []}
    b5 = b5[b5.index < t]
    days = sorted(set(b5.index.date))
    today = t.date()
    prev_days = [d for d in days if d < today]
    prev = b5[b5.index.date == prev_days[-1]] if prev_days else b5.iloc[0:0]
    sess = b5[b5.index.date == today]
    comp = b5[b5.index.date >= prev_days[-composite_sessions]] if len(prev_days) >= composite_sessions else b5.iloc[0:0]
    comp = comp[comp.index.date < today]
    out = {"step": step, "previous": profile(prev, step, f"previous session {prev_days[-1] if prev_days else '—'}"),
           "session": profile(sess, step, "today so far (developing)"),
           "developing_poc": developing_poc(sess, step),
           "composite": profile(comp, step, f"last {composite_sessions} sessions") if len(comp) else None,
           "anchored": None}
    if anchor_t is not None:
        seg = b5[b5.index >= pd.Timestamp(anchor_t)]
        if len(seg) >= 6:
            out["anchored"] = profile(seg, step, f"anchored at {pd.Timestamp(anchor_t):%d %b %H:%M}")
    return out
