"""
Strategy lab: how every strategy in strategies.py would have done over the
recent market, and which one fits the market NOW.

Replays the real 5-min candles of the last N sessions through the same
paper.Book the live desk uses (same rules, same money management). Two
honest limits, stated in the report:
  * option prices are MODELLED (Black-Scholes at a fixed IV, ±0.25% spread)
    because free historical option chains don't exist;
  * order flow is neutral (no historical intraday OI).
The 4H / 1H structure for each day uses only candles that closed BEFORE that
day, so there is no look-ahead.

Each session is also classified (trend day / range day / mixed) so the
report can say which strategies make money in which kind of market — and
what kind of market we're in now.

The LIVE forward test (live.py) is the real verdict; the lab gives a read
from day one and context for it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from modules import indicators, levels as lv, market_data as md, options as opt, paper, strategies, structure

IV = {"NIFTY": 13.0, "BANKNIFTY": 15.0}
YF = {"NIFTY": ("^NSEI", "NIFTYBEES.NS"), "BANKNIFTY": ("^NSEBANK", "BANKBEES.NS")}


def _r(x, nd=2):
    return lv._r(x, nd)


def next_expiry(d: date, key: str) -> date:
    """NIFTY: weekly Tuesday (never expiry day itself); BANK NIFTY: last Tuesday of the month, ≥ 2 days out."""
    if key == "NIFTY":
        e = d + timedelta(days=(1 - d.weekday()) % 7)
        return e if (e - d).days >= 1 else e + timedelta(days=7)
    y, m = d.year, d.month
    for _ in range(3):
        last = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        e = last - timedelta(days=(last.weekday() - 1) % 7)
        if (e - d).days >= 2:
            return e
        y, m = y + (m == 12), m % 12 + 1
    return e


def model_chain(key: str, spot: float, now: datetime, iv: float | None = None) -> dict:
    iv = iv or IV[key]
    exp = next_expiry(now.date(), key)
    step = paper.INDEX_CFG[key]["step"]
    atm = round(spot / step) * step
    t = opt.years_to_expiry(exp, now)
    rows = []
    for i in range(-8, 9):
        k = atm + i * step
        row = {"strike": k}
        for kind in ("CE", "PE"):
            p = opt.bs(spot, k, t, iv, kind)["price"]
            row[kind] = {"ltp": round(p, 2), "bid": round(p * 0.9975, 2), "ask": round(p * 1.0025, 2),
                         "oi": 1e5, "volume": 1e5, "iv": iv}
        rows.append(row)
    return {"expiry": exp, "rows": rows, "spot": spot, "summary": {"atm_iv": iv}}


def day_regime(day: pd.DataFrame, atr_d: float | None) -> dict:
    o, h, l, c = float(day["Open"].iloc[0]), float(day["High"].max()), float(day["Low"].min()), float(day["Close"].iloc[-1])
    rng = h - l or 1e-9
    body = abs(c - o) / rng
    ratio = rng / atr_d if atr_d else None
    if body >= 0.55 and (ratio is None or ratio >= 0.8):
        kind = "trend"
    elif body < 0.35 or (ratio is not None and ratio < 0.6):
        kind = "range"
    else:
        kind = "mixed"
    return {"kind": kind, "dir": "up" if c >= o else "down", "body": round(body, 2),
            "range_atr": _r(ratio, 2), "change_pct": None}


def _vix_iv(key: str, vix_daily: pd.DataFrame | None, d: date) -> float:
    """Use India VIX (prior close) as the modelled IV when we have it."""
    if vix_daily is None or not len(vix_daily):
        return IV[key]
    prior = vix_daily[vix_daily.index.date < d]
    if not len(prior):
        return IV[key]
    v = float(prior["Close"].iloc[-1])
    return v * (1.1 if key == "BANKNIFTY" else 1.0)


def run(days: int = 40, keys=("NIFTY", "BANKNIFTY"), settings: dict | None = None, log=print,
        keep_trades: bool = False) -> dict:
    data = {}
    for key in keys:
        sym, proxy = YF[key]
        daily = md.get_bars(sym, "2y", "1d")
        h1 = md.get_bars(sym, "1y", "60m")
        raw, prx = md.get_bars(sym, "60d", "5m"), md.get_bars(proxy, "60d", "5m")
        if raw is None or daily is None or h1 is None:
            log(f"[WARN] lab: no data for {key}")
            continue
        b5, _ = lv.add_weights(lv.clean(raw), lv.clean(prx) if prx is not None else None)
        data[key] = {"daily": lv.clean(daily), "h1": h1, "b5": b5}
    if not data:
        return {"ok": False, "reason": "no market data"}
    vix = md.get_bars("^INDIAVIX", "6mo", "1d")
    vix = lv.clean(vix) if vix is not None else None
    common = sorted(set.intersection(*[set(d["b5"].index.date) for d in data.values()]))
    sessions = common[-days:]
    book = paper.Book(settings or {"instruments": list(data)})
    regimes: dict[str, dict] = {}
    t0 = datetime.now()
    for d in sessions:
        cut = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 0)).tz_localize("Asia/Kolkata")
        st, bars, ivs, atrs, prevs = {}, {}, {}, {}, {}
        for key, x in data.items():
            st[key] = structure.multi_tf(key, x["daily"][x["daily"].index < cut], x["h1"][x["h1"].index < cut])
            bars[key] = x["b5"][x["b5"].index.date == d]
            ivs[key] = _vix_iv(key, vix, d)
            daily_prior = x["daily"][x["daily"].index < cut]
            atr_d = float(indicators.atr(daily_prior).iloc[-1]) if len(daily_prior) > 15 else None
            atrs[key] = atr_d
            prevs[key] = ({"high": float(daily_prior["High"].iloc[-1]), "low": float(daily_prior["Low"].iloc[-1]),
                           "close": float(daily_prior["Close"].iloc[-1])} if len(daily_prior) else None)
            reg = day_regime(bars[key], atr_d)
            prev_c = float(daily_prior["Close"].iloc[-1]) if len(daily_prior) else None
            reg["change_pct"] = _r((float(bars[key]["Close"].iloc[-1]) - prev_c) / prev_c * 100) if prev_c else None
            regimes.setdefault(d.isoformat(), {})[key] = reg
        times = sorted(set().union(*[set(b.index) for b in bars.values()]))
        for t in times:
            now = (t + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()
            m = {}
            for key, x in data.items():
                hist = x["b5"][x["b5"].index <= t]
                hist = hist.tail(600)
                spot = float(hist["Close"].iloc[-1])
                m[key] = {"bars5": hist, "path": hist.tail(1), "spot": spot, "s4": st[key]["4H"], "s1": st[key]["1H"],
                          "flow": 0.0, "chain_flow": None, "chain": model_chain(key, spot, now, ivs[key]),
                          "atr_d": atrs[key], "prev_d": prevs[key]}
            book.step(now, m)
        end = (times[-1] + pd.Timedelta(minutes=6)).to_pydatetime()
        book.force_close(end, {k: {"spot": float(b["Close"].iloc[-1]),
                                   "chain": model_chain(k, float(b["Close"].iloc[-1]), end, ivs[k])} for k, b in bars.items()})
        book.ensure_day(datetime.combine(d + timedelta(days=1), datetime.min.time()).replace(tzinfo=end.tzinfo))
    log(f"[OK] lab: {len(sessions)} sessions × {len(book.desks)} strategies in {(datetime.now() - t0).seconds}s")
    rep = report(book, sessions, regimes, data, st)
    if keep_trades:
        rep["trades"] = book.closed_trades()
    return rep


# ── The report ────────────────────────────────────────────────────────────────

def _stats(ts: list[dict], capital: float) -> dict:
    s = paper.stats(ts, {"capital": capital, "start_date": None})
    s.pop("by_setup", None)
    return s


def report(book: paper.Book, sessions: list[date], regimes: dict, data: dict, last_struct: dict) -> dict:
    cap = book.s["capital"]
    trades = book.closed_trades()
    by: dict[str, list] = {}
    for t in trades:
        by.setdefault(t["strategy"], []).append(t)
    last10 = {d.isoformat() for d in sessions[-10:]}
    rows = []
    for sid, desk in book.desks.items():
        ts = by.get(sid, [])
        st = _stats(ts, cap)                                  # every signal, 1 lot
        fit = [t for t in ts if paper._fits(t)]
        st_fit = _stats(fit, cap)                             # only what your account could take
        reg = {}
        for k in ("trend", "range", "mixed"):
            sub = [t for t in ts if regimes.get(t["date"], {}).get(t["key"], {}).get("kind") == k]
            reg[k] = {"trades": len(sub), "net": _r(sum(t["pnl"]["net"] for t in sub)),
                      "wins": sum(t["pnl"]["net"] > 0 for t in sub)}
        recent = [t for t in ts if t["date"] in last10]
        daily = {}
        for t in ts:
            daily[t["date"]] = daily.get(t["date"], 0) + t["pnl"]["net"]
        eq, curve = cap, []
        for d in sessions:
            eq += daily.get(d.isoformat(), 0)
            curve.append(round(eq, 2))
        rows.append({
            "id": sid, "name": desk.strat.name, "style": desk.strat.style, "best_in": desk.strat.best_in,
            "summary": desk.strat.summary, "rules": desk.strat.rules,
            "stats": st, "stats_fit": st_fit, "fit_share": round(len(fit) / len(ts) * 100) if ts else None,
            "by_regime": reg,
            "recent": {"trades": len(recent), "net": _r(sum(t["pnl"]["net"] for t in recent)),
                       "wins": sum(t["pnl"]["net"] > 0 for t in recent)},
            "by_index": {k: _r(sum(t["pnl"]["net"] for t in ts if t["key"] == k)) for k in data},
            "curve": curve,
            "exits": _exit_mix(ts),
            "sample": [{k: t[k] for k in ("id", "date", "key", "setup", "side")} | {"net": t["pnl"]["net"], "r": t["pnl"]["r"],
                        "option": t["option"]["name"], "exit": t["exit"]["reason"]} for t in ts[-6:]],
            "affordable": desk.strat.style != "sell",
            "skips": sorted(({"reason": k, "count": v} for k, v in getattr(desk, "skip_tally", {}).items()),
                            key=lambda x: -x["count"])[:4],
        })
    rows.sort(key=lambda r: -(r["stats"].get("net") or 0))
    # market regime now
    mix = {"trend": 0, "range": 0, "mixed": 0}
    for d in sessions[-10:]:
        for key in data:
            k = regimes.get(d.isoformat(), {}).get(key, {}).get("kind")
            if k:
                mix[k] += 1
    total = sum(mix.values()) or 1
    dominant = max(mix, key=mix.get)
    t4 = {k: ((last_struct.get(k) or {}).get("4H") or {}).get("trend", {}) for k in data}
    now_read = {"mix_last10": mix, "dominant": dominant, "trend_share": round(mix["trend"] / total * 100),
                "range_share": round(mix["range"] / total * 100),
                "trend_4h": {k: {"label": v.get("label"), "phase": v.get("phase"), "adx": v.get("adx")} for k, v in t4.items()}}
    return {"ok": True, "kind": "lab", "schema": 1, "generated_at": datetime.now().astimezone(),
            "session_dates": [d.isoformat() for d in sessions], "capital": cap, "regimes": regimes,
            "strategies": rows, "market_now": now_read, "findings": findings(rows, now_read, len(sessions), cap),
            "method": ("Replay of real 5-min NIFTY / BANK NIFTY candles through the live desk's own rules, one lot, "
                       f"₹{cap:,.0f} per strategy, {book.s['risk_per_trade_pct']}% risk cap per trade, "
                       f"{book.s['daily_loss_limit_pct']}% daily loss limit. Option prices are modelled "
                       "(Black-Scholes at India VIX, ±0.25% spread) and order flow is neutral — treat it as a "
                       "guide to behaviour, not a promise. The live forward test is the real result.")}


def _exit_mix(ts):
    out: dict[str, int] = {}
    for t in ts:
        r = t["exit"]["reason"]
        k = ("target" if "target" in r else "stop" if "stop" in r else "time" if "square" in r or "15:15" in r or "time" in r
             else "signal exit")
        out[k] = out.get(k, 0) + 1
    return out


def findings(rows: list[dict], now: dict, n_sessions: int, capital: float = 20000) -> list[dict]:
    """Plain-English conclusions, each tied to a number in the table."""
    out = []
    traded = [r for r in rows if r["stats"].get("trades")]
    if not traded:
        return [{"title": "No trades yet", "text": "None of the strategies triggered in this window."}]
    best = traded[0]
    out.append({"title": "Most profitable", "tone": "up" if (best["stats"]["net"] or 0) > 0 else "down",
                "text": f"{best['name']}: ₹{best['stats']['net']:+,.0f} over {best['stats']['trades']} trades "
                        f"({best['stats'].get('win_rate', 0):.0f}% winners, profit factor {best['stats'].get('profit_factor') or '—'})."})
    fit = [r for r in traded if (r.get("stats_fit") or {}).get("trades", 0) >= 2]
    if fit:
        bf = max(fit, key=lambda r: r["stats_fit"].get("net") or 0)
        out.append({"title": "Best for your account", "tone": "up" if (bf["stats_fit"].get("net") or 0) > 0 else "down",
                    "text": f"{bf['name']}: ₹{bf['stats_fit']['net']:+,.0f} from the {bf['stats_fit']['trades']} trades a "
                            f"₹{capital:,.0f} account could take "
                            f"({bf.get('fit_share') or 0}% of its signals fit your risk and capital limits)."})
    else:
        out.append({"title": "Best for your account", "tone": "flat",
                    "text": "Almost no signals fit your capital and risk-per-trade limits — the strategies need a bigger account "
                            "or a higher risk setting to be tradable."})
    rng_best = max(traded, key=lambda r: r["by_regime"]["range"]["net"] or 0)
    out.append({"title": "If the market turns sideways", "tone": "flat",
                "text": f"On range days the least-bad strategy was {rng_best['name']} "
                        f"(₹{rng_best['by_regime']['range']['net'] or 0:+,.0f} on {rng_best['by_regime']['range']['trades']} trades). "
                        "Breakout strategies give back profits in ranges."})
    losers = [r for r in traded if (r["stats"]["net"] or 0) < 0]
    if not losers:
        weak = min(traded, key=lambda r: r["stats"]["net"] or 0)
        out.append({"title": "Weakest", "tone": "flat",
                    "text": f"No strategy lost money in this window; the weakest was {weak['name']} "
                            f"(₹{weak['stats']['net']:+,.0f}, profit factor {weak['stats'].get('profit_factor') or '—'})."})
    if losers:
        least = max(losers, key=lambda r: r["stats"]["net"])
        out.append({"title": "Smallest loss", "tone": "flat",
                    "text": f"{least['name']} lost the least among the losing strategies: ₹{least['stats']['net']:,.0f}."})
        worst = min(losers, key=lambda r: r["stats"]["net"])
        out.append({"title": "Biggest loser", "tone": "down",
                    "text": f"{worst['name']}: ₹{worst['stats']['net']:,.0f}, max drawdown ₹{worst['stats'].get('max_drawdown', 0):,.0f}. "
                            f"Designed for {worst['best_in']}."})
    safe = [r for r in traded if r["stats"]["trades"] >= 3]
    if safe:
        calm = max(safe, key=lambda r: r["stats"].get("max_drawdown") or 0)
        out.append({"title": "Smoothest ride", "tone": "flat",
                    "text": f"{calm['name']} had the shallowest drawdown (₹{calm['stats'].get('max_drawdown', 0):,.0f}) "
                            f"among strategies with 3+ trades."})
    dom = now["dominant"]
    fit = [r for r in traded if (r["by_regime"].get(dom, {}).get("net") or 0) > 0 and (r["recent"]["net"] or 0) >= 0]
    out.append({"title": f"Market now: mostly {dom} days",
                "tone": "flat",
                "text": f"Last 10 sessions: {now['trend_share']}% trend days, {now['range_share']}% range days. "
                        + (f"Strategies making money in {dom} days and not losing over the last 10 sessions: "
                           + ", ".join(r['name'] for r in fit) + "." if fit else
                           f"No strategy has made money on {dom} days recently — a reason to trade smaller or sit out.")})
    rng = [r for r in traded if (r["by_regime"]["range"]["net"] or 0) < 0 and r["style"] == "buy"]
    if rng and dom != "trend":
        out.append({"title": "Breakout strategies in a range", "tone": "down",
                    "text": f"{len(rng)} option-buying strategies lose money on range days "
                            f"({', '.join(r['name'] for r in rng[:4])}) — premium decay plus false breakouts."})
    few = [r["name"] for r in rows if r["stats"].get("trades", 0) < 5]
    if few:
        out.append({"title": "Small samples", "tone": "flat",
                    "text": f"Fewer than 5 trades in {n_sessions} sessions for: {', '.join(few)}. Their numbers can flip "
                            "with a single trade — wait for the live record to grow."})
    return out
