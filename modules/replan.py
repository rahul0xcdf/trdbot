"""
Live re-plan — the intraday plan follows market structure instead of staying
fixed at the 8:45 AM levels.

The 8:45 plan is a forecast made before the open. Once the market trades, its
own structure decides. This module walks today's CLOSED candles in time
order (no look-ahead — a swing only counts once it is confirmed) and
re-plans on every structure change:

  swing points  the highest high / lowest low of ±k structure candles,
                usable only k candles later (when it is actually known)
  BOS           break of structure: a candle CLOSES beyond the last swing high
                (low) in the trend's direction → continuation; the plan stays
                with the trend and the broken swing becomes the new trigger
  CHoCH         change of character: a close beyond the last swing low (high)
                AGAINST the trend → the old plan is cancelled, an open trade is
                exited at that close, and a plan in the new direction is drawn
  the plan      a CE (PE) setup only on a RETEST of the broken level that holds
                (a 5-min candle comes back to it and closes beyond it again).
                Stop = the planner's buffer beyond the level (or the retest
                candle's extreme if that is further). T1 = the next real level
                with ≥ 1.5R of room — otherwise no trade ("no room"); T2 = the
                level after it (or T1 + 1R). Never on the breakout candle itself.
  managing      at T1 the stop moves to entry; exit at T2, on the stop, on a
                CHoCH against the trade, or at 15:15
  choppy days   after `max_flips` changes of character the engine stands
                aside: "range — no new trade until it breaks X or Y"

`run()` is a pure function of today's closed candles + the day's reference
levels, so the live desk, the website chart and the replays in
tools/replan_backtest.py all see exactly the same plans. Parameters were
picked on the 60-session replay in tools/replan_backtest.py (see DEFAULTS).
"""

from __future__ import annotations

import math
from datetime import datetime

import pandas as pd

from modules import levels as lv

# Chosen on tools/replan_backtest.py (59 sessions Sep–Dec 2026, 1 lot, ₹ ≈ points × 0.5 delta
# × lot − ₹70). 15-min structure with 1-candle swings, VWAP-side entries:
#   NIFTY       38 trades, 53% won, +22R (≈ ₹26.8k) vs the fixed 8:45 plan's 23 trades, +8–9R (≈ ₹12k)
#   BANK NIFTY  28 trades, 50% won, +14R (≈ ₹19.9k) vs the fixed plan's 11–13 trades, ≈ 0R
# Both halves of the sample were positive on both indices. 5-min structure traded
# more for less per trade; 15-min with 2-candle swings was too slow (BANK NIFTY lost).
# Most of the edge is the day's first clean 15-min break + retest; later BOS / CHoCH
# re-plans were roughly break-even — their job is getting out when the day turns
# (exit on CHoCH added ≈ +1R per index and cut BANK NIFTY's drawdown).
# or_seed (added 3 Dec 2026, same 58 completed sessions): NIFTY +24.5R → +27.6R, win 54% → 57%,
# max drawdown ₹7.6k → ₹5.6k; BANK NIFTY +15.8R → +19.2R, win 54% → 56%; both halves better on both.
DEFAULTS = {
    "tf": 15,               # structure timeframe (minutes): 5 or 15
    "k": 1,                 # swing strength (candles each side)
    "min_rr": 2.0,          # first target must pay ≥ this × the risk (1:2 — see planner.MIN_RR)
    "max_flips": 2,         # changes of character before standing aside (None = never)
    "entry_from": (9, 45),  # first entry candle close
    "entry_until": (14, 45),
    "square_off": (15, 15),
    "max_trades": 3,
    "max_losses": 2,
    "trail_bos": True,      # a BOS in the trade's direction trails the stop behind the new swing
    "vwap_filter": True,    # entries only on the VWAP side of the trade
    "adaptive": True,       # False = keep the 8:45 plan all day (the old behaviour; replay baseline)
    "exit_on_choch": True,  # close an open trade on a change of character against it
    "be_at_r": None,        # move the stop to entry once the trade is this many R in profit
    "t1_cap_r": None,       # T1 no further than this many R (None = the next real level)
    "t2_min_r": None,       # T2 at least this many R from the entry (None = the level after T1)
    "fixed_rr": None,       # (2, 3) = T1 / T2 at exactly 2R / 3R from the fill, levels ignored
    "or_seed": True,        # the 9:15–9:45 range counts as structure (structure_walk or_until)
}


def _r(x, nd=2):
    return lv._r(x, nd)


def _mins(t) -> int:
    return t.hour * 60 + t.minute


def _fmt(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


# ── Structure on closed candles ───────────────────────────────────────────────

def structure_walk(sb: pd.DataFrame, k: int, tol: float = 0.0, or_until=None) -> list[dict]:
    """
    Walk structure candles in order and return, for each candle j, the swings
    confirmed AT its close and any break on its close:
      [{"j", "t_close", "swings": [...], "events": [...], "trend"}]
    A swing at i is confirmed at j = i + k (left side may be shorter at the
    open). A break needs a CLOSE beyond the swing by more than `tol`.

    or_until (a timestamp, e.g. 9:45): when the candle closing at that time is
    done, the opening range's high / low become the reference high / low if no
    confirmed swing is further out. A day that trends straight from the open
    never forms a swing on the trending side (3 Dec 2026: NIFTY fell 240 pts
    from 9:15 to 10:10 with no 15-min swing low, so the engine kept the 8:45
    bullish plan); its first real break is the opening range giving way.
    """
    n = len(sb)
    if not n:
        return []
    hi, lo = sb["High"].to_numpy(float), sb["Low"].to_numpy(float)
    cl, op = sb["Close"].to_numpy(float), sb["Open"].to_numpy(float)
    step = (sb.index[1] - sb.index[0]) if n > 1 else pd.Timedelta(minutes=15)
    ref = {"H": None, "L": None}
    trend = 0
    out = []
    for j in range(n):
        swings = []
        i = j - k
        if i >= 0:
            left = max(0, i - k)
            if hi[i] >= hi[left:j + 1].max() and (i == left or hi[i] > hi[left:i].max()):
                s = {"kind": "H", "price": _r(hi[i]), "t": sb.index[i], "i": i, "broken": False}
                swings.append(s)
                ref["H"] = s
            if lo[i] <= lo[left:j + 1].min() and (i == left or lo[i] < lo[left:i].min()):
                s = {"kind": "L", "price": _r(lo[i]), "t": sb.index[i], "i": i, "broken": False}
                swings.append(s)
                ref["L"] = s
        if or_until is not None and sb.index[j] + step == or_until:
            ih, il = int(hi[:j + 1].argmax()), int(lo[:j + 1].argmin())
            if ref["H"] is None or ref["H"]["broken"] or ref["H"]["price"] < hi[ih]:
                ref["H"] = {"kind": "H", "price": _r(hi[ih]), "t": sb.index[ih], "i": j, "broken": False, "or": True}
            if ref["L"] is None or ref["L"]["broken"] or ref["L"]["price"] > lo[il]:
                ref["L"] = {"kind": "L", "price": _r(lo[il]), "t": sb.index[il], "i": j, "broken": False, "or": True}
        events = []
        brk = []
        h, l_ = ref["H"], ref["L"]
        if h and not h["broken"] and h["i"] < j and cl[j] > h["price"] + tol:
            brk.append(("up", h))
        if l_ and not l_["broken"] and l_["i"] < j and cl[j] < l_["price"] - tol:
            brk.append(("down", l_))
        if len(brk) == 2:  # an outside candle closing beyond both: keep the side it closed on
            brk = [b for b in brk if (b[0] == "up") == (cl[j] >= op[j])]
        for d, s in brk:
            s["broken"] = True
            sgn = 1 if d == "up" else -1
            kind = "CHoCH" if trend == -sgn else "BOS" if trend == sgn else "break"
            other = ref["L"] if d == "up" else ref["H"]
            events.append({"kind": kind, "dir": d, "level": s["price"], "swing_t": s["t"],
                           "protect": other["price"] if other else None, "or": bool(s.get("or"))})
            trend = sgn
        out.append({"j": j, "t_close": sb.index[j] + step, "swings": swings, "events": events, "trend": trend,
                    "last_high": ref["H"]["price"] if ref["H"] else None,
                    "last_low": ref["L"]["price"] if ref["L"] else None})
    return out


# ── Targets ───────────────────────────────────────────────────────────────────

def _targets(side: str, entry: float, risk: float, named: list[tuple[str, float]], min_rr: float,
             tol: float, reach: float | None = None, t2_min_r: float | None = None,
             fixed: tuple | None = None) -> dict:
    """T1 = the next level beyond entry (must pay ≥ min_rr × risk, else no room); T2 = the one after,
    at least t2_min_r × risk away when set. fixed=(2, 3): T1 / T2 at exactly 2R / 3R, levels ignored.
    `reach` = the furthest price the breakout has already traded to: levels it already went through
    (including its own fresh high / low) are not targets."""
    up = side == "bull"
    sgn = 1 if up else -1
    if fixed:
        return {"t1": _r(entry + sgn * fixed[0] * risk), "t2": _r(entry + sgn * fixed[1] * risk),
                "rr1": float(fixed[0]), "ok": True, "note": f"measured 1:{fixed[0]:g} / 1:{fixed[1]:g}"}
    out = _level_targets(side, entry, risk, named, min_rr, tol, reach)
    if out["ok"] and t2_min_r and out["t2"] is not None and abs(out["t2"] - entry) < t2_min_r * risk:
        out["t2"] = _r(entry + sgn * t2_min_r * risk)
    return out


def _level_targets(side: str, entry: float, risk: float, named: list[tuple[str, float]], min_rr: float,
                   tol: float, reach: float | None = None) -> dict:
    up = side == "bull"
    sgn = 1 if up else -1
    floor = entry + sgn * max(0.3 * risk, tol)
    if reach is not None and sgn * (reach - floor) > 0:
        floor = reach
    zones = lv.cluster([(n, p) for n, p in named if p and sgn * (p - floor) > tol], tol)
    zones.sort(key=lambda z: sgn * (z["price"] - entry))
    if not zones:
        t1, t2 = entry + sgn * 2 * risk, entry + sgn * 3 * risk
        return {"t1": _r(t1), "t2": _r(t2), "rr1": 2.0, "ok": True,
                "note": "no level beyond — measured 2R / 3R"}
    z1 = zones[0]
    rr1 = abs(z1["price"] - entry) / risk
    if rr1 < min_rr:
        return {"t1": z1["price"], "t2": None, "rr1": round(rr1, 2), "ok": False,
                "note": f"next {'resistance' if up else 'support'} {lv.zone_label(z1)} is only "
                        f"{abs(z1['price'] - entry):,.0f} pts away (R:R 1:{rr1:.1f})"}
    t2 = zones[1]["price"] if len(zones) > 1 else z1["price"] + sgn * risk
    return {"t1": z1["price"], "t2": _r(t2), "rr1": round(rr1, 2), "ok": True,
            "note": f"T1 = {lv.zone_label(z1)}"}


# ── The day ───────────────────────────────────────────────────────────────────

def _plan_text(p: dict) -> str:
    up = p["side"] == "bull"
    kind = "CE" if up else "PE"
    w = "above" if up else "below"
    if p["status"] in ("chop", "no room"):  # "no trade — next support … (R:R 1:1.7)" — never a setup line
        return p.get("note") or "no trade"
    if p.get("need_break"):
        return (f"{kind} setup only after a 15-min close {w} {_fmt(p['trigger'])} and a retest that holds; "
                f"stop {_fmt(p['stop'])}, T1 {_fmt(p['t1'])}")
    return (f"{kind} setup on a retest of {_fmt(p['trigger'])} that holds (5-min close back {w} it); "
            f"stop {_fmt(p['stop'])}, T1 {_fmt(p['t1'])}, T2 {_fmt(p['t2'])}. "
            f"Plan flips {'bearish' if up else 'bullish'} on a 15-min close {'below' if up else 'above'} "
            f"{_fmt(p.get('flip'))}.")


def run(day: pd.DataFrame, *, sl_buf: float, levels: list[tuple[str, float]] | None = None,
        morning: dict | None = None, now: datetime | None = None, params: dict | None = None) -> dict:
    """
    Replay today's CLOSED 5-min candles (`day`, one session, optional "W"
    weight column for VWAP) and return the plan history:

      events    every BOS / CHoCH with its time and level
      versions  every plan the engine showed, in order:
                {t_from, t_to, source, side, trigger, stop, t1, t2, flip, status, text}
      trades    what the plan actually did: fill, exit, points, R
      plan      the plan in force now (the last version), state: trend / chop / done

    sl_buf:  stop distance beyond the trigger (planner.build_scenarios' intraday buffer)
    levels:  the day's reference levels [(name, price)] — PDH/PDL/PDC, pivots, OI walls…
    morning: {"bull": {entry, stop, t1, t2}, "bear": {...}} — the 8:45 plan, used until
             the first structure change (needs a 15-min close beyond its trigger first)
    """
    P = dict(DEFAULTS, **(params or {}))
    out = {"events": [], "versions": [], "trades": [], "plan": None, "state": "waiting", "params":
           {k: P[k] for k in ("tf", "k", "min_rr", "max_flips")}}
    if day is None or len(day) < 2:
        return out
    if now is not None:
        day = day[day.index + pd.Timedelta(minutes=5) <= now]
        if len(day) < 2:
            return out
    tf = int(P["tf"])
    sb = day if tf == 5 else lv.resample(day, tf)
    sb = sb[sb.index + pd.Timedelta(minutes=tf) <= day.index[-1] + pd.Timedelta(minutes=5)]  # closed only
    # fixed at the open, so earlier plans never change as the day goes on
    tol = max(0.1 * sl_buf, float(day["Open"].iloc[0]) * 0.0001)
    t_open = day.index[0].normalize() + pd.Timedelta(hours=9, minutes=15)
    or_end = t_open + pd.Timedelta(minutes=30)
    walk = {w["t_close"]: w for w in structure_walk(sb, int(P["k"]), tol=0.0,
                                                    or_until=or_end if P.get("or_seed") else None)}
    vwap = lv.vwap_series(day)
    named = [(n, p) for n, p in (levels or []) if p]
    o, h, l, c = (day[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))

    plans: list[dict] = []     # pending plans (morning: both sides; after a structure change: one)
    trade = None
    flips = 0
    losses = 0
    n_trades = 0
    state = "waiting"
    range_hi = range_lo = None

    def version(t, source, p: dict | None, status=None, note=None):
        if out["versions"]:
            out["versions"][-1]["t_to"] = t
        v = {"t_from": t, "t_to": None, "source": source}
        if p:
            v.update({k: p.get(k) for k in ("side", "trigger", "stop", "t1", "t2", "flip", "rr1", "need_break")})
            v["status"] = status or p.get("status", "waiting")
            v["note"] = note or p.get("note")
            v["text"] = _plan_text({**p, "status": v["status"]})
        else:
            v.update({"side": None, "status": status or "none", "note": note, "text": note})
        out["versions"].append(v)
        return v

    def day_levels(upto: int) -> list[tuple[str, float]]:
        d = day.iloc[:upto + 1]
        pts = list(named)
        pts += [("day high", float(d["High"].max())), ("day low", float(d["Low"].min()))]
        if day.index[upto] + pd.Timedelta(minutes=5) >= or_end:
            first = day[day.index < or_end]
            pts += [("30-min OR high", float(first["High"].max())), ("30-min OR low", float(first["Low"].min()))]
        pts.append(("VWAP", float(vwap.iloc[upto])))
        for w in walk.values():
            if w["t_close"] <= day.index[upto] + pd.Timedelta(minutes=5):
                pts += [(f"{tf}-min swing {'high' if s['kind'] == 'H' else 'low'}", s["price"]) for s in w["swings"]]
        return pts

    def make_plan(side: str, trigger: float, flip: float | None, upto: int, source: str, since) -> dict:
        up = side == "bull"
        sgn = 1 if up else -1
        stop = trigger - sgn * sl_buf
        seg = day.iloc[:upto + 1]
        seg = seg[seg.index >= since]
        reach = (float(seg["High"].max()) if up else float(seg["Low"].min())) if len(seg) else None
        tg = _targets(side, trigger, sl_buf, day_levels(upto), P["min_rr"], tol, reach,
                      t2_min_r=P.get("t2_min_r"), fixed=P.get("fixed_rr"))
        p = {"side": side, "trigger": _r(trigger), "stop": _r(stop), "t1": tg["t1"], "t2": tg["t2"],
             "rr1": tg["rr1"], "flip": _r(flip) if flip else None, "source": source, "need_break": False,
             "status": "waiting" if tg["ok"] else "no room", "note": tg["note"]}
        if not tg["ok"]:
            p["note"] = "no trade — " + tg["note"]
        return p

    # The 8:45 plan, if any, is in force until the first structure change.
    if morning:
        for side in ("bull", "bear"):
            m = morning.get(side) or {}
            if m.get("entry") is None or m.get("stop") is None or m.get("t1") is None:
                continue
            plans.append({"side": side, "trigger": m["entry"], "stop": m["stop"], "t1": m["t1"],
                          "t2": m.get("t2") or m["t1"], "rr1": m.get("rr1"), "flip": None, "source": "8:45 plan",
                          "need_break": True, "status": "waiting", "note": "the 8:45 AM plan"})
        if plans:
            out["versions"].append({"t_from": t_open, "t_to": None, "source": "8:45 plan", "side": "both",
                                    "plans": [dict(p) for p in plans], "status": "waiting",
                                    "text": "8:45 AM plan: " + " · ".join(_plan_text(p) for p in plans)})

    sq = P["square_off"]
    for b in range(len(day)):
        t = day.index[b]
        te = t + pd.Timedelta(minutes=5)
        mins_close = _mins(te)
        # 1. manage an open trade on this candle
        if trade:
            up = trade["side"] == "bull"
            sgn = 1 if up else -1
            hit_stop = (l[b] <= trade["stop"]) if up else (h[b] >= trade["stop"])
            if hit_stop:
                at_cost = abs(trade["stop"] - trade["entry"]) < 1e-6 or sgn * (trade["stop"] - trade["entry"]) > 0
                trade.update(exit=trade["stop"], exit_t=te, why="back to cost" if at_cost else "stop")
            else:
                if P["be_at_r"] and not trade["t1_hit"] and sgn * (trade["stop"] - trade["entry"]) < 0 and \
                        sgn * ((h[b] if up else l[b]) - trade["entry"]) >= P["be_at_r"] * trade["risk"]:
                    trade["stop"] = trade["entry"]
                    version(te, "+1R", {**trade["plan"], "stop": trade["entry"]}, status="entered",
                            note=f"+{P['be_at_r']:g}R in profit — stop moved to cost {_fmt(trade['entry'])}")
                if not trade["t1_hit"] and ((h[b] >= trade["t1"]) if up else (l[b] <= trade["t1"])):
                    trade["t1_hit"] = True
                    trade["stop"] = trade["entry"]
                    version(te, "T1 hit", {**trade["plan"], "stop": trade["entry"]}, status="T1 hit",
                            note=f"T1 {_fmt(trade['t1'])} hit — stop moved to cost {_fmt(trade['entry'])}")
                if trade.get("t2") is not None and ((h[b] >= trade["t2"]) if up else (l[b] <= trade["t2"])):
                    trade.update(exit=trade["t2"], exit_t=te, why="T2")
                elif mins_close >= sq[0] * 60 + sq[1]:
                    trade.update(exit=c[b], exit_t=te, why="15:15 square-off")
            if trade.get("exit") is not None:
                pts = sgn * (trade["exit"] - trade["entry"])
                trade.update(pts=_r(pts), r=round(pts / trade["risk"], 2))
                out["trades"].append({k: v for k, v in trade.items() if k != "plan"})
                losses += pts < 0
                version(te, trade["why"], trade["plan"], status=f"closed — {trade['why']}",
                        note=f"{'Long' if up else 'Short'} closed at {_fmt(trade['exit'])} ({pts:+,.0f} pts) — {trade['why']}")
                trade = None
                plans = []
        # 2. fill a waiting plan on a retest that holds
        can_enter = (P["entry_from"][0] * 60 + P["entry_from"][1] <= mins_close <= P["entry_until"][0] * 60 + P["entry_until"][1]
                     and n_trades < P["max_trades"] and losses < P["max_losses"] and state != "chop")
        if not trade and plans:
            for p in list(plans):
                if p["status"] not in ("waiting", "armed"):
                    continue
                up = p["side"] == "bull"
                sgn = 1 if up else -1
                trig = p["trigger"]
                if p["need_break"] and p["status"] == "waiting":
                    # 8:45 plan (planner.evaluate_plan rules): a 15-min close at/after 9:45 beyond the
                    # trigger — or beyond the 9:15–9:45 range edge if that is further — then the retest.
                    if te >= or_end and (_mins(te) - 555) % 15 == 0:
                        if not p.get("gated"):
                            p["gated"] = True
                            first = day[day.index < or_end]
                            edge = float(first["High"].max()) if up else float(first["Low"].min())
                            if sgn * (edge - trig) > 0:
                                risk0 = abs(p["trigger"] - p["stop"])
                                p["trigger"] = trig = _r(edge)
                                p["stop"] = _r(edge - sgn * risk0)
                                if p["t1"] is not None and sgn * (p["t1"] - edge) < risk0:
                                    p["t1"], p["t2"] = _r(edge + sgn * 2 * risk0), _r(edge + sgn * 3 * risk0)
                        if sgn * (c[b] - trig) > 0:
                            p["status"] = "armed"
                    continue
                if not can_enter:
                    continue
                # missed: ran to T1 without a retest → don't chase
                if p["t1"] is not None and sgn * (c[b] - p["t1"]) >= 0:
                    p["status"] = "missed"
                    version(te, "missed", p, status="missed",
                            note=f"ran to T1 {_fmt(p['t1'])} without a retest of {_fmt(trig)} — don't chase")
                    continue
                touched = (l[b] <= trig + tol) if up else (h[b] >= trig - tol)
                held = sgn * (c[b] - trig) > 0 and sgn * (c[b] - o[b]) >= 0
                beyond_stop = (l[b] > p["stop"]) if up else (h[b] < p["stop"])
                vw_ok = not P["vwap_filter"] or sgn * (c[b] - float(vwap.iloc[b])) > 0
                if touched and held and beyond_stop and vw_ok:
                    entry = float(c[b])
                    stop = min(p["stop"], l[b] - tol) if up else max(p["stop"], h[b] + tol)
                    risk = abs(entry - stop)
                    if P.get("fixed_rr"):  # measured targets from the actual fill and stop
                        t1 = _r(entry + sgn * P["fixed_rr"][0] * risk)
                        t2 = _r(entry + sgn * P["fixed_rr"][1] * risk)
                    elif p["t1"] is not None and abs(p["t1"] - entry) < P["min_rr"] * risk * 0.8:
                        continue  # the retest candle already ate the room
                    else:
                        t1, t2 = p["t1"], p.get("t2")
                        if P.get("t2_min_r") and t2 is not None and abs(t2 - entry) < P["t2_min_r"] * risk:
                            t2 = _r(entry + sgn * P["t2_min_r"] * risk)
                    if P["t1_cap_r"] and t1 is not None and abs(t1 - entry) > P["t1_cap_r"] * risk:
                        t1 = _r(entry + sgn * P["t1_cap_r"] * risk)
                        t2 = p["t1"]
                    n_trades += 1
                    trade = {"side": p["side"], "entry": _r(entry), "stop": _r(stop), "risk": _r(risk),
                             "t1": t1, "t2": t2, "t1_hit": False, "fill_t": te,
                             "source": p["source"], "trigger": trig, "exit": None, "plan": p}
                    p["status"] = "entered"
                    version(te, "entry", {**p, "stop": _r(stop)}, status="entered",
                            note=f"{'CE' if up else 'PE'} retest entry at {_fmt(entry)} (retest of {_fmt(trig)} held)")
                    plans = [p]
                    break
        # 3. structure changes on a closed structure candle
        w = walk.get(te)
        if w is None:
            continue
        for ev in w["events"]:
            ev = {**ev, "t": te}
            out["events"].append(ev)
            up = ev["dir"] == "up"
            side = "bull" if up else "bear"
            if ev["kind"] == "CHoCH":
                flips += 1
            # an open trade against the new structure is closed at this candle's close
            if trade and trade["side"] != side and P["exit_on_choch"] and P["adaptive"]:
                sgn = 1 if trade["side"] == "bull" else -1
                pts = sgn * (c[b] - trade["entry"])
                trade.update(exit=_r(c[b]), exit_t=te, why=f"{ev['kind']} {ev['dir']}", pts=_r(pts),
                             r=round(pts / trade["risk"], 2))
                out["trades"].append({k: v for k, v in trade.items() if k != "plan"})
                losses += pts < 0
                version(te, ev["kind"], trade["plan"], status=f"closed — structure turned",
                        note=f"{ev['kind']}: 15-min close {'above' if up else 'below'} {_fmt(ev['level'])} — "
                             f"exit the {'short' if up else 'long'} at {_fmt(c[b])} ({pts:+,.0f} pts)")
                trade = None
            elif trade and trade["side"] == side and P["trail_bos"] and P["adaptive"] and ev.get("protect") is not None:
                new_stop = ev["protect"] - (tol if up else -tol)
                if (up and new_stop > trade["stop"]) or (not up and new_stop < trade["stop"]):
                    trade["stop"] = _r(new_stop)
                    version(te, "BOS", {**trade["plan"], "stop": trade["stop"]}, status="entered",
                            note=f"BOS {ev['dir']} at {_fmt(ev['level'])} — stop trailed to {_fmt(trade['stop'])}")
                continue
            if trade:
                continue
            if P["max_flips"] is not None and flips > P["max_flips"]:
                if state != "chop":
                    state = "chop"
                    upto = day.iloc[:b + 1]
                    range_hi, range_lo = float(upto["High"].max()), float(upto["Low"].min())
                    plans = []
                    version(te, "chop", None, status="chop",
                            note=f"{flips} changes of direction today — choppy. No new trade; "
                                 f"the range is {_fmt(range_lo)}–{_fmt(range_hi)}.")
                continue
            if not P["adaptive"]:
                continue
            p = make_plan(side, ev["level"], ev.get("protect"), b, ev["kind"], ev["swing_t"])
            if mins_close >= P["entry_until"][0] * 60 + P["entry_until"][1] and p["status"] == "waiting":
                p["status"] = "too late"
                p["note"] = "after 2:45 PM — no new entries; the levels are for reference"
            plans = [p]
            kname = "Structure break" if ev["kind"] == "break" else ev["kind"]
            what = (f"the opening-range {'high' if up else 'low'}" if ev.get("or")
                    else f"the swing {'high' if up else 'low'}")
            version(te, ev["kind"], p,
                    note=(f"{kname} {'up' if up else 'down'}: 15-min close {'above' if up else 'below'} "
                          f"{what} {_fmt(ev['level'])}. " + (p["note"] or "")).strip())
    last = day.index[-1] + pd.Timedelta(minutes=5)
    if trade:
        up = trade["side"] == "bull"
        sgn = 1 if up else -1
        out["open_trade"] = {k: v for k, v in trade.items() if k != "plan"}
        out["open_trade"]["pts_now"] = _r(sgn * (c[-1] - trade["entry"]))
        state = "in trade"
    elif state != "chop":
        if _mins(last) > P["entry_until"][0] * 60 + P["entry_until"][1]:
            state = "done"
        elif losses >= P["max_losses"] or n_trades >= P["max_trades"]:
            state = "done"
        elif any(p["status"] in ("waiting", "armed") for p in plans):
            state = "waiting"
        else:
            state = "watching"
    out["state"] = state
    out["flips"] = flips
    out["range"] = {"high": _r(range_hi), "low": _r(range_lo)} if range_hi else None
    out["plan"] = out["versions"][-1] if out["versions"] else None
    sw = [s for w in walk.values() for s in w["swings"]]
    out["swings"] = [{"t": s["t"], "kind": s["kind"], "price": s["price"]} for s in sw][-12:]
    out["trend"] = next((w["trend"] for w in reversed(list(walk.values()))), 0)
    out["as_of"] = last
    out["summary"] = summary(out)
    return out


def summary(r: dict) -> str:
    """One plain sentence for the reports / chart header."""
    st = r.get("state")
    p = r.get("plan") or {}
    ev = r["events"][-1] if r.get("events") else None
    if st == "in trade":
        tr = r.get("open_trade") or {}
        return (f"In a {'long' if tr.get('side') == 'bull' else 'short'} from {_fmt(tr.get('entry'))} "
                f"({tr.get('pts_now', 0):+,.0f} pts): stop {_fmt(tr.get('stop'))}, T1 {_fmt(tr.get('t1'))}.")
    if st == "chop":
        return p.get("note") or "Choppy day — standing aside."
    if st == "done":
        return "No new entries now — " + ("after 2:45 PM." if not r.get("trades") else "today's trades are done.")
    if not ev:
        return "No 15-min structure break yet — the 8:45 plan is still in force." if p else "Waiting for the first 15-min structure break."
    head = f"{ev['kind']} {ev['dir']} at {ev['t']:%H:%M} ({_fmt(ev['level'])})."
    return f"{head} {p.get('text') or p.get('note') or ''}".strip()


# ── Shared inputs (live desk, paper strategy, strategy lab, replays) ─────────

def sl_buffer(atr_d: float | None, price: float) -> float:
    """The planner's intraday stop buffer (planner.build_scenarios, intraday=True)."""
    return max((atr_d or price * 0.01) * 0.12, price * 0.001)


def prev_official(daily: pd.DataFrame | None, today) -> dict | None:
    """The last completed session's official high / low / close from daily bars (before `today`)."""
    if daily is None or not len(daily):
        return None
    d = daily[daily.index.date < today]
    if not len(d):
        return None
    row = d.iloc[-1]
    return {"high": float(row["High"]), "low": float(row["Low"]), "close": float(row["Close"])}


def ref_levels(prev: dict | None) -> list[tuple[str, float]]:
    """Yesterday's high / low / close and floor pivots — the static levels the replay used."""
    if not prev or prev.get("high") is None:
        return []
    h, l_, c = float(prev["high"]), float(prev["low"]), float(prev["close"])
    pv = lv.floor_pivots(h, l_, c)
    return [("PDH", h), ("PDL", l_), ("PDC", c), ("Pivot", pv["P"]), ("R1", pv["R1"]), ("S1", pv["S1"]),
            ("R2", pv["R2"]), ("S2", pv["S2"])]


def for_ctx(key: str, ctx: dict | None) -> dict | None:
    """
    The re-plan for paper.intraday_ctx()'s context (today's closed 5-min
    candles + yesterday's levels), cached on the context so the live desk,
    the chart and the paper strategy share one result per candle.
    ctx["atr_d"] (daily ATR), ctx["prev_d"] (yesterday's OFFICIAL high / low / close
    from daily bars — Yahoo's 5-min candles can freeze in the last 15 minutes, e.g.
    30 Nov 2026 closed at 26,151 while the last 5-min candle said 25,972) and
    ctx["morning"] (the 8:45 plan) are optional.
    """
    if not ctx:
        return None
    if ctx.get("replan") is not None:
        return ctx["replan"]
    day = ctx["day"]
    day = day[day.index < day.index[0].normalize() + pd.Timedelta(hours=15, minutes=15)]
    atr_d = ctx.get("atr_d")
    price = float(day["Open"].iloc[0])
    r = run(day, sl_buf=sl_buffer(atr_d, price), levels=ref_levels(ctx.get("prev_d") or ctx.get("prev")),
            morning=ctx.get("morning"))
    r["key"] = key
    r["sl_buf"] = _r(sl_buffer(atr_d, price))
    ctx["replan"] = r
    return r


def public(r: dict | None) -> dict | None:
    """The website copy: what the chart draws and the panel prints."""
    if not r:
        return None
    keep = ("t_from", "t_to", "source", "side", "trigger", "stop", "t1", "t2", "flip", "status", "note", "text",
            "need_break")
    vers = []
    for v in r["versions"]:
        x = {k: v.get(k) for k in keep if v.get(k) is not None}
        if v.get("plans"):
            x["plans"] = [{k: p.get(k) for k in ("side", "trigger", "stop", "t1", "t2")} for p in v["plans"]]
        vers.append(x)
    tr_keep = ("side", "entry", "stop", "risk", "t1", "t2", "fill_t", "exit", "exit_t", "why", "pts", "r",
               "source", "trigger", "t1_hit", "pts_now")
    return {"state": r["state"], "summary": r.get("summary"), "trend": r.get("trend"), "flips": r.get("flips"),
            "range": r.get("range"), "as_of": r.get("as_of"), "sl_buf": r.get("sl_buf"),
            "params": r.get("params"), "versions": vers[-40:],
            "events": [{k: e.get(k) for k in ("t", "kind", "dir", "level", "protect")} for e in r["events"]][-30:],
            "trades": [{k: t.get(k) for k in tr_keep} for t in r["trades"]],
            "open_trade": {k: r["open_trade"].get(k) for k in tr_keep} if r.get("open_trade") else None,
            "plan": {k: (r.get("plan") or {}).get(k) for k in keep if (r.get("plan") or {}).get(k) is not None},
            "swings": r.get("swings")}
