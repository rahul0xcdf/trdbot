"""
Paper-trading desk: trades NIFTY / BANK NIFTY options on LIVE market data
with play money, by fixed rules, and keeps an honest journal.

No broker and no real orders. Fills come from NSE's live option chain at the
moment a rule fires: BUY at the ask (or LTP + 0.3% when there is no quote),
SELL at the bid (or LTP − 0.3%). Stop-loss fills are conservative: the worse
of the live price and the modelled price at the stop. Costs follow the
current Indian F&O schedule (₹20/order brokerage, STT 0.15% on the sell
side since 1 Apr 2026, exchange 0.03503%, SEBI, stamp duty, 18% GST).

Strategy "trend-pullback v1" — top-down, built to keep losses small:

  1. DIRECTION comes from the 4-hour trend (modules/structure.py). Calls only
     in a 4H uptrend, puts only in a downtrend. In a 4H range, only when the
     1H trend AND order flow agree (or at a 4H zone, fading the range edge).
  2. ENTRY on a CLOSED 5-min candle (never a forming one):
       A. VWAP pullback   — price on the trend side of a sloping VWAP pulls
                            back to VWAP / 20-EMA; a rejection candle closes
                            back in the trend direction.
       B. ORB retest      — a 15-min close beyond the 30-min opening range,
                            then a retest of that edge that holds.
       C. 4H zone reaction — price taps a live 4H demand (supply) zone and a
                            5-min candle rejects it.
  3. FILTERS: order flow must not lean against the trade; ≥ 1.5R of room
     before the next major 4H level / zone / OI wall; VWAP crossed ≤ 4 times
     (no chop); entries 09:30–14:30 only; none around a high-impact India
     event; India VIX below the limit; no chasing a candle that ran away.
  4. RISK: the stop sits where the trade is proven wrong (beyond the
     pullback low / retest / zone). One lot, and only if one lot's premium
     risk + costs fits the risk-per-trade budget and its cost fits the
     capital — otherwise skip and say why. Target = first level ≥ 1.5R ahead
     (capped at 3R; a measured 2R if no level). At +1R the stop moves to
     breakeven; at +1.5R it locks +0.5R. Everything is closed by 15:15.
  5. DAY LIMITS: one trade at a time, max trades per day (default 2), stop for
     the day after 2 losses or once the daily loss limit is hit.
"""

from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta

import pandas as pd

from modules import indicators, levels as lv, options as opt

STRATEGY = "trend-pullback v1"
INDEX_CFG = {
    "NIFTY": {"label": "NIFTY 50", "step": 50, "min_dte": 1, "nse": "NIFTY"},
    "BANKNIFTY": {"label": "BANK NIFTY", "step": 100, "min_dte": 2, "nse": "BANKNIFTY"},
}

DEFAULTS = {
    "capital": 20000.0,
    "risk_per_trade_pct": 5.0,       # max loss on one trade, % of current equity
    "daily_loss_limit_pct": 10.0,    # stop for the day at this loss
    "max_trades_per_day": 2,
    "max_capital_per_trade_pct": 80.0,
    "instruments": ["NIFTY", "BANKNIFTY"],
    "min_rr": 1.5,
    "lot_NIFTY": int(os.environ.get("NIFTY_LOT") or 65),       # NSE lot sizes since 30 Dec 2025
    "lot_BANKNIFTY": int(os.environ.get("BANKNIFTY_LOT") or 30),
    "entry_start": "09:30",
    "entry_end": "14:30",
    "square_off": "15:15",
    "vix_max": 24.0,
    "start_date": None,              # journal counts trades from this day (YYYY-MM-DD)
    "strategies": None,              # ids to run (None = all, see strategies.REGISTRY)
    "primary_strategy": "trend_pullback",  # "your strategy" (its alerts go to Telegram only with PAPER_TELEGRAM=1)
}

# ── Costs (approximate, per Zerodha-style discount broker) ────────────────────
BROKERAGE = 20.0
STT_SELL = 0.0015
TXN = 0.0003503
SEBI = 10 / 1e7
STAMP_BUY = 0.00003
GST = 0.18
SLIP = 0.003
STOP_SLIP = 0.01


def _fits(t: dict) -> bool:
    return (t.get("account_fit") or {"ok": True}).get("ok", True)


def EDGE_RULES(s: dict) -> dict:
    """Money rules for the 1-lot record: any lot, any premium (still liquid strikes only)."""
    return dict(s, risk_per_trade_pct=25.0, max_capital_per_trade_pct=100.0)


def charges(buy_value: float, sell_value: float) -> float:
    """Round-trip cost of one option buy + sell (₹)."""
    brokerage = 2 * BROKERAGE
    txn = (buy_value + sell_value) * TXN
    sebi = (buy_value + sell_value) * SEBI
    gst = GST * (brokerage + txn + sebi)
    return round(brokerage + txn + sebi + gst + sell_value * STT_SELL + buy_value * STAMP_BUY, 2)


def _r(x, nd=2):
    return lv._r(x, nd)


def _hm(s: str) -> tuple[int, int]:
    h, m = (int(x) for x in str(s).split(":")[:2])
    return h, m


def _at(now: datetime, hhmm: str) -> datetime:
    h, m = _hm(hhmm)
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def settings_from(raw: dict | None) -> dict:
    """Validated settings: website values clamped to sane ranges, defaults for the rest."""
    s = dict(DEFAULTS)
    for k, v in (raw or {}).items():
        if k in s and v is not None and v != "":
            s[k] = v
    def num(k, lo, hi):
        try:
            s[k] = min(max(float(s[k]), lo), hi)
        except (TypeError, ValueError):
            s[k] = DEFAULTS[k]
    num("capital", 1000, 1e8)
    num("risk_per_trade_pct", 0.25, 25)
    num("daily_loss_limit_pct", 0.5, 50)
    num("max_capital_per_trade_pct", 10, 100)
    num("min_rr", 1.0, 4)
    num("vix_max", 10, 80)
    for k in ("max_trades_per_day", "lot_NIFTY", "lot_BANKNIFTY"):
        try:
            s[k] = int(s[k])
        except (TypeError, ValueError):
            s[k] = DEFAULTS[k]
    s["max_trades_per_day"] = min(max(s["max_trades_per_day"], 1), 5)
    ins = s.get("instruments") or []
    s["instruments"] = [k for k in INDEX_CFG if k in ins] or list(INDEX_CFG)
    from modules import strategies
    ids = s.get("strategies") or strategies.ALL
    # The website saves the strategies the user could see ("strategies_known"): one added
    # to the code later (not in that list) runs until the user switches it off.
    known = (raw or {}).get("strategies_known")
    if s.get("strategies") and isinstance(known, list) and known:
        ids = list(ids) + [i for i in strategies.ALL if i not in known]
    s["strategies"] = [i for i in strategies.ALL if i in ids] or strategies.ALL
    # The primary strategy (Telegram alerts with PAPER_TELEGRAM=1) must be one that runs.
    if s.get("primary_strategy") not in s["strategies"]:
        s["primary_strategy"] = "trend_pullback" if "trend_pullback" in s["strategies"] else s["strategies"][0]
    return s


# ── Intraday context from 5-min bars ──────────────────────────────────────────

def intraday_ctx(bars5: pd.DataFrame, now: datetime) -> dict | None:
    """
    Today's CLOSED 5-min bars + VWAP, 20-EMA, ATR, opening range, 15-min
    structure and VWAP chop count. `bars5` must carry the "W" weight column
    (levels.add_weights) and may include earlier sessions (for EMA / ATR
    warm-up and the previous day's levels).
    """
    if bars5 is None or not len(bars5):
        return None
    closed = bars5[bars5.index + pd.Timedelta(minutes=5) <= now]
    sess = lv.sessions(closed)
    today = now.date()
    day = sess.get(today)
    if day is None or len(day) < 3:
        return None
    prior = [d for d in sorted(sess) if d < today]
    prev = sess[prior[-1]] if prior else None
    first = sess[prior[-6]].index[0] if len(prior) >= 6 else closed.index[0]
    hist = closed[(closed.index >= first) & (closed.index <= day.index[-1])]
    ema = indicators.ema(hist["Close"], 20).reindex(day.index)
    atr = indicators.atr(hist, 14).reindex(day.index)
    vwap = lv.vwap_series(day)
    a = float(atr.iloc[-1]) if not math.isnan(atr.iloc[-1]) else float((day["High"] - day["Low"]).mean())
    tol = max(0.15 * a, float(day["Close"].iloc[-1]) * 0.0003)
    b15 = lv.resample(day, 15)
    b15 = b15[b15.index + pd.Timedelta(minutes=15) <= now]
    ctx = {
        "day": day, "vwap": vwap, "ema": ema, "atr": a, "tol": tol,
        "or30": lv.opening_range(day, 30), "b15": b15,
        "st15": lv.structure(b15, k=1) if len(b15) >= 4 else {"trend": 0, "label": "too early"},
        "crosses": lv.vwap_behaviour(day, vwap, tol)["crosses"] or 0,
        "hi": float(day["High"].max()), "lo": float(day["Low"].min()),
        "last_t": day.index[-1], "close": float(day["Close"].iloc[-1]),
        "prev": ({"high": float(prev["High"].max()), "low": float(prev["Low"].min()),
                  "close": float(prev["Close"].iloc[-1])} if prev is not None else None),
        # daily ATR stand-in from the prior sessions in view (live / lab pass the real 14-day one)
        "atr_d": _sessions_atr([sess[d] for d in prior[-5:]]),
    }
    from modules import strategies
    return strategies.enrich(ctx, hist, now)


def _sessions_atr(days: list[pd.DataFrame]) -> float | None:
    """Average true range of a few sessions built from their intraday candles."""
    out, pc = [], None
    for d in days:
        h, l_, c = float(d["High"].max()), float(d["Low"].min()), float(d["Close"].iloc[-1])
        out.append(max(h - l_, abs(h - pc), abs(l_ - pc)) if pc is not None else h - l_)
        pc = c
    return float(sum(out) / len(out)) if out else None


# ── Setups ────────────────────────────────────────────────────────────────────

def _permission(side: str, s4: dict | None, s1: dict | None, flow: float | None, setup: str = "") -> tuple[bool, str]:
    """Is this direction allowed by the higher timeframes and order flow?"""
    want = "up" if side == "bull" else "down"
    sgn = 1 if side == "bull" else -1
    d4 = ((s4 or {}).get("trend") or {}).get("direction")
    d1 = ((s1 or {}).get("trend") or {}).get("direction")
    f = (flow or 0) * sgn
    if f <= -0.25:
        return False, f"order flow leans {'bearish' if side == 'bull' else 'bullish'} ({flow:+.2f})"
    if d4 == want:
        return True, f"with the 4H {'up' if want == 'up' else 'down'}trend"
    if d4 is None:
        return False, "no 4H read yet"
    if d4 == "range":
        if setup == "4H zone reaction":
            return True, "fading the edge of a 4H range at a zone"
        if d1 == want and f >= 0.25:
            return True, "4H is ranging, but the 1H trend and order flow agree"
        return False, "4H is ranging and the 1H trend / order flow don't confirm"
    return False, f"against the 4H {d4}trend"


def find_signals(ctx: dict, s4: dict | None, s1: dict | None, now: datetime, settings: dict) -> list[dict]:
    """Setups that fired on the LAST closed 5-min candle (both directions)."""
    day, vw, ema = ctx["day"], ctx["vwap"], ctx["ema"]
    n = len(day)
    o, h, l, c = (day[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))
    b = n - 1
    t = day.index[b]
    a, tol = ctx["atr"], ctx["tol"]
    buf = max(0.1 * a, c[b] * 0.0002)
    rng = h[b] - l[b] or 1e-9
    out = []
    mins = t.hour * 60 + t.minute + 5  # candle CLOSE time
    # A. VWAP pullback (from 09:45)
    if mins >= 9 * 60 + 45 and n >= 8:
        for side in ("bull", "bear"):
            up = side == "bull"
            sgn = 1 if up else -1
            on_side = [(c[i] - vw.iloc[i]) * sgn > 0 for i in range(max(0, b - 11), b + 1)]
            slope_ok = (vw.iloc[b] - vw.iloc[max(0, b - 6)]) * sgn > 0
            touch_ref = max(vw.iloc[b], ema.iloc[b]) if up else min(vw.iloc[b], ema.iloc[b])
            pull = (min(l[b - 2:b + 1]) <= touch_ref + tol) if up else (max(h[b - 2:b + 1]) >= touch_ref - tol)
            rej = ((c[b] > o[b] and c[b] >= l[b] + 0.6 * rng) if up else (c[b] < o[b] and c[b] <= h[b] - 0.6 * rng))
            beyond = (c[b] - vw.iloc[b]) * sgn > 0 and (c[b] - ema.iloc[b]) * sgn > 0
            if sum(on_side) >= 0.6 * len(on_side) and slope_ok and pull and rej and beyond \
                    and ctx["st15"]["trend"] * sgn >= 0:
                ext = min(l[b - 2:b + 1]) if up else max(h[b - 2:b + 1])
                stop = (min(ext, vw.iloc[b]) - buf) if up else (max(ext, vw.iloc[b]) + buf)
                out.append({"side": side, "setup": "VWAP pullback", "bar_t": t, "entry_spot": _r(c[b]),
                            "stop_spot": _r(stop), "thesis": "vwap",
                            "why": [f"price held {'above' if up else 'below'} a {'rising' if up else 'falling'} VWAP "
                                    f"({vw.iloc[b]:,.0f}) for most of the last hour",
                                    f"pulled back to VWAP / 20-EMA and a {'bullish' if up else 'bearish'} candle "
                                    f"closed {'up' if up else 'down'} off it at {t + pd.Timedelta(minutes=5):%H:%M}",
                                    f"15-min structure: {ctx['st15']['label']}"]})
    # B. Opening-range breakout → retest (from 09:45)
    orr = ctx["or30"]
    if orr.get("complete") and mins >= 9 * 60 + 50 and orr["high"] and orr["low"]:
        b15 = ctx["b15"]
        for side in ("bull", "bear"):
            up = side == "bull"
            edge = orr["high"] if up else orr["low"]
            brk = b15[(b15["Close"] > edge) if up else (b15["Close"] < edge)]
            brk = brk[brk.index >= day.index[0] + pd.Timedelta(minutes=30)]
            if not len(brk):
                continue
            t0 = brk.index[0] + pd.Timedelta(minutes=15)
            after = day[(day.index >= t0) & (day.index < t)]
            failed = bool(((after["Close"] < edge - tol) if up else (after["Close"] > edge + tol)).any())
            retest = (l[b] <= edge + tol and c[b] > edge and c[b] > o[b]) if up else \
                     (h[b] >= edge - tol and c[b] < edge and c[b] < o[b])
            first = not bool(((after["Low"] <= edge + tol) if up else (after["High"] >= edge - tol)).any())
            on_vwap = (c[b] > vw.iloc[b]) if up else (c[b] < vw.iloc[b])
            if t >= t0 and not failed and retest and first and on_vwap:
                stop = (min(l[b], edge) - buf) if up else (max(h[b], edge) + buf)
                out.append({"side": side, "setup": "ORB retest", "bar_t": t, "entry_spot": _r(c[b]),
                            "stop_spot": _r(stop), "thesis": "vwap",
                            "why": [f"15-min close {'above' if up else 'below'} the 30-min opening range "
                                    f"{'high' if up else 'low'} {edge:,.0f} at {t0:%H:%M}",
                                    f"first retest of {edge:,.0f} held and closed back {'above' if up else 'below'} it",
                                    f"price {'above' if up else 'below'} VWAP"]})
    # C. 4H zone reaction (from 09:30)
    for z in (s4 or {}).get("zones") or []:
        if mins < 9 * 60 + 35 or z.get("strength") == "weak":
            continue
        up = z["type"] == "demand"
        side = "bull" if up else "bear"
        tapped = (min(l[max(0, b - 1):b + 1]) <= z["high"]) if up else (max(h[max(0, b - 1):b + 1]) >= z["low"])
        held = (c[b] > z["high"] and c[b] > o[b] and (min(o[b], c[b]) - l[b]) >= 0.4 * abs(c[b] - o[b])) if up else \
               (c[b] < z["low"] and c[b] < o[b] and (h[b] - max(o[b], c[b])) >= 0.4 * abs(c[b] - o[b]))
        alive = (min(c[max(0, b - 3):b + 1]) > z["distal"]) if up else (max(c[max(0, b - 3):b + 1]) < z["distal"])
        if tapped and held and alive:
            ext = min(l[max(0, b - 1):b + 1]) if up else max(h[max(0, b - 1):b + 1])
            stop = (min(ext, z["distal"]) - buf) if up else (max(ext, z["distal"]) + buf)
            out.append({"side": side, "setup": "4H zone reaction", "bar_t": t, "entry_spot": _r(c[b]),
                        "stop_spot": _r(stop), "thesis": "zone", "zone": z,
                        "why": [f"price tapped the {z['freshness']} 4H {z['type']} zone {z['low']:,.0f}–{z['high']:,.0f} "
                                f"({z['pattern']}, {z['strength']})",
                                f"a 5-min candle rejected it and closed back {'above' if up else 'below'} the zone"]})
    return out


# ── Targets / room ────────────────────────────────────────────────────────────

def obstacles(key: str, side: str, ctx: dict, s4: dict | None, s1: dict | None, ch: dict | None) -> list[tuple[str, float, bool]]:
    """(name, price, major) levels that can stop a move in `side`'s direction."""
    up = side == "bull"
    out: list[tuple[str, float, bool]] = []
    for lvl in (s4 or {}).get("levels") or []:
        out.append((f"4H {'resistance' if lvl['role'] == 'resistance' else 'support'}", lvl["price"],
                    bool(lvl.get("major")) and lvl["kind"] == "swing"))
    for z in (s4 or {}).get("zones") or []:
        if (up and z["type"] == "supply") or (not up and z["type"] == "demand"):
            out.append((f"4H {z['type']} zone", z["low"] if up else z["high"], True))
    tl = (s4 or {}).get("trendlines") or {}
    line = tl.get("resistance" if up else "support")
    if line:
        out.append((f"4H {'falling' if up else 'rising'} trendline", line["now"], True))
    for lvl in (s1 or {}).get("levels") or []:
        out.append(("1H swing level", lvl["price"], False))
    out.append(("day high" if up else "day low", ctx["hi"] if up else ctx["lo"], False))
    p = ctx.get("prev") or {}
    if p:
        broken = (ctx["hi"] > p["high"]) if up else (ctx["lo"] < p["low"])
        out.append(("previous day high" if up else "previous day low", p["high"] if up else p["low"], not broken))
    if ch:
        w = ch.get("call_wall") if up else ch.get("put_wall")
        if w:
            out.append((f"{'call' if up else 'put'}-OI wall", w["strike"], True))
    return [(n, float(v), m) for n, v, m in out if v]


def pick_target(side: str, entry: float, risk: float, obs: list[tuple[str, float, bool]],
                min_rr: float) -> tuple[float | None, str, float | None]:
    sgn = 1 if side == "bull" else -1
    ahead = sorted([x for x in obs if sgn * (x[1] - entry) > 0.25 * risk], key=lambda x: sgn * (x[1] - entry))
    block = next((x for x in ahead if x[2] and sgn * (x[1] - entry) < min_rr * risk), None)
    if block:
        return None, (f"no room — {block[0]} {block[1]:,.0f} is only {sgn * (block[1] - entry) / risk:.1f}R away "
                      f"(need {min_rr}R)"), None
    for name, price, _ in ahead:
        dist = sgn * (price - entry)
        if dist >= min_rr * risk:
            tgt = price - sgn * 0.1 * risk  # sell just before the level, not at it
            rr = sgn * (tgt - entry) / risk
            if rr > 3:
                return _r(entry + sgn * 3 * risk), "3R (level further away — capped)", 3.0
            return _r(tgt), f"just before the {name} {price:,.0f}", round(rr, 2)
    return _r(entry + sgn * 2 * risk), "measured 2R (no level ahead)", 2.0


# ── Option choice ─────────────────────────────────────────────────────────────

def _leg(chain: dict, strike: float, kind: str) -> dict:
    row = next((r for r in chain.get("rows") or [] if r.get("strike") == strike), None)
    return (row or {}).get(kind) or {}


def _buy_px(leg: dict) -> tuple[float | None, str]:
    ltp, bid, ask = leg.get("ltp"), leg.get("bid"), leg.get("ask")
    if bid and ask and ask >= bid and (ask - bid) / ((ask + bid) / 2) <= 0.03:
        return round(ask, 2), "ask"
    if ltp:
        return round(ltp * (1 + SLIP), 2), "ltp+0.3%"
    return None, "no price"


def _sell_px(leg: dict) -> tuple[float | None, str]:
    ltp, bid, ask = leg.get("ltp"), leg.get("bid"), leg.get("ask")
    if bid and ask and ask >= bid and (ask - bid) / ((ask + bid) / 2) <= 0.03:
        return round(bid, 2), "bid"
    if ltp:
        return round(ltp * (1 - SLIP), 2), "ltp-0.3%"
    return None, "no price"


def _model(spot: float, strike: float, expiry: date, now: datetime, iv: float, kind: str) -> float:
    return opt.bs(spot, strike, opt.years_to_expiry(expiry, now), iv, kind)["price"]


def choose_option(key: str, side: str, chain: dict | None, spot: float, stop: float, target: float,
                  now: datetime, settings: dict, equity: float, vix: float | None,
                  ceiling: float | None = None) -> tuple[dict | None, str, list]:
    """
    1-ITM → ATM → 1-OTM: the first strike whose one lot fits both the risk
    budget and the capital. If none fits the per-trade budget, the minimum
    ticket: the liquid, affordable strike that risks the fewest rupees, as
    long as that stays within `ceiling` (today's remaining daily-loss room) —
    flagged min_lot. Same rule as the reports (options.size_position).
    """
    if not chain or not chain.get("rows") or not chain.get("expiry"):
        return None, "option chain unavailable — can't price the trade", []
    kind = "CE" if side == "bull" else "PE"
    cfg = INDEX_CFG[key]
    step = opt.strike_step(chain["rows"], cfg["step"])
    atm = round(spot / step) * step
    itm = -1 if kind == "CE" else 1
    lot = int(settings[f"lot_{key}"])
    risk_budget = equity * settings["risk_per_trade_pct"] / 100
    cap_budget = equity * settings["max_capital_per_trade_pct"] / 100
    atm_iv = ((chain.get("summary") or {}).get("atm_iv")) or vix or 15.0
    tried = []
    for label, k in (("1 ITM", atm + itm * step), ("ATM", atm), ("1 OTM", atm - itm * step)):
        leg = _leg(chain, k, kind)
        px, src = _buy_px(leg)
        if not px:
            tried.append({"label": label, "strike": k, "ok": False, "why": "no quote"})
            continue
        iv = leg.get("iv") or atm_iv
        m_now = _model(spot, k, chain["expiry"], now, iv, kind)
        p_stop = max(px + _model(stop, k, chain["expiry"], now, iv, kind) - m_now, 0.05)
        p_tgt = px + _model(target, k, chain["expiry"], now, iv, kind) - m_now
        cost = px * lot
        risk_rs = (px - p_stop) * lot + charges(cost, p_stop * lot)
        c = {"label": label, "strike": k, "kind": kind, "premium": px, "src": src, "iv": _r(iv, 1),
             "delta": _r(opt.bs(spot, k, opt.years_to_expiry(chain["expiry"], now), iv, kind)["delta"], 2),
             "p_stop": _r(p_stop), "p_target": _r(p_tgt), "cost": _r(cost, 0), "risk_rs": _r(risk_rs, 0),
             "oi": leg.get("oi"), "volume": leg.get("volume")}
        if cost > cap_budget:
            c.update(ok=False, why=f"1 lot costs ₹{cost:,.0f} > {settings['max_capital_per_trade_pct']:.0f}% of "
                                   f"equity (₹{cap_budget:,.0f})")
        elif not leg.get("volume") and not leg.get("oi"):
            c.update(ok=False, why="illiquid strike")
        elif risk_rs > risk_budget:
            c.update(ok=False, over_risk=True,
                     why=f"1 lot risks ₹{risk_rs:,.0f} > the ₹{risk_budget:,.0f} per-trade limit")
        else:
            c.update(ok=True, why="fits risk and capital")
        tried.append(c)
        if c["ok"]:
            return {**c, "expiry": chain["expiry"], "lot": lot, "qty": lot,
                    "name": f"{cfg['nse']} {chain['expiry']:%d %b} {k:,.0f} {kind}"}, "", tried
    small = sorted((t for t in tried if t.get("over_risk") and abs(t.get("delta") or 0) >= opt.MIN_DELTA),
                   key=lambda t: t["risk_rs"])
    if ceiling and small and small[0]["risk_rs"] <= ceiling:
        c = small[0]
        c.update(ok=True, min_lot=True,
                 why=(f"1 lot is the smallest trade: risks ₹{c['risk_rs']:,.0f} "
                      f"({c['risk_rs'] / equity * 100:.1f}% of equity) — above the ₹{risk_budget:,.0f} per-trade "
                      f"target, inside today's ₹{ceiling:,.0f} loss room"))
        return {**c, "expiry": chain["expiry"], "lot": lot, "qty": lot,
                "name": f"{cfg['nse']} {chain['expiry']:%d %b} {c['strike']:,.0f} {kind}"}, "", tried
    why = next((t["why"] for t in tried if t.get("label") == "ATM"), None) or (tried[0]["why"] if tried else "no strikes")
    if small and ceiling is not None:
        why += f"; even the smallest (₹{small[0]['risk_rs']:,.0f}) is over today's ₹{max(ceiling, 0):,.0f} loss room"
    return None, why, tried


# ── Telegram alerts (short; trade details only — no capital / equity) ──────────

def _p(x) -> str:
    return "n/a" if x is None else (f"₹{x:,.0f}" if x >= 20 else f"₹{x:,.1f}")


def tg_entry(name: str, qty: int, lot: int, prem: float, p_stop: float, p_tgt: float, key: str,
             spot: float, stop_spot: float, tgt_spot: float, setup: str) -> str:
    idx = "NIFTY" if key == "NIFTY" else "BANKNIFTY"
    lots = max(int(round(qty / lot)), 1) if lot else 1
    rows = [("", "Option", idx), ("Buy", _p(prem), f"{spot:,.0f}"), ("Stop", _p(p_stop), f"{stop_spot:,.0f}"),
            ("Target", _p(p_tgt), f"{tgt_spot:,.0f}")]
    w = [max(len(r[i]) for r in rows) for i in range(3)]
    table = "\n".join(f"{r[0]:<{w[0]}}  {r[1]:>{w[1]}}  {r[2]:>{w[2]}}".rstrip() for r in rows)
    return (f"📝 <b>Paper BUY · {name}</b>\n{lots} lot ({qty} qty) · {setup}\n<pre>{table}</pre>")


def tg_exit(name: str, result: str | None, px: float | None, reason: str, pnl: float, day: float) -> str:
    emoji = "✅" if result == "win" else "🛑" if result == "loss" else "➖"
    sold = f"Sold {_p(px)} · " if px is not None else ""
    return (f"{emoji} <b>Paper EXIT · {name}</b>\n{sold}{reason}\n"
            f"P&amp;L <b>{'+' if pnl >= 0 else '−'}₹{abs(pnl):,.0f}</b> · today {'+' if day >= 0 else '−'}₹{abs(day):,.0f}")


# ── The desk ──────────────────────────────────────────────────────────────────

def _pnl(trade: dict, exit_px: float) -> dict:
    qty = trade["option"]["qty"]
    buy = trade["entry"]["premium"] * qty
    sell = exit_px * qty
    ch = charges(buy, sell)
    gross = sell - buy
    risk = trade["risk"]["rupees"] or 1
    return {"gross": _r(gross), "charges": _r(ch), "net": _r(gross - ch), "r": _r((gross - ch) / risk, 2)}


class Desk:
    """
    One trading day's state machine. `state` is plain JSON-able data so it
    can be saved to the website / disk between runner cycles and legs.
    """

    def __init__(self, settings: dict, history: list[dict] | None = None, state: dict | None = None,
                 strategy=None, edge: bool = False):
        from modules import strategies
        self.strat = strategy or strategies.REGISTRY["trend_pullback"]
        self.s = settings_from(settings)
        # edge=True: take EVERY signal with 1 lot (measures the strategy itself) and tag
        # whether the user's account rules would have allowed it (account_fit).
        self.edge = edge
        # A reloaded snapshot carries display-only fields; keep just the state.
        self.st = {k: v for k, v in (state or {}).items() if k not in ("settings", "meta", "stats", "stats_all", "equity")}
        # History = closed trades of OTHER days' books, once each. The afternoon leg is handed the
        # website's closed trades (which include this morning's) AND today's state holding the same
        # trades — without this, every morning trade counted twice in the stats from 12:31 on.
        in_state = {t["id"] for t in self.st.get("trades") or []}
        seen: dict = {}
        for t in history or []:
            if (t.get("status") == "closed" and t.get("strategy", "trend_pullback") == self.strat.id
                    and t["id"] not in in_state):
                seen[t["id"]] = t
        self.history = list(seen.values())

    # ---- day / equity ----
    def ensure_day(self, now: datetime):
        today = now.date().isoformat()
        if self.st.get("date") != today:
            # Yesterday's closed trades join the history before resetting.
            for t in self.st.get("trades") or []:
                if t.get("status") == "closed" and not any(h["id"] == t["id"] for h in self.history):
                    self.history.append(t)
            self.st = {"date": today, "strategy": self.strat.id, "trades": [], "skips": [], "log": [],
                       "last_bar": {}, "mem": {}, "day": {"status": "waiting", "realised": 0.0, "realised_fit": 0.0,
                                                          "losses": 0, "reason": None},
                       "equity_start": self.equity_before(today)}
        self.st.setdefault("mem", {})

    def equity_before(self, day_iso: str) -> float:
        start = self.s.get("start_date")
        pnl = sum(t["pnl"]["net"] for t in self.history
                  if t.get("date") < day_iso and (not start or t.get("date") >= start) and _fits(t))
        return round(self.s["capital"] + pnl, 2)

    @property
    def equity(self) -> float:
        """Your account: capital + P&L of the trades your rules allow (all trades when edge=False)."""
        return round(self.st["equity_start"] + self.st["day"].get("realised_fit", self.st["day"]["realised"]), 2)

    def loss_room(self) -> float:
        """Rupees the account can still lose today before the daily loss limit stops it."""
        limit = self.st["equity_start"] * self.s["daily_loss_limit_pct"] / 100
        lost = -min(self.st["day"].get("realised_fit", self.st["day"]["realised"]), 0)
        return round(max(limit - lost, 0), 2)

    def open_trade(self) -> dict | None:
        return next((t for t in self.st["trades"] if t["status"] == "open"), None)

    def _log(self, now: datetime, text: str, kind: str = "info"):
        self.st["log"].append({"t": now, "kind": kind, "text": text})
        self.st["log"] = self.st["log"][-60:]

    def _skip(self, now, key, sig, reason):
        import re as _re
        tally = self.__dict__.setdefault("skip_tally", {})
        k = _re.sub(r"[\d,.]+", "N", reason)
        tally[k] = tally.get(k, 0) + 1
        rec = {"t": now, "key": key, "setup": sig.get("setup"), "side": sig.get("side"), "reason": reason}
        if not any(s["key"] == key and s["setup"] == rec["setup"] and s["side"] == rec["side"]
                   and s["reason"] == reason and (now - s["t"]).total_seconds() < 1800 for s in self.st["skips"]):
            self.st["skips"].append(rec)
            self.st["skips"] = self.st["skips"][-30:]

    def can_enter(self, now: datetime, vix: float | None, blackout: str | None) -> str | None:
        """None if a new entry is allowed now, else the reason it isn't."""
        d = self.st["day"]
        if d["status"] == "stopped":
            return d["reason"]
        if self.open_trade():
            return "a trade is already open"
        if len(self.st["trades"]) >= self.s["max_trades_per_day"]:
            return f"max {self.s['max_trades_per_day']} trades for the day reached"
        if now < _at(now, self.s["entry_start"]):
            return f"entries start at {self.s['entry_start']}"
        if now >= _at(now, self.s["entry_end"]):
            return f"no new entries after {self.s['entry_end']}"
        if vix is not None and vix >= self.s["vix_max"]:
            return f"India VIX {vix:.1f} ≥ {self.s['vix_max']:.0f} — premiums too expensive, swings too wide"
        if blackout:
            return blackout
        return None

    # ---- one cycle ----
    def step(self, now: datetime, markets: dict, blackout: str | None = None, vix: float | None = None) -> list[str]:
        """
        markets[key] = {bars5, path (bars since last check, any interval), spot,
                        s4, s1, flow (score), chain_flow, chain (trade expiry)}.
        Returns notification lines (entries / exits) for Telegram.
        """
        self.ensure_day(now)
        notes: list[str] = []
        tr = self.open_trade()
        if tr:
            m = markets.get(tr["key"]) or {}
            msg = self._manage(tr, now, m)
            if msg:
                notes.append(msg)
        if self.st["day"]["status"] in ("waiting",) and now >= _at(now, self.s["entry_start"]):
            self.st["day"]["status"] = "active"
        reason = self.can_enter(now, vix, blackout)
        self.st["entry_block"] = reason
        if self.strat.style == "sell":
            notes += self._straddle(now, markets, reason)
            self._day_status(now)
            return notes
        for key in self.s["instruments"]:
            m = markets.get(key)
            if not m or m.get("bars5") is None:
                continue
            if "ctx" not in m:
                m["ctx"] = intraday_ctx(m["bars5"], now)
            ctx = m["ctx"]
            if not ctx:
                continue
            last = self.st["last_bar"].get(key)
            if last is not None and pd.Timestamp(last) >= ctx["last_t"]:
                continue  # this candle was already evaluated
            self.st["last_bar"][key] = ctx["last_t"]
            if reason or self.open_trade():
                continue
            mem = self.st["mem"].setdefault(key, {})
            for sig in self.strat.signals(key, ctx, m, now, mem):
                msg = self._try_open(now, key, sig, m, ctx, vix)
                if msg:
                    notes.append(msg)
                    break
            if self.open_trade():
                break
        self._day_status(now)
        return notes

    def _try_open(self, now, key, sig, m, ctx, vix) -> str | None:
        filt = self.strat.uses_desk_filters
        why_dir = "textbook rules (no extra filters)"
        if filt:
            ok, why_dir = _permission(sig["side"], m.get("s4"), m.get("s1"), m.get("flow"), sig["setup"])
            if not ok:
                self._skip(now, key, sig, why_dir)
                return None
            if ctx["crosses"] > 4 and sig["setup"] != "4H zone reaction":
                self._skip(now, key, sig, f"choppy session — VWAP crossed {ctx['crosses']} times")
                return None
        up = sig["side"] == "bull"
        sgn = 1 if up else -1
        spot = m.get("spot") or sig["entry_spot"]
        risk_sig = abs(sig["entry_spot"] - sig["stop_spot"])
        if risk_sig <= 0:
            return None
        if sgn * (spot - sig["entry_spot"]) > 0.5 * risk_sig:
            self._skip(now, key, sig, f"price ran {abs(spot - sig['entry_spot']):,.0f} pts past the signal — no chasing")
            return None
        if sgn * (spot - sig["stop_spot"]) <= 0:
            self._skip(now, key, sig, "price is already through the stop level")
            return None
        risk = abs(spot - sig["stop_spot"])
        if filt:
            obs = obstacles(key, sig["side"], ctx, m.get("s4"), m.get("s1"), m.get("chain_flow"))
            target, tnote, rr = pick_target(sig["side"], spot, risk, obs, self.s["min_rr"])
            if target is None:
                self._skip(now, key, sig, tnote)
                return None
        elif sig.get("target_spot") and sgn * (sig["target_spot"] - spot) > 0:
            target, tnote = sig["target_spot"], "strategy target"
            rr = round(abs(target - spot) / risk, 2)
        else:
            rr = self.strat.target_rr
            target, tnote = _r(spot + sgn * rr * risk), f"measured {rr:g}R"
        choice, why, tried = choose_option(key, sig["side"], m.get("chain"), spot, sig["stop_spot"], target,
                                           now, self.s, self.equity, vix, ceiling=self.loss_room())
        fit = {"ok": True, "why": (choice or {}).get("why") if (choice or {}).get("min_lot")
               else "fits your capital and risk limits", "min_lot": bool((choice or {}).get("min_lot"))}
        if not choice:
            if not self.edge or "chain unavailable" in why:
                self._skip(now, key, sig, why)
                return None
            fit = {"ok": False, "why": why}
            self._skip(now, key, sig, f"(taken for the 1-lot record) {why}")
            choice, why2, tried2 = choose_option(key, sig["side"], m.get("chain"), spot, sig["stop_spot"], target,
                                                 now, EDGE_RULES(self.s), 1e7, vix)
            if not choice:
                self._skip(now, key, sig, why2)
                return None
            tried = tried + [dict(t, label=t["label"] + " (1-lot record)") for t in tried2 if t.get("ok")]
        qty = choice["qty"]
        n = len(self.st["trades"]) + 1
        trade = {
            "id": f"{now:%Y%m%d}-{self.strat.id}-{key}-{n}", "date": now.date().isoformat(), "key": key,
            "side": sig["side"], "strategy": self.strat.id, "strategy_name": self.strat.name,
            "setup": sig["setup"], "thesis": sig.get("thesis"),
            "why": sig["why"] + [why_dir, f"order flow {(m.get('flow') or 0):+.2f}"],
            "trend_4h": ((m.get("s4") or {}).get("trend") or {}).get("label"),
            "option": {k: choice[k] for k in ("name", "strike", "kind", "expiry", "lot", "qty", "label", "iv", "delta")},
            "entry": {"t": now, "spot": _r(spot), "premium": choice["premium"], "src": choice["src"],
                      "signal_t": sig["bar_t"] + pd.Timedelta(minutes=5)},
            "stop": {"spot": sig["stop_spot"], "premium": choice["p_stop"], "initial_spot": sig["stop_spot"],
                     "hard_premium": _r(max(choice["p_stop"] - 0.25 * (choice["premium"] - choice["p_stop"]), 0.05))},
            "target": {"spot": target, "premium": choice["p_target"], "note": tnote},
            "risk": {"spot_pts": _r(risk), "premium_pts": _r(choice["premium"] - choice["p_stop"]),
                     "rupees": choice["risk_rs"], "budget": _r(self.equity * self.s["risk_per_trade_pct"] / 100, 0)},
            "rr": rr, "trail": "initial", "status": "open", "account_fit": fit,
            "mark": {"t": now, "spot": _r(spot), "premium": choice["premium"], "src": choice["src"], "pnl": 0.0},
            "mfe_spot": _r(spot), "mae_spot": _r(spot), "mfe_pnl": 0.0, "mae_pnl": 0.0,
            "strikes_tried": tried, "zone": sig.get("zone"), "exit": None, "pnl": None,
            "events": [{"t": now, "text": f"BUY {qty} × {choice['name']} @ ₹{choice['premium']:,.2f} ({choice['src']})"}],
        }
        self.st["trades"].append(trade)
        self.st["day"]["status"] = "in trade"
        self._log(now, f"ENTRY {trade['option']['name']} — {sig['setup']}", "entry")
        if not fit["ok"]:
            return None  # recorded for the strategy's 1-lot record only; no alert
        return tg_entry(choice["name"], qty, choice["lot"], choice["premium"], choice["p_stop"], choice["p_target"],
                        key, spot, sig["stop_spot"], target, sig["setup"])

    def _mark_px(self, tr: dict, m: dict, spot: float, now: datetime) -> tuple[float, str]:
        leg = _leg(m.get("chain") or {}, tr["option"]["strike"], tr["option"]["kind"]) \
            if (m.get("chain") or {}).get("expiry") == tr["option"]["expiry"] else {}
        px, src = _sell_px(leg)
        if px:
            return px, src
        o = tr["option"]
        e = tr["entry"]
        base = _model(e["spot"], o["strike"], o["expiry"], e["t"], o["iv"], o["kind"])
        return _r(max(e["premium"] + _model(spot, o["strike"], o["expiry"], now, o["iv"], o["kind"]) - base, 0.05)), "model"

    def _close(self, tr: dict, now: datetime, spot: float, px: float, src: str, reason: str) -> str:
        tr["exit"] = {"t": now, "spot": _r(spot), "premium": _r(px), "src": src, "reason": reason}
        tr["pnl"] = _pnl(tr, px)
        tr["status"] = "closed"
        tr["result"] = ("win" if tr["pnl"]["net"] > 0.1 * tr["risk"]["rupees"] else
                        "loss" if tr["pnl"]["net"] < -0.1 * tr["risk"]["rupees"] else "scratch")
        tr["grade"] = grade(tr)
        tr["events"].append({"t": now, "text": f"SELL @ ₹{px:,.2f} ({src}) — {reason}"})
        d = self.st["day"]
        d["realised"] = _r(d["realised"] + tr["pnl"]["net"])
        if _fits(tr):
            d["realised_fit"] = _r(d.get("realised_fit", 0) + tr["pnl"]["net"])
        if tr["result"] == "loss":
            d["losses"] += 1
        d["status"] = "active"
        self._log(now, f"EXIT {tr['option']['name']} — {reason}: ₹{tr['pnl']['net']:+,.0f}", "exit")
        if not _fits(tr):
            return None
        return tg_exit(tr["option"]["name"], tr["result"], px, reason, tr["pnl"]["net"], d.get("realised_fit", d["realised"]))

    def _manage(self, tr: dict, now: datetime, m: dict) -> str | None:
        if tr.get("legs"):
            return self._manage_straddle(tr, now, m)
        up = tr["side"] == "bull"
        sgn = 1 if up else -1
        path = m.get("path")
        entry_t = pd.Timestamp(tr["entry"]["t"])
        risk = tr["risk"]["spot_pts"] or 1
        e_spot = tr["entry"]["spot"]
        # Walk each CLOSED candle once, in time order, starting after the entry
        # minute (stop first if one candle hit both). Re-walking old candles
        # after the stop was trailed would fire on dips that came before it.
        # The candle containing the entry is included (conservative: it may hold a few pre-entry seconds).
        checked = pd.Timestamp(tr.get("checked_t") or (entry_t.floor("min") - pd.Timedelta(seconds=1)))
        if path is not None and len(path):
            new = path[path.index > checked]
            if len(new):
                tr["checked_t"] = new.index[-1]
            for t, row in new.iterrows():
                hi, lo = float(row["High"]), float(row["Low"])
                fav, adv = (hi, lo) if up else (lo, hi)
                tr["mfe_spot"] = _r(max(tr["mfe_spot"], fav) if up else min(tr["mfe_spot"], fav))
                tr["mae_spot"] = _r(min(tr["mae_spot"], adv) if up else max(tr["mae_spot"], adv))
                if sgn * (adv - tr["stop"]["spot"]) <= 0:
                    op = float(row["Open"])
                    gapped = sgn * (op - tr["stop"]["spot"]) <= 0  # opened beyond the stop: filled at the open
                    return self._exit_stop(tr, now, m, op if gapped else tr["stop"]["spot"])
                if sgn * (fav - tr["target"]["spot"]) >= 0:
                    px = tr["target"]["premium"]
                    live, src = self._mark_px(tr, m, float(row["Close"]), now)
                    if live > px and src != "model":
                        px = live
                    return self._close(tr, now, tr["target"]["spot"], px, "limit" if px == tr["target"]["premium"] else src,
                                       f"target {tr['target']['spot']:,.0f} hit")
                if self.strat.trail_be:
                    self._trail(tr, now)
        spot = m.get("spot") or (float(path["Close"].iloc[-1]) if path is not None and len(path) else e_spot)
        if sgn * (spot - tr["stop"]["spot"]) <= 0:
            return self._exit_stop(tr, now, m, tr["stop"]["spot"])
        px, src = self._mark_px(tr, m, spot, now)
        pnl = _pnl(tr, px)["net"]
        tr["mark"] = {"t": now, "spot": _r(spot), "premium": px, "src": src, "pnl": pnl}
        tr["mfe_pnl"] = _r(max(tr["mfe_pnl"], pnl))
        tr["mae_pnl"] = _r(min(tr["mae_pnl"], pnl))
        if src != "model" and px <= tr["stop"]["hard_premium"]:
            return self._close(tr, now, spot, px, src, "premium stop — option lost more than planned (IV / time decay)")
        if px >= tr["target"]["premium"] and src != "model":
            return self._close(tr, now, spot, px, src, "option reached its target price")
        ctx = m.get("ctx")
        if ctx and str(ctx["last_t"]) != tr.get("managed_t") and ctx["last_t"] >= pd.Timestamp(tr["entry"]["signal_t"]):
            tr["managed_t"] = str(ctx["last_t"])
            act = self.strat.manage(tr, ctx, now) or {}
            if act.get("exit"):
                return self._close(tr, now, spot, px, src, act["exit"])
            if act.get("stop") is not None:
                new = _r(act["stop"])
                if sgn * (new - tr["stop"]["spot"]) > 0 and sgn * (spot - new) > 0:
                    tr["stop"]["spot"] = new
                    tr["trail"] = "lock" if sgn * (new - tr["entry"]["spot"]) >= 0 else tr["trail"]
                    tr["events"].append({"t": now, "text": f"stop trailed to {new:,.0f}"})
        if now >= _at(now, self.s["square_off"]):
            return self._close(tr, now, spot, px, src, f"time exit — square-off at {self.s['square_off']}")
        return None

    # ---- short straddle (option-selling benchmark) ----
    def _straddle(self, now: datetime, markets: dict, block: str | None) -> list[str]:
        """Sell ATM CE + PE once a day at 9:20 (on NIFTY if enabled)."""
        d = self.st["day"]
        if self.st["trades"] or d["status"] == "stopped":
            return []
        h, mi = self.strat.from_time
        if now < now.replace(hour=h, minute=mi, second=0, microsecond=0):
            return []
        key = "NIFTY" if "NIFTY" in self.s["instruments"] else self.s["instruments"][0]
        m = markets.get(key) or {}
        if now > now.replace(hour=9, minute=45, second=0, microsecond=0):
            self._skip(now, key, {"setup": "9:20 straddle", "side": "neutral"}, "missed the 9:20 entry window (desk started late)")
            return []
        ch = m.get("chain")
        spot = m.get("spot")
        if not ch or not ch.get("rows") or not spot:
            self._skip(now, key, {"setup": "9:20 straddle", "side": "neutral"}, "option chain unavailable at 9:20")
            return []
        step = opt.strike_step(ch["rows"], INDEX_CFG[key]["step"])
        atm = round(spot / step) * step
        lot = int(self.s[f"lot_{key}"])
        legs = []
        for kind in ("CE", "PE"):
            leg = _leg(ch, atm, kind)
            px, src = _sell_px(leg)
            if not px:
                self._skip(now, key, {"setup": "9:20 straddle", "side": "neutral"}, f"no quote for {atm:,.0f} {kind}")
                return []
            legs.append({"kind": kind, "strike": atm, "entry": px, "src": src, "sl": _r(px * (1 + self.strat.SL_PCT)),
                         "iv": leg.get("iv") or ((ch.get("summary") or {}).get("atm_iv")) or 15.0,
                         "status": "open", "exit": None, "exit_t": None, "mark": px})
        credit = round(sum(l["entry"] for l in legs), 2)
        risk_rs = round(credit * self.strat.SL_PCT * lot + charges(credit * lot * 1.25, credit * lot), 0)
        margin = round(spot * lot * 0.11, -3)
        cfg = INDEX_CFG[key]
        tr = {
            "id": f"{now:%Y%m%d}-{self.strat.id}-{key}-1", "date": now.date().isoformat(), "key": key, "side": "neutral",
            "strategy": self.strat.id, "strategy_name": self.strat.name, "setup": "9:20 short straddle", "thesis": None,
            "why": [f"sold {atm:,.0f} CE @ ₹{legs[0]['entry']:,.2f} + PE @ ₹{legs[1]['entry']:,.2f} = ₹{credit:,.2f} credit",
                    "each leg stops out at +25% of its sale price", f"approx. margin needed ≈ ₹{margin:,.0f} per lot"],
            "trend_4h": ((m.get("s4") or {}).get("trend") or {}).get("label"),
            "option": {"name": f"{cfg['nse']} {ch['expiry']:%d %b} {atm:,.0f} straddle (short)", "strike": atm, "kind": "SS",
                       "expiry": ch["expiry"], "lot": lot, "qty": lot, "label": "ATM", "iv": legs[0]["iv"], "delta": 0.0},
            "entry": {"t": now, "spot": _r(spot), "premium": credit, "src": "bid", "signal_t": now},
            "stop": {"spot": None, "premium": _r(credit * 1.25), "initial_spot": None, "hard_premium": None},
            "target": {"spot": None, "premium": 0.0, "note": "keep the premium (time decay) — exit 15:15"},
            "risk": {"spot_pts": None, "premium_pts": _r(credit * self.strat.SL_PCT), "rupees": risk_rs,
                     "budget": _r(self.equity * self.s["risk_per_trade_pct"] / 100, 0)},
            "rr": None, "trail": "initial", "status": "open", "legs": legs, "margin_needed": margin,
            "account_fit": ({"ok": True, "why": "margin fits"} if margin <= self.s["capital"] else
                            {"ok": False, "why": f"needs ≈ ₹{margin:,.0f} margin per lot — more than your ₹{self.s['capital']:,.0f}"}),
            "mark": {"t": now, "spot": _r(spot), "premium": credit, "src": "bid", "pnl": 0.0},
            "mfe_spot": _r(spot), "mae_spot": _r(spot), "mfe_pnl": 0.0, "mae_pnl": 0.0, "exit": None, "pnl": None,
            "events": [{"t": now, "text": f"SELL {lot} × {atm:,.0f} CE + PE for ₹{credit:,.2f} credit"}],
        }
        self.st["trades"].append(tr)
        d["status"] = "in trade"
        self._log(now, f"ENTRY {tr['option']['name']}", "entry")
        return [f"📝 <b>Paper SELL · {tr['option']['name'].replace(' (short)', '')}</b>\n"
                f"Credit ₹{credit:,.0f} · {lot} qty · stop +25% per leg · exit {self.s['square_off']}"]

    def _leg_ask(self, tr, leg, m, spot, now) -> tuple[float, str]:
        ch = m.get("chain") or {}
        if ch.get("expiry") == tr["option"]["expiry"]:
            q = _leg(ch, leg["strike"], leg["kind"])
            px, src = _buy_px(q)
            if px:
                return px, src
        e = tr["entry"]
        base = _model(e["spot"], leg["strike"], tr["option"]["expiry"], e["t"], leg["iv"], leg["kind"])
        return _r(max(leg["entry"] + _model(spot, leg["strike"], tr["option"]["expiry"], now, leg["iv"], leg["kind"]) - base, 0.05)), "model"

    def _manage_straddle(self, tr: dict, now: datetime, m: dict) -> str | None:
        spot = m.get("spot") or tr["mark"]["spot"]
        qty = tr["option"]["qty"]
        eod = now >= _at(now, self.s["square_off"])
        for leg in tr["legs"]:
            if leg["status"] != "open":
                continue
            ask, src = self._leg_ask(tr, leg, m, spot, now)
            leg["mark"] = ask
            if ask >= leg["sl"]:
                leg.update(status="stopped", exit=_r(max(ask, leg["sl"]) * (1 + STOP_SLIP)), exit_t=now, exit_src=src)
                tr["events"].append({"t": now, "text": f"{leg['kind']} leg stopped: bought back @ ₹{leg['exit']:,.2f} (+25% SL)"})
            elif eod:
                leg.update(status="closed", exit=ask, exit_t=now, exit_src=src)
        debit = sum((l["exit"] if l["status"] != "open" else l["mark"]) for l in tr["legs"])
        credit = tr["entry"]["premium"]
        gross = (credit - debit) * qty
        ch = charges(debit * qty, credit * qty)
        tr["mark"] = {"t": now, "spot": _r(spot), "premium": _r(debit), "src": "ask", "pnl": _r(gross - ch)}
        tr["mfe_pnl"] = _r(max(tr["mfe_pnl"], gross - ch))
        tr["mae_pnl"] = _r(min(tr["mae_pnl"], gross - ch))
        if all(l["status"] != "open" for l in tr["legs"]):
            stopped = [l["kind"] for l in tr["legs"] if l["status"] == "stopped"]
            reason = ("both legs stopped out (a big move one way, then the other)" if len(stopped) == 2 else
                      f"{stopped[0]} leg stopped, rest closed at {self.s['square_off']}" if stopped else
                      f"held to {self.s['square_off']} — kept the time decay")
            tr["exit"] = {"t": now, "spot": _r(spot), "premium": _r(debit), "src": "ask", "reason": reason}
            risk = tr["risk"]["rupees"] or 1
            tr["pnl"] = {"gross": _r(gross), "charges": _r(ch), "net": _r(gross - ch), "r": _r((gross - ch) / risk, 2)}
            tr["status"] = "closed"
            tr["result"] = "win" if tr["pnl"]["net"] > 0.1 * risk else "loss" if tr["pnl"]["net"] < -0.1 * risk else "scratch"
            tr["grade"] = grade(tr)
            dd = self.st["day"]
            dd["realised"] = _r(dd["realised"] + tr["pnl"]["net"])
            if _fits(tr):
                dd["realised_fit"] = _r(dd.get("realised_fit", 0) + tr["pnl"]["net"])
            dd["losses"] += tr["result"] == "loss"
            dd["status"] = "active"
            self._log(now, f"EXIT {tr['option']['name']} — {reason}: ₹{tr['pnl']['net']:+,.0f}", "exit")
            return tg_exit(tr["option"]["name"].replace(" (short)", ""), tr["result"], None, reason, tr["pnl"]["net"],
                           dd.get("realised_fit", dd["realised"]))
        return None

    def _exit_stop(self, tr, now, m, level) -> str:
        """
        Filled like a resting stop order: the option's price when the index
        touched the stop (or the candle's open if it gapped through), less 1%
        slippage. Priced from the entry fill + the Black-Scholes change at the
        option's own IV, because the live quote seconds later can be far off.
        """
        o, e = tr["option"], tr["entry"]
        px = max(e["premium"] + _model(level, o["strike"], o["expiry"], now, o["iv"], o["kind"])
                 - _model(e["spot"], o["strike"], o["expiry"], e["t"], o["iv"], o["kind"]), 0.05) * (1 - STOP_SLIP)
        label = {"initial": "stop-loss", "breakeven": "breakeven stop", "lock": "trailing stop"}[tr["trail"]]
        return self._close(tr, now, level, _r(px), "stop order", f"{label} {tr['stop']['spot']:,.0f} hit")

    def _trail(self, tr: dict, now: datetime):
        up = tr["side"] == "bull"
        sgn = 1 if up else -1
        risk = tr["risk"]["spot_pts"] or 1
        e = tr["entry"]["spot"]
        prog = sgn * (tr["mfe_spot"] - e) / risk
        if prog >= 1.5 and tr["trail"] != "lock":
            tr["stop"]["spot"] = _r(e + sgn * 0.5 * risk)
            tr["trail"] = "lock"
            tr["events"].append({"t": now, "text": f"+1.5R reached — stop raised to lock +0.5R ({tr['stop']['spot']:,.0f})"})
        elif prog >= 1.0 and tr["trail"] == "initial":
            tr["stop"]["spot"] = _r(e)
            tr["trail"] = "breakeven"
            tr["events"].append({"t": now, "text": f"+1R reached — stop moved to breakeven ({e:,.0f})"})

    def _day_status(self, now: datetime):
        d = self.st["day"]
        limit = self.st["equity_start"] * self.s["daily_loss_limit_pct"] / 100
        if d["status"] != "stopped" and not self.open_trade():
            if d.get("realised_fit", d["realised"]) <= -limit:
                d.update(status="stopped", reason=f"daily loss limit hit (₹{d.get('realised_fit', d['realised']):,.0f} ≤ −₹{limit:,.0f}) — done for the day")
            elif d["losses"] >= 2:
                d.update(status="stopped", reason="two losing trades — done for the day (protect capital, come back tomorrow)")
        if now >= _at(now, self.s["square_off"]) and not self.open_trade() and d["status"] != "stopped":
            d["status"] = "closed"
        d["verdict"] = verdict(self.st, self.s)

    def force_close(self, now: datetime, markets: dict) -> list[str]:
        """End of session: square off anything still open."""
        self.ensure_day(now)
        out = []
        tr = self.open_trade()
        if tr and tr.get("legs"):
            m = markets.get(tr["key"]) or {}
            msg = self._manage_straddle(tr, max(now, _at(now, self.s["square_off"])), m)  # forces the 15:15 exit
            if msg:
                out.append(msg)
        elif tr:
            m = markets.get(tr["key"]) or {}
            spot = m.get("spot") or tr["mark"]["spot"]
            px, src = self._mark_px(tr, m, spot, now)
            out.append(self._close(tr, now, spot, px, src, "end-of-day square-off"))
        if self.st["day"]["status"] != "stopped":
            self.st["day"]["status"] = "closed"
        self.st["day"]["verdict"] = verdict(self.st, self.s)
        return out

    def snapshot(self) -> dict:
        closed = self.history + [t for t in self.st.get("trades", []) if t["status"] == "closed"]
        return {"settings": self.s, "strategy": self.strat.id, "meta": self.strat.meta(), "equity": self.equity, **self.st,
                "stats": stats([t for t in closed if _fits(t)], self.s),
                "stats_all": stats(closed, self.s)}


# ── Judging the day ───────────────────────────────────────────────────────────

def grade(tr: dict) -> dict:
    """Outcome grade + a one-line lesson (the rules were followed by construction)."""
    r = (tr.get("pnl") or {}).get("r") or 0
    reason = (tr.get("exit") or {}).get("reason", "")
    mfe_r = abs((tr["mfe_spot"] - tr["entry"]["spot"]) / (tr["risk"]["spot_pts"] or 1)) if tr["risk"].get("spot_pts") else 0
    if r >= 1.5:
        g, lesson = "A", "Worked as planned — the target was a real level and the trend carried price to it."
    elif r > 0.1:
        g, lesson = "B", ("Profitable but cut short — " + ("the trail protected the gain." if "stop" in reason
                                                             else "it exited before the full target."))
    elif r >= -0.1:
        g, lesson = "C", ("Scratch: the breakeven stop did its job — a winner that reversed cost nothing."
                          if "breakeven" in reason else "Flat — no edge played out.")
    elif r >= -1.2:
        g, lesson = "D", ("Loss within plan — " + (f"price first went {mfe_r:.1f}R our way, so the read wasn't wrong; "
                                                   "the move just didn't extend." if mfe_r >= 0.5 else
                                                   "the setup failed quickly; the stop kept it small."))
    else:
        g, lesson = "F", "Loss larger than planned — slippage / premium decay beyond the stop. Check the fill."
    return {"grade": g, "lesson": lesson}


def verdict(st: dict, s: dict) -> dict:
    all_trades = st.get("trades") or []
    trades = [t for t in all_trades if _fits(t)]
    closed = [t for t in trades if t["status"] == "closed"]
    pnl = sum(t["pnl"]["net"] for t in closed)
    skipped_fit = len(all_trades) - len(trades)
    eq0 = st.get("equity_start") or s["capital"]
    pct = pnl / eq0 * 100 if eq0 else 0
    if not trades:
        text = ("No trade today — no setup passed every filter. Staying out is a decision too: it protects "
                "capital for the days the market gives a clean setup.")
        tone = "flat"
    elif pnl > 0:
        text = f"Profitable day: ₹{pnl:+,.0f} ({pct:+.2f}%) from {len(closed)} trade(s). The strategy worked today."
        tone = "up"
    elif pnl < 0:
        lim = eq0 * s["daily_loss_limit_pct"] / 100
        text = (f"Losing day: ₹{pnl:+,.0f} ({pct:+.2f}%). "
                + ("Loss contained inside the daily limit (₹{:,.0f}) — the risk rules did their job.".format(lim)
                   if -pnl < lim else "The daily loss limit stopped trading for the day."))
        tone = "down"
    else:
        text, tone = "Flat day — trades scratched at breakeven.", "flat"
    if any(t["status"] == "open" for t in trades):
        text = "Trade in progress. " + text
    if skipped_fit:
        text += (f" ({skipped_fit} more signal{'s' if skipped_fit > 1 else ''} recorded for the strategy's 1-lot "
                 "record but too big for your account.)")
    return {"text": text, "tone": tone, "pnl": round(pnl, 2), "pct": round(pct, 2),
            "trades": len(trades), "wins": sum(t.get("result") == "win" for t in closed),
            "losses": sum(t.get("result") == "loss" for t in closed)}


def stats(trades: list[dict], s: dict) -> dict:
    """Journal statistics across all closed trades (from settings.start_date)."""
    start = s.get("start_date")
    ts = sorted([t for t in trades if t.get("status") == "closed" and (not start or t["date"] >= start)],
                key=lambda t: str(t["exit"]["t"]))
    if not ts:
        return {"trades": 0, "equity": s["capital"], "curve": []}
    nets = [t["pnl"]["net"] for t in ts]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    eq, peak, mdd, curve, days = s["capital"], s["capital"], 0.0, [], {}
    for t in ts:
        eq += t["pnl"]["net"]
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
        days[t["date"]] = days.get(t["date"], 0) + t["pnl"]["net"]
    eq = s["capital"]
    for d in sorted(days):
        eq += days[d]
        curve.append({"date": d, "pnl": round(days[d], 2), "equity": round(eq, 2)})
    rs = [t["pnl"]["r"] for t in ts if t["pnl"].get("r") is not None]
    return {
        "trades": len(ts), "wins": len(wins), "losses": len(losses),
        "win_rate": round(len(wins) / len(ts) * 100, 1),
        "net": round(sum(nets), 2), "equity": round(s["capital"] + sum(nets), 2),
        "return_pct": round(sum(nets) / s["capital"] * 100, 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "expectancy_r": round(sum(rs) / len(rs), 2) if rs else None,
        "max_drawdown": round(mdd, 2), "max_drawdown_pct": round(mdd / s["capital"] * 100, 2),
        "best": round(max(nets), 2), "worst": round(min(nets), 2),
        "days": len(days), "green_days": sum(1 for v in days.values() if v > 0),
        "charges": round(sum(t["pnl"]["charges"] for t in ts), 2),
        "curve": curve,
        "by_setup": {k: {"trades": len(v), "net": round(sum(x["pnl"]["net"] for x in v), 2),
                         "wins": sum(x["pnl"]["net"] > 0 for x in v)}
                     for k, v in _group(ts, "setup").items()},
    }


def _group(ts, key):
    out: dict = {}
    for t in ts:
        out.setdefault(t.get(key), []).append(t)
    return out


# ── What the desk is waiting for (shown on the site) ──────────────────────────

def watch_notes(key: str, m: dict, now: datetime) -> list[str]:
    """Plain-English list of what would trigger a trade on this index right now."""
    ctx, s4, s1 = m.get("ctx"), m.get("s4"), m.get("s1")
    out = []
    d4 = ((s4 or {}).get("trend") or {}).get("direction")
    if d4 == "up":
        out.append("4H uptrend → only CALL setups are allowed.")
    elif d4 == "down":
        out.append("4H downtrend → only PUT setups are allowed.")
    elif d4 == "range":
        out.append("4H is ranging → trades only at a 4H zone, or when the 1H trend and order flow agree.")
    if not ctx:
        out.append("Waiting for today's first candles.")
        return out
    vw = float(ctx["vwap"].iloc[-1])
    side = "bull" if d4 == "up" else "bear" if d4 == "down" else None
    if side:
        up = side == "bull"
        out.append(f"VWAP pullback: price {'above' if up else 'below'} VWAP {vw:,.0f} → wait for a dip to "
                   f"~{vw:,.0f} and a {'green' if up else 'red'} 5-min candle closing back {'up' if up else 'down'}.")
        orr = ctx["or30"]
        if orr.get("complete"):
            edge = orr["high"] if up else orr["low"]
            out.append(f"ORB retest: a 15-min close {'above' if up else 'below'} {edge:,.0f} (opening-range "
                       f"{'high' if up else 'low'}), then a retest that holds.")
    for z in ((s4 or {}).get("zones") or [])[:6]:
        if (side == "bull" and z["type"] == "demand") or (side == "bear" and z["type"] == "supply") or side is None:
            out.append(f"Zone reaction: a rejection candle at the 4H {z['type']} {z['low']:,.0f}–{z['high']:,.0f}.")
            break
    if ctx["crosses"] > 4:
        out.append(f"⚠ VWAP crossed {ctx['crosses']} times — chop filter blocks pullback / ORB entries today.")
    return out


# ── All strategies side by side ───────────────────────────────────────────────

class Book:
    """
    One paper account per strategy, all on the same live data and the same
    money-management rules. The primary strategy's entries / exits are the
    ones that would go to Telegram (only with PAPER_TELEGRAM=1); all are compared on the website.
    """

    def __init__(self, settings: dict | None, history: list[dict] | None = None, states: dict | None = None,
                 edge: bool = True):
        from modules import strategies
        self.s = settings_from(settings)
        self.primary = self.s["primary_strategy"]
        states = states or {}
        self.desks = {i: Desk(self.s, history, states.get(i), strategies.REGISTRY[i], edge=edge)
                      for i in self.s["strategies"]}

    def ensure_day(self, now: datetime):
        for d in self.desks.values():
            d.ensure_day(now)

    def step(self, now: datetime, markets: dict, blackout: str | None = None, vix: float | None = None) -> list[str]:
        for m in markets.values():
            if m.get("bars5") is not None and "ctx" not in m:
                m["ctx"] = intraday_ctx(m["bars5"], now)
            if m.get("ctx"):  # inputs for the live re-plan (modules/replan.py)
                for f in ("atr_d", "morning", "prev_d"):
                    if m.get(f) is not None and m["ctx"].get(f) != m[f]:
                        m["ctx"][f] = m[f]
                        m["ctx"].pop("replan", None)
        notes = []
        for i, d in self.desks.items():
            try:
                n = d.step(now, markets, blackout, vix)
            except Exception as e:  # one broken strategy never stops the others
                import traceback
                traceback.print_exc()
                d.st.setdefault("log", []).append({"t": now, "kind": "error", "text": f"{type(e).__name__}: {e}"})
                n = []
            if i == self.primary:
                notes += n
        return notes

    def force_close(self, now: datetime, markets: dict) -> list[str]:
        notes = []
        for i, d in self.desks.items():
            n = d.force_close(now, markets)
            if i == self.primary:
                notes += n
        return notes

    def states(self) -> dict:
        return {i: d.st for i, d in self.desks.items()}

    def closed_trades(self) -> list[dict]:
        out = {}
        for d in self.desks.values():
            for t in d.history + [t for t in d.st.get("trades", []) if t["status"] == "closed"]:
                out[t["id"]] = t
        return sorted(out.values(), key=lambda t: t["id"])

    def leaderboard(self) -> list[dict]:
        rows = []
        for i, d in self.desks.items():
            snap = d.snapshot()
            st, sa = snap["stats"], snap["stats_all"]
            day = d.st.get("day") or {}
            op = d.open_trade()
            rows.append({
                "id": i, "name": d.strat.name, "style": d.strat.style, "best_in": d.strat.best_in,
                "equity": d.equity, "today": _r(day.get("realised", 0) + ((op or {}).get("mark", {}).get("pnl") or 0)),
                "today_trades": len(d.st.get("trades", [])), "status": day.get("status"),
                "open": ({"name": op["option"]["name"], "pnl": op["mark"]["pnl"]} if op else None),
                "trades": st.get("trades", 0), "win_rate": st.get("win_rate"), "net": st.get("net", 0.0),
                "profit_factor": st.get("profit_factor"), "expectancy_r": st.get("expectancy_r"),
                "max_drawdown": st.get("max_drawdown"), "avg_loss": st.get("avg_loss"), "worst": st.get("worst"),
                "all": {k: sa.get(k) for k in ("trades", "win_rate", "net", "profit_factor", "expectancy_r",
                                               "max_drawdown", "avg_loss", "avg_win")},
                "affordable": d.strat.style != "sell",
            })
        rows.sort(key=lambda r: (-((r["all"] or {}).get("net") or 0), -(r["net"] or 0)))
        return rows

    def snapshot(self) -> dict:
        from modules import strategies
        books = {i: d.snapshot() for i, d in self.desks.items()}
        p = books.get(self.primary) or next(iter(books.values()))
        return {**p, "primary": self.primary, "books": books, "leaderboard": self.leaderboard(),
                "catalog": [strategies.REGISTRY[i].meta() for i in strategies.ALL]}
