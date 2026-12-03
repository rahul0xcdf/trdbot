"""
Live desk runner — paper-trades NIFTY / BANK NIFTY options on the live market
and keeps the website's Desk / Order flow / Paper pages current.

  every ~60 s  NSE spot + VIX, Yahoo 1-min bars → manage the open paper trade
  each 5-min   Yahoo 5-min bars → look for entries on the candle that just closed
  every 3 min  option chains + futures OI → order flow (every cycle for an
               index with an open trade, so exits use fresh option prices)
  every 15 min 4H / 1D / 1H price-action map
  each 5-min   the live re-plan (modules/replan.py): 15-min market structure →
               BOS / CHoCH → a new trigger / stop / targets, drawn on the
               website chart (starts from the 8:45 plan, fetched from the site)
  every 30 min events + headlines, FII/DII cash
  publish      the desk payload to the website (≤ every 2 min, and at once on
               an entry / exit). The paper desk stays off Telegram (set
               PAPER_TELEGRAM=1 to get entry / exit alerts there)
  10:00–11:30  the opening check (modules/opening_check.py): ONE Telegram
               report on the first 15-min break of structure — same chats as
               the 8:45 / 11:45 reports (OPENING_CHECK=0 turns it off)

Runs on GitHub Actions ("Live Desk" workflow, two legs because a job is capped
at 6 hours) or locally:

  python live.py               run until LIVE_UNTIL (default 15:35 IST)
  python live.py --once        one full cycle, publish, exit (premarket / evening / test)
  LIVE_FROM=12:30 LIVE_UNTIL=15:35 python live.py

State survives restarts: data/paper/state.json + journal.json on disk, and the
website's copy (fetched at start-up, so the second leg resumes the first).
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from modules import (desk, event_impact, indicators, levels as lv, market_data as md, nse_data, opening_check,
                     options as opt, orderflow as of, paper, replan, structure)
from modules.publish import clean

IST = ZoneInfo("Asia/Kolkata")
STATE = Path("data/paper/state.json")
JOURNAL = Path("data/paper/journal.json")
OPENING_SENT = Path("data/paper/opening_check.json")   # {"date": "YYYY-MM-DD"} once today's check went out
YF = {"NIFTY": ("^NSEI", "NIFTYBEES.NS"), "BANKNIFTY": ("^NSEBANK", "BANKBEES.NS")}
BOARD = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}
CYCLE_S = 60
PUBLISH_EVERY_S = 120


def now_ist() -> datetime:
    return datetime.now(IST)


def _hm(s: str, d: datetime) -> datetime:
    h, m = (int(x) for x in s.split(":"))
    return d.replace(hour=h, minute=m, second=0, microsecond=0)


def _parse_ts(x):
    """ISO strings from JSON back to tz-aware datetimes for the fields the desk does maths on."""
    if isinstance(x, str) and len(x) >= 19 and x[4] == "-" and x[10] == "T":
        try:
            return datetime.fromisoformat(x)
        except ValueError:
            return x
    return x


def _revive(obj, keys=("t", "signal_t", "checked_t", "bar_t", "formed_t")):
    """Restore datetimes / dates inside a saved state."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in keys:
                out[k] = _parse_ts(v)
            elif k == "expiry" and isinstance(v, str) and len(v) == 10:
                out[k] = date.fromisoformat(v)
            elif k == "last_bar" and isinstance(v, dict):
                out[k] = {kk: _parse_ts(vv) for kk, vv in v.items()}
            else:
                out[k] = _revive(v, keys)
        return out
    if isinstance(obj, list):
        return [_revive(v, keys) for v in obj]
    return obj


def send_tg(text: str):
    """The paper desk stays off Telegram unless PAPER_TELEGRAM=1 (the reports are what go there)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").split(",")[0].strip()  # owner only
    if not token or not chat or os.environ.get("DRY_RUN") or os.environ.get("PAPER_TELEGRAM", "0").strip() != "1":
        print("[TG]", text.replace("\n", " | "))
        return
    try:
        from modules.telegram import send_telegram
        send_telegram(text, token, chat)
    except Exception as e:
        print(f"[WARN] telegram: {e}")


class Runner:
    def __init__(self):
        self.t = {}            # last refresh times
        self.cache: dict = {"bars5": {}, "bars1": {}, "proxy": {}, "chain": {}, "flow_chain": {}, "fut": {},
                            "struct": {}, "daily": {}, "h1": {}}
        self.samples: dict[str, list] = {"NIFTY": [], "BANKNIFTY": []}
        self.expiries: dict[str, list] = {}
        self.errors: list[str] = []
        self.cycle = 0
        self.last_pub = 0.0
        self.events: dict = {}
        self.parts = self.cash = self.vix = None
        self.cues: dict = {}
        self.board: dict = {}
        self.bhav_prev = None
        self.holidays: set[date] = set()
        self.desk: paper.Book | None = None
        self.morning: dict = {}    # today's 8:45 plan per index (the re-plan's starting point)
        self.atr_d: dict = {}      # daily ATR (14) up to yesterday, per index
        self.prev_d: dict = {}     # yesterday's official high / low / close, per index
        self.opening_sent = None   # the date the opening check went out (one a day)
        try:
            self.opening_sent = date.fromisoformat(json.loads(OPENING_SENT.read_text())["date"])
        except Exception:
            pass

    # ---- helpers ----
    def due(self, name: str, every_s: float) -> bool:
        last = self.t.get(name, 0)
        if time.time() - last >= every_s:
            self.t[name] = time.time()
            return True
        return False

    def err(self, where: str, e: Exception):
        msg = f"{now_ist():%H:%M:%S} {where}: {e}"
        print(f"[ERROR] {msg}")
        self.errors = (self.errors + [msg])[-12:]

    # ---- start-up ----
    def boot(self, now: datetime):
        try:
            self.holidays = {d for h in nse_data.get_trading_holidays() if (d := nse_data._parse_date(h["date"]))}
        except Exception as e:
            self.err("holidays", e)
        for key in YF:
            try:
                self.expiries[key] = nse_data.get_expiries(key)
            except Exception as e:
                self.err(f"expiries {key}", e)
        # Baselines: the previous session's EOD futures OI (for today's live change)
        # and the latest published session (for pre-open / holiday reads).
        self.bhav_prev = of.latest_bhav(now.date() - timedelta(days=1))[1]
        self.bhav_last = of.latest_bhav(now.date())[1]
        try:
            self.parts = of.participant_view(now.date())
        except Exception as e:
            self.err("participants", e)
        settings = desk.fetch_settings() or json.loads(os.environ.get("PAPER_SETTINGS") or "{}") or {}
        if os.environ.get("PAPER_CAPITAL"):
            settings.setdefault("capital", float(os.environ["PAPER_CAPITAL"]))
        history, states = self._load_book(now)
        self.desk = paper.Book(settings, history, states)
        self.desk.ensure_day(now)
        print(f"[OK] desk boot: {len(self.desk.desks)} strategies, {len(history)} past trades, primary "
              f"{self.desk.primary}, settings {json.dumps({k: self.desk.s[k] for k in ('capital', 'risk_per_trade_pct', 'daily_loss_limit_pct', 'max_trades_per_day')})}")

    def _load_book(self, now: datetime) -> tuple[list, dict]:
        """(closed-trade history, {strategy_id: today's state}) from disk and the website."""
        today = now.date().isoformat()
        history, states, saved_at = [], {}, ""
        if JOURNAL.exists():
            try:
                history = _revive(json.loads(JOURNAL.read_text()).get("trades", []))
            except Exception as e:
                self.err("journal read", e)
        if STATE.exists():
            try:
                raw = _revive(json.loads(STATE.read_text()))
                states, saved_at = raw.get("books") or {}, str(raw.get("updated_at", ""))
            except Exception as e:
                self.err("state read", e)
        web = desk.fetch_book()
        if web:
            ids = {t["id"] for t in history}
            history += [t for t in _revive(web.get("trades") or []) if t["id"] not in ids and t.get("status") == "closed"]
            ws = web.get("state") or {}
            if ws.get("date") == today and ws.get("books") and str(ws.get("updated_at", "")) >= saved_at:
                states = _revive(ws["books"])  # the website copy is newer (the first leg ran elsewhere)
        ids = {h["id"] for h in history}
        for sid, st in list(states.items()):
            if st.get("date") != today:
                history += [t for t in st.get("trades", []) if t.get("status") == "closed" and t["id"] not in ids]
                states.pop(sid)
        return history, states

    def save(self, now: datetime):
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(clean({"date": now.date().isoformat(), "updated_at": now,
                                           "books": self.desk.states()}), ensure_ascii=False))
        JOURNAL.write_text(json.dumps(clean({"trades": self.desk.closed_trades()}), ensure_ascii=False, indent=1))

    # ---- data ----
    def refresh(self, now: datetime, open_keys: set):
        trading_day = now.weekday() < 5 and now.date() not in self.holidays
        live_mkt = trading_day and _hm("09:14", now) <= now <= _hm("15:31", now)
        after_open = trading_day and now >= _hm("09:15", now)
        # NSE board (spot, VIX) every cycle
        try:
            b = nse_data.get_index_board()
            if b:
                self.board = b
                v = b.get("INDIA VIX") or {}
                self.vix = {"value": v.get("last"), "change_pct": v.get("change_pct")}
        except Exception as e:
            self.err("board", e)
        for key, (sym, proxy) in YF.items():
            try:  # 5-min bars: every cycle in market hours (a new candle closes every 5 min)
                if self.due(f"b5{key}", 55 if live_mkt else 900) or key not in self.cache["bars5"]:
                    raw = md.get_bars(sym, "5d", "5m")
                    prx = md.get_bars(proxy, "5d", "5m")
                    if raw is not None:
                        self.cache["bars5"][key], _ = lv.add_weights(lv.clean(raw), lv.clean(prx) if prx is not None else None)
                # 1-min bars: every cycle while a trade is open on this index (stop / target checks)
                if (key in open_keys and live_mkt) or self.due(f"b1{key}", 300):
                    b1 = md.get_bars(sym, "1d", "1m")
                    if b1 is not None:
                        self.cache["bars1"][key] = lv.clean(b1)
            except Exception as e:
                self.err(f"bars {key}", e)
            try:
                if self.due(f"st{key}", 900) or key not in self.cache["struct"]:
                    self.cache["daily"][key] = md.get_bars(sym, "2y", "1d")
                    self.cache["h1"][key] = md.get_bars(sym, "1y", "60m")
                    self.cache["struct"][key] = structure.multi_tf(key, self.cache["daily"][key], self.cache["h1"][key])
                    d = self.cache["daily"][key]
                    if d is not None and len(d):
                        d = lv.clean(d)
                        d = d[d.index.date < now.date()]
                        if len(d) > 15:
                            self.atr_d[key] = float(indicators.atr(d).iloc[-1])
                        self.prev_d[key] = replan.prev_official(d, now.date())
            except Exception as e:
                self.err(f"structure {key}", e)
            try:
                if (key in open_keys and live_mkt) or self.due(f"ch{key}", 180 if live_mkt else 1800) \
                        or key not in self.cache["chain"]:
                    self._chains(key, now)
            except Exception as e:
                self.err(f"chain {key}", e)
            try:
                if self.due(f"fut{key}", 180 if live_mkt else 1800) or key not in self.cache["fut"]:
                    spot = (self.board.get(BOARD[key]) or {}).get("last")
                    if after_open:   # today so far vs the previous session's close / OI
                        live = of.futures_live(key)
                        f = of.futures_flow(key, live, self.bhav_prev, None, spot)
                        if live and live_mkt:
                            self.samples[key].append({"t": now, "fut": live[0]["last"],
                                                      "oi": sum(r["oi"] or 0 for r in live)})
                            self.samples[key] = self.samples[key][-200:]
                    else:            # pre-open / holiday: the last completed session
                        f = of.futures_flow(key, None, None, self.bhav_last, None)
                    self.cache["fut"][key] = f
            except Exception as e:
                self.err(f"futures {key}", e)
        if trading_day and not self.morning and self.due("morning", 600):
            self.morning = desk.fetch_morning(now.date())
            if self.morning:
                print(f"[OK] 8:45 plan loaded for {', '.join(self.morning)}")
        if self.due("events", 1800) or not self.events:
            try:
                self.events = event_impact.build(now, holidays=self.holidays,
                                                 nifty_exp=self.expiries.get("NIFTY"), bank_exp=self.expiries.get("BANKNIFTY"))
            except Exception as e:
                self.err("events", e)
            try:
                self.cash = nse_data.get_fii_dii_data()
                self.cues = desk.cue_moves()
            except Exception as e:
                self.err("cash/cues", e)

    def _chains(self, key: str, now: datetime):
        exps = self.expiries.get(key) or nse_data.get_expiries(key)
        if not exps:
            return
        cfg = paper.INDEX_CFG[key]
        trade_exp, dte, note = opt.choose_expiry(exps, now.date(), cfg["min_dte"])
        ch = nse_data.get_chain(key, trade_exp, exps)
        if ch:
            ch.update(dte=dte, expiry_note=note)
            self.cache["chain"][key] = ch
        if exps[0] != trade_exp:
            near = nse_data.get_chain(key, exps[0], exps)
            if near:
                self.cache["flow_chain"][key] = near
        else:
            self.cache["flow_chain"][key] = ch

    # ---- one cycle ----
    def markets(self, now: datetime) -> dict:
        out = {}
        for key in YF:
            st = self.cache["struct"].get(key) or {}
            chf = of.chain_flow(key, self.cache["flow_chain"].get(key))
            fut = self.cache["fut"].get(key)
            intra = of.intraday_flow(self.samples[key])
            row = self.board.get(BOARD[key]) or {}
            ex = of.explain(key, fut, intra, chf, self.parts, self.cash, row.get("change_pct"))
            b1 = self.cache["bars1"].get(key)
            path = b1[b1.index + pd.Timedelta(minutes=1) <= now] if b1 is not None else None
            spot = row.get("last") or (self.cache["chain"].get(key) or {}).get("spot")
            bars5 = self.cache["bars5"].get(key)
            ctx = paper.intraday_ctx(bars5, now) if bars5 is not None else None
            if ctx:
                ctx["atr_d"] = self.atr_d.get(key) or ctx.get("atr_d")
                ctx["morning"] = self.morning.get(key)
                ctx["prev_d"] = self.prev_d.get(key)
            try:
                rp = replan.for_ctx(key, ctx)
            except Exception as e:
                self.err(f"replan {key}", e)
                rp = None
            out[key] = {"bars5": bars5, "path": path, "spot": spot,
                        "s4": st.get("4H"), "s1": st.get("1H"), "s1d": st.get("1D"),
                        "flow": ex["score"], "explain": ex, "chain_flow": chf, "fut": fut, "intra": intra,
                        "chain": self.cache["chain"].get(key), "ctx": ctx,
                        "atr_d": ctx.get("atr_d") if ctx else None, "morning": self.morning.get(key),
                        "prev_d": self.prev_d.get(key), "replan": rp}
        return out

    def opening(self, now: datetime, m: dict):
        """The opening check: one report on the first 15-min structure break, 10:00–11:30."""
        if not opening_check.enabled() or self.opening_sent == now.date() or not opening_check.due(now) \
                or now.date() in self.holidays:
            return
        inputs = {k: {"day": (mk.get("ctx") or {}).get("day"), "replan": mk.get("replan"),
                      "morning": mk.get("morning"), "prev": mk.get("prev_d") or (mk.get("ctx") or {}).get("prev")}
                  for k, mk in m.items() if mk.get("ctx")}
        msg = opening_check.build(now, inputs)
        if not msg:
            return
        self.opening_sent = now.date()
        try:
            OPENING_SENT.parent.mkdir(parents=True, exist_ok=True)
            OPENING_SENT.write_text(json.dumps({"date": now.date().isoformat()}))
        except Exception as e:
            self.err("opening flag", e)
        opening_check.send(msg)
        print(f"[OK] opening check sent at {now:%H:%M}")

    def run_cycle(self, now: datetime, live: bool) -> list[str]:
        open_keys = {t["key"] for d in self.desk.desks.values() if (t := d.open_trade())} if self.desk else set()
        self.refresh(now, open_keys)
        m = self.markets(now)
        if live:
            try:
                self.opening(now, m)
            except Exception as e:
                self.err("opening check", e)
        notes = []
        if live:
            blk = event_impact.blackout(now, (self.events or {}).get("today", []))
            notes = self.desk.step(now, m, blackout=blk, vix=(self.vix or {}).get("value"))
            if now >= _hm(self.desk.s["square_off"], now):
                notes += self.desk.force_close(now, m)
        else:
            self.desk.ensure_day(now)  # off-hours: markets() already built the context the desk would watch
        for n in notes:
            send_tg(n)
        self.cycle += 1
        if notes or time.time() - self.last_pub >= PUBLISH_EVERY_S or not live:
            self.publish(now, m, "live" if live else ("pre" if now.hour < 9 else "eod"))
        self.save(now)
        return notes

    def publish(self, now: datetime, m: dict, mode: str):
        idx = {}
        for key in YF:
            mk = m[key]
            row = self.board.get(BOARD[key]) or {}
            st = self.cache["struct"].get(key) or {}
            label = paper.INDEX_CFG[key]["label"]
            note = desk.analyst_note(key, st, mk["explain"], mk["chain_flow"], mk["fut"], self.parts, self.cash,
                                     self.cues, self.vix, self.events, label)
            ctx = mk.get("ctx")
            idx[key] = {
                "label": label, "price": row.get("last") or (st.get("4H") or {}).get("price"),
                "change": row.get("change"), "change_pct": row.get("change_pct"), "prev_close": row.get("prev_close"),
                "open": row.get("open"), "high": row.get("high"), "low": row.get("low"),
                "structure": st, "note": note,
                "flow": {"futures": mk["fut"], "intraday": mk["intra"], "chain": mk["chain_flow"],
                         "explain": mk["explain"], "samples": self.samples[key][-60:]},
                "intraday": ({"vwap": float(ctx["vwap"].iloc[-1]), "or30": ctx["or30"], "high": ctx["hi"],
                              "low": ctx["lo"], "crosses": ctx["crosses"], "st15": ctx["st15"].get("label"),
                              "atr5": ctx["atr"], "last_t": ctx["last_t"]} if ctx else None),
                "watch": paper.watch_notes(key, mk, now),
                "replan": replan.public(mk.get("replan")),
                "trade_expiry": (mk.get("chain") or {}).get("expiry"),
                "trade_expiry_note": (mk.get("chain") or {}).get("expiry_note"),
            }
        snap = self.desk.snapshot()
        snap["updated_at"] = now
        today = [t for d in self.desk.desks.values() for t in d.st.get("trades", [])]
        today_ids = {t["id"] for t in today}
        payload = {
            "kind": "desk", "schema": 1, "generated_at": now, "mode": mode,
            "market_status": self.board.get("_status"), "trade_date": self.board.get("_date"),
            "indices": idx, "participants": self.parts, "cash": self.cash, "vix": self.vix, "cues": self.cues,
            "events": self.events, "paper": snap,
            # Today's trades every time; the full closed-trade history once per run
            # (the website upserts both into its paper_trades table — each id once).
            "trades": today,
            "history": [t for t in self.desk.closed_trades() if t["id"] not in today_ids][-1500:]
                       if self.cycle <= 1 else None,
            "run": {"cycle": self.cycle, "errors": self.errors[-6:], "leg": os.environ.get("DESK_LEG"),
                    "url": (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}"
                            f"/actions/runs/{os.environ['GITHUB_RUN_ID']}") if os.environ.get("GITHUB_RUN_ID") else None},
        }
        if desk.publish(payload):
            self.last_pub = time.time()


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}₹{abs(x):,.0f}"


def day_summary(book: paper.Book, now: datetime) -> str:
    """End-of-day Telegram summary: your strategy's day, the strategies that traded, the overall leader.
    Short, and no capital / equity figures."""
    lines = [f"📊 <b>Paper desk · {now:%a %d %b}</b>"]
    prim = book.desks.get(book.primary)
    if prim:
        v = prim.st["day"].get("verdict") or {}
        n = v.get("trades", 0)
        lines.append(f"Your strategy ({prim.strat.name}): " + (
            f"<b>{_money(v.get('pnl') or 0)}</b> · {n} trade{'s' if n != 1 else ''} "
            f"({v.get('wins', 0)} won, {v.get('losses', 0)} lost)" if n else "no trade — no setup passed every filter"))
    board = book.leaderboard()
    traded = [x for x in board if x.get("today_trades")]
    traded.sort(key=lambda x: -(x["today"] or 0))
    if traded:
        rows = [(x["name"][:20], _money(x["today"] or 0).replace("₹", "")) for x in traded[:5]]
        w = max(len(a) for a, _ in rows)
        body = "\n".join(f"{a:<{w}}  {b:>8}" for a, b in rows)
        lines.append(f"<pre>{'Traded today':<{w}}  {'P&L ₹':>8}\n{body}</pre>".replace("&", "&amp;"))
    lead = next((x for x in board if (x["all"] or {}).get("trades")), None)
    if lead:
        a = lead["all"]
        n = a.get("trades") or 0
        lines.append(f"Overall leader: {lead['name']} ({_money(a.get('net') or 0)}, {n} trade{'s' if n != 1 else ''}, "
                     f"{a.get('win_rate') or 0:.0f}% won)")
    return "\n".join(lines)


def dispatch_next_leg(now: datetime):
    """Start the afternoon leg (a job can't run past 6 h)."""
    import chain
    try:
        chain._dispatch("desk.yml", {"leg": "2"})
        print(f"[OK] dispatched leg 2 at {now:%H:%M}")
    except Exception as e:
        print(f"[ERROR] could not dispatch leg 2: {e}")
        send_tg(f"⚠️ Live desk: could not start the afternoon leg ({e}). Start 'Live Desk' manually with leg=2.")


def main():
    once = "--once" in sys.argv
    now = now_ist()
    r = Runner()
    if now.weekday() >= 5 and not once:
        print("[SKIP] weekend")
        return
    start = _hm(os.environ.get("LIVE_FROM", "09:14"), now)
    if os.environ.get("LIVE_FROM") and now < start and not once:
        # Second leg: wait for the first leg to stop and save, THEN load its state.
        wait = (start - now).total_seconds()
        print(f"[OK] leg 2 waiting {wait / 60:.1f} min for {start:%H:%M}")
        time.sleep(max(wait, 0))
        now = now_ist()
    r.boot(now)
    if not once and now.date() in r.holidays:
        print("[SKIP] NSE holiday")
        once = True
    if once:
        live = _hm("09:15", now) <= now <= _hm("15:30", now) and now.weekday() < 5 and now.date() not in r.holidays
        r.run_cycle(now, live)
        return
    until = _hm(os.environ.get("LIVE_UNTIL", "15:35"), now)
    leg2_at = _hm(os.environ.get("LEG2_AT", "99:99"), now) if os.environ.get("LEG2_AT") else None
    if now < start:
        r.run_cycle(now, live=False)   # publish the pre-open read straight away
        wait = (start - now_ist()).total_seconds()
        print(f"[OK] waiting {wait / 60:.0f} min for {start:%H:%M}")
        time.sleep(max(wait, 0))
    dispatched = False
    while True:
        now = now_ist()
        if now >= until:
            break
        live = _hm("09:15", now) <= now <= _hm("15:30", now)
        t0 = time.time()
        try:
            r.run_cycle(now, live)
        except Exception as e:
            r.err("cycle", e)
            traceback.print_exc()
        if leg2_at and not dispatched and now >= leg2_at:
            dispatch_next_leg(now)
            dispatched = True
        time.sleep(max(CYCLE_S - (time.time() - t0), 5))
    now = now_ist()
    if now >= _hm("15:29", now):
        notes = r.desk.force_close(now, r.markets(now))
        for n in notes:
            send_tg(n)
        r.run_cycle(now, live=False)
        send_tg(day_summary(r.desk, now))
    else:
        r.publish(now, r.markets(now), "live")
        r.save(now)
    print("[OK] live desk finished")


if __name__ == "__main__":
    main()
