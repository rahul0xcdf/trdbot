"""
Order flow from index-FUTURES volume: who is in control, and where they defend.

The index itself has no traded volume. The engine joins the front-month futures contract's 5-min (and
1-min) candles onto the index candles by bar time (`attach_futures`, called by the DataHub and the
replay), so every index bar carries

  Volume  futures units traded in that bar
  Delta   ESTIMATED buying minus selling volume: Σ over the bar's 1-min futures candles of
          volume × close location ((C − L) − (H − C)) / (H − L); the 5-min futures candle itself when
          the 1-min candles are incomplete. The exchange does not publish who was the aggressor, so this is
          an estimate from candles and is labelled as one wherever it is shown.

`summary(ctx)` (stored as ctx.flow) reports

  pressure          session delta ÷ session volume: ≤ −8 % SELLERS, ≥ +8 % BUYERS, else BALANCED
  recent_pressure   the same over the last 6 bars (30 min)
  zones             where heavy volume already turned price, from today and the previous session:
     turn           a 5-min swing high (low) — the extreme of the 2 bars either side — traded on at least
                    the usual volume for that time of day (mean RVOL of the bar and its neighbours ≥ 1.0),
                    after which price travelled ≥ 12 % of the daily ATR away. Above price: SELLERS
                    (supply); below: BUYERS (demand). Dropped once a 5-min close goes through its far edge.
     hvn            a run of high-volume price bins (≥ 1.3 × the mean bin) in today's profile, built only
                    from bars at least 30 min old (a climax still in progress is not yet "value").
                    An obstacle for a move INTO it; labelled SELLERS (BUYERS) when its estimated delta is
                    ≤ −5 % (≥ +5 %) of its volume — the side that won while price was accepted there.
  absorption        heavy volume at a new session extreme that could not extend price (effort, no result)

`required_rr(flow, direction, base)` — the R:R floor is not fixed; it scales with who controls the session:
     session flow against the trade                          base + 0.5   (2.0 with base 1.5)
     session flow with it and the last 30 min not against   base − 0.3   (1.2)
     otherwise                                               base
`obstacles(flow, direction, entry)` — the opposite side's zones in the way, for target selection.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

OPEN_MIN = 9 * 60 + 15
PRESSURE_X = 0.08          # |delta| ≥ 8 % of the volume = one side in control
RECENT_BARS = 6            # 30 min
SWING_K = 2                # swing = extreme of the 2 bars either side
ZONE_RVOL = 1.0            # the turn traded on at least the usual volume for that time of day
REACT_ATR = 0.12           # …and price then travelled ≥ 12 % of the daily ATR away
ZONE_MAX_ATR = 0.20        # widest zone
ZONE_MIN_ATR = 0.03        # narrowest zone
HVN_X = 1.3                # high-volume bin = ≥ 1.3 × the mean bin of today's profile
HVN_AGE_BARS = 6           # profile for obstacles uses bars ≥ 30 min old
HVN_SIDE_X = 0.05          # a high-volume area whose est. delta is ≤ −5 % (≥ +5 %) of its volume: sellers (buyers) won there
CLIMAX_RVOL = 1.8          # absorption: the last 3 bars averaged ≥ 1.8 × the usual volume
RVOL_SESSIONS = 10
THIN_SESSION = 0.35        # sessions with < 35 % of the median session volume are ignored (contract roll)


# ── volume onto index candles ────────────────────────────────────────────
def bar_delta(df: pd.DataFrame | None) -> pd.Series:
    """Estimated buy − sell volume per candle (close-location value × volume)."""
    if df is None or not len(df) or "Volume" not in df.columns:
        return pd.Series(dtype=float)
    rng = df["High"] - df["Low"]
    clv = ((df["Close"] - df["Low"]) - (df["High"] - df["Close"])) / rng.where(rng > 0)
    return clv.fillna(0.0) * df["Volume"].fillna(0.0)


def _bucket(idx: pd.DatetimeIndex, minutes: int) -> pd.DatetimeIndex:
    mins = np.asarray(idx.hour * 60 + idx.minute)
    b = ((mins - OPEN_MIN) // minutes) * minutes + OPEN_MIN
    return idx.normalize() + pd.to_timedelta(b, unit="m")


def attach_futures(idx: pd.DataFrame, fut: pd.DataFrame | None, fut1: pd.DataFrame | None = None,
                   minutes: int = 5) -> pd.DataFrame:
    """Index candles + the futures contract's Volume, estimated Delta and VWAP weight W (same bar times).
    Index bars with no futures bar keep Volume 0; a session with no futures volume at all keeps W = 1."""
    if idx is None or not len(idx) or fut is None or not len(fut) or "Volume" not in fut.columns:
        return idx
    out = idx.copy()
    vol = fut["Volume"].reindex(out.index)
    delta = bar_delta(fut).reindex(out.index)
    if fut1 is not None and len(fut1) and minutes > 1:
        d1 = bar_delta(fut1)
        g = d1.groupby(_bucket(d1.index, minutes)).agg(["sum", "count"])
        fine = g.loc[g["count"] >= minutes, "sum"].reindex(out.index)
        delta = fine.where(fine.notna(), delta)
    out["Volume"] = vol.fillna(0.0).astype(float)
    out["Delta"] = delta.fillna(0.0).astype(float)
    day_tot = out["Volume"].groupby(out.index.date).transform("sum")
    out["W"] = np.where(day_tot.to_numpy(float) > 0, out["Volume"].to_numpy(float), 1.0)
    return out


# ── relative volume ──────────────────────────────────────────────────────
def comparable_sessions(df: pd.DataFrame) -> list:
    """Dates with real volume, minus thin ones (before the contract became the front month)."""
    if df is None or not len(df) or "Volume" not in df.columns:
        return []
    tot = df.groupby(df.index.date)["Volume"].sum()
    tot = tot[tot > 0]
    if not len(tot):
        return []
    med = float(tot.median())
    return sorted(d for d, v in tot.items() if v >= THIN_SESSION * med)


def rvol_series(b5: pd.DataFrame, day, sessions: int = RVOL_SESSIONS) -> pd.Series:
    """Each bar of `day`: its volume ÷ the mean volume of the same clock bar over the prior comparable sessions."""
    today = b5[b5.index.date == day] if len(b5) else b5
    if not len(today) or "Volume" not in b5.columns:
        return pd.Series(dtype=float)
    hist = b5[b5.index.date < day]
    keep = set(comparable_sessions(hist)[-sessions:])
    if len(keep) < 3:
        return pd.Series(np.nan, index=today.index)
    hist = hist[[d in keep for d in hist.index.date]]
    usual = hist.groupby(hist.index.time)["Volume"].mean()
    exp = pd.Series([usual.get(t, np.nan) for t in today.index.time], index=today.index, dtype=float)
    return (today["Volume"] / exp.where(exp > 0)).astype(float)


# ── zones ────────────────────────────────────────────────────────────────
def _fmt(v: float) -> str:
    return f"{v / 1000:+,.0f}k" if abs(v) >= 1000 else f"{v:+,.0f}"


def turns(day: pd.DataFrame, rv: pd.Series, atr_d: float, label: str = "") -> list[dict]:
    """Swing highs / lows of one session that traded on ≥ the usual volume and were followed by a move of
    ≥ REACT_ATR × daily ATR (only bars already closed are passed in: no look-ahead)."""
    n = len(day)
    if n < SWING_K + 2 or atr_d <= 0:
        return []
    H, L, O, C = (day[c].to_numpy(float) for c in ("High", "Low", "Open", "Close"))
    D = day["Delta"].to_numpy(float) if "Delta" in day.columns else np.zeros(n)
    V = day["Volume"].to_numpy(float)
    R = rv.reindex(day.index).to_numpy(float) if len(rv) else np.full(n, np.nan)
    react, cap, minw = REACT_ATR * atr_d, ZONE_MAX_ATR * atr_d, ZONE_MIN_ATR * atr_d
    out = []
    for i in range(n - SWING_K):
        w = R[max(0, i - 1): i + 2]
        w = w[~np.isnan(w)]
        if not len(w) or float(w.mean()) < ZONE_RVOL:
            continue
        vx = float(w.mean())
        left_h = H[max(0, i - SWING_K): i].max() if i else -math.inf
        left_l = L[max(0, i - SWING_K): i].min() if i else math.inf
        right = slice(i + 1, i + 1 + SWING_K)
        seg = slice(max(0, i - 1), i + 2)
        if H[i] >= left_h and H[i] > H[right].max():
            moved = float(H[i] - L[i + 1:].min())
            if moved >= react:
                hi = float(H[i])
                lo = float(max(max(O[i], C[i]), hi - cap))
                lo = min(lo, hi - minw)
                out.append({"side": "SELLERS", "kind": "turn", "lo": round(lo, 2), "hi": round(hi, 2),
                            "t": day.index[i].isoformat(), "rvol": round(vx, 2), "volume": float(V[seg].sum()),
                            "delta": float(D[seg].sum()), "moved": round(moved, 2),
                            "why": f"{label}{day.index[i]:%H:%M} high turned down {moved:,.0f} pts on {vx:.1f}× usual "
                                   f"volume (est. delta {_fmt(float(D[seg].sum()))})"})
        if L[i] <= left_l and L[i] < L[right].min():
            moved = float(H[i + 1:].max() - L[i])
            if moved >= react:
                lo = float(L[i])
                hi = float(min(min(O[i], C[i]), lo + cap))
                hi = max(hi, lo + minw)
                out.append({"side": "BUYERS", "kind": "turn", "lo": round(lo, 2), "hi": round(hi, 2),
                            "t": day.index[i].isoformat(), "rvol": round(vx, 2), "volume": float(V[seg].sum()),
                            "delta": float(D[seg].sum()), "moved": round(moved, 2),
                            "why": f"{label}{day.index[i]:%H:%M} low turned up {moved:,.0f} pts on {vx:.1f}× usual "
                                   f"volume (est. delta {_fmt(float(D[seg].sum()))})"})
    return out


def _alive(z: dict, after: pd.DataFrame, buf: float) -> bool:
    """A zone is gone once a later 5-min close goes through its far edge."""
    later = after[after.index > pd.Timestamp(z["t"])]
    if not len(later):
        return True
    if z["side"] == "SELLERS":
        return not bool((later["Close"] > z["hi"] + buf).any())
    return not bool((later["Close"] < z["lo"] - buf).any())


def _merge(zs: list[dict]) -> list[dict]:
    out: list[dict] = []
    for z in sorted(zs, key=lambda z: (z["side"], z["lo"])):
        if out and out[-1]["side"] == z["side"] and z["lo"] <= out[-1]["hi"]:
            m = out[-1]
            keep = m if m["rvol"] >= z["rvol"] else z
            out[-1] = {**keep, "lo": min(m["lo"], z["lo"]), "hi": max(m["hi"], z["hi"]),
                       "volume": m["volume"] + z["volume"], "delta": m["delta"] + z["delta"],
                       "tests": m.get("tests", 1) + 1, "t": max(m["t"], z["t"])}
        else:
            out.append({**z, "tests": z.get("tests", 1)})
    return out


def hvn_bands(day: pd.DataFrame, atr_d: float) -> list[dict]:
    """Runs of high-volume bins in a session's volume-at-price (bars older than HVN_AGE_BARS only)."""
    from engine.analytics.volume_profile import step_for
    old = day.iloc[:-HVN_AGE_BARS] if len(day) > HVN_AGE_BARS else day.iloc[0:0]
    if len(old) < 4 or float(old["Volume"].sum()) <= 0:
        return []
    step = step_for(atr_d)
    vol: dict[int, float] = {}
    dl: dict[int, float] = {}
    has_d = "Delta" in old.columns
    for lo, hi, v, d in zip(old["Low"].to_numpy(float), old["High"].to_numpy(float), old["Volume"].to_numpy(float),
                            old["Delta"].to_numpy(float) if has_d else np.zeros(len(old))):
        a = math.floor(lo / step)
        b = max(a, math.ceil(hi / step) - 1)
        k = b - a + 1
        for j in range(a, b + 1):
            vol[j] = vol.get(j, 0.0) + v / k
            dl[j] = dl.get(j, 0.0) + d / k
    keys = list(range(min(vol), max(vol) + 1))
    mean = float(np.mean([vol.get(k, 0.0) for k in keys])) or 1.0
    out, run = [], []
    for k in keys + [None]:
        if k is not None and vol.get(k, 0.0) >= HVN_X * mean:
            run.append(k)
            continue
        if run:
            v = sum(vol[j] for j in run)
            d = sum(dl[j] for j in run)
            side = "SELLERS" if d <= -HVN_SIDE_X * v else "BUYERS" if d >= HVN_SIDE_X * v else None
            out.append({"kind": "hvn", "side": side, "lo": round(run[0] * step, 2), "hi": round((run[-1] + 1) * step, 2),
                        "volume": v, "delta": d, "x": round(max(vol[j] for j in run) / mean, 2),
                        "why": f"high-volume area {run[0] * step:,.0f}–{(run[-1] + 1) * step:,.0f} "
                               f"({max(vol[j] for j in run) / mean:.1f}× the average price bin, est. delta {_fmt(d)})"})
            run = []
    return out


def absorption(day: pd.DataFrame, rv: pd.Series, atr_d: float) -> dict | None:
    """Heavy volume into a NEW session extreme that price could not extend: the last 3 bars made the session
    low (high), averaged ≥ CLIMAX_RVOL × the usual volume, and the last bar held within 10 % of the daily ATR of
    that extreme and closed in its upper (lower) 40 % without being sold (bought) hard."""
    if len(day) < 6 or atr_d <= 0:
        return None
    last3 = day.tail(3)
    r3 = rv.reindex(last3.index).to_numpy(float) if len(rv) else np.full(3, np.nan)
    r3 = r3[~np.isnan(r3)]
    if not len(r3) or float(r3.mean()) < CLIMAX_RVOL:
        return None
    b = day.iloc[-1]
    rng = float(b["High"] - b["Low"])
    if rng <= 0:
        return None
    pos = (float(b["Close"]) - float(b["Low"])) / rng
    d = float(b.get("Delta", 0.0) or 0.0)
    v = float(b["Volume"]) or 1.0
    before = day.iloc[:-3]
    lo_now, hi_now = float(last3["Low"].min()), float(last3["High"].max())
    if lo_now < float(before["Low"].min()) and float(b["Low"]) <= lo_now + 0.1 * atr_d and pos >= 0.6 and d >= -0.1 * v:
        return {"side": "BUYERS", "extreme": lo_now, "rvol": round(float(r3.mean()), 2), "pos": round(pos, 2),
                "delta": d, "t": day.index[-1].isoformat(),
                "why": f"sellers pushed a new session low {lo_now:,.0f} on {r3.mean():.1f}× usual volume but could not "
                       f"extend it — the last candle closed in its upper {100 - pos * 100:.0f}% (absorption)"}
    if hi_now > float(before["High"].max()) and float(b["High"]) >= hi_now - 0.1 * atr_d and pos <= 0.4 and d <= 0.1 * v:
        return {"side": "SELLERS", "extreme": hi_now, "rvol": round(float(r3.mean()), 2), "pos": round(pos, 2),
                "delta": d, "t": day.index[-1].isoformat(),
                "why": f"buyers pushed a new session high {hi_now:,.0f} on {r3.mean():.1f}× usual volume but could not "
                       f"extend it — the last candle closed in its lower {pos * 100:.0f}% (absorption)"}
    return None


# ── summary ──────────────────────────────────────────────────────────────
def _pressure(delta: float, volume: float) -> str:
    if volume <= 0:
        return "UNKNOWN"
    r = delta / volume
    return "SELLERS" if r <= -PRESSURE_X else "BUYERS" if r >= PRESSURE_X else "BALANCED"


def _py(x):
    """JSON-safe copy (numpy scalars → Python numbers)."""
    if isinstance(x, dict):
        return {k: _py(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_py(v) for v in x]
    if isinstance(x, np.generic):
        return x.item()
    return x


def summary(ctx) -> dict:
    return _py(_summary(ctx))


def _summary(ctx) -> dict:
    today = ctx.today5
    if not getattr(ctx, "real_volume", False) or not len(today) or "Delta" not in today.columns:
        return {"available": False, "zones": [], "hvn": [], "absorption": None,
                "why": "no futures volume joined to this instrument's candles"}
    b5 = ctx.frames.df("5m")
    day = ctx.t.date()
    rv = rvol_series(b5, day)
    vol, dl = float(today["Volume"].sum()), float(today["Delta"].sum())
    rec = today.tail(RECENT_BARS)
    rvol_, rdl = float(rec["Volume"].sum()), float(rec["Delta"].sum())
    buf = ctx.buf()
    zs = turns(today, rv, ctx.atr_d)
    prev_days = sorted(d for d in set(b5.index.date) if d < day)
    if prev_days:
        pday = b5[b5.index.date == prev_days[-1]]
        zs += turns(pday, rvol_series(b5, prev_days[-1]), ctx.atr_d, label=f"{prev_days[-1]:%d %b} ")
    both = b5[b5.index.date >= (prev_days[-1] if prev_days else day)]
    zs = _merge([z for z in zs if _alive(z, both, buf)])
    last = today.iloc[-1]
    lv = float(last["Volume"])
    lr = rv.iloc[-1] if len(rv) and not math.isnan(rv.iloc[-1]) else None
    p, rp = _pressure(dl, vol), _pressure(rdl, rvol_)
    words = {"SELLERS": "sellers in control", "BUYERS": "buyers in control", "BALANCED": "two-sided",
             "UNKNOWN": "no volume yet"}
    return {
        "available": True, "source": "front-month futures volume; delta estimated from 1-min futures candles",
        "session_volume": vol, "session_delta": dl, "session_ratio": round(dl / vol, 3) if vol else None,
        "pressure": p, "recent_volume": rvol_, "recent_delta": rdl,
        "recent_ratio": round(rdl / rvol_, 3) if rvol_ else None, "recent_pressure": rp,
        "last": {"t": today.index[-1].isoformat(), "volume": lv, "delta": float(last["Delta"]),
                 "ratio": round(float(last["Delta"]) / lv, 3) if lv else None, "rvol": round(lr, 2) if lr is not None else None},
        "zones": zs, "hvn": hvn_bands(today, ctx.atr_d), "absorption": absorption(today, rv, ctx.atr_d),
        "words": f"session: {words[p]} (est. delta {_fmt(dl)} of {vol / 1000:,.0f}k); last 30 min: {words[rp]} "
                 f"({_fmt(rdl)})",
    }


def _sgn(direction: str) -> int:
    return 1 if direction == "BULLISH" else -1


def required_rr(flow: dict | None, direction: str, base: float) -> tuple[float, str]:
    """The R:R floor for this trade, scaled by who controls the session (see the module docstring)."""
    if not flow or not flow.get("available"):
        return base, "no futures volume: base R:R"
    g = _sgn(direction)
    fav = {1: "BUYERS", -1: "SELLERS"}[g]
    opp = {1: "SELLERS", -1: "BUYERS"}[g]
    if flow["pressure"] == opp:
        return round(base + 0.5, 2), f"against the session flow ({flow['pressure'].lower()} in control): needs ≥ 1:{base + 0.5:g}"
    if flow["pressure"] == fav and flow.get("recent_pressure") != opp:
        need = max(round(base - 0.3, 2), 1.0)
        return need, f"with the session flow ({fav.lower()} in control): 1:{need:g} is enough"
    return base, f"flow {flow['pressure'].lower()} / last 30 min {str(flow.get('recent_pressure')).lower()}: 1:{base:g}"


def obstacles(flow: dict | None, direction: str, entry: float) -> list[tuple[float, str]]:
    """The opposite side's volume zones in the way: (price edge, why), nearest first."""
    if not flow or not flow.get("available"):
        return []
    g = _sgn(direction)
    out = []
    for z in flow.get("zones") or []:
        if g > 0 and z["side"] == "SELLERS" and z["lo"] > entry:
            out.append((z["lo"], f"seller volume zone {z['lo']:,.0f}–{z['hi']:,.0f} ({z['why']})"))
        elif g < 0 and z["side"] == "BUYERS" and z["hi"] < entry:
            out.append((z["hi"], f"buyer volume zone {z['lo']:,.0f}–{z['hi']:,.0f} ({z['why']})"))
    for h in flow.get("hvn") or []:
        if g > 0 and h["lo"] > entry:
            out.append((h["lo"], h["why"]))
        elif g < 0 and h["hi"] < entry:
            out.append((h["hi"], h["why"]))
    return sorted(out, key=lambda x: abs(x[0] - entry))


def inside_opposite(flow: dict | None, direction: str, entry: float) -> dict | None:
    """A long entered INSIDE a live seller zone (or a short inside a buyer zone)."""
    if not flow or not flow.get("available") or entry is None:
        return None
    want = "SELLERS" if direction == "BULLISH" else "BUYERS"
    for z in flow.get("zones") or []:
        if z["side"] == want and z["lo"] <= entry <= z["hi"]:
            return z
    return None
