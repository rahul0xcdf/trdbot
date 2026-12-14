"""
Option pricing, implied volatility and Greeks — European, Black-Scholes-Merton
with a continuous carry, which is Black-76 when the forward is known.

Model and assumptions (documented because Greeks are computed here, not taken
on trust from a vendor):
  * Index options on NIFTY / SENSEX are European, cash-settled.
  * Forward F: the live near-month future when available (the carry it implies
    replaces any dividend assumption: q = r − ln(F/S)/T); otherwise
    F = S·e^{(r−q)T} with r = RISK_FREE_RATE (config, default 6.5%) and
    q = DIVIDEND_YIELD (config, default 1.2% for NIFTY 50 / SENSEX).
  * T = calendar time from now to 15:30 IST on expiry / 365 (ACT/365), floored
    at 1 minute. Theta is reported per CALENDAR day; intraday decay between
    now and the close is theta × minutes / 1440.
  * IV is solved from the MID of bid/ask when both exist and the spread is
    < 10% of mid, else from LTP (flagged `iv_source: "ltp"`), by bisection on
    σ ∈ [0.5%, 300%]. No IV is reported when the price is below intrinsic.
  * Greeks are w.r.t. the SPOT index: Δ, Γ (per point), Θ (₹ per unit per
    day), vega (per 1 vol point), ρ omitted.
Validated in tests/engine/test_options.py against a textbook value (Hull:
S=42, K=40, r=10%, σ=20%, T=0.5 → call 4.76, put 0.81), put-call parity and
finite-difference Greeks.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time

from engine.clock import IST

R_DEFAULT = 0.065
Q_DEFAULT = 0.012
MIN_T = 1.0 / (365 * 24 * 60)


def _n(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _phi(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def years_to_expiry(expiry: date | str, now: datetime) -> float:
    if isinstance(expiry, str):
        expiry = date.fromisoformat(expiry[:10])
    end = datetime.combine(expiry, time(15, 30), IST)
    return max((end - now.astimezone(IST)).total_seconds() / (365.0 * 86400.0), MIN_T)


def carry_from_forward(spot: float, fwd: float | None, t: float, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> float:
    """Dividend/carry yield implied by a forward (futures) price; falls back to q."""
    if fwd and spot and t > 1e-4:
        return r - math.log(fwd / spot) / t
    return q


def carry_from_future(spot: float | None, fut_price: float | None, fut_expiry: date | str | None, now: datetime,
                      r: float = R_DEFAULT, q: float = Q_DEFAULT) -> float:
    """Carry yield implied by a futures price, measured over the FUTURE's own time to expiry (falls back to q).

    The result is a rate: apply it to any option expiry. Feeding the monthly future in as the forward of
    the WEEKLY chain spread a month's basis over a few days (13 Dec live replay: q ≈ -50 %, call IV too
    low, put IV too high, Greeks / theta gate / GEX distorted). In the future's last two days the basis is
    too small against t to measure, so q is kept."""
    if not (spot and fut_price and fut_expiry):
        return q
    try:
        t = years_to_expiry(fut_expiry, now)
    except (TypeError, ValueError):
        return q
    if t < 2.0 / 365:
        return q
    c = carry_from_forward(spot, fut_price, t, r, q)
    return c if -0.15 <= c <= 0.25 else q          # outside any real index carry: a bad print, not a rate


def forward_at(spot: float, t: float, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> float:
    """Forward price for time t (years) under carry yield q."""
    return spot * math.exp((r - q) * t)


def price(s: float, k: float, t: float, sigma: float, kind: str, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> float:
    t = max(t, MIN_T)
    if sigma <= 0:
        fwd_intr = (s * math.exp(-q * t) - k * math.exp(-r * t))
        return max(fwd_intr, 0.0) if kind == "CE" else max(-fwd_intr, 0.0)
    v = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / v
    d2 = d1 - v
    if kind == "CE":
        return s * math.exp(-q * t) * _n(d1) - k * math.exp(-r * t) * _n(d2)
    return k * math.exp(-r * t) * _n(-d2) - s * math.exp(-q * t) * _n(-d1)


def greeks(s: float, k: float, t: float, sigma: float, kind: str, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> dict:
    t = max(t, MIN_T)
    v = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / v
    d2 = d1 - v
    eq, er = math.exp(-q * t), math.exp(-r * t)
    if kind == "CE":
        delta = eq * _n(d1)
        theta = (-s * eq * _phi(d1) * sigma / (2 * math.sqrt(t)) - r * k * er * _n(d2) + q * s * eq * _n(d1)) / 365.0
    else:
        delta = -eq * _n(-d1)
        theta = (-s * eq * _phi(d1) * sigma / (2 * math.sqrt(t)) + r * k * er * _n(-d2) - q * s * eq * _n(-d1)) / 365.0
    gamma = eq * _phi(d1) / (s * v)
    vega = s * eq * _phi(d1) * math.sqrt(t) / 100.0
    return {"delta": round(delta, 4), "gamma": round(gamma, 6), "theta": round(theta, 3), "vega": round(vega, 3)}


def implied_vol(px: float, s: float, k: float, t: float, kind: str, r: float = R_DEFAULT, q: float = Q_DEFAULT,
                lo: float = 0.005, hi: float = 3.0, tol: float = 1e-6) -> float | None:
    if px is None or px <= 0 or s <= 0 or k <= 0:
        return None
    if px < price(s, k, t, 0.0, kind, r, q) - 1e-6 or px > price(s, k, t, hi, kind, r, q):
        return None
    a, b = lo, hi
    for _ in range(100):
        m = 0.5 * (a + b)
        if price(s, k, t, m, kind, r, q) > px:
            b = m
        else:
            a = m
        if b - a < tol:
            break
    return 0.5 * (a + b)


def evaluate_leg(spot: float, strike: float, kind: str, expiry: str, now: datetime, bid: float | None,
                 ask: float | None, ltp: float | None, fwd: float | None = None, r: float = R_DEFAULT,
                 q: float = Q_DEFAULT) -> dict:
    """Own IV + Greeks for one contract from its quotes."""
    t = years_to_expiry(expiry, now)
    qq = carry_from_forward(spot, fwd, t, r, q)
    mid, src = None, None
    if bid and ask and ask >= bid > 0 and (ask - bid) / ((ask + bid) / 2) < 0.10:
        mid, src = (bid + ask) / 2, "mid"
    elif ltp:
        mid, src = ltp, "ltp"
    iv = implied_vol(mid, spot, strike, t, kind, r, qq) if mid else None
    intrinsic = max(spot - strike, 0.0) if kind == "CE" else max(strike - spot, 0.0)
    out = {"t_years": t, "dte_days": round(t * 365, 2), "mid": mid, "iv_source": src,
           "iv": round(iv * 100, 2) if iv else None, "intrinsic": round(intrinsic, 2),
           "extrinsic": round(mid - intrinsic, 2) if mid is not None else None, "carry_q": round(qq, 4)}
    if iv:
        out.update(greeks(spot, strike, t, iv, kind, r, qq))
    return out


def reprice(spot: float, strike: float, kind: str, t: float, sigma: float, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> float:
    return price(spot, strike, max(t, MIN_T), sigma, kind, r, q)


def greeks_ext(s: float, k: float, t: float, sigma: float, kind: str, r: float = R_DEFAULT, q: float = Q_DEFAULT) -> dict:
    """
    First-order Greeks plus rho, vanna and charm (Black-Scholes-Merton with carry q).

      rho    premium change per 1 percentage point change in r
      vanna  d(delta)/d(sigma) per 1 vol point            (model estimate)
      charm  d(delta)/d(time) per calendar day (delta decay) (model estimate)
    """
    t = max(t, MIN_T)
    out = greeks(s, k, t, sigma, kind, r, q)
    v = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / v
    d2 = d1 - v
    eq, er = math.exp(-q * t), math.exp(-r * t)
    if kind == "CE":
        rho = k * t * er * _n(d2) / 100.0
    else:
        rho = -k * t * er * _n(-d2) / 100.0
    vanna = -eq * _phi(d1) * d2 / sigma / 100.0
    common = eq * _phi(d1) * (2 * (r - q) * t - d2 * v) / (2 * t * v)
    charm = (q * eq * _n(d1) - common) if kind == "CE" else (-q * eq * _n(-d1) - common)
    out.update(rho=round(rho, 4), vanna=round(vanna, 6), charm=round(charm / 365.0, 6))
    return out
