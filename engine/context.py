"""
MarketContext — everything the strategies, regime classifier and decision
engine may look at for one instrument at time t, computed from closed candles
only. The live service and the backtester both build it with `build()`, so a
replayed session sees exactly what the live engine saw.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from engine import instruments as ins
from engine.clock import IST
from engine.structure import mtf, zones as zmod
from engine.structure.pivots import TFStructure, atr
from modules import indicators
from modules import levels as lv


@dataclass
class MarketContext:
    instrument: str
    t: pd.Timestamp
    price: float
    status: object                                 # DataStatus of the decision inputs
    frames: object
    struct: dict[str, TFStructure]
    mtf: dict
    zones: dict
    atr_d: float
    atr_5m: float
    atr_15m: float
    today5: pd.DataFrame
    today15: pd.DataFrame
    prev: dict                                     # {date, high, low, close, open}
    prev_va: dict
    cpr: dict
    vwap: pd.Series
    vwap_sd: float | None
    or30: dict                                     # {high, low, complete}
    real_volume: bool                              # REAL traded volume of the instrument (not the ETF proxy)
    regime: dict = field(default_factory=dict)
    opening: dict = field(default_factory=dict)
    chain: object | None = None
    futures_oi: list[dict] | None = None           # [{t, price, oi}] samples (live only)
    vix: float | None = None
    other: dict = field(default_factory=dict)      # cross-instrument context (e.g. SENSEX trend for NIFTY)
    indicators: dict = field(default_factory=dict) # engine/analytics/indicators snapshots per timeframe (+ rvol_5m)
    profile: dict = field(default_factory=dict)    # engine/analytics/volume_profile.build
    liquidity: dict = field(default_factory=dict)  # engine/analytics/liquidity.build
    options: dict | None = None                    # engine/analytics/options.analyse (set by the service)
    vwap_basis: str = "equal weights"              # real volume | proxy ETF volume | equal weights (TWAP)
    flow: dict = field(default_factory=dict)       # engine/analytics/orderflow.summary (futures volume, delta, zones)
    plan: dict = field(default_factory=dict)       # engine/plan.build: 4H/1H/30m bias, S/R levels, both-side scenarios

    @property
    def minutes(self) -> int:
        return self.t.hour * 60 + self.t.minute

    @property
    def vwap_now(self) -> float | None:
        return float(self.vwap.iloc[-1]) if len(self.vwap) and not math.isnan(self.vwap.iloc[-1]) else None

    def buf(self) -> float:
        """Stop buffer beyond a structure level: max(0.1 × 15m ATR, 0.02 × daily ATR)."""
        return max(0.1 * self.atr_15m, 0.02 * self.atr_d, 2.0)


def _prev_session(d1: pd.DataFrame) -> dict:
    if not len(d1):
        return {}
    r = d1.iloc[-1]
    return {"date": d1.index[-1].date(), "open": float(r["Open"]), "high": float(r["High"]),
            "low": float(r["Low"]), "close": float(r["Close"])}


def build(frames, t: datetime, chain=None, futures_oi=None, vix=None, price: float | None = None,
          zone_cfg: zmod.ZoneConfig | None = None, other: dict | None = None) -> MarketContext:
    inst = ins.get(frames.instrument)
    t = pd.Timestamp(t)
    t = t.tz_localize(IST) if t.tzinfo is None else t.tz_convert(IST)
    b5 = frames.df("5m")
    d1 = frames.df("1d")
    today5 = b5[b5.index.date == t.date()] if len(b5) else b5
    today15 = frames.df("15m")
    today15 = today15[today15.index.date == t.date()] if len(today15) else today15
    if price is None:
        price = float(today5["Close"].iloc[-1]) if len(today5) else (float(b5["Close"].iloc[-1]) if len(b5) else float(d1["Close"].iloc[-1]))
    struct = mtf.build(frames, t)
    zb = zmod.build(frames.instrument, frames, t, struct, cfg=zone_cfg, chain=chain, round_step=inst.round_step, price=price)
    prev = _prev_session(d1)
    prev_va = {}
    if len(b5):
        pdays = sorted(d for d in set(b5.index.date) if d < t.date())
        if pdays:
            pdf = b5[b5.index.date == pdays[-1]]
            prev_va = lv.value_area(pdf, max(round(zb["atr_d"] * 0.04 / 5) * 5, 5))
    cpr = lv.floor_pivots(prev["high"], prev["low"], prev["close"]) if prev else {}
    if len(today5):
        vw = lv.vwap_series(today5)
        tp = (today5["High"] + today5["Low"] + today5["Close"]) / 3
        w = today5["W"] if "W" in today5.columns else pd.Series(1.0, index=today5.index)
        var = float(((tp - vw) ** 2 * w).sum() / w.sum()) if float(w.sum()) else 0.0
        vsd = math.sqrt(var) if var > 0 else None
    else:
        vw, vsd = pd.Series(dtype=float), None
    or30 = lv.opening_range(today5, 30) if len(today5) else {"high": None, "low": None, "complete": False}
    real_vol = bool(len(today5) and "Volume" in today5.columns and float(today5["Volume"].fillna(0).sum()) > 0
                    and today5["Volume"].nunique() > 2)
    proxy_vol = bool(len(today5) and "W" in today5.columns and today5["W"].nunique() > 2)
    f15 = frames.df("15m")
    ctx = MarketContext(
        instrument=frames.instrument, t=t, price=float(price), status=frames.status, frames=frames,
        struct=struct, mtf=mtf.summary(struct), zones=zb, atr_d=zb["atr_d"],
        atr_5m=atr(b5.tail(60)) if len(b5) else 0.0, atr_15m=atr(f15.tail(60)) if len(f15) else 0.0,
        today5=today5, today15=today15, prev=prev, prev_va=prev_va, cpr=cpr, vwap=vw, vwap_sd=vsd, or30=or30,
        real_volume=real_vol, chain=chain, futures_oi=futures_oi, vix=vix, other=other or {},
        vwap_basis=("futures volume" if real_vol and "Delta" in today5.columns else "real volume") if real_vol
        else "proxy ETF volume" if proxy_vol else "equal weights (TWAP)")
    from engine import opening, regime
    from engine.analytics import indicators as ia, liquidity as la, orderflow as of, volume_profile as vpa
    ctx.flow = of.summary(ctx)
    ctx.regime = regime.classify(ctx)
    ctx.opening = opening.analyse(ctx)
    h1 = frames.df("1h")
    ctx.indicators = {"5m": ia.snapshot(b5.tail(400), "5m", series_tail=150), "15m": ia.snapshot(f15.tail(400), "15m", series_tail=150),
                      "1h": ia.snapshot(h1.tail(400), "1h"), "1d": ia.snapshot(d1.tail(300), "1d"),
                      "pivots": ia.pivots(prev),
                      # real traded volume only (index candles carry none; the ETF proxy is never used here)
                      "rvol_5m": ia.relative_volume(b5.drop(columns=["W"], errors="ignore").tail(2000), "Volume")}
    s1h = struct.get("1h")
    anchor = s1h.pivots[-1]["t"] if s1h and s1h.pivots else None
    ctx.profile = vpa.build(b5.tail(6 * 75), t, zb["atr_d"], anchor_t=anchor)
    ctx.liquidity = la.build(ctx)
    from engine import plan as planmod
    try:
        ctx.plan = planmod.build(ctx)
    except Exception as e:  # the plan is a map; never let it stop the cycle
        ctx.plan = {"error": f"{type(e).__name__}: {e}"}
    return ctx


def vwap_crosses(ctx: MarketContext) -> int:
    if not len(ctx.today5) or not len(ctx.vwap):
        return 0
    side = np.sign(ctx.today5["Close"].to_numpy(float) - ctx.vwap.to_numpy(float))
    side = side[side != 0]
    return int((np.diff(side) != 0).sum()) if len(side) > 1 else 0


def rvol(ctx: MarketContext, tf_df: pd.DataFrame, i: int = -1, sessions: int = 10) -> float | None:
    """Volume of bar i vs the average of the same clock bar over prior sessions (needs real volume)."""
    if not ctx.real_volume or not len(tf_df):
        return None
    col = "Volume"
    bar_t = tf_df.index[i]
    hist = ctx.frames.df("15m") if len(tf_df) and (tf_df.index[1] - tf_df.index[0]).seconds == 900 else ctx.frames.df("5m")
    if col not in hist.columns:
        return None
    same = hist[(hist.index.time == bar_t.time()) & (hist.index.date < bar_t.date())][col].tail(sessions)
    if len(same) < 3 or float(same.mean()) <= 0:
        return None
    return round(float(tf_df[col].iloc[i]) / float(same.mean()), 2)
