"""
The local engine service — `python main.py run` (started by `./trdbot start` / the supervisor).

Loop (every `cycle_seconds` while NSE is open; slower otherwise):
  1 clock      market phase from the NSE calendar (holidays cached locally)
  2 recovery   if the wall clock jumped (laptop slept) or the last cycle is old, re-sync history before
               trusting anything; decisions are blocked until fresh data arrives
  3 data       session candles (provider history API, kept in memory and written to Neon), quotes (stream
               or poll; the stream is watched and reconnected with exponential backoff), option chain
               (next week's expiry on an expiry day), futures OI — every input carries source + status
  4 analysis   on each new 5-min close: MarketContext (structure, zones, regime, indicators, volume
               profile, liquidity map) + option analytics → 15 strategies → decision hierarchy → Signals
  5 paper      manage open paper positions every cycle (bid/ask fills, trailing, partials, unrealised P&L);
               open desk positions only for RISK_APPROVED signals, in one Neon transaction
  6 persist    zones (immutable ledger + events), signals (on state change), regimes, option snapshots and
               metrics, futures OI, notifications, reports, portfolio — all in Neon (engine/db)
  7 alerts     Telegram per [telegram.alerts] with dedupe + delivery log + a daily cap, chart images from
               engine/charts.py drawn from the same state the website gets
  8 publish    heartbeat every `heartbeat_seconds`; full state on each 5-min close — to Neon (the website
               reads it there) and to the local / hosted /api/ingest
Graceful shutdown on Ctrl-C / SIGTERM: final state published as "stopped".
"""

from __future__ import annotations

import json
import os
import resource
import signal
import threading
import time
import traceback
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

import pandas as pd

from engine import context as cx
from engine import decision as dec_mod
from engine import instruments as ins
from engine import risk as riskmod
from engine import state as st
from engine import strategies as strat
from engine.analytics import options as oa
from engine.clock import IST, load_calendar, now as ist_now
from engine.market_data.candles import bar_close_time
from engine.market_data.hub import DataHub
from engine.market_data.providers import make as make_provider, select
from engine.options import pricing
from engine.paper import PaperBook
from engine.service import alerts
from engine.service.publisher import Publisher
from engine.storage import open_store

LOG_DIR = Path("data/engine/logs")
PID_FILE = Path("data/engine/engine.pid")
# options do not trade in the pre-open and the first minutes are wide: the day's IV baseline starts here
IV_BASE_FROM = dtime(9, 20)
WATCH_KINDS = ("zone", "sweep", "reversal", "setup", "invalidated", "regime", "iv", "oi", "developing")


class Logger:
    def __init__(self):
        LOG_DIR.mkdir(parents=True, exist_ok=True)

    def __call__(self, msg: str, level: str = "info", **kw):
        now = ist_now()
        line = {"t": now.isoformat(), "level": level, "msg": msg, **kw}
        print(f"{now:%H:%M:%S} {msg}", flush=True)
        with open(LOG_DIR / f"engine-{now:%Y%m%d}.jsonl", "a") as f:
            f.write(json.dumps(line, default=str) + "\n")


class EngineService:
    def __init__(self, cfg, store=None, providers: tuple | None = None, calendar=None):
        """providers = (live, history, chain, notes) and calendar are injectable for tests / replays."""
        self.cfg = cfg
        self.log = Logger()
        self.store = store or open_store(log=self.log)
        try:
            self.store.sync_instruments([{"key": k, "label": ins.get(k).label, "exchange": ins.get(k).exchange,
                                          "lot": ins.get(k).lot, "strike_step": ins.get(k).strike_step,
                                          "expiry_weekday": ins.get(k).expiry_weekday} for k in cfg.instruments])
        except Exception as e:
            self.log(f"[WARN] instruments not synced: {e}")
        self._cfg_over = self._db_overrides()
        if self._cfg_over:
            from engine import config as cfgmod
            try:
                self.cfg = cfgmod.load(db=self._cfg_over)
                self.log(f"applied {len(self._cfg_over)} setting(s) saved from the website")
            except Exception as e:
                self.log(f"[WARN] website settings ignored ({e})")
        self.cal = calendar or load_calendar(refresh=True)
        self._injected = providers is not None          # tests / replays: never swap providers
        self.live, self.history, self.chain_p, notes = providers or select(cfg.provider, log=self.log)
        self._nudged: str | None = None                  # date a "not connected" Telegram went out
        self._replied: str | None = None                 # date the "connected" answer was checked
        self._data_degraded: dict[str, dict] = {}        # instrument → last LIVE-feed degradation alert, still open?
        for n in notes:
            self.store.log("warn", "provider", n)
        self.mode = "live" if self.live is not None else "research"
        self.hub = DataHub(self.live, self.history, self.chain_p, self.store, self.cal, log=self.log,
                           min_dte=0 if cfg.contract.allow_expiry_day else 1)
        self.publisher = Publisher(cfg.local_url, cfg.hosted_url, cfg.token, log=self.log)
        self.book = PaperBook(self.store, cfg.paper, log=self.log, now=ist_now())
        strat.configure(min_rr=cfg.risk.min_rr)
        self.stop_flag = threading.Event()
        self.started_at = ist_now()
        self.health: dict = {"engine_started_at": self.started_at.isoformat(), "notes": notes,
                             "last_cycle_at": None, "last_structure_at": {}, "last_candle_at": {},
                             "last_tick_at": {}, "last_chain_at": {}, "last_eval_at": {}, "last_telegram_at": None,
                             "last_analysis_ok_at": None, "cycle": 0, "errors": [], "warnings": []}
        self.states: dict[str, dict] = {}
        self.ctxs: dict = {}
        self._bar_tries: dict = {}
        self.chains: dict = {}
        self.opt: dict[str, dict] = {}
        self.opt_first: dict[str, dict] = {}
        self.far_chains: dict[str, list] = {}          # next expiries (term structure / IV surface), every 10 min
        self.fut_series: dict[str, list[dict]] = {k: [] for k in cfg.instruments}
        self._fut_seeded: str | None = None             # day today's futures OI was reloaded from the store
        self.timers: dict[str, float] = {}
        self.last_bar: dict[str, pd.Timestamp] = {}
        self.prev_regime: dict[str, list[str]] = {}
        self.prev_status: dict[str, str] = {}
        self.zone_status: dict[str, str] = {}
        self._regime_logged: dict[str, str] = {}
        self.sig_cache: dict[str, dict] = {}
        self.events: list[dict] = self.store.get_state("events_today", []) or []
        self.last_cycle_wall = time.time()
        self.lab = self._load_lab()
        self.paused = bool(self.store.get_state("paused", False))
        self.alert_count = {"date": None, "n": 0}
        self.feed = {"state": "none" if self.live is None else "starting", "restarts": 0, "next_try": 0.0,
                     "backoff": 5.0, "lost_at": None}
        self.last_doc: dict | None = None
        self.control = None
        self.cmdbot = None
        self.run_state = "starting"
        self.lock = threading.RLock()
        self._cpu0 = (time.process_time(), time.time())

    # ── helpers ──────────────────────────────────────────────────────────
    def _load_lab(self) -> dict:
        p = Path("data/engine/backtest/lab_summary.json")
        try:
            return json.loads(p.read_text()) if p.exists() else {}
        except Exception:
            return {}

    def due(self, name: str, every: float) -> bool:
        t = time.time()
        if t - self.timers.get(name, 0) >= every:
            self.timers[name] = t
            return True
        return False

    def event(self, kind: str, text: str, now=None, instrument: str | None = None, level: str = "info"):
        """Log an engine event (website event list + Neon). Telegram is separate: notify()."""
        now = now or ist_now()
        ev = {"t": now.isoformat(), "kind": kind, "text": text, "instrument": instrument}
        self.events.append(ev)
        self.events = self.events[-200:]
        self.store.set_state("events_today", self.events)
        self.store.log(level, kind, text, instrument)
        self.log(f"[{kind}] {text}")

    def notify(self, kind: str, key: str, text: str, now=None, instrument: str | None = None,
               photo: bytes | None = None) -> bool:
        """Send one Telegram alert if its kind is enabled, it was never sent, and the daily cap allows it."""
        tg = self.cfg.telegram
        if not tg.get("enabled"):
            return False
        if not self.cfg.alerts.get(kind, False):
            return False
        if self.store.alert_status(key) in ("sent", "dry-run"):
            return False
        now = now or ist_now()
        d = now.date().isoformat()
        if self.alert_count["date"] != d:
            self.alert_count = {"date": d, "n": 0}
        if kind in WATCH_KINDS and self.alert_count["n"] >= int(self.cfg.thresholds.get("max_alerts_per_day", 30)):
            self.store.put_alert(key, kind, text, "suppressed", "daily alert cap reached", instrument, bool(photo))
            return False
        if photo is not None and len(text) <= alerts.MAX_CAPTION:
            ok, err = alerts.send_photo(photo, text, tg.get("token"))
        elif photo is not None:
            ok, err = alerts.send_photo(photo, text.split("\n")[0], tg.get("token"))
            if ok:
                ok, err = alerts.send(text, tg.get("token"))
        else:
            ok, err = alerts.send(text, tg.get("token"))
        dry = err == "dry-run"
        self.store.put_alert(key, kind, text, "dry-run" if dry else "sent" if ok else "failed", None if dry else err,
                             instrument, bool(photo))
        if ok:
            if kind in WATCH_KINDS:
                self.alert_count["n"] += 1
            if not dry:
                self.health["last_telegram_at"] = now.isoformat()
        return ok

    def _chart(self, k: str, mode: str, sig: dict | None = None) -> bytes | None:
        if not self.cfg.telegram.get("charts", True) or k not in self.states:
            return None
        try:
            from engine import charts
            return charts.render(self.states[k], mode, sig)
        except Exception as e:
            self.log(f"[WARN] chart {k} {mode}: {e}")
            return None

    # ── lifecycle ────────────────────────────────────────────────────────
    def boot(self):
        now = ist_now()
        self.log(f"engine {self.mode} mode · provider {self.cfg.provider} · calendar {self.cal.source} · "
                 f"store {self.store.kind} ({'durable' if self.store.durable else 'NOT durable'})")
        for k in self.cfg.instruments:
            self.hub.sync_history(k, now, full=True)
        if self.live is not None:
            self._start_stream()
        self.store.log("info", "boot", f"{self.mode} {self.cfg.provider} store={self.store.kind}")
        self.store.audit("engine", "boot", None, {"mode": self.mode, "provider": self.cfg.provider})

    def _start_stream(self) -> bool:
        try:
            ok = self.live.start_stream(self.cfg.instruments, self.hub.on_tick)
        except Exception as e:
            self.log(f"[WARN] stream start failed: {e}")
            ok = False
        self.feed["state"] = "streaming" if ok else "polling"
        self.log(f"stream {'started' if ok else 'unavailable — polling quotes'}")
        return ok

    def feed_watchdog(self, now: datetime, phase: str):
        """Restart a dead / silent stream with exponential backoff; announce loss and recovery once each."""
        if self.live is None or phase != "open":
            return
        alive = self.live.stream_alive()
        last = max((v[0] for v in self.hub.last_tick.values()), default=None)
        silent = last is None or (now - last).total_seconds() > 30
        if alive is None:                     # provider without a stream: quotes are polled every cycle
            return
        if alive and not silent:
            if self.feed["state"] == "lost":
                self.event("FEED", f"live feed recovered after {self.feed['restarts']} restart(s)", now)
                self.notify("feed", f"feed|recovered|{now:%Y%m%d%H%M}", alerts.short(
                    "LIVE FEED RECOVERED", f"stream back after {self.feed['restarts']} restart(s); "
                    "re-syncing before new entries", f"{now:%H:%M} IST"), now)
                for k in self.cfg.instruments:
                    self.hub.sync_history(k, now, full=False)
            self.feed.update(state="streaming", backoff=5.0)
            return
        if self.feed["state"] != "lost":
            self.feed.update(state="lost", lost_at=now.isoformat())
            self.event("FEED", f"live feed {'stopped' if not alive else 'silent for 30 s'} — new entries blocked", now,
                       level="warn")
            self.notify("feed", f"feed|lost|{now:%Y%m%d%H%M}", alerts.short(
                "LIVE FEED LOST", "no ticks for 30 s — new paper entries are blocked; open positions are managed "
                "from polled quotes until it reconnects", f"{now:%H:%M} IST"), now)
        if time.time() >= self.feed["next_try"]:
            try:
                self.live.stop_stream()
            except Exception:
                pass
            self.feed["restarts"] += 1
            self._start_stream()
            self.feed["next_try"] = time.time() + self.feed["backoff"]
            self.feed["backoff"] = min(self.feed["backoff"] * 2, 300.0)

    # ── live provider: reconnect after the 06:00 token reset, fall back to research data ──────────
    def live_check(self, now: datetime, phase: str):
        """Groww expires every token at 06:00 IST (the approval key also needs a fresh approval each day) and
        an account without the data plan logs in but gets 403 on market data. Either way the engine keeps
        running on research data and switches to live data on its own once a probe succeeds."""
        want = (self.cfg.provider or "none").lower()
        if self._injected or want in ("", "none", "yahoo"):
            return
        if self.live is not None:
            self._connected_reply(now)
            expired = getattr(self.live, "token_expired", None)
            suspect = getattr(self.live, "auth_error", None) or (callable(expired) and expired(now))
            if suspect and self.due("live_probe", 60 if phase == "open" else 300):
                try:
                    self.live.probe()
                    self.live.auth_error = None
                except Exception as e:
                    self._detach_live(str(e), now)
            return
        if not self.cal.is_trading_day(now.date()) or not (6 <= now.hour < 16) or not self.due("live_retry", 300):
            return
        try:
            p = make_provider(want)
            p.probe()
        except Exception as e:
            self.health["live_error"] = str(e)
            self._nudge(want, str(e), now)
            return
        self._attach_live(p, now)

    def _nudge(self, want: str, err: str, now: datetime):
        """One Telegram a day, from 08:30, while the live feed is not connected."""
        if now.hour * 60 + now.minute < 8 * 60 + 30 or self.cal.phase(now) == "post":
            return
        if self.notify("feed", f"live|missing|{now:%Y%m%d}", alerts.short(
                f"{want.upper()} NOT CONNECTED", f"{err}. Until then the engine runs on delayed research data "
                "(no paper entries) and retries every 5 min.", f"{now:%H:%M} IST"), now):
            self._nudged = now.date().isoformat()

    def _set_providers(self, live, history, chain):
        self.live, self.history, self.chain_p = live, history, chain
        self.hub.live, self.hub.history, self.hub.chain_p = live, history, chain
        self.hub._expiries.clear()
        self.last_bar.clear()                         # rebuild every context from the new source

    def _attach_live(self, p, now: datetime):
        self._set_providers(p, p if p.caps.intraday_history else self.history, p if p.caps.option_chain else self.chain_p)
        self.mode = "live"
        self.health.pop("live_error", None)
        self.health["notes"] = [f"live data: {p.id}"]
        self.feed.update(state="starting", restarts=0, next_try=0.0, backoff=5.0, lost_at=None)
        self._start_stream()
        for k in self.cfg.instruments:
            self.hub.sync_history(k, now, full=True)
        self.event("FEED", f"{p.id} live data connected", now)
        self._connected_reply(now)

    def _connected_reply(self, now: datetime):
        """Answer today's "not connected" Telegram once live data works, also when that message came from an
        earlier engine process (a restart after new keys were added)."""
        day = now.date().isoformat()
        if self.live is None or self._replied == day:
            return
        self._replied = day
        if self._nudged != day and self.store.alert_status(f"live|missing|{now:%Y%m%d}") != "sent":
            return
        self.notify("feed", f"live|on|{now:%Y%m%d}", alerts.short(
            f"{self.live.id.upper()} CONNECTED", "live data on; entries allowed once the data checks pass",
            f"{now:%H:%M} IST"), now)

    def _detach_live(self, err: str, now: datetime):
        try:
            self.live.stop_stream()
        except Exception:
            pass
        self._set_providers(None, make_provider("yahoo"), make_provider("nse_public"))
        self.mode = "research"
        self.health["live_error"] = err
        self.health["notes"] = [f"live data off: {err}"]
        self.feed.update(state="none")
        for k in self.cfg.instruments:
            self.hub.sync_history(k, now, full=True)
        self.event("FEED", f"live data off: {err} — research data until it works again", now, level="warn")
        self._nudge((self.cfg.provider or "").lower(), err, now)

    def shutdown(self, *_):
        self.stop_flag.set()
        self.hub.wake.set()

    def run(self):
        from engine.service.control import ControlServer
        signal.signal(signal.SIGINT, self.shutdown)
        signal.signal(signal.SIGTERM, self.shutdown)
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()))
        self.control = ControlServer(self, int(os.environ.get("ENGINE_INTERNAL_PORT") or self.cfg.control_port))
        if not self.control.start():
            self.log(f"[WARN] {self.control.error}")
        else:
            self.log(f"control API on http://127.0.0.1:{self.control.port} (local only)")
        self.send_heartbeat(ist_now())
        try:
            self.boot()
        except Exception as e:
            self.run_state = "error"
            self.health["errors"] = (self.health["errors"] + [f"boot: {type(e).__name__}: {e}"])[-20:]
            self.log(f"[ERROR] boot: {e}\n{traceback.format_exc()}", level="error")
        import threading
        threading.Thread(target=self._live_ticks_loop, name="live-ticks", daemon=True).start()
        if self.cfg.telegram.get("commands") and self.cfg.telegram.get("token"):
            from engine.service.tgbot import CommandBot
            self.cmdbot = CommandBot(self, self.cfg.telegram["token"])
            self.cmdbot.start()
            self.log("telegram commands: listening")
        if self.run_state != "error":
            self.run_state = "running"
        self.send_heartbeat(ist_now())
        while not self.stop_flag.is_set():
            t0 = time.time()
            try:
                with self.lock:
                    self.cycle(ist_now())
            except Exception as e:
                self.health["errors"] = (self.health["errors"] + [f"{ist_now():%H:%M:%S} {type(e).__name__}: {e}"])[-20:]
                self.log(f"[ERROR] cycle: {e}\n{traceback.format_exc()}", level="error")
                self.store.log("error", "cycle", str(e))
            if self.due("heartbeat", self.cfg.heartbeat_every):
                self.send_heartbeat(ist_now())
            phase = self.cal.phase(ist_now())
            period = self.cfg.cycle_seconds if phase in ("open", "preopen") else min(60.0, self.cfg.heartbeat_every)
            wait = max(period - (time.time() - t0), 1.0)
            if phase == "open":                           # wake 5 s after every 5-min close
                n = ist_now()
                to_close = (300 - (n.minute % 5) * 60 - n.second - n.microsecond / 1e6) + 5.0
                wait = max(min(wait, to_close), 0.5)
            # a tick through a stop / target / trigger sets hub.wake and ends the wait at once
            if self.hub.wake.wait(wait):
                self.hub.wake.clear()
                self.health["tick_wakes"] = (self.health.get("tick_wakes") or 0) + 1
        self.log("shutting down")
        self.run_state = "stopped"
        self.publish(ist_now(), offline=True)
        self.send_heartbeat(ist_now())
        self.publisher.flush(15)
        for x in (self.cmdbot, self.control):
            if x:
                x.stop()
        if self.live is not None:
            self.live.stop_stream()
        try:
            PID_FILE.unlink()
        except FileNotFoundError:
            pass
        self.store.close()

    # ── status / control (control API, CLI, website, Telegram) ───────────
    def process_stats(self) -> dict:
        ru = resource.getrusage(resource.RUSAGE_SELF)
        rss = ru.ru_maxrss / (1024 * 1024) if os.uname().sysname == "Darwin" else ru.ru_maxrss / 1024
        c0, w0 = self._cpu0
        c1, w1 = time.process_time(), time.time()
        cpu = (c1 - c0) / (w1 - w0) * 100 if w1 > w0 else None
        self._cpu0 = (c1, w1)
        return {"rss_mb_peak": round(rss, 1), "cpu_pct": round(cpu, 1) if cpu is not None else None,
                "threads": threading.active_count()}

    def heartbeat(self) -> dict:
        now = ist_now()
        h = self.health
        inst = {}
        for k in self.cfg.instruments:
            s = self.states.get(k) or {}
            ctx = self.ctxs.get(k)
            inst[k] = {"price": s.get("price"), "change_pct": s.get("change_pct"),
                       "data_status": ctx.status.value if ctx is not None else None,
                       "regime": (s.get("regime") or {}).get("detail") or (s.get("regime") or {}).get("regime"),
                       "decision": (s.get("decision") or {}).get("headline"),
                       "last_tick_at": h["last_tick_at"].get(k), "last_candle_at": h["last_candle_at"].get(k),
                       "last_structure_at": h["last_structure_at"].get(k), "last_eval_at": h["last_eval_at"].get(k),
                       "last_chain_at": h["last_chain_at"].get(k),
                       "chain_status": ((s.get("chain") or {}).get("status")),
                       "atm_iv": (s.get("options") or {}).get("atm_iv")}
        tg = self.cfg.telegram
        return {
            "kind": "engine_heartbeat", "schema_version": 2, "generated_at": now.isoformat(),
            "state": self.run_state, "paused": self.paused, "mode": self.mode, "provider": self.cfg.provider,
            "market_phase": self.cal.phase(now), "holiday": self.cal.is_holiday(now.date()),
            "interval_s": self.cfg.heartbeat_every, "started_at": self.started_at.isoformat(),
            "uptime_s": int((now - self.started_at).total_seconds()), "engine_version": st.__version__,
            "pid": os.getpid(), "cycle": h.get("cycle"), "last_cycle_at": h.get("last_cycle_at"),
            "last_analysis_ok_at": h.get("last_analysis_ok_at"), "instruments": inst,
            "publisher": self.publisher.health(), "database": self.store.health(),
            "feed": {k: v for k, v in self.feed.items() if k != "next_try"},
            "paper": {"open": len(self.book.open_positions()), "pending_writes": len(self.book.pending),
                      "circuit_breaker": self.book.day.circuit_breaker, "trades_today": self.book.day.trades,
                      "last_refusal": self.book.last_refusal},
            "strategies_enabled": sorted(self.cfg.enabled),
            "telegram": {"enabled": bool(tg.get("enabled")), "configured": bool(tg.get("token") and tg.get("chat_id")),
                         "last_sent_at": h.get("last_telegram_at"), "alerts": self.cfg.alerts,
                         "sent_today": self.alert_count.get("n", 0),
                         "commands": {"enabled": self.cmdbot is not None,
                                      "last_poll": self.cmdbot.last_poll if self.cmdbot else None,
                                      "error": self.cmdbot.error if self.cmdbot else None}},
            "control": {"port": self.cfg.control_port, "ok": bool(self.control and self.control.httpd)},
            "process": self.process_stats(),
            "calendar": self.cal.source, "notes": h.get("notes", []), "errors": h.get("errors", [])[-8:],
            "warnings": h.get("warnings", [])[-8:], "events": self.events[-10:],
        }

    def send_heartbeat(self, now: datetime):
        hb = self.heartbeat()
        Path("data/engine").mkdir(parents=True, exist_ok=True)
        Path("data/engine/heartbeat.json").write_text(json.dumps(hb, default=str))
        self.store.put_document("engine_heartbeat", hb["generated_at"], hb)
        if self.due("hb_history", 300):
            self.store.put_heartbeat(hb)
        self.publisher.publish(hb)

    def set_paused(self, on: bool, by: str):
        self.paused = on
        self.store.set_state("paused", on)
        self.store.audit(by, "pause" if on else "resume")
        self.event("CONTROL", f"{'paused' if on else 'resumed'} by {by}")
        self.send_heartbeat(ist_now())

    def publish_now(self) -> dict:
        with self.lock:
            self.publish(ist_now())
        return self.publisher.health()

    def analyse_now(self) -> dict:
        """Manual analysis: re-sync and evaluate every instrument now, whatever the phase."""
        with self.lock:
            now = ist_now()
            for k in self.cfg.instruments:
                self.hub.sync_history(k, now, full=False)
                self.last_bar.pop(k, None)
            self.cycle(now, force=True)
        return {"instruments": {k: (self.states.get(k) or {}).get("decision", {}).get("headline") for k in self.states}}

    def telegram_test(self) -> tuple[bool, str | None]:
        return alerts.send(alerts.short("ENGINE TEST", f"Engine {self.run_state} · {self.mode} mode · provider "
                                        f"{self.cfg.provider}", f"{ist_now():%H:%M} IST"), self.cfg.telegram.get("token"))

    def _db_overrides(self) -> dict:
        try:
            return self.store.get_config() if self.store.durable and self.store.available else {}
        except Exception:
            return {}

    def reload_config(self) -> tuple[bool, str | None]:
        from engine import config as cfgmod
        try:
            self._cfg_over = self._db_overrides()
            new = cfgmod.load(db=self._cfg_over)
        except Exception as e:
            return False, str(e)
        with self.lock:
            self.cfg.risk, self.cfg.enabled, self.cfg.telegram = new.risk, new.enabled, new.telegram
            self.cfg.decision, self.cfg.contract, self.cfg.paper = new.decision, new.contract, new.paper
            self.cfg.alerts, self.cfg.thresholds = new.alerts, new.thresholds
            self.book.cfg = new.paper
            self.hub.min_dte = 0 if new.contract.allow_expiry_day else 1
            self.lab = self._load_lab()
            strat.configure(min_rr=new.risk.min_rr)
        self.store.audit("engine", "config.reload")
        self.event("CONTROL", "configuration reloaded")
        return True, None

    def report_now(self, kind: str) -> dict:
        with self.lock:
            return self._report(kind, ist_now(), manual=True)

    # ── one cycle ────────────────────────────────────────────────────────
    def cycle(self, now: datetime, force: bool = False):
        gap = time.time() - self.last_cycle_wall
        self.last_cycle_wall = time.time()
        self.health["cycle"] = (self.health.get("cycle") or 0) + 1
        phase = self.cal.phase(now)
        self.book.ensure_day(now)
        if self.events and self.events[0]["t"][:10] != now.date().isoformat():
            self.events = []
        resync = gap > max(4 * self.cfg.cycle_seconds, 180)
        if resync:
            self.event("RECOVERY", f"clock jumped {gap / 60:.0f} min (sleep or network loss) — re-syncing history", now)
        self.scheduled_messages(now, phase)
        self.live_check(now, phase)
        if phase == "closed" and not resync and self.states and not force:
            if self.due("closed_pub", 600):
                self.publish(now)
            self.daily_housekeeping(now)
            return
        self.feed_watchdog(now, phase)
        if self.due("cfgpoll", 60) and self._db_overrides() != self._cfg_over:
            self.reload_config()
        for k in self.cfg.instruments:
            full = resync or k not in self.hub.last_history_sync
            if full or self.due(f"hist:{k}", 55 if phase == "open" else 600) or self._bar_due(k, now, phase):
                self.hub.sync_history(k, now, full=full)
        new_bar = False
        self._seed_futures(now)
        for k in self.cfg.instruments:
            quote = self.hub.quote(k) if self.live is not None else None
            if quote is not None and quote.price is not None:
                self.health["last_tick_at"][k] = (quote.exchange_ts or quote.received_at).isoformat()
            if phase in ("open", "post", "preopen") and self.due(f"chain:{k}", self.cfg.chain_every):
                self._refresh_chain(k, now, quote)
            if phase == "open" and self.due(f"fut:{k}", self.cfg.futures_every):
                fq = self.hub.futures(k)
                if fq is not None and fq.price and fq.oi:
                    sample = {"t": now.isoformat(), "price": fq.price, "oi": fq.oi, "volume": fq.volume,
                              "status": fq.status.value, "source": fq.source, "symbol": fq.instrument,
                              "expiry": fq.expiry, "spot": quote.price if quote is not None else None}
                    self.fut_series[k].append(sample)
                    self.fut_series[k] = [x for x in self.fut_series[k] if x["t"][:10] == now.date().isoformat()][-400:]
                    self.store.put_futures(k, sample)
            frames = self.hub.frames(k, now)
            b5 = frames.df("5m")
            last = b5.index[-1] if len(b5) else None
            if last is not None:
                self.health["last_candle_at"][k] = last.isoformat()
            fresh_bar = last is not None and self.last_bar.get(k) != last
            if fresh_bar or k not in self.ctxs or resync or force:
                self.last_bar[k] = last
                new_bar = True
                price = quote.price if quote is not None and quote.price else None
                ctx = cx.build(frames, now, chain=self.chains.get(k), futures_oi=self.fut_series.get(k) or None,
                               price=price, other={})
                ctx.options = self.opt.get(k)
                self.ctxs[k] = ctx
                self.health["last_structure_at"][k] = now.isoformat()
            ctx = self.ctxs[k]
            if not fresh_bar and phase in ("open", "preopen"):
                self._replan_live(k, ctx, now)
            if len(b5):
                hi = float(b5["High"].iloc[-1])
                lo = float(b5["Low"].iloc[-1])
                px = quote.price if quote is not None and quote.price else float(b5["Close"].iloc[-1])
                self._handle_exits(k, self.book.manage(k, px, max(hi, px), min(lo, px), now, self.chains.get(k),
                                                       bar_close=bar_close_time(b5.index[-1], "5m"),
                                                       flow=getattr(ctx, "flow", None),
                                                       tick_range=lambda since, k=k: self.hub.tick_range(k, since)), now)
            self.prev_status.setdefault(k, ctx.status.value)
            if phase == "open" and ctx.status.value != self.prev_status[k]:
                was, isnow = self.prev_status[k], ctx.status.value
                self.event("DATA", f"{k} data {was} → {isnow}", now, k, level="warn" if isnow != "LIVE" else "info")
                self._data_alert(k, was, isnow, now)
                self.prev_status[k] = isnow
        if new_bar:
            self.evaluate(now, phase)
        self._set_watch()
        self._risk_limits(now)
        self.health["last_cycle_at"] = now.isoformat()
        self._tick_prices()
        if new_bar or self.due("pulse", self.cfg.publish_every):
            self.publish(now)

    def _replan_live(self, k: str, ctx, now: datetime):
        """Between candle closes, re-plan against the newest stream tick: same 4H/1H/30m structure and levels,
        but support/resistance roles, the nearest triggers and the no-trade band follow the live price (a gap at
        the open re-plans at 09:15 instead of 09:20; a level crossed mid-candle flips role at once)."""
        tk = self.hub.last_tick.get(k)
        if not tk or not tk[1] or not getattr(ctx, "plan", None) or "bias" not in ctx.plan:
            return
        px = float(tk[1])
        if abs(px - float(ctx.plan.get("price") or 0)) < 0.5:
            return
        from engine import plan as planmod
        try:
            ctx.plan = planmod.build(ctx, price=px, at=tk[0])
        except Exception as e:  # keep the last plan
            self.log(f"[WARN] live re-plan {k}: {e}")
            return
        if self.states.get(k) is not None:
            self.states[k]["plan"] = ctx.plan

    def _bar_due(self, k: str, now: datetime, phase: str) -> bool:
        """Fetch candles right after each 5-min close (+5 s) until the just-closed bar is in, instead of waiting
        for the 55-s history cadence — a setup that confirms on a close is acted on within seconds."""
        if phase != "open":
            return False
        b = now.replace(second=0, microsecond=0)
        b = b - timedelta(minutes=b.minute % 5)
        if (now - b).total_seconds() < 5:
            return False
        want = b - timedelta(minutes=5)                 # open time of the bar that just closed
        last = self.hub.mem.get((k, "5m"))
        have = last.index[-1] if last is not None and len(last) else None
        if have is not None and have >= want:
            return False
        tries = self._bar_tries.get(k)
        if tries and tries[0] == b and (tries[1] >= 6 or time.time() - tries[2] < 8):
            return False
        n = tries[1] + 1 if tries and tries[0] == b else 1
        self._bar_tries[k] = (b, n, time.time())
        return True

    def _set_watch(self):
        """Prices whose crossing wakes the loop at once: open positions' stops and targets, and the day
        plan's triggers (so the chart and the decision see the break on that tick, not 20 s later)."""
        for k in self.cfg.instruments:
            lv: list[float] = []
            for p in self.book.open_positions():
                if p.get("instrument") == k:
                    lv += [p.get("stop_spot"), p.get("target_spot")]
            ctx = self.ctxs.get(k)
            for sc in ((getattr(ctx, "plan", None) or {}).get("scenarios") or []) if ctx is not None else []:
                lv.append(sc.get("trigger"))
            self.hub.watch[k] = [float(x) for x in lv if x is not None]

    def _live_ticks_loop(self):
        """Hosted website: the latest tick of each instrument → ops.service_state['live_ticks'] once a second
        while the market is open (the local website streams them from /ticks instead)."""
        last = None
        while not self.stop_flag.is_set():
            try:
                if self.cal.phase(ist_now()) in ("open", "preopen", "post"):
                    snap = {k: {"p": round(float(v[1]), 2), "t": v[0].isoformat()} for k, v in self.hub.last_tick.items()}
                    if snap and snap != last:
                        self.store.set_state("live_ticks", {"at": ist_now().isoformat(), "ticks": snap,
                                                            "count": dict(self.hub.tick_count)})
                        last = snap
            except Exception as e:  # never kill the engine over a display feed
                self.log(f"[WARN] live ticks: {e}")
            self.stop_flag.wait(1.0)

    def _seed_futures(self, now: datetime):
        """After a restart, reload today's futures OI samples from the store: the OI strategies need ≥ 6
        samples, and the series used to start from empty at every restart."""
        day = now.date().isoformat()
        if self._fut_seeded == day:
            return
        self._fut_seeded = day
        load = getattr(self.store, "futures_today", None)
        for k in self.cfg.instruments:
            if load is None or (self.fut_series.get(k) and self.fut_series[k][0]["t"][:10] == day):
                continue
            try:
                self.fut_series[k] = load(k, now.date())[-400:]
            except Exception as e:
                self.log(f"[WARN] futures OI reload {k}: {e}")

    def _tick_prices(self):
        """The state's price is set at each 5-min evaluation; between them show the latest tick, so the
        status, website and reports do not sit on a price up to 5 minutes (or, before the first candle of
        the day, the whole pre-open) old."""
        for k, s in self.states.items():
            tk = self.hub.last_tick.get(k)
            if not s or not tk or not tk[1]:
                continue
            ts, px = tk
            try:
                if ts <= datetime.fromisoformat(s.get("price_at") or s["t"]):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            px = float(px)
            s["price"], s["price_at"] = round(px, 2), ts.isoformat()
            prev = s.get("prev_close")
            if prev:
                s["change"], s["change_pct"] = round(px - prev, 2), round((px - prev) / prev * 100, 2)

    def _refresh_chain(self, k: str, now: datetime, quote):
        # open positions' strikes get a live bid too, however far price has moved from them
        self.hub.quote_extra[k] = {float(p["strike"]) for p in self.book.open_positions() if p.get("instrument") == k}
        # the hub's cache must be younger than the refresh period, or every other refresh reused the old chain
        ch = self.hub.chain(k, now, max_age_s=max(self.cfg.chain_every - 5.0, 10.0))
        if ch is None:
            return
        self.chains[k] = ch
        self.health["last_chain_at"][k] = ch.received_at.isoformat()
        try:
            inst = ins.get(k)
            # IV from the chain's OWN underlying price (same snapshot): the live spot may have moved since the
            # chain was taken, which pushes call IV and put IV apart in opposite directions
            spot = ch.spot or (quote.price if quote is not None and quote.price else None)
            ctx = self.ctxs.get(k)
            fr = ctx.frames if ctx is not None else self.hub.frames(k, now, check=False)
            prev = self.opt.get(k)
            if self.due(f"farchain:{k}", 600):
                far = []
                for exp in [e for e in self.hub.expiries(k, now) if e > str(ch.expiry)][:2]:
                    try:
                        x = self.chain_p.option_chain(k, exp)
                        if x is not None and x.legs:
                            far.append(x)
                    except Exception as e:
                        self.log(f"[WARN] chain {k} {exp}: {e}")
                self.far_chains[k] = far
            # carry from the future over ITS life, applied to every expiry (weekly + far chains)
            first = self.opt_first.get(k) or {}
            first = first if first.get("t", "")[:10] == now.date().isoformat() else None
            a = oa.analyse(ch, spot, now, inst.strike_step, getattr(ch, "lot", None) or inst.lot, fwd=None,
                           other_chains=self.far_chains.get(k),
                           prev=prev, first_today=first, iv_history=self.store.iv_history(k),
                           daily=fr.df("1d"), intraday=fr.df("5m"),
                           r=self.cfg.contract.r, q=self._carry(k, now))
            if a is None:
                return
            if first is None and self.cal.phase(now) == "open" and now.time() >= IV_BASE_FROM:
                self.opt_first[k] = {"t": a["t"], "atm_iv": a["atm_iv"]}
            self.opt[k] = a
            if ctx is not None:
                ctx.options = a
            # options do not trade in the pre-open: those prices are the previous close against today's spot,
            # so they are not stored (they drew a false IV spike at the start of the IV-over-time chart)
            if self.cal.phase(now) != "preopen":
                self.store.put_option_metrics(k, oa.metrics_row(a))
                if self.due(f"chainsnap:{k}", 300):
                    self.store.put_chain(k, ch, a["rows"])
            self._option_alerts(k, a, now)
        except Exception as e:
            self.log(f"[WARN] option analytics {k}: {e}")

    def _carry(self, k: str, now: datetime) -> float:
        """Carry yield from the latest futures sample, over the future's own expiry (config q without one)."""
        fq = (self.fut_series.get(k) or [None])[-1]
        q0 = self.cfg.contract.q
        if not fq:
            return q0
        return pricing.carry_from_future(fq.get("spot"), fq.get("price"), fq.get("expiry"), now, self.cfg.contract.r, q0)

    def _forward_for(self, k: str, ctx) -> float | None:
        """Forward for the expiry of the chain the decision prices (None = use config carry)."""
        ch = self.chains.get(k)
        if ch is None or not ctx.price:
            return None
        t0 = ctx.t.to_pydatetime()
        q = self._carry(k, t0)
        if q == self.cfg.contract.q:
            return None
        return pricing.forward_at(ctx.price, pricing.years_to_expiry(ch.expiry, t0), self.cfg.contract.r, q)

    def _data_alert(self, k: str, was: str, isnow: str, now: datetime):
        """Telegram only when a LIVE feed degrades (at most once per 30 min per instrument) and when that
        degradation clears. The normal morning HISTORICAL → LIVE switch at the first closed bars is not news."""
        st = self._data_degraded.setdefault(k, {"at": None, "open": False})
        if was == "LIVE" and isnow != "LIVE":
            if st["at"] and (now - st["at"]).total_seconds() < 1800:
                return                                # flapping: stay quiet, and so no "resumed" either
            if self.notify("feed", f"data|{k}|{now:%Y%m%d%H%M}", alerts.short(
                    f"{k} DATA QUALITY", f"feed status {was} → {isnow}; new trade decisions paused",
                    f"{now:%H:%M} IST"), now, k):
                st.update(at=now, open=True)
        elif isnow == "LIVE" and st["open"]:
            st["open"] = False
            self.notify("feed", f"data|{k}|{now:%Y%m%d%H%M}|ok", alerts.short(
                f"{k} DATA QUALITY", f"feed status {was} → LIVE; decisions resumed", f"{now:%H:%M} IST"), now, k)

    def evaluate(self, now: datetime, phase: str):
        exposure = sum((p.get("entry_premium") or 0) * (p.get("open_qty") or 0) for p in self.book.open_positions())
        for k in self.cfg.instruments:
            ctx = self.ctxs.get(k)
            if ctx is None:
                continue
            others = [o for o in self.cfg.instruments if o != k and o in self.ctxs]
            cross = None
            if others:
                s15 = self.ctxs[others[0]].struct.get("15m")
                cross = {"instrument": others[0], "label": s15.label if s15 else None}
            ctx.other = {"cross": cross}
            ctx.options = self.opt.get(k)
            results = strat.evaluate_all(ctx, self.cfg.enabled)
            fq = (self.fut_series.get(k) or [None])[-1]
            q = ctx.frames.quality
            dq = {"status": ctx.status.value, "blocking": any(x.blocking for x in q.values()),
                  "issues": [i.as_dict() for x in q.values() for i in x.issues][:12]}
            if self.feed["state"] == "lost":
                dq = {**dq, "status": "UNAVAILABLE", "blocking": True,
                      "issues": dq["issues"] + [{"code": "disconnected", "severity": "block", "detail": "live feed lost"}]}
            if not self.store.available and self.store.durable:
                dq = {**dq, "persistence": "database unavailable — paper entries refused"}
            d = dec_mod.decide(ctx, results, chain=self.chains.get(k), fwd=self._forward_for(k, ctx),
                               risk_cfg=self.cfg.risk, day=self.book.day, cfg=self.cfg.decision,
                               lab=self.lab, data_quality=dq, cross=cross, open_exposure=exposure)
            self.health["last_eval_at"][k] = now.isoformat()
            fut = {"series": self.fut_series.get(k) or [], "last": fq} if fq else None
            self.states[k] = st.instrument_state(ctx, d, self.chains.get(k), fut)
            self._ledger(k, ctx, now)            # zones first: zone events reference them (FK)
            self.after_decision(k, ctx, d, now, phase)
        self.health["last_analysis_ok_at"] = now.isoformat()

    def _ledger(self, k: str, ctx, now: datetime):
        """Immutable zone ledger + zone status events + regime history."""
        for z in ctx.zones.get("zones", []):
            if z.score < 35:
                continue
            zd = z.as_dict()
            self.store.record_zone(zd)
            if self.zone_status.get(z.id) not in (None, z.status):
                self.store.zone_event(z.id, now, "status", z.status, ctx.price, {"from": self.zone_status[z.id]})
            self.zone_status[z.id] = z.status
        cur = ctx.regime.get("detail") or ctx.regime.get("regime")
        if self._regime_logged.get(k) != cur:          # store the regime history on change only
            self._regime_logged[k] = cur
            self.store.put_regime(k, now, ctx.regime)

    def after_decision(self, k: str, ctx, d: dict, now: datetime, phase: str):
        label = f"{now:%H:%M} IST"
        hist = self.prev_regime.setdefault(k, [])
        hist.append(ctx.regime.get("detail") or ctx.regime["regime"])
        if len(hist) >= 3 and hist[-1] == hist[-2] != hist[-3] and phase == "open":
            self.event("REGIME", f"{k} regime {hist[-3]} → {hist[-1]}", now, k)
            self.notify("regime", f"regime|{k}|{now:%Y%m%d%H%M}", alerts.short(
                f"{k} REGIME CHANGE", f"{hist[-3].replace('_', ' ').title()} → {hist[-1].replace('_', ' ').title()}: "
                f"{'; '.join(ctx.regime['reasons'])}", label), now, k)
        self.prev_regime[k] = hist[-5:]
        self._zone_alerts(k, ctx, now)
        invalid = set()
        recent = ctx.t - pd.Timedelta(minutes=10)
        for sig in d["signals"]:
            self.store.put_signal(sig, now)
            if sig["status"] == "INVALIDATED":
                invalid.add(sig["key"])
                if self.store.alert_status(f"seen|{sig['key']}") == "sent":
                    self.event("INVALIDATED", f"{k} {sig['strategy']} {sig['direction'].lower()} invalidated", now, k)
                    self.notify("invalidated", f"inv|{sig['key']}", alerts.short(
                        f"{k} SETUP INVALIDATED", f"{sig['strategy'].replace('_', ' ').title()} ({sig['direction'].lower()}): "
                        f"{sig['trigger']}", label), now, k)
                continue
            confirmed = sig["stage"] in ("CONFIRMED", "CONTRACT_OK", "RISK_APPROVED") and sig.get("confirm_t")
            fresh = bool(confirmed) and pd.Timestamp(sig["confirm_t"]) >= recent
            if fresh:
                self.event("SETUP", f"{k} {sig['strategy']} {sig['direction'].lower()} → {sig['state']}"
                           + (" (paused: no entry)" if self.paused else ""), now, k)
                entered = False
                if sig["status"] in ("BUY CE", "BUY PE") and not self.paused:
                    pos = self.book.open_desk(sig, now)
                    if pos:
                        entered = True
                        self.sig_cache[sig["id"]] = sig
                        self.event("PAPER ENTRY", f"{k} {pos['contract']} × {pos['qty']} @ {pos['entry_premium']}", now, k)
                        self.store.put_alert(f"seen|{sig['key']}", "seen", sig["id"], "sent", instrument=k)
                        self.notify("entry", f"entry|{pos['id']}", alerts.signal_message(sig, label, fill=pos), now, k,
                                    photo=self._chart(k, "signal", sig))
                    else:
                        why = self.book.last_refusal or "refused"
                        self.store.risk_event("blocked", f"paper entry not opened: {why}", k, sig["id"])
                        self.event("PAPER REFUSED", f"{k} {sig['strategy']}: {why}", now, k, level="warn")
                        if "database" in why or "persist" in why:
                            self.notify("risk", f"risk|persist|{now:%Y%m%d}", alerts.short(
                                f"{k} PAPER ENTRY REFUSED", f"{why}. The setup is logged; nothing was pretended.", label), now, k)
                if not entered:
                    kind = "reversal" if sig["strategy"] == "REVERSAL_CONFIRMATION" else "setup"
                    if self.notify(kind, f"setup|{sig['key']}", alerts.signal_message(sig, label), now, k,
                                   photo=self._chart(k, "signal", sig)):
                        self.store.put_alert(f"seen|{sig['key']}", "seen", sig["id"], "sent", instrument=k)
                if sig.get("entry") is not None and (sig.get("risk_reward") or 0) >= self.cfg.risk.min_rr:
                    from engine.strategies.base import Setup
                    su = Setup(instrument=k, strategy=sig["strategy"], direction=sig["direction"], stage="CONFIRMED",
                               t=sig["generated_at"], trigger=sig["trigger"], entry_zone=sig["entry_zone"],
                               entry=sig["entry"], stop=sig["stop_loss"], targets=sig["targets"],
                               risk_pts=sig.get("risk_pts"), rr=sig["risk_reward"], key=sig["key"])
                    self.book.record_forward(su, ctx.status.value, now)
            elif sig["stage"] == "DEVELOPING" and self.cfg.alerts.get("developing"):
                self.notify("developing", f"dev|{sig['key']}", alerts.short(
                    f"{k} CONFIRMATION APPROACHING", f"{sig['strategy'].replace('_', ' ').title()} ({sig['direction'].lower()}): "
                    f"waiting for {sig['trigger']}", label), now, k)
        if invalid:
            b5 = ctx.frames.df("5m")
            if len(b5):
                px = float(b5["Close"].iloc[-1])
                # FIX (audit bug 1): exits caused by an invalidation are handled like every other exit
                self._handle_exits(k, self.book.manage(k, px, px, px, now, self.chains.get(k), invalidated_keys=invalid,
                                                       flow=getattr(ctx, "flow", None)), now)

    def _handle_exits(self, k: str, events: list[dict], now: datetime):
        label = f"{now:%H:%M} IST"
        for ev in events:
            if ev["book"] != "desk":
                continue
            fx = ev.get("fill") or {}
            what = "PARTIAL EXIT" if ev.get("partial") else "PAPER EXIT"
            self.event(what, f"{k} {ev['strategy']} {fx.get('reason')} {ev.get('pts', 0):+.0f} pts "
                       f"(option {ev.get('entry_premium')} → {fx.get('premium')})", now, k)
            n = len(ev.get("exits") or [])
            self.notify("exit", f"exit|{ev['id']}|{n}", alerts.exit_message(ev, label), now, k)
            if not ev.get("partial"):
                sig = self.sig_cache.pop(ev.get("signal_id"), None)
                if sig:
                    self.store.put_signal({**sig, "state": "CLOSED",
                                           "reasons": [f"paper position closed: {ev.get('exit_reason')}"]}, now)

    def _risk_limits(self, now: datetime):
        d = self.book.day
        if not d.circuit_breaker and riskmod.daily_limit_hit(self.cfg.risk, d):
            d.circuit_breaker = True
            try:
                self.store.put_day({"date": d.date, "trades": d.trades, "realized": d.realized,
                                    "consecutive_losses": d.consecutive_losses, "circuit_breaker": True})
            except Exception as e:
                self.log(f"[WARN] day state: {e}")
            self.store.risk_event("circuit_breaker", "daily loss limit reached — no new paper entries today")
            self.event("RISK", "daily circuit breaker tripped — no new entries today", now, level="warn")
            self.notify("risk", f"risk|breaker|{now:%Y%m%d}", alerts.short(
                "DAILY RISK LIMIT", "daily loss limit reached: the paper desk takes no new entries today. "
                "Open positions keep their stops.", f"{now:%H:%M} IST"), now)
        if d.consecutive_losses >= self.cfg.risk.max_consecutive_losses:
            self.notify("risk", f"risk|streak|{now:%Y%m%d}|{d.consecutive_losses}", alerts.short(
                "LOSING STREAK STOP", f"{d.consecutive_losses} paper losses in a row — standing aside for the day",
                f"{now:%H:%M} IST"), now)

    # ── WATCH alerts ─────────────────────────────────────────────────────
    def _zone_alerts(self, k: str, ctx, now: datetime):
        """WATCH alert when price reaches a strong zone: once per price AREA per day (zone ids change as the
        evidence is re-scored every bar, so "once per zone id" sent ~30 a day), at most
        `zone_max_per_instrument` a day, and only on current data (not the pre-09:30 HISTORICAL frames)."""
        if self.cal.phase(now) != "open":
            return
        th = self.cfg.thresholds
        near = float(th.get("zone_near_atr", 0.08)) * (ctx.atr_d or 1)
        price = ctx.price
        day = now.date().isoformat()
        areas = self.store.get_state("zone_alert_areas") or {}
        if areas.get("date") != day:
            areas = {"date": day, "areas": {}}
        current = ctx.status.value in ("LIVE", "DELAYED")
        cap = int(th.get("zone_max_per_instrument", 3))
        changed = False
        for side, xs in (("buyer", ctx.zones.get("support") or []), ("seller", ctx.zones.get("resistance") or [])):
            for z in xs[:2]:
                if z.score < int(th.get("zone_min_score", 55)):
                    continue
                inside = z.lo <= price <= z.hi
                close = (z.lo - near <= price <= z.hi + near)
                if not close:
                    continue
                zd = {**z.as_dict(), "inside": inside}
                self.store.record_zone(z.as_dict())     # idempotent; the event's FK needs the zone row
                self.store.zone_event(z.id, now, "approach" if not inside else "touch", z.status, price)
                if not current:
                    continue
                seen = areas["areas"].setdefault(k, [])
                if len(seen) >= cap or any(a["side"] == side and z.lo <= a["hi"] + near and z.hi >= a["lo"] - near
                                           for a in seen):
                    continue
                text = alerts.zone_message(k, zd, side, price, ctx.liquidity, f"{now:%H:%M} IST", ctx.status.value)
                if self.notify("zone", f"zone|{k}|{side}|{z.lo:.0f}-{z.hi:.0f}|{now:%Y%m%d}", text, now, k):
                    seen.append({"side": side, "lo": z.lo, "hi": z.hi})
                    changed = True
        if changed:
            self.store.set_state("zone_alert_areas", areas)
        for e in (ctx.liquidity or {}).get("events", [])[-3:]:
            if e["t"][:10] != now.date().isoformat():
                continue
            self.notify("sweep", f"sweep|{k}|{e['t']}|{e['level']}", alerts.short(
                f"{k} LIQUIDITY {e['event'].replace('_', ' ').upper()}", e["words"] + f" ({e['t'][11:16]}); "
                "a description of what price did — confirmation still needed", f"{now:%H:%M} IST"), now, k)

    def _option_alerts(self, k: str, a: dict, now: datetime):
        if self.cal.phase(now) != "open":
            return
        th = self.cfg.thresholds
        ch = a.get("iv_change_day")
        if ch is not None and abs(ch) >= float(th.get("iv_change_pts", 2.5)):
            word = "EXPANSION" if ch > 0 else "CRUSH"
            self.notify("iv", f"iv|{k}|{now:%Y%m%d}|{word}", alerts.short(
                f"{k} IV {word}", f"ATM IV {a['atm_iv']:.1f}% ({ch:+.1f} pts since the first snapshot today); "
                + ("option buyers now pay more — premiums can deflate after the move" if ch > 0 else
                   "premiums deflating: long options lose value even if price holds") + f" · chain {a['status']}",
                f"{now:%H:%M} IST"), now, k)
        for m in (a.get("oi_moves") or [])[:2]:
            tot = sum(x.get("oi") or 0 for x in a.get("rows") or [] if x["strike"] == m["strike"] and x["kind"] == m["kind"])
            if tot and m.get("chg_oi") and abs(m["chg_oi"]) / max(tot, 1) * 100 >= float(th.get("oi_change_pct", 15)):
                self.notify("oi", f"oi|{k}|{now:%Y%m%d}|{m['strike']}{m['kind']}", alerts.short(
                    f"{k} UNUSUAL OI", f"{m['strike']:,.0f} {m['kind']}: change in OI {m['chg_oi']:+,.0f}"
                    + (f" ({m['buildup']})" if m.get("buildup") else "") + " — positioning, not direction",
                    f"{now:%H:%M} IST"), now, k)

    # ── reports ──────────────────────────────────────────────────────────
    def scheduled_messages(self, now: datetime, phase: str):
        if not self.cal.is_trading_day(now.date()):
            return
        tg = self.cfg.telegram
        hm = now.strftime("%H:%M")
        day = now.strftime("%Y%m%d")
        plan = [("premarket", tg.get("premarket_at") or "08:45", "09:14"),
                ("opening", tg.get("briefing_at") or "09:20", "10:30"),
                ("midday", tg.get("midday_at") or "11:45", "13:00"),
                ("eod", tg.get("eod_at") or "15:40", "21:00")]
        for kind, start, until in plan:
            if start <= hm <= until and self.store.alert_status(f"report|{kind}|{day}") not in ("sent", "dry-run", "failed") \
                    and self.store.get_state(f"report_done|{kind}|{day}") is None:
                self.store.set_state(f"report_done|{kind}|{day}", now.isoformat())
                self._report(kind, now)
        if hm >= (tg.get("eod_at") or "15:40") and self.cal.next_trading_day(now.date()).isocalendar()[1] != now.isocalendar()[1] \
                and self.store.get_state(f"report_done|weekly|{day}") is None:
            self.store.set_state(f"report_done|weekly|{day}", now.isoformat())
            self._report("weekly", now)
        # the website's Markets → Stocks radar (modules/stocks.py; the old GitHub job is off since 14 Dec)
        for slot, start, until in (("morning", "08:30", "09:10"), ("evening", "18:00", "23:00")):
            if start <= hm <= until and self.store.get_state(f"stocks_done|{slot}|{day}") is None:
                self.store.set_state(f"stocks_done|{slot}|{day}", now.isoformat())
                self.stock_radar(slot)

    def stock_radar(self, slot: str = "manual") -> bool:
        """Rebuild the F&O stock radar in a background thread (it downloads ~200 stocks' daily candles) and store
        it where both websites read it (desk_state 'stocks'). Never blocks the trading loop."""
        if getattr(self, "_stocks_busy", False):
            return False
        self._stocks_busy = True

        def work():
            try:
                from engine.clock import now as ist_now_
                from modules import stocks
                t0 = time.time()
                payload = stocks.build(ist_now_(), session={"morning": "premarket", "evening": "evening"}.get(slot, "manual"))
                if not payload.get("ok"):
                    self.log(f"[WARN] stock radar: {payload.get('reason')}")
                    return
                put = getattr(self.store, "put_desk_doc", None)
                if put is None:
                    self.log("[WARN] stock radar: this store cannot hold website documents")
                    return
                from modules.publish import clean          # NaN / numpy → JSON-safe (jsonb rejects NaN)
                put("stocks", payload.get("generated_at") or ist_now_().isoformat(), clean(payload))
                self.event("STOCKS", f"stock radar rebuilt ({slot}, {time.time() - t0:.0f}s)", ist_now_())
            except Exception as e:  # the radar is a side page; never let it touch trading
                self.log(f"[WARN] stock radar: {type(e).__name__}: {e}")
            finally:
                self._stocks_busy = False

        import threading
        threading.Thread(target=work, name="stock-radar", daemon=True).start()
        return True

    def _report(self, kind: str, now: datetime, manual: bool = False) -> dict:
        from engine import reports as rp
        day = now.strftime("%Y%m%d")
        if kind == "premarket" or not self.states:
            for k in self.cfg.instruments:
                self.hub.sync_history(k, now, full=False)
                self.last_bar.pop(k, None)
            self.cycle(now, force=True)
        paper = self.paper_state(now)
        photos: list[tuple[bytes, str]] = []
        payload: dict = {}
        if kind == "premarket":
            ctxd = rp.gather_context(now)
            payload = {"context": ctxd, "scenarios": {k: rp.scenarios(s, self.cfg.risk.min_rr) for k, s in self.states.items()}}
            text = rp.premarket_text(self.states, ctxd, now, self.cfg.risk.min_rr)
            for k in self.states:
                png = self._chart(k, "premarket")
                if png:
                    photos.append((png, rp.premarket_caption(k, self.states[k], self.cfg.risk.min_rr)))
            try:
                self.store.put_news(rp.news_items(ctxd))
            except Exception as e:
                self.log(f"[WARN] news not stored: {e}")
            first = now.date().replace(day=1)
            if not manual and all(not self.cal.is_trading_day(first + timedelta(days=i)) for i in range((now.date() - first).days)):
                self._report("monthly", now)
        elif kind == "opening":
            text = rp.opening_text(self.states, now)
        elif kind == "midday":
            text = rp.midday_text(self.states, paper, now)
            for k in self.states:
                png = self._chart(k, "live")
                if png:
                    photos.append((png, f"<b>{k}</b> — midday map"))
        elif kind == "eod":
            text = rp.eod_text(self.states, paper, now)
            for k, s in self.states.items():
                prof = (s.get("profile") or {}).get("session") or {}
                if prof.get("poc"):
                    self.store.put_profile(k, now.date(), "session", now, prof)
                oa_ = s.get("options") or {}
                if oa_.get("atm_iv"):
                    self.store.put_iv_daily(k, now.date(), oa_.get("expiry"), oa_.get("atm_iv"), oa_.get("hv20"), oa_.get("source", ""))
            self.store.put_portfolio({"t": now.isoformat(), "day": now.date().isoformat(), "realized": self.book.day.realized,
                                      "unrealized": self.book.unrealized(), "open_positions": len(self.book.open_positions()),
                                      **self.book.greeks()})
        elif kind == "weekly":
            start = (now - timedelta(days=now.weekday())).date().isoformat()
            text = rp.weekly_text(self.store.positions_since(start), self.store.forwards(since_day=start), now)
        elif kind == "monthly":
            text = rp.monthly_text(self.lab, self.store.forwards(since_day=now.date().replace(day=1).isoformat()), now)
        else:
            return {"ok": False, "error": f"unknown report {kind}"}
        rid = f"{kind}-{now:%Y-%m-%d}" + (f"-manual-{now:%H%M%S}" if manual else "")
        sent = self.notify(kind if kind != "opening" else "briefing", f"report|{kind}|{day}" + (f"|{now:%H%M%S}" if manual else ""),
                           text, now)
        for png, cap in photos:
            self.notify(kind if kind != "opening" else "briefing",
                        f"report|{kind}|{day}|photo|{cap[:24]}" + (f"|{now:%H%M%S}" if manual else ""), cap, now, photo=png)
        self.store.put_report({"id": rid, "kind": kind, "trade_date": now.date().isoformat(), "t": now.isoformat(),
                               "text": text, "payload": payload, "sent": sent})
        self.event("REPORT", f"{kind} report {'sent' if sent else 'stored'}", now)
        return {"ok": True, "id": rid, "sent": sent, "chars": len(text), "photos": len(photos)}

    def daily_housekeeping(self, now: datetime):
        if now.hour >= 18 and self.store.get_state(f"retention|{now:%Y%m%d}") is None:
            self.store.set_state(f"retention|{now:%Y%m%d}", now.isoformat())
            try:
                r = self.store.retention()
                if r:
                    self.log(f"retention: {r}")
            except Exception as e:
                self.log(f"[WARN] retention: {e}")

    def paper_state(self, now: datetime) -> dict:
        d = now.date().isoformat()
        t = self.book.today(d)
        return {"desk_today": t["desk"], "forward_today": t["forward"], "open": self.book.open_positions(),
                "forward_stats": self.book.forward_stats(), "unrealized": self.book.unrealized(),
                "greeks": self.book.greeks(), "pending_writes": len(self.book.pending),
                "day": {"trades": self.book.day.trades, "consecutive_losses": self.book.day.consecutive_losses,
                        "realized": round(self.book.day.realized, 2), "circuit_breaker": self.book.day.circuit_breaker}}

    def publish(self, now: datetime, offline: bool = False):
        phase = self.cal.phase(now)
        health = {**self.health, "publisher": self.publisher.health(), "mode": self.mode, "database": self.store.health(),
                  "offline": offline, "calendar": self.cal.source, "holiday": self.cal.is_holiday(now.date()),
                  "feed": {k: v for k, v in self.feed.items() if k != "next_try"}}
        doc = st.document(self.mode, self.cfg.provider, phase, health, self.cfg.public(), self.states,
                          self.paper_state(now), self.lab, self.events, now)
        doc["paused"] = self.paused
        self.last_doc = doc
        self.store.put_document("engine", doc["generated_at"], st.public(doc))
        self.publisher.publish(doc)
        Path("data/engine").mkdir(parents=True, exist_ok=True)
        Path("data/engine/state.json").write_text(json.dumps(doc, default=str))
