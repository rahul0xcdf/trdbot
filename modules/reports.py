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

Telegram gets a summarised version of each report — one message, phone-width
tables: the mood and why, support / resistance, the one trade (or why there
is none) with its Plan B, the day's 15-min structure changes (the live
re-plan, modules/replan.py) and what is coming up. No capital / equity
figures and no links or mentions of the website. The full analysis goes to
the website via `data["web"]`.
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

from modules import ai_engine, calendar_events, levels as lv, market_data, news, nse_data, planner, replan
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
    tail = "1 lot doesn't fit your money settings"
    return f"{head}, but {tail}" if head and not _MONEY.search(head) else tail[0].upper() + tail[1:]


def _prem(x) -> str:
    if x is None:
        return "n/a"
    return f"₹{x:,.0f}" if x >= 20 else f"₹{x:.1f}"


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


def _level_rows(plans: dict, biases: dict) -> list[tuple]:
    """Today's lean (from today's own price action) and BOTH sides' trigger levels for tomorrow."""
    return [("Lean", *[(biases.get(k) or {}).get("bias", "n/a") for k in KEYS])] + _trigger_rows(plans)


def _short_name(k: str) -> str:
    return "NIFTY" if k == "NIFTY" else "BANKNIFTY"


def _sr(sc: dict | None) -> tuple[float | None, float | None]:
    """Nearest support / resistance zone around the plan's reference price (the planner's own zones)."""
    if not sc or not sc.get("zones") or sc.get("ref") is None:
        return None, None
    ref = sc["ref"]
    gap = ref * 0.0008
    below = [z["price"] for z in sc["zones"] if z["price"] < ref - gap]
    above = [z["price"] for z in sc["zones"] if z["price"] > ref + gap]
    return (max(below) if below else None), (min(above) if above else None)


def _sr_rows(scs: dict) -> list[tuple]:
    """Resistance / Support rows for the NIFTY | BANKNIFTY table."""
    vals = {k: _sr(scs.get(k)) for k in KEYS}
    return [("Resistance", *[_f(vals[k][1]) if vals[k][1] else "—" for k in KEYS]),
            ("Support", *[_f(vals[k][0]) if vals[k][0] else "—" for k in KEYS])]


_WHY_SHORT = (("higher highs / higher lows", "uptrend"), ("lower highs / lower lows", "downtrend"),
              ("mixed (range)", "range"), ("daily structure ", "daily "),
              ("last session closed ", "yesterday closed "))


def _trigger_rows(scs: dict) -> list[tuple]:
    """'Up above' / 'Down below' rows: BOTH sides' triggers, whatever the lean — the level where
    each idea starts (and where the opposite idea is dead)."""
    def lvl(k, side):
        e = ((scs.get(k) or {}).get(side) or {}).get("entry")
        return _f(e) if e is not None else "—"
    return [("Up above", *[lvl(k, "bull") for k in KEYS]),
            ("Down below", *[lvl(k, "bear") for k in KEYS])]


_CTX_SKIP = ("GIFT", "FII", "S&P")  # already on the GIFT / VIX · FII lines


def _context_line(k: str, plan: dict | None, bias: dict | None) -> str | None:
    """'NIFTY: daily uptrend · above rising 20 & 50 EMA · 2 down days in a row (-1.8%) · gap-up opens
    under yesterday's high 25,814 — first resistance · PCR 0.68' — facts, no for/against verdict."""
    items = []
    for w in (bias or {}).get("why") or []:
        text = re.sub(r"\s*\(.*?\)", "", w.partition(" ")[2]).strip()
        for a, b in _WHY_SHORT:
            text = text.replace(a, b)
        if text and not text.startswith(_CTX_SKIP):
            items.append(text)
    pcr = [x for x in items if x.startswith("PCR")]
    items = [x for x in items if not x.startswith("PCR")] + list((plan or {}).get("context") or []) + pcr
    if not items:
        return None
    return _brief(f"{_short_name(k)}: " + " · ".join(items), 230)


def _scenario_block(scs: dict) -> list[str]:
    """Both sides of each index next to each other: trigger, stop, target, R:R and the option —
    conditional ideas to check on the chart, not orders."""
    out = ["🔍 <b>Scenarios after 9:45 — check, don't chase</b>"]
    notes, band, exps = [], [], []
    for k in KEYS:
        sc = scs.get(k) or {}
        up, dn = sc.get("bull") or {}, sc.get("bear") or {}
        if up.get("entry") is None and dn.get("entry") is None:
            continue

        def cell(s, fn):
            return fn(s) if s.get("entry") is not None else "—"

        def opt_cell(s, fn):
            return fn(s["option"]) if planner._usable(s) else "—"
        rows = [("Trigger", cell(up, lambda s: _f(s["entry"])), cell(dn, lambda s: _f(s["entry"]))),
                ("Stop", cell(up, lambda s: _f(s["stop"])), cell(dn, lambda s: _f(s["stop"]))),
                ("Target", cell(up, lambda s: _f(s["t1"])), cell(dn, lambda s: _f(s["t1"]))),
                ("R:R", cell(up, lambda s: f"1:{s['rr1']:.1f}"), cell(dn, lambda s: f"1:{s['rr1']:.1f}")),
                ("Option", *[opt_cell(s, lambda o, s=s: f"{o['strike']:.0f} {'CE' if s['side'] == 'bull' else 'PE'}")
                             for s in (up, dn)]),
                ("Premium", *[opt_cell(s, lambda o: _prem(o["premiums"]["entry"])) for s in (up, dn)])]
        out.append(_table(rows, head=(_short_name(k), "Up", "Down")))
        for word, s in (("up", up), ("down", dn)):
            name = f"{_short_name(k)} {word}"
            if s.get("entry") is None:
                notes.append(f"{name}: no level within reach — wait for the opening range.")
            elif not s.get("rr_ok"):
                notes.append(f"{name}: target only {abs(s['t1'] - s['entry']):,.0f} pts away (1:{s['rr1']:.1f}) — "
                             "no trade from this level; the 15-min re-plan may find room.")
            elif not s.get("option"):
                notes.append(f"{name}: {s.get('option_note') or 'no liquid option'}.")
            elif not s.get("sizing_ok"):
                notes.append(f"{name}: {_no_capital(s.get('size_reason'))}.")
        if up.get("entry") is not None and dn.get("entry") is not None:
            band.append(f"{_short_name(k)} {_f(dn['entry'])}–{_f(up['entry'])}")
        exp = next((s["option"]["expiry"] for s in (up, dn) if planner._usable(s)), None)
        if exp:
            exps.append(f"{_short_name(k)} {exp:%d %b}")
    out += [_esc(n) for n in notes[:3]]
    if band:
        out.append("⏸ No-trade zone: " + " · ".join(band) + ". Take only the side that triggers.")
    if exps:
        out.append(f"<i>Expiry {' · '.join(exps)}; premium = estimate at the trigger.</i>")
    return out


def _morning_sides(m: dict | None) -> dict | None:
    """The 8:45 plan's sides that passed R:R, in replan.run()'s format."""
    sc = (m or {}).get("scenarios") or {}
    out = {s: {f: sc[s].get(f) for f in ("entry", "stop", "t1", "t2", "rr1")}
           for s in ("bull", "bear") if (sc.get(s) or {}).get("rr_ok") and sc[s].get("entry") is not None}
    return out or None


def _live_replan(snap: dict, morning: dict | None = None) -> dict | None:
    """The live re-plan over today's candles so far — the same engine and inputs as the live desk."""
    day = snap.get("today_bars")
    if day is None or len(day) < 3:
        return None
    day = day[day.index < day.index[0].normalize() + timedelta(hours=15, minutes=15)]
    try:
        price = float(day["Open"].iloc[0])
        return replan.run(day, sl_buf=replan.sl_buffer((snap.get("tech") or {}).get("atr"), price),
                          levels=replan.ref_levels(snap.get("prev")), morning=_morning_sides(morning), now=snap["now"])
    except Exception as e:
        print(f"[WARN] live re-plan: {e}")
        return None


_EV_WORD = {"break": "broke", "CHoCH": "turned", "BOS": "pushed on"}


def _structure_line(k: str, r: dict | None, max_events: int = 3) -> str | None:
    """'NIFTY: broke down 10:30 (25,934) → turned up 12:15 (25,925). Now: …' — the day's 15-min structure."""
    if not r:
        return None
    evs = r.get("events") or []
    if not evs:
        return f"{_short_name(k)}: no 15-min structure break yet — the morning plan still stands."
    steps = [f"{_EV_WORD.get(e['kind'], e['kind'])} {e['dir']} {e['t']:%H:%M} ({_f(e['level'])})" for e in evs[-max_events:]]
    head = ("… " if len(evs) > max_events else "") + " → ".join(steps)
    st = r.get("state")
    cur = None
    for v in reversed(r.get("versions") or []):
        if v["status"].startswith("closed") or v["status"] in ("chop", "missed"):
            break
        if v.get("side") in ("bull", "bear") and v.get("trigger") is not None and v["source"] != "8:45 plan":
            cur = v
            break
    if st == "chop":
        now = f"choppy ({r.get('flips')} turns) — stand aside" + (
            f" between {_f(r['range']['low'])}–{_f(r['range']['high'])}" if r.get("range") else "")
    elif st == "in trade" and r.get("open_trade"):
        t = r["open_trade"]
        now = (f"plan is in a {'long' if t['side'] == 'bull' else 'short'} from {_f(t['entry'])} "
               f"(stop {_f(t['stop'])}, T1 {_f(t['t1'])})")
    elif cur and cur["status"] == "no room":
        now = f"{'bullish' if cur['side'] == 'bull' else 'bearish'}, but no trade — next level too close"
    elif cur and st == "waiting":
        up = cur["side"] == "bull"
        now = (f"{'CE' if up else 'PE'} setup only on a retest of {_f(cur['trigger'])} that holds "
               f"(stop {_f(cur['stop'])}, T1 {_f(cur['t1'])})")
    elif st == "done":
        now = "no new entries after 2:45 PM"
    else:
        now = "waiting for the next clean break"
    tr = r.get("trades") or []
    pts = ", ".join("{:+,.0f} pts".format(t["pts"]) for t in tr)
    done = f" Re-plan trades: {pts}." if tr else ""
    return f"{_short_name(k)}: {head}. Now: {now}.{done}"


def _trade_block(dec: dict, title: str, plans: dict | None = None, note: str | None = None) -> list[str]:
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
    elif sc.get("how") == "retest":
        when = (f"The 15-min structure already broke {'up' if up else 'down'} — enter only on a retest of "
                f"{_f(sc['entry'])} that holds (a 5-min candle closes back {'above' if up else 'below'} it, "
                f"{'above' if up else 'below'} VWAP). Don't chase.")
    else:
        when = (f"Enter only after a 15-min close {'above' if up else 'below'} {_f(sc['entry'])}, "
                "then a retest that holds.")
    out = [f"🔍 <b>{title}: {_esc(o['name'])}</b> <i>({_esc(note) if note else dec['confidence'].lower() + ' confidence'}"
           " — only if your chart confirms)</i>",
           _table(rows, head=("", "Option", _short_name(k))), when]
    if dec.get("action", "").startswith("WAIT FOR BREAKOUT"):
        other = ((plans or {}).get(k) or {}).get("bear" if up else "bull")
        if planner._usable(other):
            out.append(f"No clear side — or the <b>{'PE' if up else 'CE'}</b> setup instead if {_short_name(k)} closes "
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
    """Planner actions as things to check, not orders: 'ENTER: BUY CE (only on confirmation)' →
    'CE setup — confirm first'."""
    return (a.replace("ENTER: ", "").replace(" (only on confirmation)", " — confirm first")
             .replace("BUY CE", "CE setup").replace("BUY PE", "PE setup").replace(" → ", " — "))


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

    # The 8:45 message is a MAP, not a call: pre-open signals (GIFT gap, daily EMAs, yesterday's
    # close, the last days' move) picked the side of the move after 9:45 only ~50% of the time
    # (planner.open_context). So: real levels, both scenarios side by side, what the open walks
    # into, and a checklist the trader ticks on the chart before any entry. No "BUY" headline.
    lines = [f"🌅 <b>Pre-market · {now:%a %d %b}</b>"]
    if gift and gift_pct is not None:
        lines.append(f"GIFT Nifty {_pct(gift_pct)}"
                     + (f" → NIFTY opens ≈ {_f(gift['implied_open'])}" if gift.get("implied_open") else ""))
    ml = _market_line(g["vix_row"], fii)
    if ml:
        lines.append(ml)
    scs = {k: plans[k].get("scenarios") or {} for k in KEYS}
    rows = [("Prev close", *[_f((g["snaps"][k]["prev"] or {}).get("close")) for k in KEYS]),
            ("Prev high", *[_f((g["snaps"][k]["prev"] or {}).get("high")) for k in KEYS]),
            ("Prev low", *[_f((g["snaps"][k]["prev"] or {}).get("low")) for k in KEYS])]
    rows += _trigger_rows(scs)
    lines += ["", _table(rows)]
    ctx_lines = [c for k in KEYS if (c := _context_line(k, plans.get(k), biases.get(k)))]
    if ctx_lines:
        lines += ["🧭 <b>What the open walks into</b> <i>(context, not a call)</i>"] + [_esc(c) for c in ctx_lines]
    lines.append("<i>Pre-open signals pick the side only about half the time — the first 15-min break after "
                 "9:45 decides.</i>")
    lines += [""] + _scenario_block(scs)
    lines += ["", "✔️ <b>Before any entry — all 4 on your chart</b>",
              "1. A 15-min candle CLOSED past the trigger (a wick doesn't count)",
              "2. Price is on the same side of VWAP",
              "3. Retest held: a 5-min candle closed back past the level",
              "4. Stop goes in the moment you enter",
              "<i>Miss one → no trade. If the market turns, the 11:45 report has the new plan.</i>"]
    ctx = _first(ai.get("global_read"), 2) or (headlines[0]["title"] if headlines else "")
    if ctx:
        lines += ["", f"📰 {_esc(_brief(ctx, 220))}"]
    for e in cal_today:
        if e["impact"] == "HIGH":
            lines.append(f"⚠️ {_esc(e['event'])}{' at ' + e['time'].replace(' IST', '') if e.get('time') else ''} "
                         "— no new trade until it's out")
    lines.append("<i>Nothing before 9:45 AM. Not advice — check live prices.</i>")

    save_day_plan(now, plans)
    nifty_chain = (g["snaps"]["NIFTY"]["chain"] or {}).get("summary")
    return "\n".join(lines), {"nifty_chain": nifty_chain, "vix": g["vix_row"], "fii_dii": fii,
                              "plans": plans, "decision": dec,
                              # chart images sent right after the text (bot.flow_premarket)
                              "charts": premarket_charts(g, plans, now),
                              # for modules/publish.py (website) — the same objects, no new numbers
                              "web": {"g": g, "plans": plans, "biases": biases, "decision": dec, "ai": ai,
                                      "acct": acct, "gift": gift, "cues": cues, "headlines": headlines,
                                      "events_today": cal_today}}


# ── Chart images (modules/chart_image.py) ─────────────────────────────────────

def _chart_bars(key: str):
    """~1 month of 30-min bars: the structure lines and Fibonacci need ~2 weeks of swings
    (3 Dec 2026's target sat on a 24 Nov swing low — older than the 5 days the reports load)."""
    return market_data.get_bars(planner.INDICES[key]["yf"], "1mo", "30m")


def premarket_charts(g: dict, plans: dict, now: datetime) -> list[tuple[bytes, str]]:
    """(png, caption) per index for the 8:45 report. A failed chart only costs the image."""
    out = []
    for k in KEYS:
        try:
            p = plans.get(k) or {}
            raw = _chart_bars(k) if p.get("ok") else None
            if raw is None or not len(raw):
                continue
            from modules import chart_image
            out.append(chart_image.index_chart(
                planner.INDICES[k]["label"], raw[raw.index.date < now.date()], g["snaps"][k]["prev"],
                p["scenarios"], when=f"plan for {now:%a %d %b}", expected_open=p.get("expected_open")))
        except Exception as e:
            print(f"[WARN] chart {k}: {e}")
    return out


def _replan_scenarios(r: dict | None) -> dict:
    """The live re-plan's current setup in the shape chart_image._zone reads."""
    for v in reversed((r or {}).get("versions") or []):
        if v["status"].startswith("closed") or v["status"] in ("chop", "missed"):
            break
        if v.get("side") in ("bull", "bear") and v.get("trigger") is not None and v["source"] != "8:45 plan":
            return {v["side"]: {k: v.get(k) for k in ("trigger", "stop", "t1", "rr1", "status")}}
    return {}


def chart_pack(now: datetime, symbols: str = "") -> list[tuple[bytes, str]]:
    """
    Charts on demand (bot.py RUN_TYPE=charts): NIFTY + BANK NIFTY drawn for the
    time it is — before 9:15 the day's plan, in market hours the live re-plan's
    setup with today's opening range and VWAP, after the close tomorrow's plan —
    then a daily chart per stock in `symbols` ("BEML:2753/3005, OBEROIRLTY:2347").
    """
    from modules import chart_image
    hm = (now.hour, now.minute)
    trading = now.weekday() < 5
    mode = "live" if trading and (9, 15) <= hm <= (15, 30) else ("pre" if trading and hm < (9, 15) else "eod")
    out = []
    try:
        g = _gather(mode, now)
        acct = planner.account()
        gift_pct = (nse_data.get_gift_nifty() or {}).get("change_pct") if mode == "pre" else None
        morning = load_day_plan(now.date()) if mode == "live" else {}
    except Exception as e:
        print(f"[WARN] chart pack data: {e}")
        g = None
    for k in KEYS if g else ():
        try:
            snap, raw = g["snaps"][k], _chart_bars(k)
            if raw is None or not len(raw):
                continue
            label, today, exp = planner.INDICES[k]["label"], None, None
            if mode == "pre":
                p = planner.premarket_plan(snap, gift_pct, now, acct)
                scen, prev, exp, when = p.get("scenarios"), snap["prev"], p.get("expected_open"), f"plan for {now:%a %d %b}"
                raw = raw[raw.index.date < now.date()]
            elif mode == "live" and snap.get("intraday"):
                i = snap["intraday"]
                scen = _replan_scenarios(_live_replan(snap, morning.get(k)))
                prev, when = snap["prev"], f"now {now:%H:%M}"
                today = {"or_high": i["or30"]["high"], "or_low": i["or30"]["low"], "vwap": i["vwap"]}
            else:
                e = planner.eod_analysis(snap, now, acct) if snap.get("today") and snap.get("intraday") else {}
                scen, prev = e.get("tomorrow"), snap.get("today") or snap["prev"]
                when = f"plan for {_next_trading_day(now.date(), g['holidays']):%a %d %b}"
            out.append(chart_image.index_chart(label, raw, prev, scen, when=when, expected_open=exp, today=today))
        except Exception as e:
            print(f"[WARN] chart {k}: {e}")
    for sym, lvls in chart_image.parse_symbols(symbols):
        try:
            d = market_data.get_bars(f"{sym}.NS", "5y", "1d")
            if d is None or len(d) < 60:
                print(f"[WARN] chart {sym}: no daily data")
                continue
            out.append(chart_image.stock_chart(sym, d, lvls))
        except Exception as e:
            print(f"[WARN] chart {sym}: {e}")
    return out


# ── 11:45 AM — Midday ─────────────────────────────────────────────────────────

def _morning_lines(mids: dict, snaps: dict) -> list[str]:
    out = []
    for k in KEYS:
        mp = mids.get(k)
        m = (mp or {}).get("morning")
        if not mp or not m or not m.get("ok") or not mp.get("status"):
            continue
        said = []
        for side, word in (("bull", "up"), ("bear", "down")):
            st = mp["status"].get(side) or {}
            s = st.get("status")
            if s in _STATUS_SHORT:
                if not ((m.get("scenarios") or {}).get(side) or {}).get("rr_ok"):
                    # the 8:45 report showed this side as "no trade from this level" — say so
                    said.append(f"{word} side (no trade at 8:45, target too close) {s.split(',')[0]}")
                    continue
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
    hi_lo = [("High", *[col(k, lambda s: _f(s["intraday"]["high"])) for k in KEYS]),
             ("Low", *[col(k, lambda s: _f(s["intraday"]["low"])) for k in KEYS])]
    lines[-1] = _table(rows + hi_lo)
    ml = _morning_lines(mids, g["snaps"])
    if ml:
        lines += ["", "<b>Morning plan</b>"] + [_esc(x) for x in ml]
    rps = {k: _live_replan(g["snaps"][k], mids[k].get("morning")) for k in KEYS if k in mids}
    sl = [x for k in KEYS if (x := _structure_line(k, rps.get(k)))]
    if sl:
        lines += ["", "📐 <b>Structure since the open (15-min)</b>"] + [_esc(_brief(x, 260)) for x in sl]
    # The live re-plan decides once the 15-min structure has broken; the planner's midday read before that.
    ra = {k: _replan_action(k, rps.get(k), g["snaps"][k], now, acct) for k in KEYS if k in mids}
    best = dec.get("best")
    enter = bool(best) and str(dec["action"]).startswith("ENTER") and not ra.get(best[1])
    rp_trades = [(k, x[2]) for k, x in ra.items() if x and x[2] and x[2].get("option")]
    rp_trades.sort(key=lambda kv: -(kv[1].get("rr1") or 0))
    lines.append("")
    for k in KEYS:
        if k not in mids:
            continue
        if ra.get(k):
            act, why, _ = ra[k]
            if rp_trades and rp_trades[0][0] == k:
                continue  # its trade block follows
            lines.append(f"👉 <b>{_short_name(k)}: {_esc(act)}</b>: {_esc(_brief(_no_capital(why), 260))}")
            continue
        if enter and best[1] == k:
            continue
        lines.append(f"👉 <b>{_short_name(k)}: {_esc(_action_words(actions[k]))}</b>: "
                     f"{_esc(_brief(_no_capital(mids[k]['action_why']), 110))}")
    if rp_trades:
        k, sc = rp_trades[0]
        lines += _trade_block({"best": (0, k, sc["side"], sc), "confidence": "", "action": "ENTER"}, "Setup to check",
                              note="live re-plan · 15-min structure")
    elif enter:
        lines += _trade_block(dec, "Setup to check", plans)
    ctx = _first(ai.get("what_is_happening"), 2)
    if ctx:
        lines += ["", f"🧭 {_esc(_brief(ctx, 260))}"]
    after = _first(ai.get("after_12"))
    if after:
        lines.append(f"⏭ {_esc(_brief(after, 200))}")
    holding = any((st or {}).get("status") in ("open", "T1 hit")
                  for mp in mids.values() for st in (mp.get("status") or {}).values())
    if holding or enter or rp_trades or any(x and "SINCE" in x[0] for x in ra.values()):
        lines.append(f"<i>Keep the stop, never widen it. Square off by {planner.SQUARE_OFF_BY}.</i>")
    return "\n".join(lines), {"decision": dec,
                              "web": {"g": g, "mids": mids, "biases": biases, "decision": dec, "ai": ai,
                                      "acct": acct, "replan": {k: replan.public(r) for k, r in rps.items()}}}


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


def _replan_action(k: str, r: dict | None, snap: dict, now: datetime, acct: dict) -> tuple[str, str, dict | None] | None:
    """
    The 11:45 action for one index from the live re-plan, once its 15-min
    structure has broken (None before that — the planner's midday read
    stands). Returns (action, why, scenario-with-option or None).
    """
    if not r or not r.get("events"):
        return None
    st = r.get("state")
    if st == "in trade" and r.get("open_trade"):
        t = r["open_trade"]
        up = t["side"] == "bull"
        stop = f"stop at cost {_f(t['stop'])} (T1 done)" if t.get("t1_hit") else f"stop {_f(t['stop'])}, T1 {_f(t['t1'])}"
        return (f"{'LONG' if up else 'SHORT'} SINCE {t['fill_t']:%H:%M}",
                f"the re-plan bought {'CE' if up else 'PE'} at {_f(t['entry'])} on the retest of {_f(t['trigger'])} "
                f"({t.get('pts_now', 0):+,.0f} pts now). In it: {stop}; exit on a 15-min close back through the "
                "structure. Not in it: don't chase — wait for the next retest", None)
    if st == "chop":
        return ("WAIT", f"the 15-min structure turned {r.get('flips')} times — choppy, stand aside", None)
    if st == "done":
        return ("NO TRADE", "too late in the day or today's re-plan trades are done", None)
    cur = None
    for v in reversed(r.get("versions") or []):
        if v["status"].startswith("closed") or v["status"] in ("chop", "missed"):
            break
        if v.get("side") in ("bull", "bear") and v.get("trigger") is not None and v["source"] != "8:45 plan":
            cur = v
            break
    if not cur:
        return ("WAIT", "waiting for the next clean 15-min break of structure", None)
    up = cur["side"] == "bull"
    if cur["status"] == "no room":
        return ("WAIT", f"structure is {'bullish' if up else 'bearish'}, but "
                        + (cur.get("note") or "the next level is too close").replace("no trade — ", ""), None)
    sc = {"side": cur["side"], "how": "retest", "entry": cur["trigger"], "stop": cur["stop"], "t1": cur["t1"],
          "t2": cur.get("t2") or cur["t1"], "rr1": cur.get("rr1"), "rr_ok": True, "valid": True}
    planner.attach_option(sc, snap, now, acct)
    kind = "CE" if up else "PE"
    if sc.get("option") and not sc.get("sizing_ok"):
        return ("NO TRADE", f"the {'bullish' if up else 'bearish'} retest setup is valid, but "
                            f"{sc.get('size_reason') or '1 lot does not fit your money settings'}", None)
    return (f"{kind} SETUP — RETEST ONLY", f"15-min structure {_EV_WORD.get(cur['source'], 'broke')} "
                                          f"{'up' if up else 'down'} — check for a retest of {_f(cur['trigger'])} "
                                          "that holds; no retest, no trade", sc)


def _macro_ahead(today: date, holidays, days: int = 7) -> str | None:
    """'⚠️ Next 7 days: RBI policy Fri 04 Dec 10 AM · FOMC Thu 10 Dec' — HIGH-impact macro dates (curated calendar)."""
    try:
        evs = []
        for y, m in sorted({(today.year, today.month), ((today + timedelta(days=days)).year, (today + timedelta(days=days)).month)}):
            evs += calendar_events.month_calendar(y, m, sorted(holidays or []))
    except Exception as e:
        print(f"[WARN] macro ahead: {e}")
        return None
    hi = [e for e in evs if e["impact"] == "HIGH" and today < e["date"] <= today + timedelta(days=days)
          and not e["type"].startswith(("expiry", "results"))]
    if not hi:
        return None
    seen, parts = set(), []
    for e in sorted(hi, key=lambda e: e["date"]):
        name = re.sub(r"\s*\(.*?\)", "", e["event"]).strip()
        if name in seen:
            continue
        seen.add(name)
        t = (e.get("time") or "").replace(" IST", "")
        t = re.sub(r"\s*\(.*?\)", "", t)
        parts.append(f"{name} {e['date']:%a %d %b}" + (f" {t}" if t and len(t) <= 9 else "") + (" (est.)" if e["est"] else ""))
    return "⚠️ Next 7 days: " + " · ".join(parts[:4])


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
            ("High", *[tcol(k, "high", _f) for k in KEYS]),
            ("Low", *[tcol(k, "low", _f) for k in KEYS]),
            ("Day", *[_trend_word(g["snaps"][k]["intraday"]) if g["snaps"][k].get("intraday") else "n/a" for k in KEYS])]
    lines = [f"🌙 <b>Day wrap · {now:%a %d %b}</b>", "", _table(rows)]
    for x in (_market_line(g["vix_row"], g["fii"], vix=False), _sector_line(g["sectors"])):
        if x:
            lines.append(x)
    story = _first(ai.get("nifty_story"), 3) or " ".join(s for k in KEYS if (s := _story(g["snaps"][k])))
    if story:
        lines += ["", "<b>What happened</b>", _esc(_brief(story, 360))]
    rps = {k: _live_replan(g["snaps"][k], load_day_plan(g["snaps"][k]["now"].date()).get(k)) for k in KEYS if k in eods}
    sl = [x for k in KEYS if (x := _structure_line(k, rps.get(k), max_events=4))]
    if sl:
        lines += ["", "📐 <b>Structure today (15-min)</b>"] + [_esc(_brief(x.replace("Now: no new entries after 2:45 PM. ", "")
                                                                         .replace(" Now: no new entries after 2:45 PM.", ""), 280))
                                                               for x in sl]
    if plans:
        scs = {k: (eods[k].get("tomorrow") or {}) for k in KEYS if k in eods}
        lines += ["", "<b>Tomorrow</b>", _table(_level_rows(plans, biases) + _sr_rows(scs))]
        watch = []
        for k in KEYS:
            p = plans.get(k) or {}
            up, dn = (p.get("bull") or {}).get("entry"), (p.get("bear") or {}).get("entry")
            if up is not None or dn is not None:
                watch.append(f"{_short_name(k)} up only above {_f(up)}, down only below {_f(dn)}")
        if watch:
            lines.append(f"👉 <b>Watch tomorrow:</b> {_esc('; '.join(watch))} (15-min close + retest). "
                         "The open decides the side — the 8:45 AM report has both scenarios.")
        else:
            lines.append("⛔ <b>No trade planned</b>" + (f" — {_esc(_brief(_first(_no_capital(dec['reason'])), 150))}"
                                                        if dec.get("reason") else ""))
        tm = _first(ai.get("tomorrow"))
        if tm:
            lines.append(f"<i>{_esc(_brief(tm, 220))}</i>")
    les = (eods.get("NIFTY") or {}).get("lesson")
    if les:
        lines += ["", f"📘 <b>{_esc(les['title'])}</b> — {_esc(_brief(_first(ai.get('lesson') or les['text']), 200))}"]
    up = _coming_up(events, nifty_exp, holidays, now.date())
    if up:
        lines += ["", _esc(up)]
    macro = _macro_ahead(now.date(), g["holidays"])
    if macro:
        lines.append(_esc(macro))

    nifty_chain = (g["snaps"]["NIFTY"]["chain"] or {}).get("summary")
    return "\n".join(lines), {"nifty_chain": nifty_chain, "vix": g["vix_row"], "fii_dii": g["fii"],
                              "web": {"g": g, "eods": eods, "biases": biases, "decision": dec, "ai": ai,
                                      "replan": {k: replan.public(r) for k, r in rps.items()},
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
