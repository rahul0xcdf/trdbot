"""
Contract selection — the underlying decides the thesis, the contract decides
the cost of expressing it.

Candidates: the ATM strike and one strike in the money (1-OTM is evaluated for
comparison only and never preferred). Each is rejected when:
  * it has no two-sided quote (no bid or no ask),
  * the spread is wider than max_spread_pct of mid (default 1.0%) or
    max_spread_pts (default 3.0),
  * its open interest is below min_oi_share (20%) of the largest OI among the
    nearby strikes, or it has traded no volume today,
  * it expires today (expiry-day restriction — no strategy here is tested for
    expiry-day option behaviour),
  * the chain data is not LIVE (DELAYED chains are shown, never traded).
Ranking among survivors: spread (cost), delta closest to 0.55, theta cost per
hour as a share of the expected move to T1, premium per lot. The expected
option P&L to T1 and to the stop is re-priced with the model (same IV, time to
the expected exit, and an IV-crush allowance on the stop leg).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from engine.options import pricing
from engine.types import ChainSnapshot, DataStatus


@dataclass
class ContractConfig:
    max_spread_pct: float = 1.0
    max_spread_pts: float = 3.0
    min_oi_share: float = 0.2
    allow_expiry_day: bool = False
    hold_minutes: int = 45            # expected time to T1 / stop, used for theta
    iv_crush_pts: float = 1.0         # vol points lost on the stop leg
    r: float = pricing.R_DEFAULT
    q: float = pricing.Q_DEFAULT


def _leg_dict(lg) -> dict:
    return {"symbol": lg.symbol, "strike": lg.strike, "kind": lg.kind, "ltp": lg.ltp, "bid": lg.bid, "ask": lg.ask,
            "volume": lg.volume, "oi": lg.oi, "chg_oi": lg.chg_oi, "vendor_iv": lg.iv, "vendor_greeks": lg.greeks}


def evaluate(chain: ChainSnapshot | None, direction: str, spot: float, entry: float, stop: float, t1: float,
             step: float, lot: int, now: datetime, cfg: ContractConfig | None = None,
             fwd: float | None = None) -> dict:
    cfg = cfg or ContractConfig()
    kind = "CE" if direction == "BULLISH" else "PE"
    out = {"kind": kind, "candidates": [], "preferred": None, "status": "REJECTED", "reasons": []}
    if chain is None or not chain.legs:
        out["reasons"].append("no option chain")
        return out
    if chain.status is not DataStatus.LIVE:
        out["reasons"].append(f"option chain is {chain.status.value} — contracts are shown, not traded")
    dte = pricing.years_to_expiry(chain.expiry, now) * 365
    if dte < 1.0 and not cfg.allow_expiry_day:
        out["reasons"].append(f"expiry-day restriction ({chain.expiry} expires today)")
    atm = round(spot / step) * step
    itm = atm - step if kind == "CE" else atm + step
    otm = atm + step if kind == "CE" else atm - step
    near = [lg for lg in chain.legs if lg.kind == kind and abs(lg.strike - atm) <= 5 * step]
    max_oi = max((lg.oi or 0) for lg in near) if near else 0
    move = abs(t1 - entry)
    for label, k in (("1-ITM", itm), ("ATM", atm), ("1-OTM", otm)):
        lg = chain.leg(k, kind)
        if lg is None:
            out["candidates"].append({"label": label, "strike": k, "ok": False, "why": ["strike missing from chain"]})
            continue
        ev = pricing.evaluate_leg(spot, k, kind, chain.expiry, now, lg.bid, lg.ask, lg.ltp, fwd, cfg.r, cfg.q)
        c = {"label": label, **_leg_dict(lg), **ev, "ok": True, "why": []}
        if not lg.bid or not lg.ask:
            c["ok"] = False
            c["why"].append("no two-sided quote")
        else:
            spread = lg.ask - lg.bid
            mid = (lg.ask + lg.bid) / 2
            c["spread"] = round(spread, 2)
            c["spread_pct"] = round(spread / mid * 100, 2) if mid else None
            if c["spread_pct"] is not None and (c["spread_pct"] > cfg.max_spread_pct or spread > cfg.max_spread_pts):
                c["ok"] = False
                c["why"].append(f"spread {spread:.2f} ({c['spread_pct']}%) too wide")
        if max_oi and (lg.oi or 0) < cfg.min_oi_share * max_oi:
            c["ok"] = False
            c["why"].append("open interest thin vs nearby strikes")
        if not lg.volume:
            c["ok"] = False
            c["why"].append("no volume today")
        if label == "1-OTM":
            c["ok"] = False
            c["why"].append("comparison only (OTM never preferred)")
        if ev.get("iv") is None:
            c["ok"] = False
            c["why"].append("no implied volatility (price below intrinsic or missing)")
        if ev.get("iv"):
            sig = ev["iv"] / 100
            tt = max(ev["t_years"] - cfg.hold_minutes / (365 * 1440), pricing.MIN_T)
            p_t1 = pricing.reprice(t1, k, kind, tt, sig, cfg.r, ev["carry_q"])
            p_sl = pricing.reprice(stop, k, kind, tt, max(sig - cfg.iv_crush_pts / 100, 0.01), cfg.r, ev["carry_q"])
            buy = lg.ask or ev["mid"]
            half = ((lg.ask - lg.bid) / 2) if lg.ask and lg.bid else 0.0
            c["model"] = {"entry_premium": round(buy, 2), "premium_at_t1": round(p_t1 - half, 2),
                          "premium_at_stop": round(max(p_sl - half, 0.05), 2),
                          "gain_per_unit": round(p_t1 - half - buy, 2), "loss_per_unit": round(buy - max(p_sl - half, 0.05), 2),
                          "theta_per_hour": round(ev.get("theta", 0) / 24, 2),
                          "premium_per_lot": round(buy * lot, 2)}
            hourly_theta = abs(ev.get("theta", 0)) / 24
            exp_gain = abs(ev.get("delta", 0)) * move
            c["theta_share"] = round(hourly_theta / exp_gain, 3) if exp_gain else None
        out["candidates"].append(c)
    ok = [c for c in out["candidates"] if c["ok"]]
    if not ok:
        out["reasons"].append("no liquid ATM / 1-ITM contract")
        return out

    def score(c):
        return ((c.get("spread_pct") or 9) * 1.0 + abs(abs(c.get("delta") or 0) - 0.55) * 10
                + (c.get("theta_share") or 0) * 5)

    best = sorted(ok, key=score)[0]
    out["preferred"] = best
    blocking = [r for r in out["reasons"] if "expiry-day" in r or "not traded" in r or "shown, not traded" in r]
    out["status"] = "OK" if not blocking else "REJECTED"
    return out


def choose_expiry(expiries: list[str], today, min_dte: int = 1) -> str | None:
    """Nearest expiry at least `min_dte` calendar days away (expiry-day contracts are skipped)."""
    for e in sorted(expiries):
        from datetime import date
        d = date.fromisoformat(e[:10])
        if (d - today).days >= min_dte:
            return e
    return None
