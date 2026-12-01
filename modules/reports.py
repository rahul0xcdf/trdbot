"""
Scheduled Telegram reports (Mon–Fri, IST) for NIFTY 50 and BANK NIFTY:

  premarket  8:45 AM — global & Indian factors, previous-session price action,
                       levels, Scenario A (bullish) / B (bearish) / C (no-trade),
                       ATM-vs-ITM option comparison, final trade-plan table
  midday    11:45 AM — what the morning actually did (opening range, VWAP,
                       structure, breakouts / failed breakouts, OI, sectors),
                       what the morning plan did, the three after-12 scenarios
                       and HOLD / BOOK / TRAIL / EXIT / WAIT / ENTER
  evening    6:00 PM — full daily wrap: where buyers / sellers entered, VWAP,
                       false breakouts, candles, structure, tomorrow's levels
                       and plans, one trading lesson, upcoming dates
  monthly    first trading day of the month (sent with the pre-market
                       report) — volatility event calendar

Telegram gets a SHORT version of each report — one phone screen: the mood,
a small NIFTY / BANK NIFTY table, the one trade (or why there is none) and
one line of context. No capital / equity figures. The full analysis (all
scenarios, levels, option comparison) goes to the website via `data["web"]`.
All levels, triggers, stops, targets, strikes and sizes come from
modules/planner.py (fixed rules); Gemini only explains them in plain words
and is optional. Numbers are never made up.
Each builder returns (message_html, data).
"""

import html
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from modules import ai_engine, calendar_events, levels as lv, market_data, news, nse_data, planner
from modules import options as opt
from modules.telegram import IST

PLAN_PATH = Path("data/day_plan.json")
KEYS = ("NIFTY", "BANKNIFTY")


# ── Small formatting helpers ──────────────────────────────────────────────────

def _dot(pct) -> str:
    if pct is None:
        return "⚪"
    return "🟢" if pct > 0 else "🔴" if pct < 0 else "⚪"


def _n(x, d: int = 2) -> str:
    return "n/a" if x is None else f"{x:,.{d}f}"


def _f(x) -> str:  # index level, whole points
    return "n/a" if x is None else f"{x:,.0f}"


def _pct(x) -> str:
    return "n/a" if x is None else f"{x:+.2f}%"


def _signed(x, d: int = 2) -> str:
    return "n/a" if x is None else f"{x:+,.{d}f}"


def _esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def _day(date_str: str | None, fmt: str = "%a %d %b") -> str:
    d = nse_data._parse_date(date_str or "")
    return d.strftime(fmt) if d else (date_str or "n/a")


def _now_label(now: datetime | None = None) -> str:
    return (now or datetime.now(IST)).strftime("%a %d %b %Y · %I:%M %p IST")


def _tm(ts) -> str:
    try:
        return ts.strftime("%I:%M %p").lstrip("0")
    except Exception:
        return "n/a"


# ── Telegram layout (short, phone-sized) ─────────────────────────────────────

def _table(rows: list[tuple], head: tuple = ("", "NIFTY", "BANKNIFTY")) -> str:
    """A small aligned <pre> table (≤ ~30 characters wide, fits a phone)."""
    rows = [tuple("" if v is None else str(v) for v in r) for r in [head] + rows]
    w = [max(len(r[i]) for r in rows) for i in range(len(head))]
    out = []
    for r in rows:
        cells = [r[0].ljust(w[0])] + [r[i].rjust(w[i]) for i in range(1, len(r))]
        out.append(html.escape("  ".join(cells).rstrip(), quote=False))
    return "<pre>" + "\n".join(out) + "</pre>"


def _first(text: str | None, n: int = 1) -> str:
    """The first n sentences."""
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return " ".join(parts[:n]).strip()


def _brief(text: str | None, n: int = 120) -> str:
    t = (text or "").strip()
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"


_MONEY = re.compile(r"capital|daily loss limit|per-trade|₹", re.I)


def _no_capital(text: str | None) -> str:
    """Telegram never shows capital / money-rule figures: a sizing reason becomes a plain phrase."""
    t = (text or "").strip()
    if not _MONEY.search(t):
        return t
    head = re.split(r",? but ", t, maxsplit=1)[0] if " but " in t else ""
    tail = "1 lot doesn't fit your money settings (details on the website)"
    return f"{head}, but {tail}" if head and not _MONEY.search(head) else tail[0].upper() + tail[1:]


def _prem(x) -> str:
    if x is None:
        return "n/a"
    return f"₹{x:,.0f}" if x >= 20 else f"₹{x:.1f}"


def _mood(b: str | None) -> str:
    return {"Bullish": "🟢 Bullish", "Bearish": "🔴 Bearish"}.get(b or "", "🟡 Neutral")


def _vix_word(v: float) -> str:
    return "very calm" if v < 12 else "calm" if v < 16 else "elevated" if v < 20 else "HIGH — trade small"


def _market_line(vix_row: dict | None, fii: dict | None, vix: bool = True) -> str:
    parts = []
    v = (vix_row or {}).get("last")
    if vix and v is not None:
        parts.append(f"VIX {v:.1f} ({_vix_word(v)})")
    for k, lab in (("fii_net_buy_sell", "FII"), ("dii_net_buy_sell", "DII")):
        if (fii or {}).get(k) is not None:
            parts.append(f"{lab} {_signed(fii[k], 0)} cr")
    return " · ".join(parts)


def _allowed(sc: dict | None, bias: str) -> bool:
    """A usable setup on a side the decision engine would take (never against the bias)."""
    if not planner._usable(sc):
        return False
    return not ((bias == "Bullish" and sc["side"] == "bear") or (bias == "Bearish" and sc["side"] == "bull"))


def _level_rows(plans: dict, biases: dict) -> list[tuple]:
    def lvl(k, side):
        sc = (plans.get(k) or {}).get(side)
        return _f(sc["entry"]) if _allowed(sc, (biases.get(k) or {}).get("bias", "Neutral")) else "—"
    return [("Bias", *[(biases.get(k) or {}).get("bias", "n/a") for k in KEYS]),
            ("Buy above", *[lvl(k, "bull") for k in KEYS]),
            ("Sell below", *[lvl(k, "bear") for k in KEYS])]


def _short_name(k: str) -> str:
    return "NIFTY" if k == "NIFTY" else "BANKNIFTY"


def _trade_block(dec: dict, title: str, plans: dict | None = None) -> list[str]:
    """The one trade: option, qty, entry / stop / target (premium + index level), when to enter.
    `plans` = {index: {"bull": sc, "bear": sc}} — used to name the other side when there is no bias."""
    best = dec.get("best")
    if not best:
        out = [f"⛔ <b>{title}: NO TRADE</b>"]
        if dec.get("reason"):
            out.append(f"<i>{_esc(_brief(_first(_no_capital(dec['reason'])), 170))}</i>")
        return out
    _, k, side, sc = best
    o = sc["option"]
    p, sz = o["premiums"], o["size"]
    up = side == "bull"
    rows = [("Entry", _prem(p["entry"]), _f(sc["entry"])),
            ("Stop", _prem(p["stop"]), _f(sc["stop"])),
            ("Target", _prem(p["t1"]), _f(sc["t1"])),
            ("Qty", f"{sz['lots']} lot", f"{sz['lots'] * o['lot']} qty")]
    if sc.get("how") == "pullback":
        when = f"Enter on a pullback to VWAP near {_f(sc['entry'])} that holds."
    else:
        when = (f"Enter only after a 15-min close {'above' if up else 'below'} {_f(sc['entry'])}, "
                "then a retest that holds.")
    out = [f"✅ <b>{title}: BUY {_esc(o['name'])}</b> <i>({dec['confidence'].lower()} confidence)</i>",
           _table(rows, head=("", "Option", _short_name(k))), when]
    if dec.get("action", "").startswith("WAIT FOR BREAKOUT"):
        other = ((plans or {}).get(k) or {}).get("bear" if up else "bull")
        if planner._usable(other):
            out.append(f"No clear bias — or <b>BUY {'PE' if up else 'CE'}</b> instead if {_short_name(k)} closes "
                       f"{'below' if up else 'above'} {_f(other['entry'])} first. Take only the side that triggers.")
        else:
            out.append("No clear bias — take it only if this side triggers.")
    elif dec.get("reason"):  # e.g. high VIX warning
        out.append(f"<i>⚠️ {_esc(_brief(_first(_no_capital(dec['reason'])), 150))}</i>")
    return out


_STATUS_SHORT = {
    "triggered, no retest": "triggered, no retest — don't chase",
    "open": "in the trade",
    "T1 hit": "✅ target 1 hit — book half, stop to cost",
    "T1 hit, rest stopped at entry": "✅ target 1 hit, rest closed at cost",
    "T2 hit": "✅ target 2 hit — done",
    "stopped out": "❌ stopped out — done for this side",
}


def _trend_word(i: dict) -> str:
    dt = i.get("day_type") or ""
    if "trending up" in dt:
        return "up"
    if "trending down" in dt:
        return "down"
    if "choppy" in dt:
        return "choppy"
    if "range" in dt:
        return "range"
    return "drift " + ("up" if i.get("above_vwap") else "down")


def _action_words(a: str) -> str:
    return a.replace("ENTER: ", "").replace(" (only on confirmation)", " on confirmation")


# ── Data gathering ────────────────────────────────────────────────────────────

def _next_trading_day(d: date, holidays: set[date]) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5 or d in holidays:
        d += timedelta(days=1)
    return d


def _chain_for(key: str, ref_day: date) -> dict | None:
    """Chain for the expiry we'd actually trade (rolls off expiry day), with the
    nearest expiry's PCR / OI walls as the positioning summary."""
    cfg = planner.INDICES[key]
    exps = nse_data.get_expiries(cfg["nse"])
    if not exps:
        return None
    expiry, dte, note = opt.choose_expiry(exps, ref_day, cfg["min_dte"])
    ch = nse_data.get_chain(cfg["nse"], expiry, exps)
    if not ch:
        return None
    ch.update(dte=dte, expiry_note=note, summary_expiry=expiry)
    if expiry != exps[0]:
        near = nse_data.get_chain(cfg["nse"], exps[0], exps)
        if near and near.get("summary"):
            ch["summary"], ch["summary_expiry"] = near["summary"], exps[0]
    return ch


def _gather(mode: str, now: datetime) -> dict:
    board = nse_data.get_index_board() or {}
    vix_row = board.get("INDIA VIX") or {}
    vix = vix_row.get("last")
    holidays = {d for h in nse_data.get_trading_holidays() if (d := nse_data._parse_date(h["date"]))}
    ref_day = _next_trading_day(now.date(), holidays) if mode == "eod" else now.date()
    snaps = {}
    for key in KEYS:
        cfg = planner.INDICES[key]
        b = market_data.get_index_bundle(cfg["yf"], cfg["proxy"])
        ch = _chain_for(key, ref_day)
        fut = nse_data.get_index_futures(cfg["nse"]) if mode != "pre" else None
        snaps[key] = planner.snapshot(key, b["daily"], b["intra"], b["proxy"], now, mode,
                                      chain=ch, futures=fut, vix=vix)
    return {"board": board, "vix_row": vix_row, "vix": vix, "snaps": snaps, "holidays": holidays,
            "fii": nse_data.get_fii_dii_data(), "sectors": nse_data.get_sector_indices() or [],
            "now": now, "ref_day": ref_day}


# ── Shared helpers ────────────────────────────────────────────────────────────

def _cue(cues: list[dict], label: str) -> dict | None:
    return next((c for c in cues if c["label"] == label), None)


def _setup_name(k: str, sc: dict) -> str:
    how = sc.get("how", "breakout")
    side = "Bullish" if sc["side"] == "bull" else "Bearish"
    if how == "pullback":
        return f"{planner.INDICES[k]['label']} {side} — VWAP pullback near {_f(sc['entry'])}"
    return (f"{planner.INDICES[k]['label']} {side} — {'breakout' if sc['side'] == 'bull' else 'breakdown'}"
            f"-retest of {_f(sc['entry'])}")


def _compact(sc: dict | None) -> dict | None:
    if not sc or sc.get("entry") is None:
        return {"valid": False, "reason": (sc or {}).get("reason")}
    o = sc.get("option") or {}
    return {"side": sc["side"], "how": sc.get("how", "breakout"), "level": sc["entry"], "stop": sc["stop"],
            "t1": sc["t1"], "t2": sc["t2"], "rr1": sc["rr1"], "valid": sc.get("rr_ok"),
            "reason": sc.get("reason"), "option": o.get("name"),
            "lots": (o.get("size") or {}).get("lots")}


def _decision_facts(dec: dict) -> dict:
    best = dec.get("best")
    return {"market_bias": dec["market_bias"], "conflict": dec["conflict"], "action": dec["action"],
            "confidence": dec["confidence"], "reason": dec.get("reason"),
            "best": _setup_name(best[1], best[3]) if best else None}


# ── Day-plan persistence (pre-market → midday) ────────────────────────────────

def save_day_plan(now: datetime, plans: dict):
    out = {"date": now.date().isoformat(), "plans": {}}
    for k, p in plans.items():
        if not p.get("ok"):
            continue
        out["plans"][k] = {s: {f: p["scenarios"][s].get(f) for f in ("side", "entry", "stop", "t1", "t2", "rr1", "rr_ok")}
                           for s in ("bull", "bear")}
    try:
        PLAN_PATH.parent.mkdir(exist_ok=True)
        PLAN_PATH.write_text(json.dumps(out, indent=1, default=str))
    except Exception as e:
        print(f"[WARN] save_day_plan: {e}")


def load_day_plan(today: date) -> dict:
    try:
        raw = json.loads(PLAN_PATH.read_text())
        if raw.get("date") != today.isoformat():
            return {}
        return {k: {"ok": True, "scenarios": v, "source": "8:45 AM plan"} for k, v in raw["plans"].items()}
    except Exception:
        return {}


def _momentum_sectors(sectors: list[dict], n: int = 3) -> tuple[list[dict], list[dict]]:
    """Sectors up today AND over the week (building) vs down on both (fading)."""
    up = [s for s in sectors if (s.get("change_pct") or 0) > 0 and (s.get("week_pct") or 0) > 0]
    down = [s for s in sectors if (s.get("change_pct") or 0) < 0 and (s.get("week_pct") or 0) < 0]
    up.sort(key=lambda s: (s.get("week_pct") or 0) + (s.get("change_pct") or 0), reverse=True)
    down.sort(key=lambda s: (s.get("week_pct") or 0) + (s.get("change_pct") or 0))
    return up[:n], down[:n]


def _sector_line(sectors: list[dict], n: int = 2) -> str | None:
    if not sectors:
        return None
    r = sorted(sectors, key=lambda s: s.get("change_pct") or 0, reverse=True)
    strong = [s["sector"] for s in r[:n] if (s.get("change_pct") or 0) > 0]
    weak = [s["sector"] for s in r[::-1][:n] if (s.get("change_pct") or 0) < 0]
    parts = ([f"🟢 {', '.join(strong)}"] if strong else []) + ([f"🔴 {', '.join(weak)}"] if weak else [])
    return " · ".join(parts) or None


# ── 8:45 AM — Pre-market ──────────────────────────────────────────────────────

def build_premarket() -> tuple[str, dict]:
    now = datetime.now(IST)
    g = _gather("pre", now)
    gift = nse_data.get_gift_nifty()
    cues = market_data.get_global_cues()
    headlines = news.fetch_indian_news(lookback_hours=14)
    acct = planner.account()
    gift_pct = (gift or {}).get("change_pct")
    spx = _cue(cues, "S&P 500")
    fii = g["fii"] or {}
    today = now.date()
    todays = [e for e in nse_data.get_upcoming_events(days=0).get("results", [])
              if nse_data._parse_date(e["date"]) == today]
    exps = {k: ((g["snaps"][k]["chain"] or {}).get("expiries") or []) for k in KEYS}
    cal_today = [e for e in calendar_events.month_calendar(
        today.year, today.month, sorted(g["holidays"]), exps["NIFTY"], exps["BANKNIFTY"],
        [{"date": today, "symbol": e["symbol"]} for e in todays]) if e["date"] == today]

    plans, biases = {}, {}
    for k, snap in g["snaps"].items():
        plans[k] = planner.premarket_plan(snap, gift_pct, now, acct,
                                          spx_pct=(spx or {}).get("change_pct"),
                                          fii_net=fii.get("fii_net_buy_sell"))
        biases[k] = plans[k]["bias"] if plans[k].get("ok") else {"score": 0, "bias": "Neutral", "why": []}
    ok_plans = {k: p["scenarios"] for k, p in plans.items() if p.get("ok")}
    dec = planner.decide(ok_plans, biases, g["vix"], "pre")

    facts = {
        "gift_nifty": gift, "global": cues, "vix": g["vix_row"], "fii_dii": fii,
        "headlines": [h["title"] for h in headlines[:10]], "events_today": [e["event"] for e in cal_today],
        "indices": {k: {"prev": {x: (g["snaps"][k]["prev"] or {}).get(x) for x in ("close", "change_pct", "high", "low", "clv")},
                        "pattern": ((g["snaps"][k]["prev"] or {}).get("pattern") or {}).get("name"),
                        "structure": ((g["snaps"][k]["tech"] or {}).get("structure") or {}).get("label"),
                        "bias": biases[k], "expected_open": plans[k].get("expected_open"),
                        "bull": _compact((plans[k].get("scenarios") or {}).get("bull")),
                        "bear": _compact((plans[k].get("scenarios") or {}).get("bear"))} for k in KEYS},
        "decision": _decision_facts(dec),
    }
    ai = ai_engine.narrate("8:45 AM pre-market report", facts, {
        "global_read": "2-3 sentences: what the global and Indian factors (GIFT, US, Asia, crude, USD/INR, VIX, FII/DII, the most important headline) mean for today's open. Name what is unknown.",
        "nifty_read": "2 sentences on NIFTY: yesterday's price action and what must happen today before a trade.",
        "banknifty_read": "2 sentences on BANK NIFTY, same style; mention any conflict with NIFTY.",
        "beginner_tip": "1 sentence of practical risk advice for today specifically.",
    }) or {}

    lines = [f"🌅 <b>Pre-market · {now:%a %d %b}</b>", f"Mood: <b>{_mood(dec['market_bias'])}</b>"]
    if gift and gift_pct is not None:
        lines.append(f"GIFT Nifty {_pct(gift_pct)}"
                     + (f" → NIFTY opens ≈ {_f(gift['implied_open'])}" if gift.get("implied_open") else ""))
    ml = _market_line(g["vix_row"], fii)
    if ml:
        lines.append(ml)
    rows = [("Prev close", *[_f((g["snaps"][k]["prev"] or {}).get("close")) for k in KEYS])]
    rows += _level_rows({k: plans[k].get("scenarios") or {} for k in KEYS}, biases)
    lines += ["", _table(rows), ""] + _trade_block(dec, "Today", {k: plans[k].get("scenarios") or {} for k in KEYS})
    ctx = _first(ai.get("global_read")) or (headlines[0]["title"] if headlines else "")
    if ctx:
        lines += ["", f"📰 {_esc(_brief(ctx, 170))}"]
    for e in cal_today:
        if e["impact"] == "HIGH":
            lines.append(f"⚠️ {_esc(e['event'])}{' at ' + e['time'].replace(' IST', '') if e.get('time') else ''} "
                         "— no new trade until it's out")
    lines.append("<i>No trade before 9:45 AM. Not advice — check live prices.</i>")

    save_day_plan(now, plans)
    nifty_chain = (g["snaps"]["NIFTY"]["chain"] or {}).get("summary")
    return "\n".join(lines), {"nifty_chain": nifty_chain, "vix": g["vix_row"], "fii_dii": fii,
                              "plans": plans, "decision": dec,
                              # for modules/publish.py (website) — the same objects, no new numbers
                              "web": {"g": g, "plans": plans, "biases": biases, "decision": dec, "ai": ai,
                                      "acct": acct, "gift": gift, "cues": cues, "headlines": headlines,
                                      "events_today": cal_today}}


# ── 11:45 AM — Midday ─────────────────────────────────────────────────────────

def _morning_lines(mids: dict, snaps: dict) -> list[str]:
    out = []
    for k in KEYS:
        mp = mids.get(k)
        m = (mp or {}).get("morning")
        if not mp or not m or not m.get("ok") or not mp.get("status"):
            continue
        said = []
        for side, word in (("bull", "buy"), ("bear", "sell")):
            st = mp["status"].get(side) or {}
            s = st.get("status")
            if s in _STATUS_SHORT:
                extra = f" ({st['pnl_pts']:+,.0f} pts)" if s == "open" and st.get("pnl_pts") is not None else ""
                said.append(f"{word} {_STATUS_SHORT[s]}{extra}")
        out.append(f"{_short_name(k)}: " + ("; ".join(said) if said else "no trigger yet"))
    return out


def build_midday() -> tuple[str, dict]:
    now = datetime.now(IST)
    g = _gather("live", now)
    acct = planner.account()
    morning = load_day_plan(now.date())
    plans, biases, mids, actions = {}, {}, {}, {}
    for k, snap in g["snaps"].items():
        if snap.get("intraday") is None:
            continue
        m = morning.get(k)
        if not m and snap["today"]:
            m = planner.premarket_plan(snap, snap["today"]["gap_pct"], now, acct)
            if m.get("ok"):
                m["source"] = "rebuilt from today's actual open"
        mids[k] = planner.midday_plan(snap, now, acct, m)
        mids[k]["morning"] = m
        plans[k] = mids[k]["scenarios"]
        biases[k] = planner.score_bias(snap, use_today=True)
        actions[k] = mids[k]["action"]
    if not mids:
        msg = (f"🕚 <b>Midday · {now:%I:%M %p}</b>\n"
               "Today's intraday data is not available (market closed or data feed down). <b>NO TRADE</b>.")
        return msg, {"web": {"g": g, "unavailable": "today's intraday data is not available"}}
    dec = planner.decide(plans, biases, g["vix"], "live", actions)
    if dec.get("best"):
        dec["action"] = actions.get(dec["best"][1], dec["action"])

    facts = {"vix": g["vix_row"], "sectors": g["sectors"][:16],
             "indices": {k: {"open": snap["intraday"]["open"], "last": snap["intraday"]["last"],
                             "high": snap["intraday"]["high"], "low": snap["intraday"]["low"],
                             "vwap": snap["intraday"]["vwap"],
                             "vwap_behaviour": snap["intraday"]["vwap_behaviour"]["label"],
                             "day_type": snap["intraday"]["day_type"], "extended": snap["intraday"]["extended"],
                             "or30": snap["intraday"]["or30"],
                             "failed_breakouts": [(e["level"], e["price"]) for e in snap["intraday"]["failed"]],
                             "structure_15m": snap["intraday"]["struct_15m"]["label"],
                             "bias": biases[k], "action": actions[k],
                             "bull": _compact(plans[k]["bull"]), "bear": _compact(plans[k]["bear"])}
                         for k, snap in g["snaps"].items() if k in mids},
             "decision": _decision_facts(dec)}
    ai = ai_engine.narrate("11:45 AM midday report", facts, {
        "what_is_happening": "3-5 very simple sentences for a beginner: who is in control (buyers/sellers), relation to VWAP and the opening range, any trap/failed breakout, sector leadership. Mention any NIFTY vs BANK NIFTY disagreement.",
        "after_12": "2 sentences: which of the three scenarios (bullish, bearish, range) looks more likely from the facts and why — as probability, never certainty — and what confirmation to wait for.",
    }) or {}

    def col(k, fn):
        return fn(g["snaps"][k]) if k in mids else "—"

    def day_pct(s):
        p = (s["prev"] or {}).get("close")
        return _pct((s["intraday"]["last"] - p) / p * 100) if p else "n/a"
    rows = [("Now", *[col(k, lambda s: _f(s["intraday"]["last"])) for k in KEYS]),
            ("Day", *[col(k, day_pct) for k in KEYS]),
            ("VWAP", *[col(k, lambda s: "above" if s["intraday"]["above_vwap"] else "below") for k in KEYS]),
            ("Trend", *[col(k, lambda s: _trend_word(s["intraday"])) for k in KEYS])]
    lines = [f"🕚 <b>Midday · {now:%I:%M %p}</b>".replace("· 0", "· "), "", _table(rows)]
    ml = _morning_lines(mids, g["snaps"])
    if ml:
        lines += ["", "<b>Morning plan</b>"] + [_esc(x) for x in ml]
    best = dec.get("best")
    enter = bool(best) and str(dec["action"]).startswith("ENTER")
    lines.append("")
    for k in KEYS:
        if k not in mids or (enter and best[1] == k):
            continue
        lines.append(f"👉 <b>{_short_name(k)}: {_esc(_action_words(actions[k]))}</b>: "
                     f"{_esc(_brief(_no_capital(mids[k]['action_why']), 110))}")
    if enter:
        lines += _trade_block(dec, "New trade", plans)
    ctx = _first(ai.get("what_is_happening"))
    if ctx:
        lines += ["", f"🧭 {_esc(_brief(ctx, 170))}"]
    holding = any((st or {}).get("status") in ("open", "T1 hit")
                  for mp in mids.values() for st in (mp.get("status") or {}).values())
    if holding or enter:
        lines.append(f"<i>Keep the stop, never widen it. Square off by {planner.SQUARE_OFF_BY}.</i>")
    return "\n".join(lines), {"decision": dec,
                              "web": {"g": g, "mids": mids, "biases": biases, "decision": dec, "ai": ai,
                                      "acct": acct}}


# ── 6:00 PM — Daily wrap ──────────────────────────────────────────────────────

def _story(snap: dict) -> str | None:
    t, i = snap.get("today") or {}, snap.get("intraday") or {}
    if not t or not i or t.get("change_pct") is None:
        return None
    close_v = "above" if t["close"] > (t.get("vwap_close") or 0) else "below"
    return (f"{snap['label']} {'rose' if t['change_pct'] > 0 else 'fell'} {abs(t['change_pct']):.2f}% — "
            f"{i.get('day_type', 'mixed day')}, closed {close_v} VWAP.")


def _coming_up(events: dict, nifty_exp: list[str], holidays: list[dict], today: date) -> str | None:
    parts = []
    if nifty_exp:
        parts.append(f"Expiry {_day(nifty_exp[0], '%a %d %b')}")
    res = [f"{e['symbol']} {_day(e['date'], '%d %b')}" for e in (events.get("results") or [])[:4]]
    if res:
        parts.append("Results: " + ", ".join(res))
    soon = [h for h in holidays if (d := nse_data._parse_date(h["date"])) and today < d <= today + timedelta(days=7)]
    if soon:
        parts.append("Holiday " + ", ".join(_day(h["date"], "%a %d %b") for h in soon))
    return "📅 " + " · ".join(parts) if parts else None


def build_evening(days_ahead: int = 7) -> tuple[str, dict]:
    now = datetime.now(IST)
    g = _gather("eod", now)
    acct = planner.account()
    cues = market_data.get_global_cues()
    movers = nse_data.get_top_movers("NIFTY")
    bank_movers = nse_data.get_top_movers("BANKNIFTY", n=2)
    events = nse_data.get_upcoming_events(days=days_ahead)
    nifty_exp = nse_data.get_next_expiries("NIFTY", 1)
    bank_exp = nse_data.get_next_expiries("BANKNIFTY", 1)
    holidays = nse_data.get_trading_holidays()
    headlines = news.fetch_indian_news(lookback_hours=10)

    eods, plans, biases = {}, {}, {}
    for k, snap in g["snaps"].items():
        if not snap.get("today") or not snap.get("intraday"):
            continue
        eods[k] = planner.eod_analysis(snap, now, acct)
        if eods[k].get("tomorrow"):
            plans[k] = {s: eods[k]["tomorrow"][s] for s in ("bull", "bear")}
        biases[k] = planner.score_bias(snap, use_today=True)
    dec = planner.decide(plans, biases, g["vix"], "eod")

    facts = {"vix": g["vix_row"], "fii_dii": g["fii"], "sectors": g["sectors"][:16], "global": cues,
             "headlines": [h["title"] for h in headlines[:8]],
             "indices": {k: {"today": {x: (g["snaps"][k]["today"] or {}).get(x) for x in
                                       ("open", "high", "low", "close", "change_pct", "vwap_close", "clv", "gap_pct")},
                             "pattern": (g["snaps"][k]["today"] or {}).get("pattern"),
                             "vwap_behaviour": (g["snaps"][k].get("intraday") or {}).get("vwap_behaviour"),
                             "failed": [(e["level"], e["price"], str(e["time"])) for e in (g["snaps"][k].get("intraday") or {}).get("failed", [])],
                             "day_type": (g["snaps"][k].get("intraday") or {}).get("day_type"),
                             "buyers": eods[k]["buyers"], "sellers": eods[k]["sellers"],
                             "tomorrow_bull": _compact((eods[k].get("tomorrow") or {}).get("bull")),
                             "tomorrow_bear": _compact((eods[k].get("tomorrow") or {}).get("bear"))}
                         for k in eods},
             "lesson": {k: eods[k]["lesson"] for k in eods}, "decision": _decision_facts(dec)}
    ai = ai_engine.narrate("6:00 PM end-of-day report", facts, {
        "nifty_story": "3 simple sentences: what NIFTY did today and why (who was in control when, VWAP, traps).",
        "banknifty_story": "3 simple sentences, same for BANK NIFTY; note if it diverged from NIFTY.",
        "tomorrow": "2 sentences: what today's price action suggests for tomorrow, as probabilities with the levels given.",
        "lesson": "Rewrite the NIFTY lesson in under 70 simple words, keep its point and numbers.",
    }) or {}

    def tcol(k, key, fmt):
        t = g["snaps"][k]["today"] or {}
        return fmt(t.get(key)) if t else "n/a"
    rows = [("Close", *[tcol(k, "close", _f) for k in KEYS]),
            ("Change", *[tcol(k, "change_pct", _pct) for k in KEYS]),
            ("Day", *[_trend_word(g["snaps"][k]["intraday"]) if g["snaps"][k].get("intraday") else "n/a" for k in KEYS])]
    lines = [f"🌙 <b>Day wrap · {now:%a %d %b}</b>", "", _table(rows)]
    for x in (_market_line(g["vix_row"], g["fii"], vix=False), _sector_line(g["sectors"])):
        if x:
            lines.append(x)
    story = _first(ai.get("nifty_story"), 2) or " ".join(s for k in KEYS if (s := _story(g["snaps"][k])))
    if story:
        lines += ["", "<b>What happened</b>", _esc(_brief(story, 260))]
    if plans:
        lines += ["", "<b>Tomorrow</b>", _table(_level_rows(plans, biases))]
        best = dec.get("best")
        if best:
            _, k, side, sc = best
            when = ("on a pullback to VWAP that holds" if sc.get("how") == "pullback" else
                    f"only after a 15-min close {'above' if side == 'bull' else 'below'} {_f(sc['entry'])} + retest")
            lines.append(f"👉 <b>Plan: BUY {_short_name(k)} {'CE' if side == 'bull' else 'PE'}</b> {when}. "
                         "Final call at 8:45 AM.")
        else:
            lines.append("⛔ <b>No trade planned</b>" + (f" — {_esc(_brief(_first(_no_capital(dec['reason'])), 150))}"
                                                        if dec.get("reason") else ""))
    up = _coming_up(events, nifty_exp, holidays, now.date())
    if up:
        lines += ["", _esc(up)]

    nifty_chain = (g["snaps"]["NIFTY"]["chain"] or {}).get("summary")
    return "\n".join(lines), {"nifty_chain": nifty_chain, "vix": g["vix_row"], "fii_dii": g["fii"],
                              "web": {"g": g, "eods": eods, "biases": biases, "decision": dec, "ai": ai,
                                      "acct": acct, "cues": cues, "headlines": headlines,
                                      "movers": {"NIFTY": movers, "BANKNIFTY": bank_movers},
                                      "sector_momentum": dict(zip(("building", "fading"),
                                                                  _momentum_sectors(g["sectors"]))),
                                      "upcoming": events, "holidays": holidays, "days_ahead": days_ahead,
                                      "expiries": {"NIFTY": nifty_exp, "BANKNIFTY": bank_exp}}}


# ── Monthly event calendar ────────────────────────────────────────────────────

_IMPACT_DOT = {"HIGH": "🔴", "MEDIUM": "🟠", "LOW": "🟢"}


def build_monthly(year: int | None = None, month: int | None = None) -> tuple[str, dict]:
    now = datetime.now(IST)
    year, month = year or now.year, month or now.month
    import calendar as _cal
    last = date(year, month, _cal.monthrange(year, month)[1])
    holidays = [d for h in nse_data.get_trading_holidays() if (d := nse_data._parse_date(h["date"]))]
    nexp = nse_data.get_expiries("NIFTY")
    bexp = nse_data.get_expiries("BANKNIFTY")
    days = max((last - now.date()).days, 0)
    ev = nse_data.get_upcoming_events(days=days)
    results = [{"date": nse_data._parse_date(e["date"]), "symbol": e["symbol"]} for e in ev.get("results", [])]
    events = calendar_events.month_calendar(year, month, holidays, nexp, bexp, results)

    high = [e for e in events if e["impact"] == "HIGH"]
    ai = ai_engine.narrate("monthly event calendar", {"month": f"{year}-{month:02d}",
                                                      "events": [{k: e[k] for k in ("date", "event", "impact")} for e in events]},
                           {"month_note": "2 sentences: which weeks/days look most volatile and how a small-capital trader should adjust (size, no overnight options)."}) or {}

    lines = [f"🗓 <b>{date(year, month, 1):%B %Y} — key dates</b>", ""]
    weekly = [e for e in events if e["type"] == "expiry_weekly"]
    for e in events:
        if e["impact"] == "LOW" or e["type"] == "expiry_weekly":
            continue
        tm = f" · {e['time'].replace(' IST', '')}" if e.get("time") else ""
        lines.append(f"{_IMPACT_DOT[e['impact']]} {e['date']:%a %d} · {_esc(e['event'])}{tm}"
                     + (" <i>(est.)</i>" if e["est"] else ""))
    if weekly:
        lines.append(f"🟠 NIFTY weekly expiry: {weekly[0]['date']:%a}s — "
                     + ", ".join(f"{e['date']:%d}" for e in weekly))
    hols = [e for e in events if e["type"] == "holiday"]
    if hols:
        lines.append("🏖 Market holiday: " + ", ".join(f"{e['date']:%a %d}" for e in hols))
    if high:
        lines += ["", "⚠️ <b>Trade light, no overnight option buys:</b> "
                  + ", ".join(sorted({f'{e["date"]:%d %b}' for e in high}))]
    if ai.get("month_note"):
        lines.append(f"<i>{_esc(_brief(_first(ai['month_note']), 170))}</i>")
    return "\n".join(lines), {"events": events,
                              "web": {"events": events, "ai": ai, "month": f"{year}-{month:02d}"}}


# ── Back-compat name ──────────────────────────────────────────────────────────

build_afternoon = build_midday
