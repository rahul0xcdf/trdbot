"""
The trading desk: assembles the 4H price-action map, order flow, events and
the paper-trading book into one payload for the website, and writes the
research note a desk analyst would — a factor scorecard, if/then scenarios
and a "what to watch" list. Rules only: every sentence comes from a number
computed in structure.py / orderflow.py / event_impact.py / paper.py.

  POST {WEB_INGEST_URL} with {"kind": "desk", ...}  (same token as reports)

Not financial advice: the note describes what the market structure and
positioning show and which levels decide the next move.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import requests

from modules import market_data, nse_data, orderflow as of
from modules.publish import clean

OUT = Path("data/web")


def _r(x, nd=0):
    try:
        return None if x is None else round(float(x), nd)
    except (TypeError, ValueError):
        return None


def _fmt(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


# ── Research note ─────────────────────────────────────────────────────────────

def _nearest(levels: list[dict], price: float, role: str) -> dict | None:
    xs = [l for l in levels if l["role"] == role]
    return min(xs, key=lambda l: abs(l["price"] - price)) if xs else None


def analyst_note(key: str, st: dict, flow: dict | None, chf: dict | None, fut: dict | None,
                 parts: dict | None, cash: dict | None, cues: dict, vix: dict | None,
                 events: dict | None, label: str) -> dict:
    """Scorecard → bias, plus scenarios and a watch list."""
    a4, a1d, a1h = st.get("4H") or {}, st.get("1D") or {}, st.get("1H") or {}
    price = a4.get("price") or a1d.get("price")
    if not price:
        return {"ok": False}
    t4, td, th = a4.get("trend") or {}, a1d.get("trend") or {}, a1h.get("trend") or {}
    zones, levels = a4.get("zones") or [], a4.get("levels") or []
    atr4, atrd = a4.get("atr") or 0, a1d.get("atr") or 0
    rows = []

    def add(name, tone, value, why, weight=1.0):
        rows.append({"factor": name, "tone": round(max(min(tone, 1), -1), 2), "value": value, "why": why,
                     "weight": weight})

    if td:
        add("Daily trend", td["score"] / 3, f"{td['label']} ({td['strength']})",
            f"Daily swings {td['swing_words']}; {td['ema_words']}.", 1.5)
    if t4:
        brk = t4.get("last_break")
        add("4H trend", t4["score"] / 3, f"{t4['label']} — {t4['phase']}",
            (f"Last structure break: {brk['kind']} {'up' if brk['dir'] == 'up' else 'down'} through {_fmt(brk['level'])}. "
             if brk else "") + f"{t4['ema_words']}; ADX {t4.get('adx')}.", 2)
    if th:
        add("1H momentum", th["score"] / 3, f"{th['label']} — {th['phase']}", f"1H {th['ema_words']}.", 1)
    # Location: are we sitting on support or pressing into resistance?
    inside = next((z for z in zones if z.get("inside")), None)
    near_sup = [z for z in zones if z["type"] == "demand" and not z.get("inside") and z["dist_pts"] <= atr4 * 1.0]
    near_res = [z for z in zones if z["type"] == "supply" and not z.get("inside") and z["dist_pts"] <= atr4 * 1.0]
    if inside:
        tone = {"strong": 0.7, "medium": 0.5}.get(inside["strength"], 0.3) * (1 if inside["type"] == "demand" else -1)
        add("Location", tone, f"inside 4H {inside['type']} {_fmt(inside['low'])}–{_fmt(inside['high'])}",
            f"A {inside['freshness']} {inside['pattern']} zone — "
            f"{'buyers' if inside['type'] == 'demand' else 'sellers'} tend to react here.", 1.5)
    elif near_res:
        z = near_res[0]
        add("Location", -0.5, f"{_fmt(z['dist_pts'])} pts below 4H supply {_fmt(z['low'])}",
            "Little room before sellers' zone — upside may stall there.", 1.5)
    elif near_sup:
        z = near_sup[0]
        add("Location", 0.5, f"{_fmt(z['dist_pts'])} pts above 4H demand {_fmt(z['high'])}",
            "A buyers' zone sits just below — dips into it are where longs get defended.", 1.5)
    else:
        sup = _nearest(levels, price, "support")
        res = _nearest(levels, price, "resistance")
        add("Location", 0, f"between {_fmt(sup and sup['price'])} and {_fmt(res and res['price'])}",
            "Away from major zones — no location edge.", 0.5)
    if fut and fut.get("label") not in (None, "unknown"):
        add("Futures OI", fut["tone"], fut["label"], fut["words"], 2)
    if chf and chf.get("net_writing") is not None:
        tot = abs(chf["ce_chg_near"] or 0) + abs(chf["pe_chg_near"] or 0) or 1
        lean = (chf["net_writing"] or 0) / tot
        add("Option writers", lean, ("floor building" if lean > 0.25 else "ceiling building" if lean < -0.25 else "balanced")
            + f" · PCR {chf.get('pcr')}",
            f"Put wall {_fmt((chf.get('put_wall') or {}).get('strike'))}, call wall "
            f"{_fmt((chf.get('call_wall') or {}).get('strike'))}, max pain {_fmt(chf.get('max_pain'))}.", 1.5)
    fii = ((parts or {}).get("groups") or {}).get("FII")
    if fii and fii.get("long_pct") is not None:
        chg = fii.get("fut_net_chg") or 0
        add("FII positioning", 0.5 if chg > 0 else -0.5 if chg < 0 else 0,
            f"{fii['long_pct']:.0f}% long in index futures",
            ("Heavily short: covering adds fuel to rallies. " if fii["long_pct"] < 30 else "")
            + f"Net {'added longs / cut shorts' if chg > 0 else 'added shorts / cut longs' if chg < 0 else 'unchanged'} "
              f"last session.", 1.5)
    if cash and cash.get("fii_net_buy_sell") is not None:
        fv = cash["fii_net_buy_sell"]
        add("FII cash", 0.5 if fv > 1000 else -0.5 if fv < -1000 else 0, f"₹{fv:+,.0f} cr",
            f"DII ₹{(cash.get('dii_net_buy_sell') or 0):+,.0f} cr ({cash.get('date')}).", 1)
    spx, gift = cues.get("spx"), cues.get("gift")
    if spx is not None or gift is not None:
        g = gift if gift is not None else spx
        add("Global cues", 0.6 if g >= 0.4 else -0.6 if g <= -0.4 else 0,
            " · ".join(x for x in [f"GIFT Nifty {gift:+.2f}%" if gift is not None else None,
                                   f"S&P 500 {spx:+.2f}%" if spx is not None else None] if x),
            "Overnight / global risk mood that decides the opening gap.", 1)
    if vix and vix.get("value") is not None:
        v, vc = vix["value"], vix.get("change_pct") or 0
        add("Volatility", -0.3 if vc >= 5 else 0.2 if vc <= -5 else 0, f"India VIX {v:.1f} ({vc:+.1f}%)",
            ("Rising VIX = traders paying up for protection; option premiums get dearer. " if vc > 0 else
             "Falling VIX = calm; cheaper premiums, smaller ranges. ")
            + ("VIX above 20: expect wide swings." if v >= 20 else ""), 0.5)
    risk_ev = [e for e in (events or {}).get("today", []) + (events or {}).get("upcoming", [])[:12]
               if e.get("impact") == "HIGH" and e.get("status") != "released"][:3]
    score = sum(r["tone"] * r["weight"] for r in rows) / (sum(r["weight"] for r in rows) or 1)
    agree_up = sum(1 for r in rows if r["tone"] >= 0.25)
    agree_dn = sum(1 for r in rows if r["tone"] <= -0.25)
    if score >= 0.35:
        bias = "Bullish"
    elif score >= 0.12:
        bias = "Mildly bullish"
    elif score <= -0.35:
        bias = "Bearish"
    elif score <= -0.12:
        bias = "Mildly bearish"
    else:
        bias = "Neutral"
    stretched = (td.get("direction") == "up" and a1d.get("price") and td.get("ema20")
                 and (a1d["price"] - td["ema20"]) > 1.5 * atrd)
    if stretched and bias.endswith("ullish"):
        bias += " (stretched)"
    sc = scenarios(key, price, a4, a1d, chf, bias)
    watch = watchlist(key, price, a4, chf, fii, risk_ev, fut)
    summary = (f"{label}: {bias.lower()} — {agree_up} of {len(rows)} factors lean bullish, {agree_dn} bearish. "
               f"4H {t4.get('label', '—').lower()} ({t4.get('phase', '—')}); daily {td.get('label', '—').lower()}.")
    if stretched:
        summary += f" Price is {((a1d['price'] - td['ema20']) / atrd):.1f} daily ATRs above the 20-day EMA — extended, so chasing is poor value; pullbacks are the better entries."
    return {"ok": True, "bias": bias, "score": round(score, 2), "factors": rows, "agree_up": agree_up,
            "agree_down": agree_dn, "summary": summary, "scenarios": sc, "watch": watch,
            "event_risk": [{"date": e["date"], "event": e["event"], "time": e.get("time")} for e in risk_ev],
            "ranges": {"atr_day": _r(atrd), "atr_4h": _r(atr4),
                       "next_day_low": _r(price - 0.6 * atrd) if atrd else None,
                       "next_day_high": _r(price + 0.6 * atrd) if atrd else None,
                       "expiry_low": chf and chf.get("range_low"), "expiry_high": chf and chf.get("range_high"),
                       "expiry": chf and chf.get("expiry")}}


def scenarios(key: str, price: float, a4: dict, a1d: dict, chf: dict | None, bias: str) -> list[dict]:
    """Base / bull / bear cases built from the real levels, each with a trigger and an invalidation."""
    t4 = a4.get("trend") or {}
    levels = a4.get("levels") or []
    zones = a4.get("zones") or []
    sup = sorted([l["price"] for l in levels if l["role"] == "support"], reverse=True)
    res = sorted([l["price"] for l in levels if l["role"] == "resistance"])
    dem = sorted([z for z in zones if z["type"] == "demand"], key=lambda z: -z["high"])
    sup_z = sorted([z for z in zones if z["type"] == "supply"], key=lambda z: z["low"])
    cw = (chf or {}).get("call_wall") or {}
    pw = (chf or {}).get("put_wall") or {}
    up_obj = [x for x in [res[0] if res else None, sup_z[0]["low"] if sup_z else None, cw.get("strike"),
                          (chf or {}).get("range_high")] if x and x > price]
    dn_obj = [x for x in [sup[0] if sup else None, dem[0]["high"] if dem else None, pw.get("strike"),
                          (chf or {}).get("range_low")] if x and x < price]
    r1 = min(up_obj) if up_obj else price + (a4.get("atr") or 0)
    r2 = sorted(set(up_obj))[1] if len(set(up_obj)) > 1 else r1 + (a4.get("atr") or 0)
    s1 = max(dn_obj) if dn_obj else price - (a4.get("atr") or 0)
    s2 = sorted(set(dn_obj), reverse=True)[1] if len(set(dn_obj)) > 1 else s1 - (a4.get("atr") or 0)
    prot = t4.get("protected")
    out = []
    if "ullish" in bias:
        out.append({"name": "Base case", "tone": "up",
                    "text": f"Trend continuation: dips toward {_fmt(s1)} get bought while price holds above it; "
                            f"upside objective {_fmt(r1)} then {_fmt(r2)}.",
                    "trigger": f"Hold above {_fmt(s1)} on 1H closes", "invalidation": f"1H close below {_fmt(s1)}"})
    elif "earish" in bias:
        out.append({"name": "Base case", "tone": "down",
                    "text": f"Trend continuation: bounces toward {_fmt(r1)} get sold while price stays below it; "
                            f"downside objective {_fmt(s1)} then {_fmt(s2)}.",
                    "trigger": f"Stay below {_fmt(r1)} on 1H closes", "invalidation": f"1H close above {_fmt(r1)}"})
    else:
        out.append({"name": "Base case", "tone": "flat",
                    "text": f"Range: {_fmt(s1)}–{_fmt(r1)} likely contains price until one side breaks with a "
                            f"1H close; fade the edges, avoid the middle.",
                    "trigger": f"Rejection at {_fmt(s1)} or {_fmt(r1)}", "invalidation": "a 1H close outside the range"})
    out.append({"name": "Bull case", "tone": "up",
                "text": f"Acceptance above {_fmt(r1)} (a 1H close and a retest that holds) opens {_fmt(r2)}"
                        + (f"; call writers at {_fmt(cw.get('strike'))} would be forced to cover — fuel for the move."
                           if cw.get("strike") and cw.get("strike") >= r1 else "."),
                "trigger": f"1H close above {_fmt(r1)}", "invalidation": f"back below {_fmt(r1)} within the hour"})
    out.append({"name": "Bear case", "tone": "down",
                "text": f"A 1H close below {_fmt(s1)} targets {_fmt(s2)}"
                        + (f"; below {_fmt(prot)} the 4H trend flips (change of character)." if prot and t4.get("direction") == "up"
                           else "."),
                "trigger": f"1H close below {_fmt(s1)}", "invalidation": f"reclaim of {_fmt(s1)}"})
    return out


def watchlist(key, price, a4, chf, fii, risk_ev, fut) -> list[str]:
    t4 = a4.get("trend") or {}
    out = []
    up = t4.get("direction") == "up"
    if t4.get("resume") and t4.get("direction") in ("up", "down"):
        beyond = price > t4["resume"] if up else price < t4["resume"]
        if beyond:
            out.append(f"Fresh break of structure: price is through the last swing {'high' if up else 'low'} "
                       f"{_fmt(t4['resume'])}. Old {'resistance' if up else 'support'} there should now act as "
                       f"{'support' if up else 'resistance'} — a retest that holds is the classic continuation entry.")
        else:
            out.append(f"A 4H close {'above' if up else 'below'} {_fmt(t4['resume'])} confirms the next leg of the "
                       "4H trend (break of structure).")
    if t4.get("protected"):
        out.append(f"{_fmt(t4['protected'])} is the 4H line in the sand — a 4H close "
                   f"{'below' if t4.get('direction') == 'up' else 'above'} it flips the trend (CHoCH).")
    tl = (a4.get("trendlines") or {})
    if tl.get("support"):
        out.append(f"Rising 4H trendline near {_fmt(tl['support']['now'])} ({tl['support']['touches']} touches) — "
                   "first dynamic support on a pullback.")
    if tl.get("broken_support") and price < tl["broken_support"]["now"]:
        out.append(f"The steeper rising trendline broke near {_fmt(tl['broken_support']['now'])} — momentum has "
                   "cooled from its fastest pace; expect slower, two-way trade.")
    fresh = [z for z in a4.get("zones") or [] if z["freshness"] == "fresh"]
    if fresh:
        z = fresh[0]
        out.append(f"Fresh 4H {z['type']} {_fmt(z['low'])}–{_fmt(z['high'])} ({z['pattern']}, {z['strength']}) — "
                   f"first test of an untouched zone usually gets a reaction.")
    if chf and chf.get("call_wall") and chf.get("put_wall"):
        out.append(f"OI walls: {_fmt(chf['put_wall']['strike'])} (puts) / {_fmt(chf['call_wall']['strike'])} (calls). "
                   "If price pushes into a wall and that side's OI starts falling, writers are covering → breakout fuel.")
    if fii and fii.get("long_pct") is not None and fii["long_pct"] < 30:
        out.append(f"FIIs only {fii['long_pct']:.0f}% long in index futures: a rise in that number over the next "
                   "sessions = short covering (supportive); a further fall = fresh shorting.")
    if fut and fut.get("label") == "short covering":
        out.append("Today's rise is short covering — needs fresh long buildup (price up + OI up) to sustain.")
    for e in risk_ev:
        out.append(f"Event risk: {e['event']} ({e['date']}{', ' + e['time'] if e.get('time') else ''}) — "
                   "size down or stay flat into it.")
    return out[:9]


# ── One-shot gather (premarket / evening / manual) ───────────────────────────

def cue_moves() -> dict:
    out = {"spx": None, "gift": None}
    try:
        for c in market_data.get_global_cues():
            if c["label"] in ("S&P 500", "S&P500", "SPX"):
                out["spx"] = c["change_pct"]
    except Exception as e:
        print(f"[WARN] desk.cue_moves: {e}")
    g = nse_data.get_gift_nifty()
    if g:
        out["gift"] = g.get("change_pct")
    return out


def publish(payload: dict) -> bool:
    if os.environ.get("PREVIEW", "").strip().lower() == "true":
        print(f"[SKIP] desk publish {payload.get('kind')}: preview run — website not updated")
        return False
    url = (os.environ.get("WEB_INGEST_URL") or "").strip()
    token = (os.environ.get("WEB_INGEST_TOKEN") or "").strip()
    body = json.dumps(clean(payload), ensure_ascii=False, separators=(",", ":"))
    dry = (os.environ.get("DRY_RUN") or "").strip().lower() in ("1", "true", "yes")
    if dry or not url:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{payload['kind']}.json").write_text(body)
        print(f"[OK] desk publish (local): data/web/{payload['kind']}.json ({len(body) / 1024:.0f} KB)")
        return True
    for attempt in (1, 2):
        try:
            r = requests.post(url, data=body.encode(), timeout=20,
                              headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
            if r.status_code < 300:
                print(f"[OK] desk publish: {payload['kind']} ({len(body) / 1024:.0f} KB)")
                return True
            print(f"[WARN] desk publish {attempt}: HTTP {r.status_code} {r.text[:200]}")
            if r.status_code in (400, 401, 403, 413, 422):
                return False
        except Exception as e:
            print(f"[WARN] desk publish {attempt}: {e}")
    return False


def fetch_settings() -> dict | None:
    """Paper-trading settings saved on the website (Settings page), if reachable."""
    url = (os.environ.get("WEB_INGEST_URL") or "").strip()
    if not url:
        return None
    try:
        r = requests.get(url.replace("/api/ingest", "/api/paper/settings"), timeout=10,
                         headers={"Authorization": f"Bearer {os.environ.get('WEB_INGEST_TOKEN', '')}"})
        if r.status_code == 200:
            return (r.json() or {}).get("settings")
    except Exception as e:
        print(f"[WARN] desk.fetch_settings: {e}")
    return None


def fetch_book() -> dict | None:
    """Today's saved desk state + closed-trade history from the website (for resuming)."""
    url = (os.environ.get("WEB_INGEST_URL") or "").strip()
    if not url:
        return None
    try:
        r = requests.get(url.replace("/api/ingest", "/api/paper/book"), timeout=15,
                         headers={"Authorization": f"Bearer {os.environ.get('WEB_INGEST_TOKEN', '')}"})
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"[WARN] desk.fetch_book: {e}")
    return None


def fetch_morning(today) -> dict:
    """
    Today's 8:45 AM plan levels from the website ({index: {"bull": {...}, "bear": {...}}}),
    the starting plan for the live re-plan (modules/replan.py). Only sides that passed the
    planner's R:R check. Empty if the report hasn't published yet or the site is unreachable.
    """
    url = (os.environ.get("WEB_INGEST_URL") or "").strip()
    if not url:
        return {}
    try:
        r = requests.get(url.replace("/api/ingest", "/api/latest"), timeout=15)
        if r.status_code != 200:
            return {}
        pre = ((r.json() or {}).get("latest") or {}).get("premarket") or {}
        if pre.get("plan_for") != today.isoformat():
            return {}
        out = {}
        for key, ix in (pre.get("indices") or {}).items():
            plan = (ix or {}).get("plan") or {}
            sides = {s: {f: plan[s].get(f) for f in ("entry", "stop", "t1", "t2", "rr1")}
                     for s in ("bull", "bear") if (plan.get(s) or {}).get("rr_ok") and plan[s].get("entry") is not None}
            if sides:
                out[key] = sides
        return out
    except Exception as e:
        print(f"[WARN] desk.fetch_morning: {e}")
        return {}
