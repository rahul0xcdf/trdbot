"""
PgStore — the engine's persistent store on Neon PostgreSQL (schema: web/db/migrations/0003_engine.sql).

Write classes:
  critical     paper entries / exits / day state: one transaction, PersistenceError on failure —
               the paper book then refuses the entry (or keeps the exit pending and says so)
  idempotent   candles, zones, signals, notifications, documents, analytics: insert … on conflict,
               so a replay after an outage never duplicates anything
  best effort  events / heartbeats / analytics while the database is down go to the outbox
               (engine/db/__init__.py) and are replayed in order when it returns

Reads used on the hot path (candles) happen once at start-up; the DataHub keeps candles in
memory afterwards.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from engine.clock import IST
from engine.db import Database, jsonb
from engine.storage import PersistenceError, StoreBase, frame_rows, rows_frame

UTC = "UTC"


def _ts(x) -> datetime | None:
    if x is None:
        return None
    t = pd.Timestamp(x)
    if t.tzinfo is None:
        t = t.tz_localize("Asia/Kolkata")
    return t.to_pydatetime()


def _d(x) -> date | None:
    if x is None or x == "":
        return None
    if isinstance(x, date) and not isinstance(x, datetime):
        return x
    return pd.Timestamp(str(x)[:10]).date()


class PgStore(StoreBase):
    kind = "neon"
    durable = True

    def __init__(self, url: str, log=print, db: Database | None = None):
        self.db = db or Database(url, log=log)
        self.log_fn = log
        self._sig_state: dict[str, str] = {}       # last stored state per signal id (write only on change)
        self._mem_state: dict[str, Any] = {}
        self._zones_seen: set[str] = set()

    @property
    def available(self) -> bool:
        return self.db.available

    def health(self) -> dict:
        return {"kind": self.kind, "durable": True, **self.db.health()}

    # ── instruments ──────────────────────────────────────────────────────
    def sync_instruments(self, items: list[dict]):
        self.db.write(
            "insert into market.instruments (key, label, exchange, segment, lot_size, strike_step, expiry_weekday, meta) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (key) do update set label=excluded.label, "
            "exchange=excluded.exchange, lot_size=excluded.lot_size, strike_step=excluded.strike_step, "
            "expiry_weekday=excluded.expiry_weekday, meta=excluded.meta, updated_at=now()",
            [(i["key"], i["label"], i["exchange"], i.get("segment", "INDEX"), i["lot"], i["strike_step"],
              i.get("expiry_weekday"), jsonb(i.get("meta") or {})) for i in items], many=True, what="instruments")

    # ── candles ──────────────────────────────────────────────────────────
    def put_bars(self, instrument: str, tf: str, df: pd.DataFrame, source: str, status: str = "HISTORICAL") -> int:
        if df is None or not len(df):
            return 0
        rows = [(instrument, tf, _ts(t), o, h, l, c, v, oi, w, source, status) for t, o, h, l, c, v, oi, w in frame_rows(df)]
        sql = ("insert into market.candles (instrument, tf, t, o, h, l, c, v, oi, w, source, status) "
               "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (instrument, tf, t) do update set "
               "o=excluded.o, h=excluded.h, l=excluded.l, c=excluded.c, v=excluded.v, oi=excluded.oi, "
               "w=coalesce(excluded.w, market.candles.w), source=excluded.source, status=excluded.status, updated_at=now()")
        for i in range(0, len(rows), 2000):
            self.db.write(sql, rows[i:i + 2000], many=True, what="candles")
        return len(rows)

    def get_bars(self, instrument: str, tf: str, start: datetime | None = None, end: datetime | None = None) -> pd.DataFrame:
        q = "select t, o, h, l, c, v, oi, w, source from market.candles where instrument=%s and tf=%s"
        args: list = [instrument, tf]
        if start is not None:
            q += " and t >= %s"
            args.append(_ts(start))
        if end is not None:
            q += " and t <= %s"
            args.append(_ts(end))
        q += " order by t"
        try:
            rows = self.db.execute(q, args, fetch="all") if self.available else []
        except Exception as e:
            self.log_fn(f"[WARN] candles read {instrument} {tf}: {e}")
            rows = []
        return rows_frame(rows or [])

    # ── zones (immutable) + events ───────────────────────────────────────
    def record_zone(self, z: dict) -> bool:
        if z["id"] in self._zones_seen:
            return False
        side = {"support": "buyer", "resistance": "seller"}.get(z.get("role"), "level")
        try:
            n = self.db.execute(
                "insert into analytics.zones (id, instrument, created_at, lo, hi, timeframe, side, score, grade, sources, "
                "invalidation, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                (z["id"], z["instrument"], _ts(z.get("created_at")), z["lo"], z["hi"], z.get("timeframe"), side,
                 z.get("score"), z.get("grade"), list(z.get("sources") or []), z.get("invalidation"), jsonb(z)))
            self._zones_seen.add(z["id"])
            if n:
                self.zone_event(z["id"], z.get("created_at"), "created", z.get("status"), None, {"score": z.get("score")})
            return bool(n)
        except Exception as e:
            if Database._retryable(e):
                return False
            raise

    def zone(self, zid: str) -> dict | None:
        r = self.db.execute("select payload from analytics.zones where id=%s", (zid,), fetch="one")
        return r[0] if r else None

    def zone_event(self, zid: str, t, event: str, status: str | None = None, price: float | None = None,
                   detail: dict | None = None):
        self.db.write("insert into analytics.zone_events (zone_id, t, event, status, price, detail) values "
                      "(%s,%s,%s,%s,%s,%s) on conflict (zone_id, t, event) do nothing",
                      (zid, _ts(t) or datetime.now().astimezone(), event, status, price, jsonb(detail or {})),
                      what="zone event")

    def zones_for(self, instrument: str, since: datetime | None = None, limit: int = 500) -> list[dict]:
        rows = self.db.execute("select payload from analytics.zones where instrument=%s and first_seen_at >= %s "
                               "order by first_seen_at desc limit %s",
                               (instrument, _ts(since) or datetime(2000, 1, 1).astimezone(), limit), fetch="all")
        return [r[0] for r in rows or []]

    # ── regimes / profiles / options ─────────────────────────────────────
    def put_regime(self, instrument: str, t, r: dict):
        self.db.write("insert into analytics.regimes (instrument, t, regime, volatility, labels, reasons, metrics) "
                      "values (%s,%s,%s,%s,%s,%s,%s) on conflict (instrument, t) do nothing",
                      (instrument, _ts(t), r.get("regime"), r.get("volatility"), list(r.get("labels") or []),
                       jsonb(r.get("reasons") or []), jsonb({k: v for k, v in r.items() if k not in ("reasons", "labels")})),
                      what="regime")

    def put_profile(self, instrument: str, session, kind: str, t, p: dict):
        self.db.write("insert into analytics.volume_profiles (instrument, session, kind, t, poc, vah, val, hvn, lvn, bins, "
                      "volume_source) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                      (instrument, _d(session), kind, _ts(t), p.get("poc"), p.get("vah"), p.get("val"),
                       jsonb(p.get("hvn") or []), jsonb(p.get("lvn") or []), jsonb(p.get("bins") or []),
                       p.get("volume_source", "time")), what="profile")

    def put_chain(self, instrument: str, chain, rows: list[dict]) -> int | None:
        """Option chain snapshot + normalised legs (engine Greeks). Returns the snapshot id."""
        if not self.available:
            return None
        try:
            def go(c):
                with c.transaction():
                    r = c.execute(
                        "insert into market.option_chain_snapshots (instrument, expiry, t, spot, futures_price, source, status, legs) "
                        "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (instrument, expiry, t) do nothing returning id",
                        (instrument, _d(chain.expiry), _ts(chain.received_at), chain.spot, chain.futures_price,
                         chain.source, chain.status.value, len(rows))).fetchone()
                    if not r:
                        return None
                    sid = r[0]
                    with c.cursor() as cur:
                        cur.executemany(
                            "insert into market.option_quotes (snapshot_id, strike, kind, symbol, ltp, bid, ask, bid_qty, ask_qty, "
                            "volume, oi, chg_oi, iv, delta, gamma, theta, vega, rho, vendor_iv) values "
                            "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                            [(sid, x["strike"], x["kind"], x.get("symbol"), x.get("ltp"), x.get("bid"), x.get("ask"),
                              x.get("bid_qty"), x.get("ask_qty"), x.get("volume"), x.get("oi"), x.get("chg_oi"),
                              x.get("iv"), x.get("delta"), x.get("gamma"), x.get("theta"), x.get("vega"), x.get("rho"),
                              x.get("vendor_iv")) for x in rows])
                    return sid
            return self.db.run(go, what="chain")
        except Exception as e:
            self.log_fn(f"[WARN] chain snapshot not stored: {e}")
            return None

    def put_option_metrics(self, instrument: str, m: dict):
        self.db.write(
            "insert into analytics.option_metrics (instrument, expiry, t, atm_strike, atm_iv, call_iv, put_iv, skew, pcr_oi, "
            "pcr_volume, max_pain, call_wall, put_wall, straddle, expected_move, gex_estimate, source, status, payload) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
            (instrument, _d(m.get("expiry")), _ts(m.get("t")), m.get("atm_strike"), m.get("atm_iv"), m.get("call_iv"),
             m.get("put_iv"), m.get("skew"), m.get("pcr_oi"), m.get("pcr_volume"), m.get("max_pain"), m.get("call_wall"),
             m.get("put_wall"), m.get("straddle"), m.get("expected_move"), (m.get("gex") or {}).get("total"),
             m.get("source", ""), m.get("status", ""), jsonb(m)), what="option metrics")

    def put_iv_daily(self, instrument: str, d, expiry, atm_iv: float | None, hv20: float | None, source: str):
        self.db.write("insert into analytics.iv_daily (instrument, d, expiry, atm_iv, hv20, source) values (%s,%s,%s,%s,%s,%s) "
                      "on conflict (instrument, d) do update set atm_iv=excluded.atm_iv, hv20=excluded.hv20, "
                      "expiry=excluded.expiry, source=excluded.source",
                      (instrument, _d(d), _d(expiry), atm_iv, hv20, source), what="iv daily")

    def iv_history(self, instrument: str, days: int = 400) -> list[dict]:
        if not self.available:
            return []
        rows = self.db.execute("select d, atm_iv, hv20 from analytics.iv_daily where instrument=%s and d >= %s order by d",
                               (instrument, date.today() - timedelta(days=days)), fetch="all")
        return [{"d": r[0].isoformat(), "atm_iv": r[1], "hv20": r[2]} for r in rows or []]

    def futures_today(self, instrument: str, day: date) -> list[dict]:
        """Today's futures OI samples, so a restart keeps the intraday OI series (the OI strategies need ≥ 6)."""
        if not self.available:
            return []
        start = datetime(day.year, day.month, day.day, tzinfo=IST)
        rows = self.db.execute("select t, price, oi, volume, symbol, source, status from market.futures_oi "
                               "where instrument=%s and t >= %s order by t", (instrument, start), fetch="all")
        return [{"t": r[0].astimezone(IST).isoformat(), "price": r[1], "oi": r[2], "volume": r[3], "symbol": r[4],
                 "source": r[5], "status": r[6]} for r in rows or [] if r[1] and r[2]]

    def put_futures(self, instrument: str, s: dict):
        self.db.write("insert into market.futures_oi (instrument, t, symbol, price, oi, volume, source, status) values "
                      "(%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                      (instrument, _ts(s["t"]), s.get("symbol"), s.get("price"), s.get("oi"), s.get("volume"),
                       s.get("source", ""), s.get("status", "")), what="futures")

    # ── signals + evidence (stored on state change) ──────────────────────
    def put_signal(self, sig: dict, t) -> bool:
        state = sig.get("state") or sig.get("status")
        prev = self._sig_state.get(sig["id"])
        if prev == state:
            return False
        tg = sig.get("targets") or []
        ev = []
        for x in sig.get("evidence", {}).get("supporting", []):
            ev.append(("support", x.get("item", ""), True, x.get("detail")))
        for x in sig.get("evidence", {}).get("opposing", []):
            ev.append(("oppose", x.get("item", ""), False, x.get("detail")))
        for g in sig.get("gates") or []:
            ev.append(("gate", g.get("gate", ""), g.get("ok"), g.get("detail")))
        tt = _ts(t)

        def go(c):
            with c.transaction():
                c.execute(
                    "insert into analytics.signals (id, t, instrument, strategy, direction, state, stage, setup_key, entry, stop, "
                    "t1, t2, rr, data_status, validation, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "on conflict (id, t) do nothing",
                    (sig["id"], tt, sig["instrument"], sig["strategy"], sig["direction"], state, sig.get("stage"),
                     sig.get("key", sig["id"]), sig.get("entry"), (sig.get("stop_loss") or {}).get("price"),
                     tg[0]["price"] if tg else None, tg[1]["price"] if len(tg) > 1 else None, sig.get("risk_reward"),
                     (sig.get("data_quality") or {}).get("status") or "UNAVAILABLE", sig.get("validation"), jsonb(sig)))
                with c.cursor() as cur:
                    cur.executemany("insert into analytics.signal_evidence (signal_id, t, seq, side, item, ok, detail) values "
                                    "(%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                                    [(sig["id"], tt, i, s, item[:300], ok, (detail or "")[:1000])
                                     for i, (s, item, ok, detail) in enumerate(ev)])
        try:
            if not self.available:
                raise ConnectionError("database unavailable")
            self.db.run(go, what="signal")
        except Exception as e:
            if not Database._retryable(e) and not isinstance(e, ConnectionError):
                raise
            self.db._queue("insert into analytics.signals (id, t, instrument, strategy, direction, state, stage, setup_key, "
                           "data_status, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                           (sig["id"], tt, sig["instrument"], sig["strategy"], sig["direction"], state, sig.get("stage"),
                            sig.get("key", sig["id"]), (sig.get("data_quality") or {}).get("status") or "UNAVAILABLE",
                            jsonb(sig)), False)
        self._sig_state[sig["id"]] = state
        return True

    def signals_since(self, t) -> list[dict]:
        rows = self.db.execute("select payload from analytics.signals where t >= %s order by t", (_ts(t),), fetch="all")
        return [r[0] for r in rows or []]

    # ── notifications (Telegram delivery log + dedupe) ───────────────────
    def alert_status(self, key: str) -> str | None:
        if key in self._mem_state.get("_alerts", {}):
            return self._mem_state["_alerts"][key]
        try:
            r = self.db.execute("select status from ops.notifications where key=%s", (key,), fetch="one") if self.available else None
        except Exception:
            r = None
        return r[0] if r else None

    def put_alert(self, key: str, kind: str, text: str, status: str, error: str | None = None,
                  instrument: str | None = None, has_image: bool = False):
        self._mem_state.setdefault("_alerts", {})[key] = status
        self.db.write("insert into ops.notifications (key, kind, instrument, text, has_image, status, attempts, sent_at, error) "
                      "values (%s,%s,%s,%s,%s,%s,1,%s,%s) on conflict (key) do update set status=excluded.status, "
                      "attempts=ops.notifications.attempts+1, sent_at=coalesce(excluded.sent_at, ops.notifications.sent_at), "
                      "error=excluded.error",
                      (key, kind, instrument, text[:8000], has_image, status,
                       datetime.now().astimezone() if status == "sent" else None, error), what="notification")

    def last_alert_sent(self) -> str | None:
        r = self.db.execute("select max(sent_at) from ops.notifications where status='sent'", fetch="one")
        return r[0].isoformat() if r and r[0] else None

    def notifications(self, limit: int = 100) -> list[dict]:
        rows = self.db.execute("select key, created_at, kind, instrument, text, has_image, status, attempts, sent_at, error "
                               "from ops.notifications order by created_at desc limit %s", (limit,), fetch="all")
        cols = ("key", "created_at", "kind", "instrument", "text", "has_image", "status", "attempts", "sent_at", "error")
        return [dict(zip(cols, r)) for r in rows or []]

    # ── events / service state / documents / heartbeats ──────────────────
    def log(self, level: str, code: str, detail: str, instrument: str | None = None, extra: dict | None = None):
        self.db.write("insert into ops.engine_events (level, kind, instrument, text, detail) values (%s,%s,%s,%s,%s)",
                      (level, code, instrument, str(detail)[:4000], jsonb(extra or {})), what="event")

    def set_state(self, k: str, v):
        self._mem_state[k] = v
        self.db.write("insert into ops.service_state (key, value) values (%s,%s) on conflict (key) do update "
                      "set value=excluded.value, updated_at=now()", (k, jsonb(v)), what="state")

    def get_state(self, k: str, default=None):
        if k in self._mem_state:
            return self._mem_state[k]
        try:
            r = self.db.execute("select value from ops.service_state where key=%s", (k,), fetch="one") if self.available else None
        except Exception:
            r = None
        if r:
            self._mem_state[k] = r[0]
            return r[0]
        return default

    def put_document(self, kind: str, generated_at, payload: dict):
        self.db.write("insert into ops.engine_documents (kind, generated_at, payload) values (%s,%s,%s) on conflict (kind) "
                      "do update set generated_at=excluded.generated_at, payload=excluded.payload, updated_at=now()",
                      (kind, _ts(generated_at), jsonb(payload)), what=f"document {kind}")

    def put_desk_doc(self, kind: str, generated_at, payload: dict):
        """A website document in public.desk_state (the table the site's store reads, e.g. 'stocks')."""
        self.db.write("insert into desk_state (id, generated_at, payload) values (%s,%s,%s) on conflict (id) do update "
                      "set generated_at=excluded.generated_at, payload=excluded.payload, received_at=now()",
                      (kind, _ts(generated_at), jsonb(payload)), what=f"desk {kind}")

    def put_heartbeat(self, hb: dict):
        self.db.write("insert into ops.engine_heartbeats (engine_id, t, state, payload) values ('local',%s,%s,%s) "
                      "on conflict do nothing", (_ts(hb["generated_at"]), hb.get("state", "running"), jsonb(hb)),
                      what="heartbeat")

    # ── paper trading (critical, transactional) ──────────────────────────
    def get_day(self, day: str) -> dict | None:
        r = self.db.execute("select trades, realized, consecutive_losses, circuit_breaker from trading.day_state where day=%s",
                            (_d(day),), fetch="one")
        return ({"date": day, "trades": r[0], "realized": r[1], "consecutive_losses": r[2], "circuit_breaker": r[3]}
                if r else None)

    def _day_sql(self, c, d: dict):
        c.execute("insert into trading.day_state (day, trades, realized, consecutive_losses, circuit_breaker) values "
                  "(%s,%s,%s,%s,%s) on conflict (day) do update set trades=excluded.trades, realized=excluded.realized, "
                  "consecutive_losses=excluded.consecutive_losses, circuit_breaker=excluded.circuit_breaker, updated_at=now()",
                  (_d(d["date"]), d["trades"], d["realized"], d["consecutive_losses"], bool(d.get("circuit_breaker"))))

    def put_day(self, d: dict):
        try:
            self.db.run(lambda c: self._day_sql(c, d), what="day state")
        except Exception as e:
            raise PersistenceError(f"day state not saved: {e}") from e

    _POS_COLS = ("id", "setup_key", "signal_id", "instrument", "strategy", "direction", "symbol", "strike", "kind", "expiry",
                 "lot_size", "lots", "qty", "open_qty", "status", "entry_premium", "entry_spot", "stop_spot", "target_spot",
                 "target2_spot", "trail_spot", "iv", "delta", "opened_at", "closed_at", "exit_reason", "exit_premium",
                 "exit_spot", "gross", "charges", "net", "realized", "mark_premium", "unrealized", "marked_at",
                 "data_status", "payload")

    def _pos_values(self, p: dict) -> tuple:
        out = []
        for k in self._POS_COLS:
            v = p.get(k)
            if k in ("opened_at", "closed_at", "marked_at"):
                v = _ts(v)
            elif k == "expiry":
                v = _d(v)
            elif k == "payload":
                v = jsonb({x: y for x, y in p.items() if x not in self._POS_COLS})
            elif k == "realized":
                v = v or 0.0
            out.append(v)
        return tuple(out)

    def _order_exec(self, c, order: dict, exe: dict):
        c.execute("insert into trading.paper_orders (id, idempotency_key, position_id, signal_id, instrument, symbol, side, qty, "
                  "purpose, status, reason) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (order["id"], order["idempotency_key"], order["position_id"], order.get("signal_id"), order["instrument"],
                   order["symbol"], order["side"], order["qty"], order["purpose"], order.get("status", "filled"),
                   order.get("reason")))
        c.execute("insert into trading.paper_executions (order_id, position_id, t, side, qty, price, price_source, spread, "
                  "slippage, charges) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (order["id"], order["position_id"], _ts(exe["t"]), exe["side"], exe["qty"], exe["price"],
                   exe["price_source"], exe.get("spread"), exe.get("slippage"), exe.get("charges")))

    def open_position(self, pos: dict, order: dict, exe: dict, day: dict) -> bool:
        """Atomic: position + entry order + fill + day counters. False if this setup already has a position."""
        if not self.available:
            raise PersistenceError("database unavailable — paper entry refused (nothing would be persisted)")
        cols = ", ".join(self._POS_COLS)
        ph = ", ".join(["%s"] * len(self._POS_COLS))

        def go(c):
            with c.transaction():
                r = c.execute(f"insert into trading.paper_positions ({cols}) values ({ph}) on conflict (setup_key) do nothing "
                              "returning id", self._pos_values(pos)).fetchone()
                if not r:
                    return False
                self._order_exec(c, order, exe)
                self._day_sql(c, day)
                return True
        try:
            return bool(self.db.run(go, attempts=2, what="open position"))
        except Exception as e:
            if type(e).__name__ == "UniqueViolation":
                return False      # one open position per instrument (partial unique index) or duplicate order
            raise PersistenceError(f"paper entry not persisted: {type(e).__name__}: {e}") from e

    def close_position(self, pos: dict, order: dict, exe: dict, day: dict, partial: bool = False):
        """Atomic: exit order + fill + position update + day counters (partial exits keep status open)."""
        if not self.available:
            raise PersistenceError("database unavailable — exit applied in memory, NOT yet persisted")
        sets = ", ".join(f"{k}=%s" for k in self._POS_COLS if k not in ("id", "setup_key"))
        vals = tuple(v for k, v in zip(self._POS_COLS, self._pos_values(pos)) if k not in ("id", "setup_key"))

        def go(c):
            with c.transaction():
                self._order_exec(c, order, exe)
                c.execute(f"update trading.paper_positions set {sets} where id=%s", vals + (pos["id"],))
                self._day_sql(c, day)
        try:
            self.db.run(go, attempts=2, what="close position")
        except Exception as e:
            if type(e).__name__ == "UniqueViolation":
                return          # this exit order was already stored (idempotent replay)
            raise PersistenceError(f"paper exit not persisted: {type(e).__name__}: {e}") from e

    def mark_positions(self, marks: list[dict]):
        self.db.write("update trading.paper_positions set mark_premium=%s, unrealized=%s, marked_at=%s, trail_spot=%s, "
                      "target_spot=coalesce(%s, target_spot) where id=%s and status='open'",
                      [(m["mark_premium"], m["unrealized"], _ts(m["marked_at"]), m.get("trail_spot"), m.get("target_spot"),
                        m["id"]) for m in marks],
                      many=True, what="marks")

    def _positions(self, where: str, args: tuple) -> list[dict]:
        rows = self.db.execute(f"select {', '.join(self._POS_COLS)} from trading.paper_positions where {where} "
                               "order by opened_at", args, fetch="all")
        out = []
        for r in rows or []:
            d = dict(zip(self._POS_COLS, r))
            extra = d.pop("payload") or {}
            for k in ("opened_at", "closed_at", "marked_at"):
                d[k] = d[k].isoformat() if d.get(k) else None
            d["expiry"] = d["expiry"].isoformat() if d.get("expiry") else None
            out.append({**extra, **d})
        return out

    def open_positions(self) -> list[dict]:
        return self._positions("status='open'", ())

    def positions_since(self, day: str) -> list[dict]:
        return self._positions("opened_at >= %s", (pd.Timestamp(day, tz="Asia/Kolkata").to_pydatetime(),))

    def executions(self, position_id: str) -> list[dict]:
        rows = self.db.execute("select o.id, o.purpose, e.t, e.side, e.qty, e.price, e.price_source, e.spread, e.slippage, "
                               "e.charges from trading.paper_executions e join trading.paper_orders o on o.id=e.order_id "
                               "where e.position_id=%s order by e.t", (position_id,), fetch="all")
        cols = ("order_id", "purpose", "t", "side", "qty", "price", "price_source", "spread", "slippage", "charges")
        return [dict(zip(cols, r)) for r in rows or []]

    # forward tests (underlying, every strategy) — idempotent, best effort
    _FWD = ("id", "setup_key", "instrument", "strategy", "direction", "entry", "stop", "target", "risk_pts", "rr",
            "opened_at", "status", "closed_at", "exit_reason", "exit_spot", "pts", "r", "data_status")

    def put_forward(self, f: dict):
        vals = tuple(_ts(f.get(k)) if k in ("opened_at", "closed_at") else f.get(k if k != "setup_key" else "key")
                     for k in self._FWD)
        self.db.write(f"insert into trading.forward_trades ({', '.join(self._FWD)}) values ({', '.join(['%s'] * len(self._FWD))}) "
                      "on conflict (setup_key) do update set status=excluded.status, closed_at=excluded.closed_at, "
                      "exit_reason=excluded.exit_reason, exit_spot=excluded.exit_spot, pts=excluded.pts, r=excluded.r",
                      vals, what="forward trade")

    def forwards(self, since_day: str | None = None, status: str | None = None) -> list[dict]:
        where, args = ["true"], []
        if since_day:
            where.append("opened_at >= %s")
            args.append(pd.Timestamp(since_day, tz="Asia/Kolkata").to_pydatetime())
        if status:
            where.append("status=%s")
            args.append(status)
        rows = self.db.execute(f"select {', '.join(self._FWD)} from trading.forward_trades where {' and '.join(where)} "
                               "order by opened_at", tuple(args), fetch="all")
        out = []
        for r in rows or []:
            d = dict(zip(self._FWD, r))
            d["key"] = d.pop("setup_key")
            for k in ("opened_at", "closed_at"):
                d[k] = d[k].isoformat() if d.get(k) else None
            out.append(d)
        return out

    def risk_event(self, kind: str, detail: str, instrument: str | None = None, signal_id: str | None = None,
                   payload: dict | None = None):
        self.db.write("insert into trading.risk_events (kind, detail, instrument, signal_id, payload) values (%s,%s,%s,%s,%s)",
                      (kind, detail[:2000], instrument, signal_id, jsonb(payload or {})), what="risk event")

    def put_portfolio(self, snap: dict):
        self.db.write("insert into trading.portfolio_snapshots (t, day, capital, realized, unrealized, open_positions, exposure, "
                      "delta, gamma, theta, vega, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                      (_ts(snap["t"]), _d(snap["day"]), snap.get("capital"), snap.get("realized", 0), snap.get("unrealized", 0),
                       snap.get("open_positions", 0), snap.get("exposure", 0), snap.get("delta"), snap.get("gamma"),
                       snap.get("theta"), snap.get("vega"), jsonb(snap)), what="portfolio")

    # ── reports / news / config / audit / strategies ─────────────────────
    def put_report(self, r: dict):
        self.db.write("insert into ops.reports (id, kind, trade_date, t, text, payload, sent) values (%s,%s,%s,%s,%s,%s,%s) "
                      "on conflict (id) do update set text=excluded.text, payload=excluded.payload, sent=excluded.sent, t=excluded.t",
                      (r["id"], r["kind"], _d(r["trade_date"]), _ts(r["t"]), r["text"], jsonb(r.get("payload") or {}),
                       bool(r.get("sent"))), what="report")

    def reports(self, kind: str | None = None, limit: int = 30) -> list[dict]:
        rows = self.db.execute("select id, kind, trade_date, t, text, sent from ops.reports "
                               + ("where kind=%s " if kind else "") + "order by t desc limit %s",
                               ((kind, limit) if kind else (limit,)), fetch="all")
        return [{"id": r[0], "kind": r[1], "trade_date": r[2].isoformat(), "t": r[3].isoformat(), "text": r[4], "sent": r[5]}
                for r in rows or []]

    def put_news(self, items: list[dict]):
        self.db.write("insert into ops.news_items (id, published_at, source, headline, url, category, instruments, impact, "
                      "classification, fact, interpretation, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                      "on conflict (id) do nothing",
                      [(n["id"], _ts(n.get("published_at")), n["source"], n["headline"][:1000], n.get("url"), n.get("category"),
                        list(n.get("instruments") or []), n.get("impact"), n.get("classification", "unclassified"),
                        n.get("fact"), n.get("interpretation"), jsonb(n)) for n in items], many=True, what="news")

    def put_economic_events(self, items: list[dict]):
        self.db.write("insert into ops.economic_events (id, at, d, title, country, category, impact, source, payload) values "
                      "(%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do update set title=excluded.title, impact=excluded.impact, "
                      "at=excluded.at, payload=excluded.payload",
                      [(e["id"], _ts(e.get("at")), _d(e["d"]), e["title"], e.get("country"), e.get("category"), e.get("impact"),
                        e["source"], jsonb(e)) for e in items], many=True, what="economic events")

    def get_config(self) -> dict:
        try:
            rows = self.db.execute("select key, value from ops.system_config", fetch="all") if self.available else []
        except Exception:
            rows = []
        return {r[0]: r[1] for r in rows or []}

    def set_config(self, key: str, value, by: str = "engine"):
        self.db.execute("insert into ops.system_config (key, value, updated_by) values (%s,%s,%s) on conflict (key) do update "
                        "set value=excluded.value, updated_at=now(), updated_by=excluded.updated_by", (key, jsonb(value), by))
        self.audit(by, "config.set", key, {"value": value})

    def audit(self, actor: str, action: str, target: str | None = None, detail: dict | None = None):
        self.db.write("insert into ops.audit_log (actor, action, target, detail) values (%s,%s,%s,%s)",
                      (actor, action, target, jsonb(detail or {})), what="audit")

    def put_strategy_perf(self, rows: list[dict]):
        self.db.write("insert into analytics.strategy_performance (strategy, instrument, source, as_of, trades, win_rate, "
                      "expectancy_r, net_r, profit_factor, max_dd_r, verdict, payload) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                      "on conflict (strategy, instrument, source, as_of) do update set trades=excluded.trades, "
                      "win_rate=excluded.win_rate, expectancy_r=excluded.expectancy_r, net_r=excluded.net_r, "
                      "profit_factor=excluded.profit_factor, max_dd_r=excluded.max_dd_r, verdict=excluded.verdict, payload=excluded.payload",
                      [(r["strategy"], r["instrument"], r["source"], _d(r["as_of"]), r.get("trades", 0), r.get("win_rate"),
                        r.get("expectancy_r"), r.get("net_r"), r.get("profit_factor"), r.get("max_dd_r"), r.get("verdict"),
                        jsonb(r)) for r in rows], many=True, what="strategy performance")

    def put_strategy_configs(self, rows: list[dict]):
        self.db.write("insert into analytics.strategy_configs (strategy, enabled, params, validation) values (%s,%s,%s,%s) "
                      "on conflict (strategy) do update set enabled=excluded.enabled, params=excluded.params, "
                      "validation=excluded.validation, updated_at=now()",
                      [(r["strategy"], r["enabled"], jsonb(r.get("params") or {}), r["validation"]) for r in rows],
                      many=True, what="strategy configs")

    def put_backtest(self, run: dict):
        self.db.write("insert into analytics.backtest_runs (id, instrument, date_from, date_to, sessions, params, summary, report) "
                      "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                      (run["id"], run["instrument"], _d(run.get("from")), _d(run.get("to")), run.get("sessions"),
                       jsonb(run.get("params") or {}), jsonb(run.get("summary") or {}), jsonb(run.get("report"))),
                      what="backtest")

    def retention(self) -> dict:
        r = self.db.execute("select ops.apply_retention()", fetch="one")
        return r[0] if r else {}

    def close(self):
        try:
            self.db.flush_outbox()
        except Exception:
            pass
        self.db.close()
