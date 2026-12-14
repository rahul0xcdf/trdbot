"""
Telegram delivery + message formatting. The text is built from Signal / state objects (the same dicts
the website shows); images come from engine/charts.py drawn from the same state.

Which kinds are sent is configured in [telegram.alerts] (engine/config.ALERT_KINDS); each event is sent
once (dedupe key + delivery log in ops.notifications), with a daily cap for WATCH-type alerts.
Default: setup messages only for PAPER ENTRIES, plus exits, the reports (08:45 / 09:20 / 11:45 / 15:40),
risk-limit and feed alerts, strong-zone WATCH alerts and IV warnings.

House rules (Rahul's Telegram feedback, enforced by tests): one message each, ≤ 2,600 characters
(photo captions ≤ 1,024), short <pre> blocks, no capital / budget / %-of-capital figures, no links or
mentions of the website, never a one-sided pre-open call. Every alert states the instrument, the time
and the data freshness.
"""

from __future__ import annotations

import html
import os
import time

import requests

MAX_LEN = 2600
MAX_CAPTION = 1024


def esc(x) -> str:
    return html.escape(str(x), quote=False)


def f0(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


def f2(x) -> str:
    return "—" if x is None else f"{x:,.2f}"


def _chats() -> list[str]:
    ids = [x.strip() for x in (os.environ.get("TELEGRAM_CHAT_ID", "") or "").split(",") if x.strip()]
    share = [x.strip() for x in (os.environ.get("TELEGRAM_SHARE_CHAT_IDS", "") or "").split(",") if x.strip()]
    if os.environ.get("AUDIENCE", "").strip().lower() == "owner":
        return ids[:1]
    return list(dict.fromkeys(ids + share))


def _post(method: str, token: str, chat: str, data: dict, files: dict | None = None) -> tuple[bool, str | None]:
    err = None
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/{method}", data={**data, "chat_id": chat},
                              files=files, timeout=20)
            if r.ok:
                return True, None
            err = f"HTTP {r.status_code}"
            if r.status_code == 429:
                time.sleep(float((r.json().get("parameters") or {}).get("retry_after", 2)))
            elif 400 <= r.status_code < 500:
                return False, f"{err}: {r.text[:200]}"
        except requests.RequestException as e:
            err = str(e)
            time.sleep(1.5 * (attempt + 1))
    return False, err


def send(text: str, token: str | None = None, chats: list[str] | None = None) -> tuple[bool, str | None]:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chats = chats if chats is not None else _chats()
    if os.environ.get("DRY_RUN") or not token or not chats:
        print("----- TELEGRAM (dry run) -----\n" + text)
        return True, "dry-run"
    ok_all, err = True, None
    for c in chats:
        ok, e = _post("sendMessage", token, c, {"text": text[:4000], "parse_mode": "HTML",
                                                 "disable_web_page_preview": "true"})
        if not ok:
            ok_all, err = False, e
    return ok_all, err


def send_photo(png: bytes, caption: str, token: str | None = None, chats: list[str] | None = None) -> tuple[bool, str | None]:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chats = chats if chats is not None else _chats()
    if os.environ.get("DRY_RUN") or not token or not chats:
        print(f"----- TELEGRAM PHOTO (dry run, {len(png)} bytes) -----\n" + caption)
        return True, "dry-run"
    ok_all, err = True, None
    for c in chats:
        ok, e = _post("sendPhoto", token, c, {"caption": caption[:MAX_CAPTION], "parse_mode": "HTML"},
                      files={"photo": ("chart.png", png, "image/png")})
        if not ok:
            ok_all, err = False, e
    return ok_all, err


# ── formatting ────────────────────────────────────────────────────────────────

def _fresh(sig_or_state: dict) -> str:
    dq = sig_or_state.get("data_quality") or {}
    return f"data {dq.get('status') or sig_or_state.get('status') or '—'}"


def _tf_lines(sig: dict) -> str:
    tc = sig.get("timeframe_context") or {}
    return "\n".join(f"{k.upper():>4}: {str(v).title()}" for k, v in tc.items())


def signal_message(sig: dict, now_label: str, fill: dict | None = None) -> str:
    """Setup / paper-entry message: decision, structure, levels, contract, WHY (evidence), risk."""
    inst = sig["instrument"]
    status = sig.get("state") or sig["status"]
    head = {"BUY CE": "BUY CE — PAPER", "BUY PE": "BUY PE — PAPER"}.get(status, status)
    tg = sig.get("targets") or []
    c = ((sig.get("contract") or {}).get("preferred")) or {}
    rk = sig.get("risk") or {}
    lines = [f"<b>{esc(inst)} — {esc(sig['strategy'].replace('_', ' ').title())}</b> · {esc(now_label)} · {esc(_fresh(sig))}",
             f"<b>{esc(head)}</b> · {esc(sig['direction'].title())} · regime "
             f"{esc(str(sig.get('regime_detail') or sig.get('market_regime')).replace('_', ' ').lower())}",
             "<pre>" + esc("\n".join([f"Entry  {f0(sig.get('entry'))}",
                                      f"Stop   {f0((sig.get('stop_loss') or {}).get('price'))}",
                                      f"T1     {f0(tg[0]['price']) if tg else '—'}",
                                      f"T2     {f0(tg[1]['price']) if len(tg) > 1 else '—'}",
                                      f"R:R    1:{sig.get('risk_reward')}"])) + "</pre>",
             "<pre>" + esc(_tf_lines(sig)) + "</pre>"]
    if c:
        lines.append(esc(f"Option {c.get('symbol') or ''} {f0(c.get('strike'))} {(sig.get('contract') or {}).get('kind', '')}"
                         f" · ask {f2(c.get('ask'))} · IV {c.get('iv')}% · Δ {c.get('delta')} · θ {c.get('theta')}/day"
                         f" · spread {c.get('spread')} · OI {f0(c.get('oi'))}"))
    if fill:
        lines.append(esc(f"Paper fill: {fill['qty']} × {f2(fill['entry_premium'])} (ask + slippage) · "
                         f"expiry {fill.get('expiry') or '—'}"))
    inv = sig.get("invalidation") or []
    if inv:
        lines.append(f"Invalidation: {esc(inv[0])}")
    ev = sig.get("evidence") or {}
    sup = [x["item"] for x in ev.get("supporting", [])][:4]
    opp = [x["item"] for x in ev.get("opposing", [])][:3]
    if sup:
        lines += ["<b>Why</b>"] + [f"✓ {esc(x)}" for x in sup]
    if opp:
        lines += ["<b>Against</b>"] + [f"✗ {esc(x)}" for x in opp]
    why = [r for r in (sig.get("reasons") or []) if "₹" not in r and "capital" not in r.lower()][:2]
    if status not in ("BUY CE", "BUY PE") and why:
        lines.append(f"Blocked: {esc(why[0])}")
    lines.append(f"Backtest: {esc(sig.get('validation_detail') or sig.get('validation') or 'no result')}")
    if rk.get("ok"):
        lines.append(f"Risk: {rk.get('lots')} lot(s), ≈ ₹{rk.get('risk_per_lot', 0):,.0f} per lot at the stop "
                     f"(premium, spread, slippage, charges)")
    lines.append("<i>Paper trading only. Check your own chart.</i>")
    return "\n".join(lines)[:MAX_LEN]


def exit_message(ev: dict, now_label: str) -> str:
    fx = ev.get("fill") or {}
    part = ev.get("partial")
    head = "PAPER PARTIAL EXIT" if part else f"PAPER EXIT — {str(ev.get('exit_reason') or fx.get('reason', '')).upper()}"
    lines = [f"<b>{esc(ev['instrument'])} {esc(head)}</b> · {esc(now_label)}",
             esc(f"{ev['strategy'].replace('_', ' ').title()} ({ev['direction'].lower()}) · {ev.get('contract') or ev.get('symbol')}"),
             esc(f"Sold {fx.get('qty')} at {f2(fx.get('premium'))} ({fx.get('source')}) · bought at {f2(ev.get('entry_premium'))}"),
             esc(f"Index {f0(ev.get('entry_spot'))} → {f0(fx.get('spot'))} ({ev.get('pts', 0):+.0f} pts)")]
    if part:
        lines.append(esc(f"Rest: {ev.get('open_qty')} open, stop trailed to {f0(ev.get('stop_spot'))}, target {f0(ev.get('target_spot'))}"))
    else:
        lines.append(esc(f"Result: {'+' if (ev.get('net') or 0) >= 0 else ''}₹{(ev.get('net') or 0):,.0f} after charges"))
    if ev.get("persist_error"):
        lines.append("<i>Saved in memory only — the database write is pending.</i>")
    return "\n".join(lines)[:MAX_LEN]


def zone_message(inst: str, z: dict, side: str, price: float, liq: dict | None, now_label: str, data: str) -> str:
    seller = side == "seller"
    lines = [f"<b>{esc(inst)} — {'SELLER' if seller else 'BUYER'} ZONE {'APPROACHING' if not z.get('inside') else 'ENTERED'}</b>"
             f" · {esc(now_label)} · data {esc(data)}",
             esc(f"Price {f0(price)} at the {'supply' if seller else 'demand'} zone {f0(z['lo'])}–{f0(z['hi'])} "
                 f"(score {z['score']}, {z['grade']})"),
             esc(f"History: {z.get('reaction_count', 0)} reactions, {z.get('break_count', 0)} breaks; sources {', '.join(z.get('sources', [])[:4])}")]
    pools = (liq or {}).get("buy_side" if seller else "sell_side") or []
    beyond = [p for p in pools if (p["price"] > z["hi"] if seller else p["price"] < z["lo"])][:2]
    if beyond:
        lines.append(esc(f"Liquidity {'above' if seller else 'below'}: " + ", ".join(f"{p['kind']} {f0(p['price'])}" for p in beyond)))
    lines += [esc(f"Needed: {'bearish' if seller else 'bullish'} confirmation — rejection, a 5/15-min structure break "
                  f"{'down' if seller else 'up'}, a close {'below' if seller else 'above'} VWAP"),
              esc(f"Invalidation: {z.get('invalidation')}"),
              f"<i>WATCH alert, not a {'PE' if seller else 'CE'} recommendation.</i>"]
    return "\n".join(lines)[:MAX_LEN]


def short(title: str, body: str, now_label: str) -> str:
    return f"<b>{esc(title)}</b> · {esc(now_label)}\n{esc(body)}"[:MAX_LEN]
