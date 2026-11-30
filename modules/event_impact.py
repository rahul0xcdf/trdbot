"""
Future events — what each announcement can move, how the market usually
reacts, and, once it's out, what happened and how the market took it.

Sources: modules/calendar_events.py (RBI, Fed, US / India data, expiries,
holidays — curated dates + rules), NSE's corporate event calendar (Nifty 50 /
Bank Nifty results), Yahoo daily bars (the actual reaction) and the RSS
headlines (what was reported). Nothing is forecast as a number: "if better /
if worse" playbooks describe the usual direction of the reaction only.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from modules import calendar_events as cal, market_data as md, news, nse_data

# type → (what it moves, playbook if better / dovish, playbook if worse / hawkish, headline keywords)
PLAYBOOK = {
    "rbi": (["BANK NIFTY", "Financials / NBFCs", "Realty", "Auto"],
            "Cut or dovish tone → banks and rate-sensitives rally; BANK NIFTY usually leads NIFTY.",
            "Hold with a hawkish tone (or a hike) → BANK NIFTY under pressure; NBFCs and realty fall hardest.",
            [r"\bRBI\b", r"repo", r"monetary policy", r"\bMPC\b"]),
    "budget": (["Whole market", "PSU / capex stocks", "FMCG", "Banks"],
               "Capex push + fiscal discipline → PSU, infra, banks rally.",
               "Higher taxes on markets / fiscal slippage → broad sell-off, F&O-heavy names hit.",
               [r"budget", r"fiscal deficit", r"\bSTT\b"]),
    "in_gdp": (["NIFTY", "Banks", "Capital goods / infra"],
               "Above estimates → cyclicals (banks, capital goods) gap up next morning.",
               "Below estimates → rotation into defensives (FMCG, pharma); rate-cut hopes rise.",
               [r"\bGDP\b", r"growth (rate|data|print)", r"economy grew"]),
    "in_cpi": (["BANK NIFTY", "Rate-sensitives (NBFC, realty, auto)"],
               "Inflation lower than expected → rate-cut hopes → banks, NBFCs, realty up.",
               "Inflation hotter → rate-cut hopes fade → rate-sensitives fall.",
               [r"\bCPI\b", r"retail inflation", r"inflation"]),
    "in_wpi": (["Metals", "FMCG margins"], "Softer WPI → input-cost relief.", "Hotter WPI → margin worries.",
               [r"\bWPI\b", r"wholesale inflation"]),
    "in_iip": (["Capital goods", "Industrials"], "Strong output → cyclicals supported.", "Weak output → cyclicals soft.",
               [r"\bIIP\b", r"industrial (output|production)"]),
    "in_pmi": (["NIFTY (minor)"], "PMI rising → growth confidence.", "PMI falling → growth worries.", [r"\bPMI\b"]),
    "in_gst": (["Consumption (minor)"], "Strong collections → consumption read positive.", "Weak collections.", [r"\bGST\b"]),
    "in_auto": (["NIFTY Auto"], "Strong dispatches → auto stocks up.", "Weak numbers → auto stocks down.",
                [r"auto sales", r"(car|vehicle|two-wheeler) sales"]),
    "fomc": (["FII flows", "NIFTY IT", "USD/INR", "Metals"],
             "Dovish Fed → dollar weakens, FII money flows to India; IT mixed (rupee).",
             "Hawkish Fed → dollar and US yields up, FII selling, emerging markets gap down.",
             [r"\bFed\b", r"FOMC", r"Powell", r"US Federal Reserve", r"rate (cut|hike)"]),
    "fomc_strategy": (["Global sentiment"], "—", "—", [r"FOMC"]),
    "us_cpi": (["FII flows", "NIFTY IT", "GIFT Nifty (overnight)"],
               "Softer US inflation → rate-cut odds up → risk-on, NIFTY gap-up next morning.",
               "Hot US inflation → yields and dollar up → FII outflows, gap-down risk.",
               [r"US (CPI|inflation)", r"consumer prices"]),
    "us_ppi": (["Global sentiment"], "Soft PPI → risk-on.", "Hot PPI → yields up.", [r"\bPPI\b", r"producer prices"]),
    "us_nfp": (["FII flows", "NIFTY IT", "Monday's open"],
               "Cooling jobs (not collapsing) → rate-cut hopes → risk-on.",
               "Very strong jobs → fewer cuts → dollar up; very weak → recession fears.",
               [r"payrolls", r"jobs report", r"\bNFP\b", r"unemployment rate"]),
    "us_gdp": (["Global sentiment"], "Solid growth → risk-on.", "Weak growth → risk-off.", [r"US GDP", r"US economy"]),
    "expiry_weekly": (["NIFTY options"],
                      "Expiry pin: price tends to gravitate toward max pain / the biggest OI strikes.",
                      "A break of the OI walls forces writers to cover → fast, one-way moves late in the day.",
                      []),
    "expiry_monthly": (["NIFTY, BANK NIFTY & stock F&O"],
                       "Rollovers: watch whether longs or shorts roll to next month (rollover % + price).",
                       "Large unwinding into the close can whipsaw the last hour.", []),
    "holiday": (["Market closed"], "—", "—", []),
    "results_heavy": (["The stock", "Its index (heavy weight)"],
                      "Profit / margin beat + firm guidance → stock gaps up and lifts its index.",
                      "Miss or weak guidance → gap down; heavyweights drag the whole index.", []),
    "results": (["The stock", "Its sector"],
                "Beat → stock up; matters for the index only if several big names report together.",
                "Miss → stock down.", []),
}

STOCK_NOTE = {
    "HDFCBANK": "largest BANK NIFTY weight and a top-2 NIFTY weight",
    "ICICIBANK": "No. 2 in BANK NIFTY, top-3 in NIFTY",
    "RELIANCE": "a top-3 NIFTY weight (energy / telecom / retail)",
    "INFY": "NIFTY IT bellwether", "TCS": "NIFTY IT bellwether",
    "SBIN": "largest PSU bank — moves BANK NIFTY and PSU banks",
    "KOTAKBANK": "a big BANK NIFTY weight", "AXISBANK": "a big BANK NIFTY weight",
    "BHARTIARTL": "a top NIFTY weight (telecom)", "LT": "capital-goods bellwether",
    "ITC": "a top FMCG weight", "BAJFINANCE": "NBFC bellwether",
}


def _tm(s: str | None) -> tuple[int, int] | None:
    """'10:00 AM IST' → (10, 0); None if no clock time."""
    if not s:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)", s, re.I)
    if not m:
        return None
    h, mi = int(m.group(1)) % 12, int(m.group(2))
    if m.group(3).upper() == "PM":
        h += 12
    return h, mi


def _reaction_day(ev_date: date, hhmm: tuple[int, int] | None, sessions: list[date]) -> date | None:
    """The session that prices the event: same day if released before 15:30 IST, else the next one."""
    if hhmm and (hhmm[0] * 60 + hhmm[1]) < 15 * 60 + 30:
        return ev_date if ev_date in sessions else next((d for d in sessions if d > ev_date), None)
    return next((d for d in sessions if d > ev_date), None)


def _move(df, d: date) -> dict | None:
    """Gap % and close-to-close % for session d."""
    if df is None or not len(df):
        return None
    rows = [(i, t) for i, t in enumerate(df.index) if t.date() == d]
    if not rows or rows[0][0] == 0:
        return None
    i = rows[0][0]
    pc, o, c = float(df["Close"].iloc[i - 1]), float(df["Open"].iloc[i]), float(df["Close"].iloc[i])
    return {"date": d, "gap_pct": round((o - pc) / pc * 100, 2), "change_pct": round((c - pc) / pc * 100, 2)}


def _headlines(items: list[dict], pats: list[str], limit: int = 3) -> list[dict]:
    if not pats:
        return []
    rx = re.compile("|".join(pats), re.I)
    return [{"title": n["title"], "source": n["source"], "published": n["published"], "link": n.get("link")}
            for n in items if rx.search(n["title"])][:limit]


def _verdict_stock(m: dict | None) -> str | None:
    if not m:
        return None
    ch = m["change_pct"]
    if ch >= 2:
        return f"Market LIKED it — stock {ch:+.1f}% (gap {m['gap_pct']:+.1f}%)"
    if ch <= -2:
        return f"Market DISLIKED it — stock {ch:+.1f}% (gap {m['gap_pct']:+.1f}%)"
    return f"Muted / in line — stock {ch:+.1f}%"


def _verdict_index(nifty: dict | None, bank: dict | None) -> str | None:
    if not nifty:
        return None
    s = f"NIFTY {nifty['change_pct']:+.2f}% (gap {nifty['gap_pct']:+.2f}%)"
    if bank:
        s += f", BANK NIFTY {bank['change_pct']:+.2f}%"
    return s + " on the session that priced it"


def build(now: datetime, days_ahead: int = 14, days_back: int = 5, holidays: set[date] | None = None,
          nifty_exp: list[date] | None = None, bank_exp: list[date] | None = None) -> dict:
    """
    {"today": [...], "upcoming": [...], "recent": [...]}: each event has
    what / when / impact / affects / if_better / if_worse / caution, and for
    released ones: reaction (index or stock move), verdict and headlines.
    """
    today = now.date()
    holidays = holidays or set()
    evs: list[dict] = []
    months = {(today.year, today.month)}
    end = today + timedelta(days=days_ahead)
    start = today - timedelta(days=days_back)
    months.add((end.year, end.month))
    months.add((start.year, start.month))
    for y, m in sorted(months):
        try:
            evs += cal.month_calendar(y, m, sorted(holidays), nifty_exp or [], bank_exp or [], [])
        except Exception as e:
            print(f"[WARN] event_impact calendar {y}-{m}: {e}")
    for e in evs:
        e["date"] = e["date"].isoformat() if isinstance(e["date"], date) else str(e["date"])[:10]
    evs = [e for e in evs if start.isoformat() <= e["date"] <= end.isoformat()]
    # Corporate results (Nifty 50 / Bank Nifty members) from NSE
    members = nse_data.get_index_constituents()
    raw = nse_data._fetch_json(f"/api/event-calendar?index=equities&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}") or []
    for r in raw:
        sym = r.get("symbol")
        if sym not in members or "result" not in (r.get("purpose") or "").lower():
            continue
        d = nse_data._parse_date(r.get("date"))
        if not d:
            continue
        heavy = sym in cal.HEAVYWEIGHTS
        info = cal.INFO["results_heavy" if heavy else "results"]
        evs.append({"date": d.isoformat(), "event": f"{sym} results — {(r.get('company') or sym).replace(' Limited', '')}",
                    "time": "after market hours (usual)", "impact": info[0], "market": info[1], "why": info[2],
                    "caution": info[3], "est": False, "source": "NSE event calendar",
                    "type": "results_heavy" if heavy else "results", "symbol": sym,
                    "indices": members[sym], "note": STOCK_NOTE.get(sym)})
    # Reactions for anything already out
    sessions: list[date] = []
    nifty = bank = None
    if any(e["date"] <= today.isoformat() for e in evs):
        nifty = md.get_bars("^NSEI", "1mo", "1d")
        bank = md.get_bars("^NSEBANK", "1mo", "1d")
        sessions = sorted({t.date() for t in nifty.index}) if nifty is not None else []
    items = news.fetch_indian_news(lookback_hours=24 * (days_back + 1), limit=300) if evs else []
    out = {"today": [], "upcoming": [], "recent": [], "as_of": now}
    for e in sorted(evs, key=lambda x: (x["date"], cal.IMPACT_ORDER.get(x["impact"], 3))):
        pb = PLAYBOOK.get(e["type"], (["—"], "—", "—", []))
        d = date.fromisoformat(e["date"])
        hhmm = _tm(e.get("time"))
        item = {**e, "affects": pb[0], "if_better": pb[1], "if_worse": pb[2]}
        released = d < today or (d == today and hhmm is not None and (now.hour, now.minute) >= hhmm)
        if e["type"].startswith("results") and d < today:
            released = True
        item["status"] = "released" if released else "upcoming"
        if released and e["type"] not in ("holiday", "expiry_weekly", "expiry_monthly", "fomc_strategy"):
            rd = _reaction_day(d, hhmm if not e["type"].startswith("results") else None, sessions)
            if e.get("symbol"):
                sb = md.get_bars(f"{e['symbol']}.NS", "1mo", "1d")
                mv = _move(sb, rd) if rd else None
                item["reaction"] = mv
                item["verdict"] = _verdict_stock(mv) or ("Reaction pending — prices next session" if not rd else None)
                pats = [re.escape(e["symbol"]), re.escape(e["event"].split(" — ")[-1].split()[0])]
                item["headlines"] = _headlines(items, pats)
            else:
                nm, bm = (_move(nifty, rd), _move(bank, rd)) if rd else (None, None)
                item["reaction"] = {"nifty": nm, "bank": bm}
                item["verdict"] = _verdict_index(nm, bm) or "Reaction pending — prices at the next session's open (watch GIFT Nifty)"
                item["headlines"] = _headlines(items, pb[3])
        bucket = "today" if d == today else "upcoming" if d > today else "recent"
        out[bucket].append(item)
    out["recent"] = out["recent"][::-1][:12]
    out["upcoming"] = out["upcoming"][:25]
    print(f"[OK] event_impact: {len(out['today'])} today, {len(out['upcoming'])} upcoming, {len(out['recent'])} recent")
    return out


def blackout(now: datetime, today_events: list[dict]) -> str | None:
    """A reason to block new entries around a HIGH-impact India event during market hours."""
    for e in today_events:
        if e.get("impact") != "HIGH" or "India" not in (e.get("market") or "") or e["type"].startswith("results"):
            continue
        hhmm = _tm(e.get("time"))
        if not hhmm:
            continue
        t = now.replace(hour=hhmm[0], minute=hhmm[1], second=0, microsecond=0)
        if t - timedelta(minutes=30) <= now <= t + timedelta(minutes=45):
            return f"{e['event']} at {e['time']} — no new entries from 30 min before to 45 min after"
    return None
