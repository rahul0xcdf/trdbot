"""
Event playbook for F&O stocks — the dated announcements of the next two
weeks, what to focus on in each, and which liquid F&O stocks usually go UP or
DOWN for each possible outcome.

  dates      modules/calendar_events.py (RBI, Fed, US / India data — curated
             official dates, rule-based estimates marked "est.") and NSE's
             board-meeting calendar for F&O stocks (results)
  outcomes   fixed playbooks below: the usual direction of the reaction for
             each outcome, by sector. They describe how Indian stocks have
             typically reacted, not a forecast of size.
  stocks     each sector's F&O names that are liquid today (radar liquidity A/B,
             not in the F&O ban), most-traded options first
  likely     Gemini reads the week's headlines and says what the market
             expects ("likely" / "possible" / "unlikely" per outcome). Without
             the AI, or without relevant news, it says so — never guessed.
  stories    developing news topics (AI, optional): "if X is announced →
             these stocks up / down", stocks limited to the liquid F&O list.

build(now, rows, results, use_ai) → {"events": [...], "stories": [...], "ai": bool}
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from modules import calendar_events as cal

# Sector baskets (F&O symbols as of Dec 2026; names not in today's F&O list drop out on their own).
THEMES: dict[str, tuple[str, list[str]]] = {
    "banks_pvt": ("Private banks", ["HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "FEDERALBNK",
                                    "IDFCFIRSTB", "AUBANK", "RBLBANK", "BANDHANBNK", "YESBANK"]),
    "banks_psu": ("PSU banks", ["SBIN", "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "INDIANB", "BANKINDIA"]),
    "nbfc": ("NBFCs / housing finance", ["BAJFINANCE", "SHRIRAMFIN", "CHOLAFIN", "MUTHOOTFIN", "LICHSGFIN",
                                         "PNBHOUSING", "LTF", "SBICARD", "PFC", "RECLTD", "ABCAPITAL", "BAJAJFINSV"]),
    "realty": ("Realty", ["DLF", "GODREJPROP", "LODHA", "OBEROIRLTY", "PRESTIGE", "PHOENIXLTD"]),
    "auto": ("Auto", ["MARUTI", "M&M", "TMPV", "BAJAJ-AUTO", "TVSMOTOR", "EICHERMOT", "HEROMOTOCO", "ASHOKLEY",
                      "HYUNDAI", "MOTHERSON", "BOSCHLTD", "SONACOMS"]),
    "it": ("IT services", ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTM", "PERSISTENT", "COFORGE", "MPHASIS",
                           "KPITTECH", "OFSS"]),
    "pharma": ("Pharma", ["SUNPHARMA", "DRREDDY", "CIPLA", "DIVISLAB", "LUPIN", "AUROPHARMA", "ZYDUSLIFE",
                          "TORNTPHARM", "GLENMARK", "MANKIND", "ALKEM", "BIOCON", "LAURUSLABS"]),
    "fmcg": ("FMCG", ["HINDUNILVR", "ITC", "NESTLEIND", "BRITANNIA", "TATACONSUM", "DABUR", "MARICO", "VBL"]),
    "metals": ("Metals", ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "JINDALSTEL", "NMDC", "NATIONALUM",
                          "HINDZINC", "COALINDIA", "SAIL"]),
    "capgoods": ("Capital goods / defence", ["LT", "BEL", "HAL", "SIEMENS", "ABB", "BHEL", "CGPOWER", "CUMMINSIND",
                                             "POLYCAB", "BDL", "MAZDOCK", "KEI"]),
    "power": ("Power / utilities", ["NTPC", "POWERGRID", "TATAPOWER", "ADANIPOWER", "JSWENERGY", "ADANIGREEN"]),
    "cement": ("Cement", ["ULTRACEMCO", "AMBUJACEM", "GRASIM", "SHREECEM"]),
    "omc": ("Oil marketing (gain on cheaper crude)", ["BPCL", "HINDPETRO", "IOC"]),
    "upstream": ("Oil producers (gain on costlier crude)", ["ONGC", "OIL", "RELIANCE"]),
    "capmkt": ("Capital-market stocks", ["BSE", "MCX", "ANGELONE", "CDSL", "CAMS", "HDFCAMC", "NAM-INDIA",
                                         "MOTILALOFS", "KFINTECH", "360ONE"]),
    "consumer": ("Consumer / retail", ["TITAN", "TRENT", "DMART", "ASIANPAINT", "HAVELLS", "VOLTAS", "DIXON",
                                       "ETERNAL", "KALYANKJIL"]),
    "telecom": ("Telecom", ["BHARTIARTL", "IDEA", "INDUSTOWER"]),
}

# type → (what to focus on, [(outcome, summary, up themes, down themes), ...])
PLAYS: dict[str, tuple[str, list[tuple[str, str, list[str], list[str]]]]] = {
    "rbi": ("The repo-rate decision, the stance (neutral / accommodative), any CRR or liquidity step, and the "
            "new inflation and growth forecasts. Decision 10 AM, Governor's press conference ~12 PM.",
            [("Rate cut or dovish tone",
              "Cheaper loans: NBFCs, realty and autos usually rally first; PSU banks gain on bond prices. Big private "
              "banks can lag — a cut squeezes their lending margins.",
              ["nbfc", "realty", "auto", "banks_psu"], []),
             ("Hold, as expected",
              "Usually a non-event: a fast spike both ways in the first 30 minutes, then option premiums drop "
              "(IV crush). Trade the 15-min structure after 10:45, not the headline.",
              [], []),
             ("Hold with a hawkish tone (or a hike)",
              "Rate-cut hopes fade: NBFCs, realty and autos fall hardest, BANK NIFTY under pressure. Money rotates "
              "into defensives.",
              ["it", "pharma", "fmcg"], ["nbfc", "realty", "auto", "banks_psu"]),
             ("CRR cut / big liquidity injection",
              "Frees bank money for lending — banks rally even without a repo cut.",
              ["banks_pvt", "banks_psu"], [])]),
    "fomc": ("The Fed's rate decision, the 'dot plot' (how many cuts ahead) and the Fed chair's press conference. "
             "Lands after midnight IST — India reacts at the next open (watch GIFT Nifty).",
             [("Cut or dovish (more cuts ahead)",
               "Weaker dollar → foreign money flows into India: banks, metals and realty gain; IT can lag as the "
               "rupee strengthens.",
               ["banks_pvt", "metals", "realty"], ["it"]),
              ("As expected",
               "Little change; the gap at the open fades within the first hour.", [], []),
              ("Hawkish (fewer cuts)",
               "Stronger dollar, foreign selling: banks, metals and realty fall; IT and pharma (dollar earners) hold up.",
               ["it", "pharma"], ["banks_pvt", "metals", "realty"])]),
    "us_cpi": ("US inflation vs forecast, especially 'core' CPI month-on-month — it moves Fed rate-cut odds. "
               "~7 PM IST: India reacts next morning.",
               [("Softer than expected",
                 "Rate-cut odds rise → risk-on gap-up: banks and metals lead.", ["banks_pvt", "metals"], ["it"]),
                ("Hotter than expected",
                 "Yields and dollar up → foreign outflow risk: banks and metals fall; IT and pharma hold up.",
                 ["it", "pharma"], ["banks_pvt", "metals"])]),
    "us_nfp": ("US jobs added and the unemployment rate vs forecast. Friday ~7 PM IST: Monday's open carries it.",
               [("Cooling, not collapsing",
                 "Rate-cut hopes → risk-on: banks, metals up.", ["banks_pvt", "metals"], []),
                ("Very strong",
                 "Fewer Fed cuts → dollar up: banks and metals soft; IT gains on the rupee.", ["it"], ["banks_pvt", "metals"]),
                ("Very weak",
                 "US recession fear: IT (US revenue) and metals fall; FMCG and pharma hold up.", ["fmcg", "pharma"],
                 ["it", "metals"])]),
    "in_cpi": ("India retail inflation vs forecast — it sets RBI rate-cut odds. ~4 PM, after the close: the reaction "
               "is the next morning's gap.",
               [("Lower than expected",
                 "Rate-cut hopes → rate-sensitives up next morning.", ["nbfc", "realty", "auto", "banks_psu"], []),
                ("Higher than expected",
                 "Cut hopes fade → rate-sensitives down.", [], ["nbfc", "realty", "auto"])]),
    "in_gdp": ("Quarterly GDP growth vs estimates (and the private-investment number). ~4 PM: next-morning gap.",
               [("Above estimates",
                 "Cyclicals gap up: capital goods, banks, cement, metals.", ["capgoods", "banks_pvt", "cement", "metals"], []),
                ("Below estimates",
                 "Rotation into defensives; rate-cut hopes rise (NBFCs can hold).", ["fmcg", "pharma"],
                 ["capgoods", "cement", "metals"])]),
    "in_auto": ("Monthly sales (dispatches) of the big auto makers — released through the 1st of the month.",
                [("Strong numbers", "The reporting auto stocks gap up; ancillaries follow.", ["auto"], []),
                 ("Weak numbers", "Auto stocks slip; check each company's own figure.", [], ["auto"])]),
    "budget": ("Capex allocation, fiscal deficit target and any change to taxes on markets (STT, capital gains).",
               [("Capex push, deficit on track",
                 "PSU, defence, railways, capital goods and banks rally.", ["capgoods", "banks_psu", "power", "cement"], []),
                ("Higher taxes on markets",
                 "Broad sell-off; capital-market stocks hit hardest.", [], ["capmkt", "banks_pvt"]),
                ("Fiscal slippage",
                 "Bond yields up → banks and rate-sensitives fall.", [], ["banks_psu", "nbfc", "realty"])]),
}

LIKELY = ("likely", "possible", "unlikely")
NEWS_KEYS = {  # headline patterns per event type (event_impact.PLAYBOOK reuses the same idea)
    "rbi": [r"\bRBI\b", r"repo", r"monetary policy", r"\bMPC\b", r"rate cut", r"Malhotra"],
    "fomc": [r"\bFed\b", r"FOMC", r"Powell", r"Federal Reserve"],
    "us_cpi": [r"US (CPI|inflation)", r"consumer prices"],
    "us_nfp": [r"payrolls", r"jobs report", r"\bNFP\b"],
    "in_cpi": [r"\bCPI\b", r"retail inflation"],
    "in_gdp": [r"\bGDP\b", r"growth (rate|data|print)"],
    "in_auto": [r"auto sales", r"(car|vehicle|two-wheeler|tractor) sales"],
    "budget": [r"budget", r"fiscal deficit"],
}


def _liquid(rows: dict) -> dict[str, dict]:
    return {s: r for s, r in rows.items() if r.get("eligible")}


def theme_stocks(theme: str, liquid: dict[str, dict], n: int = 4, exclude: set[str] | None = None) -> list[str]:
    """The theme's liquid F&O names, most-traded options first."""
    names = [s for s in THEMES.get(theme, ("", []))[1] if s in liquid and s not in (exclude or set())]
    names.sort(key=lambda s: -(((liquid[s].get("opt") or {}).get("premium_cr")) or 0))
    return names[:n]


def _side(themes: list[str], liquid: dict) -> list[dict]:
    return [{"theme": t, "label": THEMES[t][0], "stocks": theme_stocks(t, liquid)} for t in themes
            if t in THEMES and theme_stocks(t, liquid)]


def theme_of(sym: str) -> str | None:
    return next((t for t, (_, names) in THEMES.items() if sym in names), None)


def macro_events(today: date, days: int = 14, holidays: list[date] | None = None) -> list[dict]:
    evs = []
    end = today + timedelta(days=days)
    for y, m in sorted({(today.year, today.month), (end.year, end.month)}):
        try:
            evs += cal.month_calendar(y, m, sorted(holidays or []))
        except Exception as e:
            print(f"[WARN] event_playbook calendar {y}-{m}: {e}")
    out, seen = [], set()
    for e in sorted(evs, key=lambda e: (e["date"], cal.IMPACT_ORDER[e["impact"]])):
        if not (today <= e["date"] <= end) or e["type"] not in PLAYS:
            continue
        key = (e["type"], e["date"])
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def build(now: datetime, rows: dict, results: dict[str, dict] | None = None, use_ai: bool = True,
          days: int = 14, holidays: list[date] | None = None, headlines: list[dict] | None = None) -> dict:
    """
    rows:    stocks.build()'s per-stock facts ({SYMBOL: {eligible, opt: {premium_cr}, sector, ...}})
    results: {SYMBOL: {date, what}} — F&O board meetings (stocks.results_calendar)
    """
    today = now.date()
    liquid = _liquid(rows)
    events = []
    for e in macro_events(today, days, holidays):
        focus, cases = PLAYS[e["type"]]
        events.append({
            "id": f"{e['type']}-{e['date']:%Y%m%d}", "date": e["date"].isoformat(), "time": e.get("time"),
            "event": e["event"], "type": e["type"], "impact": e["impact"], "est": e["est"], "focus": focus,
            "cases": [{"name": n, "summary": sm, "up": _side(up, liquid), "down": _side(dn, liquid), "likely": None}
                      for n, sm, up, dn in cases],
            "expect": None,
        })
    # F&O results in the window (liquid names only), with sector peers that usually move in sympathy
    for sym, ev in sorted((results or {}).items(), key=lambda kv: kv[1]["date"]):
        if sym not in liquid or "result" not in (ev.get("what") or "").lower():
            continue
        d = date.fromisoformat(ev["date"])
        if not (today <= d <= today + timedelta(days=days)):
            continue
        th = theme_of(sym)
        peers = theme_stocks(th, liquid, 3, exclude={sym}) if th else []
        events.append({
            "id": f"results-{sym}-{d:%Y%m%d}", "date": d.isoformat(), "time": "usually after market hours",
            "event": f"{sym} results", "type": "results", "symbol": sym, "impact": "MEDIUM", "est": False,
            "focus": ("Profit margins and the management's guidance matter more than the headline profit. Option "
                      "premiums usually collapse the morning after (IV crush) — an option buyer needs a big move."),
            "cases": [{"name": "Beat with firm guidance", "summary": f"{sym} gaps up; sector peers often follow.",
                       "up": [{"theme": "stock", "label": sym, "stocks": [sym]}] +
                             ([{"theme": th, "label": f"{THEMES[th][0]} peers", "stocks": peers}] if peers else []),
                       "down": [], "likely": None},
                      {"name": "Miss or weak guidance", "summary": f"{sym} gaps down; peers can slip in sympathy.",
                       "up": [], "down": [{"theme": "stock", "label": sym, "stocks": [sym]}] +
                                         ([{"theme": th, "label": f"{THEMES[th][0]} peers", "stocks": peers}] if peers else []),
                       "likely": None}],
            "expect": None,
        })
    events.sort(key=lambda e: (e["date"], cal.IMPACT_ORDER.get(e["impact"], 3)))
    events = events[:12]
    out = {"events": events, "stories": [], "ai": False, "as_of": now}
    if not use_ai or not (events or headlines):
        return out
    try:
        from modules import ai_engine, news
        items = headlines if headlines is not None else news.fetch_indian_news(lookback_hours=96, limit=200)
    except Exception as e:
        print(f"[WARN] event_playbook news: {e}")
        return out
    facts = {"today": today.isoformat(), "events": [], "liquid_fo_stocks": sorted(liquid),
             "headlines": [f"{(h.get('published') or '')[:16]} {h['title']}" for h in items[:120]]}
    for e in events:
        pats = NEWS_KEYS.get(e["type"]) or ([re.escape(e["symbol"])] if e.get("symbol") else [])
        rx = re.compile("|".join(pats), re.I) if pats else None
        rel = [h["title"] for h in items if rx and rx.search(h["title"])][:12]
        facts["events"].append({"id": e["id"], "event": e["event"], "date": e["date"],
                                "outcomes": [c["name"] for c in e["cases"]], "related_headlines": rel})
    ai = ai_engine.event_playbook(facts)
    if not ai:
        return out
    out["ai"] = True
    out["model"] = ai.get("model")
    by_id = ai.get("events") or {}
    for e in events:
        a = by_id.get(e["id"]) or {}
        if a.get("expect"):
            e["expect"] = str(a["expect"]).strip()[:240]
        odds = a.get("odds") or {}
        for c in e["cases"]:
            v = str(odds.get(c["name"], "")).lower().strip()
            c["likely"] = v if v in LIKELY else None
    for s in (ai.get("stories") or [])[:4]:
        cases = []
        for c in (s.get("cases") or [])[:3]:
            up = [x for x in (c.get("up") or []) if x in liquid][:5]
            dn = [x for x in (c.get("down") or []) if x in liquid][:5]
            if not (up or dn):
                continue
            lk = str(c.get("likely", "")).lower().strip()
            cases.append({"name": str(c.get("name") or "").strip()[:80], "summary": str(c.get("summary") or "").strip()[:220],
                          "up": [{"theme": "ai", "label": "", "stocks": up}] if up else [],
                          "down": [{"theme": "ai", "label": "", "stocks": dn}] if dn else [],
                          "likely": lk if lk in LIKELY else None})
        if cases and s.get("topic"):
            out["stories"].append({"topic": str(s["topic"]).strip()[:90], "when": str(s.get("when") or "").strip()[:60] or None,
                                   "focus": str(s.get("focus") or "").strip()[:200] or None, "cases": cases})
    return out


SHORT = {"banks_pvt": "pvt banks", "banks_psu": "PSU banks", "nbfc": "NBFCs", "realty": "realty", "auto": "auto",
         "it": "IT", "pharma": "pharma", "fmcg": "FMCG", "metals": "metals", "capgoods": "cap goods", "power": "power",
         "cement": "cement", "omc": "OMCs", "upstream": "oil producers", "capmkt": "cap-market", "consumer": "consumer",
         "telecom": "telecom"}


def _groups(groups: list[dict], per: int = 2, max_groups: int = 2) -> str:
    """'NBFCs SHRIRAMFIN, BAJFINANCE · realty DLF, LODHA' — a couple of names per sector."""
    parts = []
    for g in groups[:max_groups]:
        names = ", ".join(g["stocks"][:per])
        lab = SHORT.get(g["theme"], "" if g["theme"] in ("stock", "ai") else g["label"])
        if g["theme"] == "stock":
            parts.append(names)
        elif g["label"].endswith("peers"):
            parts.append(f"peers {names}")
        else:
            parts.append(f"{lab} {names}".strip())
    return " · ".join(parts)


def _case_name(n: str) -> str:
    return n if len(n) > 1 and n[1].isupper() else n[:1].lower() + n[1:]


def telegram_lines(pb: dict | None, max_events: int = 3, days: int = 10, today: date | None = None,
                   max_cases: int = 2) -> list[str]:
    """The playbook in a few phone lines: the most important events of the next `days` days."""
    import html
    esc = lambda s: html.escape(str(s or ""), quote=False)  # noqa: E731
    if not pb or not (pb.get("events") or pb.get("stories")):
        return []
    today = today or date.today()
    soon = [e for e in pb.get("events") or [] if date.fromisoformat(e["date"]) <= today + timedelta(days=days)]
    soon.sort(key=lambda e: (cal.IMPACT_ORDER.get(e["impact"], 3), e["date"]))
    pick = sorted(soon[:max_events], key=lambda e: e["date"])
    out = ["📅 <b>Events to watch — what moves which stocks</b>"]
    for e in pick:
        d = date.fromisoformat(e["date"])
        t = re.sub(r"\s*\(.*?\)", "", (e.get("time") or "").replace(" IST", ""))
        when = f"{d:%a %d %b}" + (f" {t}" if t and len(t) <= 9 else "") + (" (est.)" if e.get("est") else "")
        name = re.sub(r"\s*\(.*?\)", "", e["event"])
        out.append(f"<b>{esc(when)} · {esc(name)}</b>")
        first = re.split(r"(?<=\.)\s+", e.get("focus") or "")[0]
        if first:
            out.append(f"Focus: {esc(first if len(first) <= 120 else first[:120].rsplit(' ', 1)[0] + '…')}")
        if e.get("expect"):
            out.append(f"<i>Market expects: {esc(e['expect'][:150])}</i>")
        rank = {"likely": 0, "possible": 1, None: 2, "unlikely": 3}
        cases = sorted([c for c in e["cases"] if c["up"] or c["down"] or c.get("likely") == "likely"],
                       key=lambda c: rank.get(c.get("likely"), 2))[:max_cases]
        for c in sorted(cases, key=lambda c: e["cases"].index(c)):
            lk = f" [{c['likely']}]" if c.get("likely") else ""
            ups, dns = _groups(c["up"]), _groups(c["down"])
            if not ups and not dns:
                if c.get("likely") == "likely":
                    first = re.split(r"(?<=[.:])\s+", c["summary"])[0][:110]  # outside the f-string: Python 3.11
                    out.append(f"• If {esc(_case_name(c['name']))}{esc(lk)}: {esc(first)}")
                continue
            move = "  ".join(x for x in ((f"↑ {ups}" if ups else ""), (f"↓ {dns}" if dns else "")) if x)
            out.append(f"• If {esc(_case_name(c['name']))}{esc(lk)}: {esc(move)}")
    for st in (pb.get("stories") or [])[:1]:
        c = st["cases"][0]
        move = "  ".join(x for x in ((f"↑ {_groups(c['up'], 4)}" if c["up"] else ""),
                                     (f"↓ {_groups(c['down'], 4)}" if c["down"] else "")) if x)
        out.append(f"📰 <b>{esc(st['topic'])}</b>" + (f" ({esc(st['when'])})" if st.get("when") else ""))
        out.append(f"• If {esc(_case_name(c['name']))}: {esc(move)}")
    return out if len(out) > 1 else []
