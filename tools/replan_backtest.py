"""
Replay the live re-plan engine (modules/replan.py) against the fixed 8:45 AM
plan on every session Yahoo still has 5-min candles for (~60 sessions), for
NIFTY 50 and BANK NIFTY. No look-ahead: each session is walked candle by
candle exactly as the live desk sees it.

  python tools/replan_backtest.py               summary table (both indices, default params)
  python tools/replan_backtest.py grid          the parameter grid used to pick replan.DEFAULTS
  python tools/replan_backtest.py day 2026-12-01   one session, every plan change

Rupee figures are an APPROXIMATION for 1 lot of an ATM option: index points ×
0.5 delta × lot size − ₹70 a round trip (brokerage, taxes, slippage). Real
option P&L also depends on theta and IV; treat ₹ as a guide, R and points as
the honest measure.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd  # noqa: E402

from modules import indicators, levels as lv, market_data as md, planner, replan  # noqa: E402

IX = {"NIFTY": ("^NSEI", "NIFTYBEES.NS", 65), "BANKNIFTY": ("^NSEBANK", "BANKBEES.NS", 30)}
COST = 70.0
DELTA = 0.5
_cache: dict = {}


def load(key: str):
    if key in _cache:
        return _cache[key]
    sym, proxy, _ = IX[key]
    raw = md.get_bars(sym, "60d", "5m")
    prx = md.get_bars(proxy, "60d", "5m")
    bars, _ = lv.add_weights(lv.clean(raw), lv.clean(prx) if prx is not None else None)
    daily = lv.clean(md.get_bars(sym, "2y", "1d"))
    _cache[key] = (bars, daily, raw, prx)
    return _cache[key]


def day_inputs(key: str, d, bars, daily, raw, prx, with_morning: bool = True):
    """(day candles to 15:15, sl_buf, levels, morning plan) for session d, from data known before it."""
    sess = lv.sessions(bars)
    ds = sorted(sess)
    i = ds.index(d)
    day = sess[d]
    day = day[day.index < day.index[0].normalize() + pd.Timedelta(hours=15, minutes=15)]
    prev = sess[ds[i - 1]]
    dprev = daily[daily.index.date < d]
    # yesterday's OFFICIAL high / low / close (the live desk uses the same: replan.prev_official)
    pd_ = replan.prev_official(daily, d) or {"high": float(prev["High"].max()), "low": float(prev["Low"].min()),
                                             "close": float(prev["Close"].iloc[-1])}
    levels = replan.ref_levels(pd_)
    atr_d = float(indicators.atr(dprev).iloc[-1]) if len(dprev) > 20 else (pd_["high"] - pd_["low"])
    price = float(day["Open"].iloc[0])
    sl_buf = replan.sl_buffer(atr_d, price)
    morning = None
    if with_morning:
        now = datetime.combine(d, datetime.min.time()).replace(hour=8, minute=45, tzinfo=day.index.tz)
        intra = raw[raw.index.date < d]
        pr = prx[prx.index.date < d] if prx is not None else None
        snap = planner.snapshot(key, daily[daily.index.date < d], intra, pr, now, "pre")
        pc = pd_["close"]
        gap = (price - pc) / pc * 100   # stands in for GIFT Nifty (known before the open in real life)
        acct = {"capital": 20000, "risk_pct": 5, "daily_loss_pct": 10, "max_capital_pct": 80, "costs_per_lot": 100}
        mp = planner.premarket_plan(snap, gap, now, acct)
        if mp.get("ok"):
            morning = {s: {f: mp["scenarios"][s].get(f) for f in ("entry", "stop", "t1", "t2", "rr1")}
                       for s in ("bull", "bear") if mp["scenarios"][s].get("rr_ok")}
    return day, sl_buf, levels, morning


def run_all(key: str, params: dict, sessions=None, verbose=False) -> dict:
    bars, daily, raw, prx = load(key)
    lot = IX[key][2]
    ds = sorted(lv.sessions(bars))[1:]
    if sessions:
        ds = [d for d in ds if d in sessions]
    trades = []
    for d in ds:
        day, sl_buf, levels, morning = _day_cache(key, d, bars, daily, raw, prx)
        r = replan.run(day, sl_buf=sl_buf, levels=levels, morning=morning, params=params)
        for t in r["trades"]:
            t["date"] = d
            t["rs"] = t["pts"] * DELTA * lot - COST
            trades.append(t)
        if verbose:
            print(d, [(t["source"], t["side"], t["pts"]) for t in r["trades"]])
    return stats(trades, len(ds))


_dc: dict = {}


def _day_cache(key, d, bars, daily, raw, prx):
    if (key, d) not in _dc:
        _dc[(key, d)] = day_inputs(key, d, bars, daily, raw, prx)
    return _dc[(key, d)]


def stats(trades: list[dict], days: int) -> dict:
    n = len(trades)
    wins = sum(t["pts"] > 0 for t in trades)
    eq = peak = dd = 0.0
    for t in trades:
        eq += t["rs"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    by_day: dict = {}
    for t in trades:
        by_day[t["date"]] = by_day.get(t["date"], 0) + t["rs"]
    half = sorted(by_day)
    mid = len(half) // 2
    return {"days": days, "trades": n, "win%": round(100 * wins / n) if n else 0,
            "pts": round(sum(t["pts"] for t in trades)), "R": round(sum(t["r"] for t in trades), 1),
            "avgR": round(sum(t["r"] for t in trades) / n, 2) if n else 0,
            "rs": round(sum(t["rs"] for t in trades)), "maxDD_rs": round(dd),
            "worst_day": round(min(by_day.values())) if by_day else 0,
            "h1_rs": round(sum(by_day[d] for d in half[:mid])), "h2_rs": round(sum(by_day[d] for d in half[mid:])),
            "trades_list": trades}


def show(name: str, s: dict):
    print(f"{name:<34} days {s['days']:>2}  trades {s['trades']:>3}  win {s['win%']:>3}%  pts {s['pts']:>6}  "
          f"R {s['R']:>6}  avgR {s['avgR']:>5}  ₹ {s['rs']:>7,}  maxDD ₹ {s['maxDD_rs']:>7,}  "
          f"1st half ₹ {s['h1_rs']:>7,}  2nd half ₹ {s['h2_rs']:>7,}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if mode == "day":
        d = pd.Timestamp(sys.argv[2]).date()
        for key in IX:
            bars, daily, raw, prx = load(key)
            day, sl_buf, levels, morning = day_inputs(key, d, bars, daily, raw, prx)
            r = replan.run(day, sl_buf=sl_buf, levels=levels, morning=morning)
            print(f"\n== {key} {d}  sl_buf {sl_buf:.0f}  morning {morning}")
            for v in r["versions"]:
                print(f"  {v['t_from']:%H:%M}  {v['source']:<10} {str(v.get('side')):<5} trig {v.get('trigger')}  "
                      f"stop {v.get('stop')}  T1 {v.get('t1')}  T2 {v.get('t2')}  [{v['status']}]  {v.get('note') or ''}")
            for t in r["trades"]:
                print(f"  TRADE {t['side']} {t['fill_t']:%H:%M} @ {t['entry']} → {t['exit_t']:%H:%M} @ {t['exit']} "
                      f"{t['pts']:+.0f} pts ({t['r']:+.2f}R) {t['why']}")
            print("  NOW:", r["summary"])
        return
    grid = [("8:45 plan all day (old)", {"adaptive": False, "max_flips": None})]
    if mode == "grid":
        for tf, k in ((5, 2), (5, 3), (15, 1), (15, 2)):
            for mf in (None, 2, 1):
                for vf in (True, False):
                    grid.append((f"re-plan tf{tf} k{k} flips{mf} vwap{int(vf)}",
                                 {"tf": tf, "k": k, "max_flips": mf, "vwap_filter": vf}))
    else:
        grid.append(("live re-plan (defaults)", {}))
    for key in IX:
        print(f"\n=== {key} ===")
        for name, p in grid:
            show(name, run_all(key, p))


if __name__ == "__main__":
    main()
