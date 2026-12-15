"""
Reports — every one built from the engine's own state (the same instrument_state objects the website and
the charts use) plus a labelled external context. Times (IST): 08:45 pre-market, 09:20 opening briefing,
11:45 midday, 15:40 end of day; weekly (last session of the week, after the EOD) and monthly (first
session of the month, with the pre-market).

House rules (Rahul's Telegram feedback, enforced by tests): ≤ 2,600 characters per text message and
≤ 1,024 per photo caption, phone-width <pre> tables, no capital / budget figures, no website mentions,
and the pre-market report is a TWO-SIDED MAP — never a one-sided BUY call.

External context (`gather_context`) — every data point carries its source, timestamp and status:
  global markets   Yahoo Finance daily closes / last prints (DELAYED; US and Asian sessions)
  GIFT NIFTY, VIX  NSE website (DELAYED)
  FII / DII cash   NSE, REPORTED for the previous session (HISTORICAL — not live flows)
  participant OI   NSE archives, end of day (HISTORICAL)
  events / news    calendar file + NSE event list; RSS headlines (facts only, unclassified)
A source that fails is shown as unavailable; nothing is filled in.
"""

from __future__ import annotations

import html
import math
from datetime import date, datetime, timedelta

MAX_TEXT, MAX_CAPTION = 2600, 1024


def esc(x) -> str:
    return html.escape(str(x), quote=False)


def f0(x) -> str:
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:,.0f}"


def pct(x) -> str:
    return "—" if x is None else f"{x:+.2f}%"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


# ── external context ─────────────────────────────────────────────────────────

def gather_context(now: datetime, fetch: bool = True) -> dict:
    """Global markets, GIFT, VIX, FII/DII, participant OI, events, news — each labelled."""
    out: dict = {"fetched_at": now.isoformat(), "global": [], "gift": None, "vix": None, "fii_dii": None,
                 "participants": None, "events": [], "news": [], "errors": []}
    if not fetch:
        return out
    try:
        from modules import market_data
        for c in market_data.get_global_cues():
            out["global"].append({**c, "source": "Yahoo Finance", "status": "DELAYED"})
    except Exception as e:
        out["errors"].append(f"global markets: {e}")
    try:
        from modules import nse_data
        g = nse_data.get_gift_nifty()
        if g:
            out["gift"] = {**g, "source": "NSE (GIFT NIFTY)", "status": "DELAYED", "fetched_at": _now_iso()}
        v = nse_data.get_india_vix()
        if v:
            out["vix"] = {**v, "source": "NSE", "status": "DELAYED", "fetched_at": _now_iso()}
        fd = nse_data.get_fii_dii_data()
        if fd:
            out["fii_dii"] = {**fd, "source": "NSE", "status": "HISTORICAL",
                              "note": "reported cash-market activity for the session shown — not live flows"}
    except Exception as e:
        out["errors"].append(f"NSE: {e}")
    try:
        from modules import orderflow
        pv = orderflow.participant_view(now.date() - timedelta(days=1))
        if pv:
            out["participants"] = {**{k: (str(v) if isinstance(v, date) else v) for k, v in pv.items()},
                                   "source": "NSE archives (participant-wise OI)", "status": "HISTORICAL",
                                   "note": "end-of-day positions of the session shown"}
    except Exception as e:
        out["errors"].append(f"participant OI: {e}")
    try:
        from modules import calendar_events
        cal = calendar_events.month_calendar(now.year, now.month)
        today = now.date()
        out["events"] = [{**{k: (str(v) if isinstance(v, date) else v) for k, v in e.items()}, "source": "calendar"}
                         for e in cal if today <= e["date"] <= today + timedelta(days=7)][:12]
    except Exception as e:
        out["errors"].append(f"events: {e}")
    try:
        from modules import news
        out["news"] = [{"headline": n.get("title"), "source": n.get("source"),
                        "published_at": n["published"].isoformat() if hasattr(n.get("published"), "isoformat") else n.get("published"),
                        "status": "REPORTED"} for n in news.fetch_indian_news(14)[:10]]
    except Exception as e:
        out["errors"].append(f"news: {e}")
    return out


def news_items(ctx: dict) -> list[dict]:
    """Rows for ops.news_items: facts only; classification stays 'unclassified' (no invented reading)."""
    import hashlib
    cats = (("RBI", "RBI"), ("SEBI", "SEBI"), ("Fed", "Fed"), ("FOMC", "Fed"), ("result", "results"),
            ("Q3", "results"), ("GDP", "economy"), ("inflation", "economy"), ("CPI", "economy"),
            ("war", "geopolitics"), ("tariff", "geopolitics"), ("crude", "commodities"))
    out = []
    for n in ctx.get("news") or []:
        h = n.get("headline") or ""
        if not h:
            continue
        cat = next((c for k, c in cats if k.lower() in h.lower()), "market")
        out.append({"id": hashlib.sha1(f"{n.get('source')}|{h}".encode()).hexdigest()[:20], "headline": h,
                    "source": n.get("source") or "RSS", "published_at": n.get("published_at"), "category": cat,
                    "instruments": ["NIFTY", "SENSEX"], "impact": "HIGH" if cat in ("RBI", "Fed") else None,
                    "classification": "unclassified", "fact": h, "interpretation": None})
    return out


# ── scenarios (pre-market): a two-sided map from the engine's zones ──────────

def scenarios(st: dict, min_rr: float = 1.5) -> dict:
    """Bullish / bearish / no-trade scenarios from the nearest valid zones. T1 is the FIRST obstacle;
    an entry is never moved to reach R:R — a side without room is reported as 'no room'."""
    zs = st.get("zones") or {}
    res, sup = zs.get("resistance") or [], zs.get("support") or []
    atr = zs.get("atr_d") or 0
    buf = max(0.03 * atr, 2.0)
    out: dict = {}
    if res:
        z = res[0]
        trig, stop = z["hi"], z["lo"] - buf
        nxt = [r for r in res[1:] if r["lo"] > trig]
        t1 = nxt[0]["lo"] if nxt else trig + 2 * (trig - stop)
        t2 = nxt[1]["lo"] if len(nxt) > 1 else t1 + (trig - stop)
        rr = round((t1 - trig) / (trig - stop), 2) if trig > stop else None
        out["bullish"] = {"trigger": f"15m close above {f0(trig)}", "confirmation": "retest holds above the zone, price above VWAP",
                          "entry_area": [round(trig, 2), round(trig + 0.1 * atr, 2)], "stop": round(stop, 2),
                          "t1": round(t1, 2), "t2": round(t2, 2), "rr": rr, "room": rr is not None and rr >= min_rr,
                          "t1_basis": "next resistance zone" if nxt else "measured 2R (no zone above)",
                          "invalidation": f"15m close back below {f0(z['lo'])}",
                          "evidence": [f"seller zone {f0(z['lo'])}–{f0(z['hi'])} ({z.get('why')})"],
                          "cancel_if": [f"open above {f0(trig + 0.5 * atr)} (chasing)", "rejected at the zone on the first test"]}
    if sup:
        z = sup[0]
        trig, stop = z["lo"], z["hi"] + buf
        nxt = [r for r in sup[1:] if r["hi"] < trig]
        t1 = nxt[0]["hi"] if nxt else trig - 2 * (stop - trig)
        t2 = nxt[1]["hi"] if len(nxt) > 1 else t1 - (stop - trig)
        rr = round((trig - t1) / (stop - trig), 2) if stop > trig else None
        out["bearish"] = {"trigger": f"15m close below {f0(trig)}", "confirmation": "retest fails below the zone, price below VWAP",
                          "entry_area": [round(trig - 0.1 * atr, 2), round(trig, 2)], "stop": round(stop, 2),
                          "t1": round(t1, 2), "t2": round(t2, 2), "rr": rr, "room": rr is not None and rr >= min_rr,
                          "t1_basis": "next support zone" if nxt else "measured 2R (no zone below)",
                          "invalidation": f"15m close back above {f0(z['hi'])}",
                          "evidence": [f"buyer zone {f0(z['lo'])}–{f0(z['hi'])} ({z.get('why')})"],
                          "cancel_if": [f"open below {f0(trig - 0.5 * atr)} (chasing)", "held at the zone on the first test"]}
    lo = sup[0]["hi"] if sup else None
    hi = res[0]["lo"] if res else None
    out["neutral"] = {"no_trade_between": [lo, hi],
                      "rule": "no trade inside; range trades only at the edges after a rejection candle and a 15m close back inside"}
    return out


# ── builders ─────────────────────────────────────────────────────────────────

def _cue(ctx: dict, label: str):
    return next((c for c in ctx.get("global") or [] if c["label"] == label), None)


def premarket_text(states: dict, ctx: dict, now: datetime, min_rr: float = 1.5) -> str:
    lines = [f"🌅 <b>PRE-MARKET</b> · {now:%a %d %b} · {now:%H:%M} IST"]
    rows = []
    for lbl, short in (("S&P 500", "S&P 500"), ("Nasdaq", "Nasdaq"), ("Dow Jones", "Dow"), ("Nikkei 225", "Nikkei"),
                       ("Hang Seng", "Hang Seng"), ("Shanghai", "Shanghai"), ("Dollar index", "DXY"),
                       ("USD/INR", "USD/INR"), ("US 10Y yield", "US 10Y"), ("Brent crude", "Brent"), ("Gold", "Gold")):
        c = _cue(ctx, lbl)
        if c:
            rows.append(f"{short:<10}{c['last']:>10,.2f} {pct(c.get('change_pct')):>8}")
    if rows:
        as_of = sorted({c.get("as_of") for c in ctx["global"] if c.get("as_of")})
        lines += ["", f"<b>Global</b> <i>(Yahoo, delayed; closes {', '.join(as_of[-2:])})</i>", "<pre>" + esc("\n".join(rows)) + "</pre>"]
    else:
        lines += ["", "<b>Global</b>: unavailable"]
    g, v = ctx.get("gift"), ctx.get("vix")
    gv = []
    if g:
        gv.append(f"GIFT NIFTY {f0(g.get('last'))} ({pct(g.get('gap_pct'))} vs NIFTY close)")
    if v:
        gv.append(f"VIX {v.get('value', v.get('last', '—'))}")
    if gv:
        lines.append(esc(" · ".join(gv)) + " <i>(NSE)</i>")
    fd = ctx.get("fii_dii")
    if fd:
        lines.append(esc(f"FII {fd.get('fii_net_buy_sell'):+,.0f} cr · DII {fd.get('dii_net_buy_sell'):+,.0f} cr")
                     + f" <i>(reported, {esc(fd.get('date'))} — not live)</i>")
    pv = ctx.get("participants") or {}
    fii = (pv.get("groups") or {}).get("FII")
    if fii:
        chg = fii.get("fut_net_chg")
        lines.append(esc(f"FII index futures: {fii.get('long_pct')}% long"
                         + (f", net {chg:+,.0f} contracts vs prior" if chg is not None else ""))
                     + f" <i>(EOD {esc(pv.get('date'))})</i>")
    from engine import plan as planmod
    for k, st in states.items():
        pl = planmod.telegram_lines(k, st, esc, f0)
        if pl:            # the engine's 4H/1H/30m plan — the same numbers as the website's Plan panel
            lines += [""] + pl
            lv = st.get("levels") or {}
            lines.append(esc(" · ".join([f"PDH {f0(lv.get('pdh'))}", f"PDL {f0(lv.get('pdl'))}",
                                         f"PWH {f0(lv.get('pwh'))}", f"PWL {f0(lv.get('pwl'))}"])))
            continue
        mtf = {r["tf"]: r["label"][:4] for r in ((st.get("mtf") or {}).get("rows") or [])}
        tfs = " ".join(f"{tf.upper()} {mtf[tf]}" for tf in ("1mo", "1w", "1d", "4h", "1h") if tf in mtf)
        lv = st.get("levels") or {}
        sc = scenarios(st, min_rr)
        lines += ["", f"<b>{esc(k)}</b> {f0(st.get('price'))} · {esc(tfs)}"]
        tab = [f"{'':8}{'Up':>9}{'Down':>9}"]
        b, s = sc.get("bullish"), sc.get("bearish")
        def cell(x, key):
            return f0(x.get(key)) if x else "—"
        tab += [f"{'Trigger':8}{(f0(b['entry_area'][0]) if b else '—'):>9}{(f0(s['entry_area'][1]) if s else '—'):>9}",
                f"{'Stop':8}{cell(b, 'stop'):>9}{cell(s, 'stop'):>9}",
                f"{'T1':8}{cell(b, 't1'):>9}{cell(s, 't1'):>9}",
                f"{'R:R':8}{(('1:' + str(b['rr'])) if b and b['rr'] else '—'):>9}{(('1:' + str(s['rr'])) if s and s['rr'] else '—'):>9}"]
        lines.append("<pre>" + esc("\n".join(tab)) + "</pre>")
        notes = []
        for name, x in (("up", b), ("down", s)):
            if x and not x["room"]:
                notes.append(f"{name}: T1 too close (1:{x['rr']}) — no room, not a setup")
        nb = sc["neutral"]["no_trade_between"]
        if nb[0] and nb[1]:
            notes.append(f"no trade between {f0(nb[0])} and {f0(nb[1])}")
        lvl = [f"PDH {f0(lv.get('pdh'))}", f"PDL {f0(lv.get('pdl'))}", f"PWH {f0(lv.get('pwh'))}", f"PWL {f0(lv.get('pwl'))}"]
        notes.append(" · ".join(lvl))
        lines += [esc(n) for n in notes]
    ev = [e for e in ctx.get("events") or [] if e.get("date", "")[:10] == now.date().isoformat()]
    if ev:
        lines += ["", "📅 " + esc("; ".join(f"{e.get('event')}" for e in ev[:3]))]
    lines += ["", "<i>A map, not a call: pre-open bias picks the side about half the time. Wait for the first "
              "15-min close beyond a level after 9:45, then a retest.</i>"]
    return _fit("\n".join(lines))


def premarket_caption(k: str, st: dict, min_rr: float = 1.5) -> str:
    sc = scenarios(st, min_rr)
    out = [f"<b>{esc(k)} — 4H map</b>"]
    for name, x in (("Bullish", sc.get("bullish")), ("Bearish", sc.get("bearish"))):
        if not x:
            out.append(f"{name}: no valid zone in range")
            continue
        out.append(esc(f"{name}: {x['trigger']}, {x['confirmation']}. Stop {f0(x['stop'])}, T1 {f0(x['t1'])} "
                       f"({x['t1_basis']}), T2 {f0(x['t2'])}, R:R 1:{x['rr']}"
                       + ("" if x["room"] else " — no room") + f". Invalid: {x['invalidation']}."))
    nb = sc["neutral"]["no_trade_between"]
    if nb[0] and nb[1]:
        out.append(esc(f"Neutral: no trade between {f0(nb[0])} and {f0(nb[1])}."))
    return "\n".join(out)[:MAX_CAPTION]


def opening_text(states: dict, now: datetime) -> str:
    out = [f"🔔 <b>OPENING BRIEFING</b> · {now:%d %b %H:%M} IST"]
    for k, s in states.items():
        o = (s.get("opening") or {}).get("metrics") or {}
        sup = (s.get("zones") or {}).get("support") or []
        res = (s.get("zones") or {}).get("resistance") or []
        rows = [f"Open   {f0(o.get('open'))} ({o.get('gap_pct', 0):+.2f}%)" if o.get("open") else "Open   —",
                f"Prev   {f0(o.get('prev_low'))}–{f0(o.get('prev_high'))}",
                f"Res    {f0(res[0]['lo'])}–{f0(res[0]['hi'])}" if res else "Res    none valid",
                f"Sup    {f0(sup[0]['lo'])}–{f0(sup[0]['hi'])}" if sup else "Sup    none valid"]
        rg = s.get("regime") or {}
        plan = s.get("plan") or {}
        if plan.get("levels"):     # the plan's nearest levels (same as the website / chart)
            R = sorted([x for x in plan["levels"] if x["role"] == "R"], key=lambda x: x["price"])
            S = sorted([x for x in plan["levels"] if x["role"] == "S"], key=lambda x: -x["price"])
            rows = rows[:2] + [f"R1/R2  {f0(R[0]['price'])} / {f0(R[1]['price']) if len(R) > 1 else '—'}" if R else "Res    none",
                               f"S1/S2  {f0(S[0]['price'])} / {f0(S[1]['price']) if len(S) > 1 else '—'}" if S else "Sup    none"]
        word = {"BULLISH": "structure bullish", "BEARISH": "structure bearish", "RANGE": "structure two-sided"}.get(
            (plan.get("bias") or {}).get("label"))
        out += ["", f"<b>{esc(k)}</b> · {esc(word or str(rg.get('detail') or rg.get('regime')).replace('_', ' ').title())}",
                "<pre>" + esc("\n".join(rows)) + "</pre>"]
        if plan.get("headline"):
            out.append(esc(plan["headline"]))
        sc = plan.get("scenarios") or []
        if sc:            # the plan's triggers — the same as the 8:45 message, the website and PLAN_LEVEL
            for x in sc:
                if not x.get("ok"):
                    continue
                name = ("★ " if x["with_bias"] else "") + ("UPSIDE" if x["side"] == "LONG" else "DOWNSIDE") + \
                    (" (pullback)" if x["kind"] == "pullback" else "")
                out.append(f"• <b>{esc(name)}</b>: {esc(x['condition'])} → stop {f0(x['stop'])}, T1 {f0(x['t1'])}, "
                           f"T2 {f0(x['t2'])} (1:{x['rr']})")
            if plan.get("no_trade"):
                out.append(f"• <b>NO TRADE</b>: between {f0(plan['no_trade']['lo'])} and {f0(plan['no_trade']['hi'])}")
        else:
            for p in (s.get("opening") or {}).get("playbook", [])[:3]:
                out.append(f"• <b>{esc(p['name'])}</b>: {esc(p['confirmation'])}")
        liq = s.get("liquidity") or {}
        near = liq.get("stop_run_candidates") or []
        if near:
            out.append(esc("Liquidity near: " + ", ".join(f"{p['kind']} {f0(p['price'])}" for p in near[:3])))
    out += ["", "<i>Map, not a call: wait for the first 15-min close after 9:45 beyond a level, then a retest.</i>"]
    return _fit("\n".join(out))


def midday_text(states: dict, paper: dict, now: datetime) -> str:
    out = [f"🕚 <b>MIDDAY</b> · {now:%d %b %H:%M} IST"]
    for k, s in states.items():
        rg = s.get("regime") or {}
        lv = s.get("levels") or {}
        vw = lv.get("vwap")
        rows = [f"Now    {f0(s.get('price'))} ({(s.get('change_pct') or 0):+.2f}%)",
                f"VWAP   {f0(vw)} ({'above' if vw and s.get('price') and s['price'] > vw else 'below'})",
                f"OR     {f0(lv.get('or_low'))}–{f0(lv.get('or_high'))}"]
        oa = s.get("options") or {}
        if oa.get("atm_iv"):
            rows.append(f"ATM IV {oa['atm_iv']:.1f}% ({(oa.get('iv_change_day') or 0):+.1f})")
        out += ["", f"<b>{esc(k)}</b> · {esc(str(rg.get('detail') or rg.get('regime')).replace('_', ' ').lower())}",
                "<pre>" + esc("\n".join(rows)) + "</pre>"]
        ev = ((s.get("structure") or {}).get("15m") or {}).get("events") or []
        today = [e for e in ev if str(e.get("t", ""))[:10] == now.date().isoformat()]
        if today:
            out.append(esc("15m: " + " → ".join(f"{e['kind']} {e['dir']} {f0(e['level'])} ({str(e['t'])[11:16]})" for e in today[-3:])))
        liq = (s.get("liquidity") or {}).get("events") or []
        if liq:
            out.append(esc("Liquidity: " + liq[-1]["words"] + f" ({liq[-1]['t'][11:16]})"))
        sigs = ((s.get("decision") or {}).get("signals")) or []
        live = [x for x in sigs if x.get("state") in ("BUY CE", "BUY PE", "CONFIRMED", "DEVELOPING")]
        if live:
            out.append(esc("Setups: " + ", ".join(f"{x['strategy'].replace('_', ' ').lower()} {x['direction'].lower()} "
                                                  f"({x['state'].lower()})" for x in live[:3])))
    d = paper.get("desk_today") or []
    if d:
        out += ["", f"<b>Paper</b>: {len(d)} trade(s) today, {sum(1 for p in d if p['status'] == 'open')} open"]
    return _fit("\n".join(out))


def eod_text(states: dict, paper: dict, now: datetime) -> str:
    out = [f"🌙 <b>END OF DAY</b> · {now:%d %b}"]
    for k, s in states.items():
        rg = s.get("regime") or {}
        out += ["", f"<b>{esc(k)}</b> {f0(s.get('price'))} ({(s.get('change_pct') or 0):+.2f}%) · "
                    f"{esc(str(rg.get('detail') or rg.get('regime')).replace('_', ' ').lower())}",
                f"Opening: {esc(', '.join(b['name'].replace('_', ' ').lower() for b in (s.get('opening') or {}).get('behaviours', [])) or 'nothing classified')}"]
        ev = [e for e in ((s.get("structure") or {}).get("15m") or {}).get("events") or []
              if str(e.get("t", ""))[:10] == now.date().isoformat()]
        if ev:
            out.append(esc("Structure: " + " → ".join(f"{e['kind']} {e['dir']} {f0(e['level'])}" for e in ev[-4:])))
        liq = (s.get("liquidity") or {}).get("events") or []
        if liq:
            out.append(esc(f"Liquidity: {len(liq)} event(s); last — {liq[-1]['words']}"))
        plan = s.get("plan") or {}
        pup = next((x for x in plan.get("scenarios") or [] if x["side"] == "LONG" and x["kind"] == "break"), None)
        pdn = next((x for x in plan.get("scenarios") or [] if x["side"] == "SHORT" and x["kind"] == "break"), None)
        sc = scenarios(s)
        if pup or pdn:
            word = {"BULLISH": "bullish", "BEARISH": "bearish", "RANGE": "two-sided"}.get((plan.get("bias") or {}).get("label"), "")
            out.append(esc(f"Tomorrow ({word} structure): up only above {f0((pup or {}).get('trigger'))}, "
                           f"down only below {f0((pdn or {}).get('trigger'))} (15m close + retest)"))
        elif sc.get("bullish") or sc.get("bearish"):
            out.append(esc("Tomorrow: up only above " + f0((sc.get("bullish") or {}).get("entry_area", [None])[0])
                           + ", down only below " + f0((sc.get("bearish") or {}).get("entry_area", [None, None])[1])
                           + " (15m close + retest)"))
    d = paper.get("desk_today") or []
    out += ["", f"<b>Paper desk</b>: {len(d)} trade(s)"]
    for p in d:
        out.append(f"• {esc(p['strategy'].replace('_', ' ').lower())} {esc(p['direction'].lower())}: "
                   f"{esc(p.get('exit_reason') or p['status'])}"
                   + (f", {p['pts']:+.0f} index pts" if p.get("pts") is not None else ""))
    closed = [f for f in paper.get("forward_today") or [] if f.get("status") == "closed"]
    if closed:
        out.append(f"<b>Forward tests</b>: {len(closed)} closed")
        for f in closed[:8]:
            out.append(f"• {esc(f['instrument'])} {esc(f['strategy'].replace('_', ' ').lower())}: "
                       f"{(f.get('r') or 0):+.2f}R ({esc(f.get('exit_reason'))})")
    return _fit("\n".join(out))


def weekly_text(paper_week: list[dict], forward_week: list[dict], now: datetime) -> str:
    out = [f"📊 <b>WEEK</b> · to {now:%d %b}", ""]
    closed = [p for p in paper_week if p["status"] == "closed"]
    wins = sum(1 for p in closed if (p.get("net") or 0) > 0)
    out.append(f"<b>Paper desk</b>: {len(closed)} closed, {wins} won" + (f" ({wins / len(closed):.0%})" if closed else ""))
    by: dict = {}
    for f in forward_week:
        if f.get("status") == "closed" and f.get("r") is not None:
            b = by.setdefault(f["strategy"], [0, 0.0])
            b[0] += 1
            b[1] += f["r"]
    if by:
        rows = [f"{k.replace('_', ' ').lower()[:18]:<18}{n:>3}{r:>+7.1f}R" for k, (n, r) in sorted(by.items(), key=lambda x: -x[1][1])]
        out += ["<b>Forward tests</b> (underlying, R)", "<pre>" + esc("\n".join(rows[:12])) + "</pre>"]
    out.append("<i>Forward results are a small sample: no strategy is promoted on them.</i>")
    return _fit("\n".join(out))


def monthly_text(lab: dict, forward_month: list[dict], now: datetime) -> str:
    out = [f"🗓 <b>STRATEGY REPORT</b> · {now:%B %Y}", ""]
    rows = []
    for sid, per in sorted(lab.items()):
        for inst, v in per.items():
            rows.append(f"{sid.replace('_', ' ').lower()[:16]:<16}{inst[:3]:>4}{v.get('trades', 0):>4}"
                        f"{(v.get('expectancy_r') or 0):>+6.2f} {str(v.get('verdict', ''))[:5]}")
    if rows:
        out += ["<b>Backtest</b> (trades, avg R, verdict)", "<pre>" + esc("\n".join(rows[:24])) + "</pre>"]
    n = sum(1 for f in forward_month if f.get("status") == "closed")
    out.append(f"Forward tests closed this month: {n}")
    out.append("<i>Strategies without enough evidence stay UNVALIDATED; REJECTED ones never paper-trade.</i>")
    return _fit("\n".join(out))


def _fit(text: str) -> str:
    """Telegram-safe length: drop trailing lines (never cut inside an HTML tag)."""
    if len(text) <= MAX_TEXT:
        return text
    lines = text.split("\n")
    while lines and len("\n".join(lines)) > MAX_TEXT - 20:
        lines.pop()
    out = "\n".join(lines)
    if out.count("<pre>") > out.count("</pre>"):
        out += "</pre>"
    return out + "\n…"
