"""
Opening check — one short Telegram message after the open, sent by the live
desk (live.py) on the FIRST 15-min break of structure between 10:00 and
11:30 IST (the 9:15–9:45 opening range counts as structure, replan.or_seed).

Why: the 8:45 report is written before the market trades and the 11:45
report comes after the morning move is done. On 3 Dec 2026 NIFTY gapped up,
broke its opening range at 10:00 and fell 240 pts; the plan had flipped at
10:00 but the next message was at 11:45. This message says, at the moment it
happens: which way the structure broke, whether that cancels an 8:45 idea,
whether the gap held, and the one setup to check now (retest only).

No break by 11:30 → no message (the 11:45 report covers it). At most one a
day. Levels only — no option sizing, no capital, no links. Same recipients
as the reports (TELEGRAM_CHAT_ID list + TELEGRAM_SHARE_CHAT_IDS; AUDIENCE=owner
→ owner only; DRY_RUN=1 → print). OPENING_CHECK=0 turns it off.
"""

from __future__ import annotations

import html
import os
from datetime import datetime

import pandas as pd

from modules import levels as lv

KEYS = ("NIFTY", "BANKNIFTY")
FROM, UNTIL = (10, 0), (11, 30)
_EV_WORD = {"break": "broke", "CHoCH": "turned", "BOS": "pushed on"}


def enabled() -> bool:
    return os.environ.get("OPENING_CHECK", "1").strip() != "0"


def due(now: datetime) -> bool:
    return now.weekday() < 5 and FROM <= (now.hour, now.minute) <= UNTIL


def _f(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


def _esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def _table(rows: list[tuple], head: tuple) -> str:
    rows = [tuple("" if v is None else str(v) for v in r) for r in [head] + rows]
    w = [max(len(r[i]) for r in rows) for i in range(len(head))]
    out = []
    for r in rows:
        cells = [r[0].ljust(w[0])] + [r[i].rjust(w[i]) for i in range(1, len(r))]
        out.append(_esc("  ".join(cells).rstrip()))
    return "<pre>" + "\n".join(out) + "</pre>"


def _current(r: dict) -> dict | None:
    """The plan in force: the latest structure version with a side and a trigger."""
    for v in reversed(r.get("versions") or []):
        if v["status"].startswith("closed") or v["status"] in ("chop", "missed"):
            return None
        if v.get("side") in ("bull", "bear") and v.get("trigger") is not None and v["source"] != "8:45 plan":
            return v
    return None


def _opening(day: pd.DataFrame | None) -> dict:
    if day is None or not len(day):
        return {}
    or_end = day.index[0].normalize() + pd.Timedelta(hours=9, minutes=45)
    first = day[day.index < or_end]
    vw = lv.vwap_series(day)
    last = float(day["Close"].iloc[-1])
    return {"open": float(day["Open"].iloc[0]), "last": last, "vwap": float(vw.iloc[-1]),
            "or_high": float(first["High"].max()) if len(first) else None,
            "or_low": float(first["Low"].min()) if len(first) else None}


def index_line(key: str, r: dict | None, morning: dict | None, prev: dict | None, o: dict) -> str | None:
    """'NIFTY: broke down 10:00 — 15-min close below the opening-range low 25,677. Gap-up filled …'"""
    if not o:
        return None
    if not r or not r.get("events"):
        return (f"{key}: no break yet — still inside {_f(o.get('or_low'))}–{_f(o.get('or_high'))}. "
                "No side until a 15-min close outside it.")
    ev = r["events"][-1]
    up = ev["dir"] == "up"
    what = (f"the opening-range {'high' if up else 'low'}" if ev.get("or")
            else f"the 15-min swing {'high' if up else 'low'}")
    parts = [f"{key}: {_EV_WORD.get(ev['kind'], 'broke')} {ev['dir']} {ev['t']:%H:%M} — 15-min close "
             f"{'above' if up else 'below'} {what} {_f(ev['level'])}."]
    pc = (prev or {}).get("close")
    if pc:
        if o["open"] > pc and o["last"] < pc:
            parts.append(f"Gap-up filled: now below yesterday's close {_f(pc)}.")
        elif o["open"] < pc and o["last"] > pc:
            parts.append(f"Gap-down filled: now above yesterday's close {_f(pc)}.")
    m = morning or {}
    against = m.get("bear" if up else "bull") or {}
    same = m.get("bull" if up else "bear") or {}
    if against.get("entry") is not None:
        parts.append(f"The 8:45 {'down' if up else 'up'} idea ({'below' if up else 'above'} "
                     f"{_f(against['entry'])}) is off.")
    elif same.get("entry") is not None:
        parts.append(f"Same side as the 8:45 {'up' if up else 'down'} idea.")
    st = r.get("state")
    cur = _current(r)
    if st == "chop":
        now = "choppy — the structure keeps turning; stand aside"
    elif st == "in trade" and r.get("open_trade"):
        t = r["open_trade"]
        now = (f"the retest already filled at {_f(t['entry'])} (stop {_f(t['stop'])}, T1 {_f(t['t1'])}). "
               "Not in it? Don't chase — wait for the next retest")
    elif cur and cur["status"] == "no room":
        now = (f"{'up' if cur['side'] == 'bull' else 'down'} structure, but the next level is too close — no trade")
    elif cur and cur["status"] in ("waiting", "armed"):
        k = "CE" if cur["side"] == "bull" else "PE"
        now = (f"{k} setup only on a retest of {_f(cur['trigger'])} that holds — stop {_f(cur['stop'])}, "
               f"T1 {_f(cur['t1'])}")
    else:
        now = "waiting for a clean retest"
    parts.append(f"Now: {now}.")
    return " ".join(parts)


def build(now: datetime, inputs: dict) -> str | None:
    """
    inputs: {index: {"day": today's closed 5-min candles, "replan": replan.run() result,
                     "morning": the 8:45 sides {"bull": {...}, "bear": {...}} or None,
                     "prev": yesterday's official {"high", "low", "close"} or None}}
    Returns the message, or None while no index has broken its 15-min structure.
    """
    keys = [k for k in KEYS if k in inputs]
    if not any(((inputs[k].get("replan") or {}).get("events")) for k in keys):
        return None
    ops = {k: _opening(inputs[k].get("day")) for k in keys}

    def col(fn):
        return [fn(ops[k], inputs[k]) if ops[k] else "—" for k in keys]

    def vs_prev(o, x):
        pc = (x.get("prev") or {}).get("close")
        return f"{(o['last'] / pc - 1) * 100:+.2f}%" if pc else "—"
    rows = [("Now", *col(lambda o, x: _f(o["last"]))),
            ("vs prev", *col(vs_prev)),
            ("Open", *col(lambda o, x: _f(o["open"]))),
            ("OR high", *col(lambda o, x: _f(o["or_high"]))),
            ("OR low", *col(lambda o, x: _f(o["or_low"]))),
            ("VWAP", *col(lambda o, x: "above" if o["last"] > o["vwap"] else "below"))]
    lines = [f"⏰ <b>Opening check · {now:%I:%M %p}</b>".replace("· 0", "· "),
             "<i>OR = the 9:15–9:45 opening range</i>", _table(rows, head=("", *keys))]
    for k in keys:
        x = inputs[k]
        line = index_line(k, x.get("replan"), x.get("morning"), x.get("prev"), ops[k])
        if line:
            lines.append(_esc(line))
    lines += ["✔️ <b>Still check on your chart:</b> 15-min close past the level · same side of VWAP · "
              "retest held · stop in at entry. No retest → no trade.",
              "<i>Next update 11:45. Not advice — check live prices.</i>"]
    return "\n".join(lines)


def send(message: str):
    """To the report recipients — the owner first, then the share list (bot.py's rules)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    ids = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
    if os.environ.get("AUDIENCE", "").strip().lower() != "owner":
        ids += [c.strip() for c in os.environ.get("TELEGRAM_SHARE_CHAT_IDS", "").split(",") if c.strip()]
    if not token or not ids or os.environ.get("DRY_RUN", "").strip() == "1":
        print("[TG opening check — not sent]\n" + message)
        return
    from modules.telegram import send_telegram
    for chat_id in dict.fromkeys(ids):
        send_telegram(message, token, chat_id)
