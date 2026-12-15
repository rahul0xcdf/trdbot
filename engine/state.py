"""
The published engine state (kind "engine") — one JSON document with
everything the web desk shows, built from the SAME objects the decision engine
and Telegram use. Nothing here computes a new signal; it serialises.

Privacy: the hosted website is public, so capital, risk budget and account
figures are stripped (`public()`); the local copy keeps them.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from engine import __version__
from engine.options import pricing
from modules import indicators

BARS_KEEP = {"5m": 375, "15m": 250, "30m": 200, "1h": 420, "4h": 160, "1d": 250}


def _r(x, nd=2):
    try:
        if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def bars(df: pd.DataFrame, n: int) -> list[list]:
    """[[unix, o, h, l, c, volume]] — volume is REAL traded volume only (None when the source has none);
    the ETF proxy weight is never published as volume."""
    if df is None or not len(df):
        return []
    d = df.tail(n)
    vol = d["Volume"] if "Volume" in d.columns else pd.Series(0.0, index=d.index)
    return [[int(t.timestamp()), _r(o), _r(h), _r(l), _r(c), (_r(v, 0) if v and v > 0 else None)]
            for t, o, h, l, c, v in zip(d.index, d["Open"], d["High"], d["Low"], d["Close"], vol)]


def chain_summary(chain, spot: float | None, step: float, now: datetime, width: int = 10) -> dict | None:
    if chain is None or not chain.legs:
        return None
    s = spot or chain.spot
    atm = round(s / step) * step if s else None
    rows = []
    for k in chain.strikes():
        if atm is not None and abs(k - atm) > width * step:
            continue
        row = {"strike": k}
        for kind in ("CE", "PE"):
            lg = chain.leg(k, kind)
            if lg is None:
                continue
            ev = pricing.evaluate_leg(s, k, kind, chain.expiry, now, lg.bid, lg.ask, lg.ltp) if s else {}
            row[kind] = {"ltp": lg.ltp, "bid": lg.bid, "ask": lg.ask, "oi": lg.oi, "chg_oi": lg.chg_oi,
                         "volume": lg.volume, "iv": ev.get("iv"), "delta": ev.get("delta"), "gamma": ev.get("gamma"),
                         "theta": ev.get("theta"), "vega": ev.get("vega"), "intrinsic": ev.get("intrinsic"),
                         "extrinsic": ev.get("extrinsic"), "vendor_iv": lg.iv, "symbol": lg.symbol,
                         "spread": _r(lg.ask - lg.bid) if lg.ask and lg.bid else None}
        rows.append(row)
    ce_oi = sum((lg.oi or 0) for lg in chain.legs if lg.kind == "CE")
    pe_oi = sum((lg.oi or 0) for lg in chain.legs if lg.kind == "PE")
    pain = None
    ks = chain.strikes()
    if ks and ce_oi and pe_oi:
        def payout(x):
            return sum(max(x - lg.strike, 0) * (lg.oi or 0) for lg in chain.legs if lg.kind == "CE") + \
                sum(max(lg.strike - x, 0) * (lg.oi or 0) for lg in chain.legs if lg.kind == "PE")
        pain = min(ks, key=payout)
    ce = [lg for lg in chain.legs if lg.kind == "CE" and lg.oi]
    pe = [lg for lg in chain.legs if lg.kind == "PE" and lg.oi]
    return {"expiry": chain.expiry, "spot": _r(s), "status": chain.status.value, "source": chain.source,
            "received_at": chain.received_at.isoformat(), "atm": atm, "rows": rows,
            "pcr": _r(pe_oi / ce_oi, 2) if ce_oi else None, "max_pain": pain,
            "call_wall": max(ce, key=lambda x: x.oi).strike if ce else None,
            "put_wall": max(pe, key=lambda x: x.oi).strike if pe else None,
            "note": "OI shows positioning; it is not a direction signal on its own"}


def instrument_state(ctx, dec: dict, chain=None, futures: dict | None = None, quote=None) -> dict:
    f = ctx.frames
    s15 = f.df("15m")
    e20 = indicators.ema(s15["Close"], 20) if len(s15) > 20 else None
    e50 = indicators.ema(s15["Close"], 50) if len(s15) > 50 else None
    zb = ctx.zones
    valid = [z for z in zb["zones"] if z.score >= 35]
    prev = ctx.prev or {}
    price = ctx.price
    from engine.structure.zones import prior_week
    pw = prior_week(f.df("1d"), ctx.t)
    lv = {"pdh": prev.get("high"), "pdl": prev.get("low"), "pdc": prev.get("close"),
          "pwh": _r(pw[0]) if pw else None, "pwl": _r(pw[1]) if pw else None,
          "or_high": ctx.or30.get("high"), "or_low": ctx.or30.get("low"), "or_complete": ctx.or30.get("complete"),
          "vah": ctx.prev_va.get("vah"), "val": ctx.prev_va.get("val"), "poc": ctx.prev_va.get("poc"),
          "cpr_tc": ctx.cpr.get("TC"), "cpr_bc": ctx.cpr.get("BC"), "pivot": ctx.cpr.get("P"), "vwap": _r(ctx.vwap_now)}
    s4 = ctx.struct.get("4h")
    tl = {}
    if s4 is not None and len(f.df("4h")) >= 30:
        try:
            from modules import structure as legacy
            raw = legacy.trendlines(f.df("4h"), [p for p in s4.pivots if not p.get("seed")], s4.atr)
            for k, v in raw.items():
                tl[k] = {"p1": {"t": v["p1"]["t"].isoformat(), "price": v["p1"]["price"]},
                         "p2": {"t": v["p2"]["t"].isoformat(), "price": v["p2"]["price"]},
                         "now": v["now"], "next": v["next"], "touches": v["touches"], "broken": v["broken"],
                         "slope_per_bar": v["slope_per_bar"]}
        except Exception:
            pass
    return {
        "instrument": ctx.instrument, "t": ctx.t.isoformat(), "price": _r(price),
        "prev_close": prev.get("close"), "change": _r(price - prev["close"]) if prev.get("close") else None,
        "change_pct": _r((price - prev["close"]) / prev["close"] * 100) if prev.get("close") else None,
        "status": ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status),
        "quote": quote.as_dict() if quote is not None else None,
        "quality": {tf: q.as_dict() for tf, q in f.quality.items()}, "frames": f.meta()["timeframes"],
        "candles": {tf: bars(f.df(tf), n) for tf, n in BARS_KEEP.items()},
        "vwap": [[int(t.timestamp()), _r(v)] for t, v in ctx.vwap.items()] if len(ctx.vwap) else [],
        "vwap_sd": _r(ctx.vwap_sd), "vwap_basis": ctx.vwap_basis,
        "volume_source": "real" if ctx.real_volume else "none",
        "flow": getattr(ctx, "flow", None) or {},
        "indicators": ctx.indicators, "profile": ctx.profile, "liquidity": ctx.liquidity,
        "options": _options_public(ctx.options),
        "ema15": {"ema20": [[int(t.timestamp()), _r(v)] for t, v in e20.tail(250).items()] if e20 is not None else [],
                  "ema50": [[int(t.timestamp()), _r(v)] for t, v in e50.tail(250).items()] if e50 is not None else []},
        "structure": {tf: s.as_dict() for tf, s in ctx.struct.items()}, "mtf": ctx.mtf,
        "zones": {"atr_d": zb["atr_d"], "support": [z.as_dict() for z in zb["support"]],
                  "resistance": [z.as_dict() for z in zb["resistance"]], "valid": [z.as_dict() for z in valid],
                  "far": zb["far"], "evidence_count": zb["evidence_count"],
                  "note": ("Zones are decision points, not bounce levels: over 2 years of NIFTY/SENSEX data, "
                           "zones held no more often than random prices once touched (docs/ENGINE_STATUS.md).")},
        "trendlines": tl, "levels": lv, "regime": ctx.regime, "opening": ctx.opening, "decision": dec,
        "plan": ctx.plan, "chart": _chart_map(ctx),
        "chain": chain_summary(chain, price, __import__("engine.instruments", fromlist=["get"]).get(ctx.instrument).strike_step,
                               ctx.t.to_pydatetime()) if chain is not None else None,
        "futures": futures,
    }


def _chart_map(ctx) -> dict:
    from engine import plan as planmod
    try:
        return planmod.chart_map(ctx)
    except Exception as e:  # drawing aids only
        return {"error": f"{type(e).__name__}: {e}"}


def _options_public(a: dict | None) -> dict | None:
    """Option analytics for the website / charts (rows trimmed to ATM ± 10 strikes)."""
    if not a:
        return None
    out = dict(a)
    rows = a.get("rows") or []
    if rows and a.get("atm_strike") is not None:
        ks = sorted({x["strike"] for x in rows}, key=lambda k: abs(k - a["atm_strike"]))[:21]
        out["rows"] = [x for x in rows if x["strike"] in ks]
    return out


def document(mode: str, provider: str, phase: str, health: dict, settings: dict, inst_states: dict,
             paper: dict, lab: dict, events: list[dict], now: datetime) -> dict:
    return {"kind": "engine", "schema_version": 1, "engine_version": __version__, "generated_at": now.isoformat(),
            "mode": mode, "provider": provider, "market_phase": phase, "health": health, "settings": settings,
            "instruments": inst_states, "paper": paper, "lab": lab, "events": events[-60:]}


_PRIVATE = ("budget", "config", "capital", "capital_needed")


def public(doc: dict) -> dict:
    """Strip capital / budget figures before the hosted (public) website gets the document."""
    def scrub(x):
        if isinstance(x, dict):
            return {k: scrub(v) for k, v in x.items() if k not in _PRIVATE}
        if isinstance(x, list):
            return [scrub(v) for v in x]
        if isinstance(x, str) and ("% of ₹" in x or "budget (" in x):
            return x.split(" vs a ₹")[0].split(" — budget")[0]
        return x
    return scrub(doc)
