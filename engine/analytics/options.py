"""
Options analytics — the whole available chain, one expiry or several.

Every number says where it came from:
  quoted     LTP / bid / ask / volume / OI / change in OI as the source published them
  model      IV and Greeks solved by engine/options/pricing.py (Black-76 / BSM with carry from the
             future when known) — labelled `model`; vendor IV is kept alongside for comparison
  estimate   dealer-positioning numbers (GEX, gamma flip, vanna / charm exposure) — these rest on an
             ASSUMPTION about who is long or short each contract and are never verified positioning

Outputs (all optional — missing inputs give None, never 0):
  per strike: CE / PE quotes, spread, IV, delta, gamma, theta (per day), vega (per vol point), rho,
              vanna, charm, moneyness, ΔOI and ΔLTP vs the previous snapshot, OI build-up class
  chain:      ATM strike, ATM / call / put IV, 25-delta skew (put − call), put / call skew vs ATM,
              smile (OTM IV by strike), PCR by OI / volume (+ change), max pain, call / put OI walls,
              OI build-up / unwinding by strike, volume concentration, ATM straddle, implied expected
              move (straddle and IV based), GEX estimate + gamma flip estimate, vanna / charm exposure
  history:    IV rank / IV percentile (needs ≥ 20 sessions of stored ATM IV), HV20, realised intraday
              vol, IV − HV, IV change since the previous snapshot and since the session's first one
  multi-exp:  term structure (ATM IV per expiry) and an IV surface (strike × expiry)
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from engine.options import pricing

GEX_ASSUMPTION = ("Estimate only: assumes dealers are long call OI and short put OI (customers sell calls, buy puts). "
                  "Real dealer positioning is not published; treat sign and size as a rough map.")


def _r(x, nd=2):
    if x is None:
        return None
    try:
        if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def legs(chain, spot: float, now: datetime, fwd: float | None = None, r: float = pricing.R_DEFAULT,
         q: float = pricing.Q_DEFAULT) -> list[dict]:
    """Model IV + Greeks for every leg with a usable price."""
    out = []
    t = pricing.years_to_expiry(chain.expiry, now)
    for lg in chain.legs:
        ev = pricing.evaluate_leg(spot, lg.strike, lg.kind, chain.expiry, now, lg.bid, lg.ask, lg.ltp, fwd, r, q)
        row = {"strike": lg.strike, "kind": lg.kind, "symbol": lg.symbol, "ltp": lg.ltp, "bid": lg.bid, "ask": lg.ask,
               "bid_qty": lg.bid_qty, "ask_qty": lg.ask_qty, "volume": lg.volume, "oi": lg.oi, "chg_oi": lg.chg_oi,
               "vendor_iv": lg.iv, "mid": _r(ev.get("mid")), "iv": ev.get("iv"), "iv_source": ev.get("iv_source"),
               "intrinsic": ev.get("intrinsic"), "extrinsic": ev.get("extrinsic"),
               "spread": _r(lg.ask - lg.bid) if lg.ask and lg.bid else None,
               "spread_pct": _r((lg.ask - lg.bid) / ((lg.ask + lg.bid) / 2) * 100) if lg.ask and lg.bid else None}
        if ev.get("iv"):
            g = pricing.greeks_ext(spot, lg.strike, t, ev["iv"] / 100, lg.kind, r, ev["carry_q"])
            row.update(g)
        itm = (lg.strike < spot) if lg.kind == "CE" else (lg.strike > spot)
        row["moneyness"] = "ITM" if itm else "OTM"
        out.append(row)
    return out


def _closest(rows: list[dict], kind: str, target_delta: float) -> dict | None:
    xs = [x for x in rows if x["kind"] == kind and x.get("delta") is not None and x.get("iv")]
    return min(xs, key=lambda x: abs(x["delta"] - target_delta)) if xs else None


def max_pain(rows: list[dict]) -> float | None:
    ks = sorted({x["strike"] for x in rows})
    ce = [(x["strike"], x["oi"]) for x in rows if x["kind"] == "CE" and x.get("oi")]
    pe = [(x["strike"], x["oi"]) for x in rows if x["kind"] == "PE" and x.get("oi")]
    if not ks or not ce or not pe:
        return None

    def payout(s):
        return sum(max(s - k, 0) * oi for k, oi in ce) + sum(max(k - s, 0) * oi for k, oi in pe)
    return min(ks, key=payout)


def buildup(d_price: float | None, d_oi: float | None) -> str | None:
    """Price-vs-OI classification (for one contract between two snapshots)."""
    if d_price is None or d_oi is None or d_oi == 0 or d_price == 0:
        return None
    if d_oi > 0:
        return "long buildup" if d_price > 0 else "short buildup"
    return "short covering" if d_price > 0 else "long unwinding"


def gex_at(rows: list[dict], s: float, t: float, lot: int, r: float, q: float) -> float:
    """Total gamma exposure (₹ per 1% move) at a hypothetical spot s, under GEX_ASSUMPTION."""
    tot = 0.0
    for x in rows:
        if not x.get("oi") or not x.get("iv"):
            continue
        g = pricing.greeks(s, x["strike"], t, x["iv"] / 100, x["kind"], r, q)["gamma"]
        sign = 1.0 if x["kind"] == "CE" else -1.0
        tot += sign * g * x["oi"] * s * s * 0.01
    return tot


def realised_vol(closes: pd.Series, periods_per_year: float) -> float | None:
    if closes is None or len(closes) < 6:
        return None
    lr = np.log(closes.astype(float)).diff().dropna()
    if len(lr) < 5:
        return None
    return _r(float(lr.std(ddof=1)) * math.sqrt(periods_per_year) * 100)


def iv_rank(history: list[dict], current: float | None, min_days: int = 20) -> dict:
    vals = [h["atm_iv"] for h in history if h.get("atm_iv")]
    if current is None or len(vals) < min_days:
        return {"rank": None, "percentile": None, "days": len(vals),
                "note": f"needs ≥ {min_days} sessions of stored ATM IV (have {len(vals)})"}
    lo, hi = min(vals), max(vals)
    return {"rank": _r((current - lo) / (hi - lo) * 100, 1) if hi > lo else None,
            "percentile": _r(sum(v < current for v in vals) / len(vals) * 100, 1), "days": len(vals),
            "low": _r(lo), "high": _r(hi)}


def analyse(chain, spot: float | None, now: datetime, step: float, lot: int, fwd: float | None = None,
            prev: dict | None = None, first_today: dict | None = None, iv_history: list[dict] | None = None,
            daily: pd.DataFrame | None = None, intraday: pd.DataFrame | None = None, other_chains: list | None = None,
            r: float = pricing.R_DEFAULT, q: float = pricing.Q_DEFAULT, width: int = 15) -> dict | None:
    if chain is None or not chain.legs:
        return None
    s = spot or chain.spot
    if not s:
        return None
    rows = legs(chain, s, now, fwd, r, q)
    atm = round(s / step) * step
    near = [x for x in rows if abs(x["strike"] - atm) <= width * step]
    t = pricing.years_to_expiry(chain.expiry, now)
    qq = pricing.carry_from_forward(s, fwd, t, r, q)
    ce_atm = next((x for x in rows if x["kind"] == "CE" and x["strike"] == atm), None)
    pe_atm = next((x for x in rows if x["kind"] == "PE" and x["strike"] == atm), None)
    ivs = [x["iv"] for x in (ce_atm, pe_atm) if x and x.get("iv")]
    atm_iv = _r(sum(ivs) / len(ivs)) if ivs else None
    c25, p25 = _closest(rows, "CE", 0.25), _closest(rows, "PE", -0.25)
    skew = _r(p25["iv"] - c25["iv"]) if c25 and p25 else None
    smile = sorted([[x["strike"], x["iv"]] for x in near if x.get("iv") and
                    ((x["kind"] == "PE" and x["strike"] <= atm) or (x["kind"] == "CE" and x["strike"] >= atm))])
    ce_oi = sum(x["oi"] or 0 for x in rows if x["kind"] == "CE")
    pe_oi = sum(x["oi"] or 0 for x in rows if x["kind"] == "PE")
    ce_v = sum(x["volume"] or 0 for x in rows if x["kind"] == "CE")
    pe_v = sum(x["volume"] or 0 for x in rows if x["kind"] == "PE")
    pcr = _r(pe_oi / ce_oi, 3) if ce_oi else None
    walls_c = sorted([x for x in rows if x["kind"] == "CE" and x.get("oi") and x["strike"] >= s], key=lambda x: -x["oi"])[:3]
    walls_p = sorted([x for x in rows if x["kind"] == "PE" and x.get("oi") and x["strike"] <= s], key=lambda x: -x["oi"])[:3]
    # changes vs the previous snapshot (engine-side, so they work for any source)
    pmap = {(x["strike"], x["kind"]): x for x in (prev or {}).get("rows", [])}
    for x in rows:
        p = pmap.get((x["strike"], x["kind"]))
        d_oi = (x["oi"] - p["oi"]) if p and x.get("oi") is not None and p.get("oi") is not None else None
        d_px = (x["ltp"] - p["ltp"]) if p and x.get("ltp") is not None and p.get("ltp") is not None else None
        x["d_oi"], x["d_ltp"] = d_oi, _r(d_px)
        x["buildup"] = buildup(d_px, d_oi)
    oi_moves = sorted([x for x in near if x.get("chg_oi")], key=lambda x: -abs(x["chg_oi"]))[:8]
    vol_tot = ce_v + pe_v
    vol_conc = sorted([{"strike": x["strike"], "kind": x["kind"], "share": _r(x["volume"] / vol_tot * 100, 1)}
                       for x in near if x.get("volume") and vol_tot], key=lambda x: -x["share"])[:6]
    straddle = None
    if ce_atm and pe_atm:
        cm = ce_atm.get("mid") or ce_atm.get("ltp")
        pm = pe_atm.get("mid") or pe_atm.get("ltp")
        straddle = _r(cm + pm) if cm and pm else None
    em_iv = _r(s * atm_iv / 100 * math.sqrt(t)) if atm_iv else None
    em_day = _r(s * atm_iv / 100 * math.sqrt(1 / 365)) if atm_iv else None
    gex_rows = [x for x in near if x.get("oi") and x.get("iv")]
    gex_total = _r(gex_at(gex_rows, s, t, lot, r, qq) / 1e7, 3) if gex_rows else None
    flip = None
    if gex_rows:
        grid = np.linspace(s * 0.97, s * 1.03, 31)
        vals = [gex_at(gex_rows, float(g), t, lot, r, qq) for g in grid]
        for i in range(1, len(grid)):
            if vals[i - 1] == 0 or (vals[i - 1] < 0) != (vals[i] < 0):
                a, b = vals[i - 1], vals[i]
                flip = _r(grid[i - 1] + (grid[i] - grid[i - 1]) * (-a / (b - a)) if b != a else grid[i])
                break
    by_strike_gex = sorted([{"strike": x["strike"], "kind": x["kind"],
                             "gex_cr": _r((1 if x["kind"] == "CE" else -1) * x["gamma"] * x["oi"] * s * s * 0.01 / 1e7, 3)}
                            for x in gex_rows if x.get("gamma")], key=lambda y: -abs(y["gex_cr"] or 0))[:10]
    vanna_exp = _r(sum((1 if x["kind"] == "CE" else -1) * (x.get("vanna") or 0) * x["oi"] * s for x in gex_rows) / 1e7, 3) \
        if gex_rows else None
    charm_exp = _r(sum((1 if x["kind"] == "CE" else -1) * (x.get("charm") or 0) * x["oi"] for x in gex_rows), 1) \
        if gex_rows else None
    hv20 = realised_vol(daily["Close"].tail(21), 252) if daily is not None and len(daily) > 21 else None
    rv_intra = None
    if intraday is not None and len(intraday) > 6:
        today = intraday[intraday.index.date == pd.Timestamp(now).date()]
        rv_intra = realised_vol(today["Close"], 75 * 252) if len(today) > 6 else None
    rank = iv_rank(iv_history or [], atm_iv)
    iv_chg = _r(atm_iv - prev["atm_iv"]) if prev and prev.get("atm_iv") and atm_iv else None
    iv_chg_day = _r(atm_iv - first_today["atm_iv"]) if first_today and first_today.get("atm_iv") and atm_iv else None
    pcr_chg = _r(pcr - prev["pcr_oi"], 3) if prev and prev.get("pcr_oi") is not None and pcr is not None else None
    words = []
    if rank.get("percentile") is not None and rank["percentile"] >= 80:
        words.append(f"IV high for this instrument ({rank['percentile']:.0f}th percentile): option buyers pay up; IV crush risk after events")
    elif rank.get("percentile") is not None and rank["percentile"] <= 20:
        words.append(f"IV low ({rank['percentile']:.0f}th percentile): premiums cheap relative to history")
    if atm_iv and hv20:
        words.append(f"ATM IV {atm_iv:.1f}% vs 20-day realised {hv20:.1f}% ({'IV richer' if atm_iv > hv20 else 'IV cheaper'})")
    if iv_chg_day is not None and abs(iv_chg_day) >= 2:
        words.append(f"ATM IV {'expanded' if iv_chg_day > 0 else 'contracted'} {abs(iv_chg_day):.1f} pts since the first snapshot today")
    if pcr is not None:
        words.append(f"PCR (OI) {pcr:.2f} — positioning, not direction")
    term, surface = [], []
    for ch in [chain] + list(other_chains or []):
        try:
            rr = legs(ch, s, now, fwd, r, q) if ch is not chain else rows
            ca = next((x for x in rr if x["kind"] == "CE" and x["strike"] == atm and x.get("iv")), None)
            pa = next((x for x in rr if x["kind"] == "PE" and x["strike"] == atm and x.get("iv")), None)
            v = [x["iv"] for x in (ca, pa) if x]
            term.append({"expiry": ch.expiry, "dte": _r(pricing.years_to_expiry(ch.expiry, now) * 365, 1),
                         "atm_iv": _r(sum(v) / len(v)) if v else None})
            for x in rr:
                if x.get("iv") and abs(x["strike"] - atm) <= 10 * step and \
                        ((x["kind"] == "PE" and x["strike"] <= atm) or (x["kind"] == "CE" and x["strike"] >= atm)):
                    surface.append([ch.expiry, x["strike"], x["iv"]])
        except Exception:
            continue
    return {
        "instrument": chain.underlying, "expiry": chain.expiry, "t": chain.received_at.isoformat(), "spot": _r(s),
        "source": chain.source, "status": chain.status.value, "dte": _r(t * 365, 2), "atm_strike": atm,
        "atm_iv": atm_iv, "call_iv": ce_atm.get("iv") if ce_atm else None, "put_iv": pe_atm.get("iv") if pe_atm else None,
        "skew": skew, "put_skew": _r(p25["iv"] - atm_iv) if p25 and atm_iv else None,
        "call_skew": _r(c25["iv"] - atm_iv) if c25 and atm_iv else None,
        "skew_strikes": {"put25": p25["strike"] if p25 else None, "call25": c25["strike"] if c25 else None},
        "smile": smile, "pcr_oi": pcr, "pcr_volume": _r(pe_v / ce_v, 3) if ce_v else None, "pcr_change": pcr_chg,
        "max_pain": max_pain(rows), "call_wall": walls_c[0]["strike"] if walls_c else None,
        "put_wall": walls_p[0]["strike"] if walls_p else None,
        "call_walls": [{"strike": x["strike"], "oi": x["oi"]} for x in walls_c],
        "put_walls": [{"strike": x["strike"], "oi": x["oi"]} for x in walls_p],
        "oi_moves": [{"strike": x["strike"], "kind": x["kind"], "chg_oi": x["chg_oi"], "buildup": x.get("buildup")}
                     for x in oi_moves],
        "volume_concentration": vol_conc, "straddle": straddle,
        "expected_move": {"straddle": straddle, "iv_to_expiry": em_iv, "iv_1day": em_day,
                          "note": "straddle ≈ market-implied move to expiry; IV figures are 1 standard deviation (model)"},
        "gex": {"total": gex_total, "unit": "₹ crore per 1% move", "flip": flip, "by_strike": by_strike_gex,
                "vanna_exposure": vanna_exp, "charm_exposure": charm_exp, "assumption": GEX_ASSUMPTION},
        "iv_rank": rank, "hv20": hv20, "rv_intraday": rv_intra, "iv_minus_hv": _r(atm_iv - hv20) if atm_iv and hv20 else None,
        "iv_change": iv_chg, "iv_change_day": iv_chg_day, "term_structure": term, "surface": surface,
        "rows": sorted(near, key=lambda x: (x["strike"], x["kind"])), "words": words,
        "labels": {"quoted": "as published by the source", "model": "engine Black-76/BSM", "estimate": GEX_ASSUMPTION},
    }


def metrics_row(a: dict) -> dict:
    """The compact per-snapshot record stored in analytics.option_metrics."""
    keep = ("expiry", "t", "atm_strike", "atm_iv", "call_iv", "put_iv", "skew", "pcr_oi", "pcr_volume", "max_pain",
            "call_wall", "put_wall", "straddle", "source", "status", "spot", "hv20", "iv_change", "iv_change_day")
    out = {k: a.get(k) for k in keep}
    out["expected_move"] = (a.get("expected_move") or {}).get("iv_to_expiry")
    out["gex"] = {"total": (a.get("gex") or {}).get("total"), "flip": (a.get("gex") or {}).get("flip")}
    return out
