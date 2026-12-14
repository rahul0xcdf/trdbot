"""
Telegram command handler (optional, `[telegram] commands = true`).

Long-polls the Bot API (getUpdates) in a background thread and answers from
the engine's CURRENT state — the same objects the website shows:

  /status            engine health, mode, data status, last evaluation
  /levels [NIFTY]    nearest support / resistance zones with their evidence
  /signals           current setups and the decision for each instrument
  /pause /resume     owner only: stop / restart new paper entries and setup alerts
  /help

Only chats listed in TELEGRAM_CHAT_ID (+ TELEGRAM_SHARE_CHAT_IDS) get an
answer; /pause and /resume only from the owner (the first TELEGRAM_CHAT_ID).
The update offset is stored locally so a restart does not replay old commands.
Do not run this together with the GitHub "Telegram Command Listener"
workflow: two getUpdates consumers on one bot take turns stealing messages.
"""

from __future__ import annotations

import os
import threading
import time

import requests

from engine.service import alerts


def _ids(name: str) -> list[str]:
    return [x.strip() for x in (os.environ.get(name, "") or "").split(",") if x.strip()]


class CommandBot:
    def __init__(self, service, token: str):
        self.svc = service
        self.token = token
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None
        self.offset = int(service.store.get_state("tg_offset", 0) or 0)
        self.owner = (_ids("TELEGRAM_CHAT_ID") or [None])[0]
        self.allowed = set(_ids("TELEGRAM_CHAT_ID") + _ids("TELEGRAM_SHARE_CHAT_IDS"))
        self.last_poll: float | None = None
        self.error: str | None = None

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="telegram-commands", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def _api(self, method: str, **params):
        r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=40)
        r.raise_for_status()
        return r.json()

    def _loop(self):
        while not self.stop_flag.is_set():
            try:
                res = self._api("getUpdates", offset=self.offset, timeout=25, allowed_updates=["message"])
                self.last_poll = time.time()
                self.error = None
                for u in res.get("result", []):
                    self.offset = u["update_id"] + 1
                    self.svc.store.set_state("tg_offset", self.offset)
                    msg = u.get("message") or {}
                    chat = str((msg.get("chat") or {}).get("id", ""))
                    text = (msg.get("text") or "").strip()
                    if not text.startswith("/") or chat not in self.allowed:
                        continue
                    reply = self.handle(text, chat)
                    if reply:
                        alerts.send(reply, self.token, [chat])
            except Exception as e:
                self.error = str(e)[:200]
                self.stop_flag.wait(10)

    def handle(self, text: str, chat: str) -> str | None:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].upper() if len(parts) > 1 else None
        hb = self.svc.heartbeat()
        states = self.svc.states
        if cmd in ("/start", "/help"):
            return ("<b>Engine commands</b>\n/status — engine health\n/levels NIFTY — nearest zones\n"
                    "/signals — setups and decisions\n/pause · /resume — owner only")
        if cmd == "/status":
            rows = [f"State   {hb['state']}{' (paused)' if hb['paused'] else ''}",
                    f"Mode    {hb['mode']} · {hb['provider']}",
                    f"Market  {hb['market_phase']}"]
            for k, v in (hb.get("instruments") or {}).items():
                rows.append(f"{k:<7} {alerts.f0(v.get('price'))} {v.get('data_status') or '—'}")
            return "<b>ENGINE STATUS</b>\n<pre>" + alerts.esc("\n".join(rows)) + "</pre>"
        if cmd == "/levels":
            keys = [arg] if arg in states else list(states)
            out = []
            for k in keys:
                z = (states.get(k) or {}).get("zones") or {}
                out.append(f"<b>{k}</b> {alerts.f0((states.get(k) or {}).get('price'))}")
                for side, label in (("resistance", "Res"), ("support", "Sup")):
                    for x in (z.get(side) or [])[:2]:
                        out.append(f"{label} {alerts.f0(x['lo'])}–{alerts.f0(x['hi'])} · {alerts.esc(x['why'])}")
                for v in (z.get("far") or {}).values():
                    out.append(f"• {alerts.esc(v)}")
            return "\n".join(out) or "No analysis yet."
        if cmd == "/signals":
            out = []
            for k, s in states.items():
                d = s.get("decision") or {}
                out.append(f"<b>{k}</b>: {alerts.esc(d.get('headline', '—'))}")
                for sig in (d.get("signals") or [])[:4]:
                    out.append(f"• {alerts.esc(sig['strategy'].replace('_', ' ').title())} "
                               f"{sig['direction'].lower()} — {sig['stage'].lower()} → {sig['status']}")
            return "\n".join(out) or "No analysis yet."
        if cmd in ("/pause", "/resume"):
            if chat != self.owner:
                return "Only the owner can pause or resume the engine."
            self.svc.set_paused(cmd == "/pause", "telegram")
            return "Paused: no new paper entries or setup alerts." if cmd == "/pause" else "Resumed."
        return None
