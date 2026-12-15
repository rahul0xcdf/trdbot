"""
MemoryStore — the same interface as PgStore, kept in process memory.

Used by tests, replays and research mode when no database is configured. It is NOT
durable: `durable = False`, so the paper book refuses entries on it unless a test
explicitly allows them (`allow_paper=True`), and the status page says
"persistence: none".
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import pandas as pd

from engine.storage import PersistenceError, StoreBase, frame_rows, rows_frame


class MemoryStore(StoreBase):
    kind = "memory"
    durable = False

    def __init__(self, note: str = "", allow_paper: bool = False, fail_writes: bool = False):
        self.note = note
        self.allow_paper = allow_paper
        self.fail_writes = fail_writes          # tests: simulate a database outage
        self.bars: dict[tuple, dict] = defaultdict(dict)
        self.zones: dict[str, dict] = {}
        self.zone_events: list[dict] = []
        self.signals: list[dict] = []
        self._sig_state: dict[str, str] = {}
        self.alerts: dict[str, dict] = {}
        self.events: list[dict] = []
        self.state: dict = {}
        self.documents: dict[str, dict] = {}
        self.heartbeats: list[dict] = []
        self.days: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.execs: list[dict] = []
        self.forward: dict[str, dict] = {}
        self.risk_events: list[dict] = []
        self.regimes: list[dict] = []
        self.profiles: list[dict] = []
        self.chains: list[dict] = []
        self.option_metrics: list[dict] = []
        self.iv_days: dict[tuple, dict] = {}
        self.futures: list[dict] = []
        self.reports_: dict[str, dict] = {}
        self.news: dict[str, dict] = {}
        self.econ: dict[str, dict] = {}
        self.config: dict = {}
        self.audit_log: list[dict] = []
        self.perf: list[dict] = []
        self.strategy_cfg: dict[str, dict] = {}
        self.backtests: dict[str, dict] = {}
        self.portfolio: list[dict] = []

    @property
    def available(self) -> bool:
        return not self.fail_writes

    def health(self) -> dict:
        return {"kind": self.kind, "durable": False, "available": self.available, "note": self.note}

    def _critical(self):
        if self.fail_writes:
            raise PersistenceError("database unavailable (simulated)")
        if not (self.durable or self.allow_paper):
            raise PersistenceError("no persistent database configured — paper entries are refused")

    def sync_instruments(self, items):
        pass

    # candles
    def put_bars(self, instrument, tf, df, source, status="HISTORICAL"):
        if df is None or not len(df):
            return 0
        for row in frame_rows(df):
            self.bars[(instrument, tf)][row[0]] = (*row, source)
        return len(df)

    def get_bars(self, instrument, tf, start=None, end=None):
        rows = sorted(self.bars.get((instrument, tf), {}).values(), key=lambda r: r[0])
        if start is not None:
            rows = [r for r in rows if r[0] >= pd.Timestamp(start)]
        if end is not None:
            rows = [r for r in rows if r[0] <= pd.Timestamp(end)]
        return rows_frame(rows)

    # zones
    def record_zone(self, z):
        if z["id"] in self.zones:
            return False
        self.zones[z["id"]] = dict(z)
        self.zone_event(z["id"], z.get("created_at"), "created", z.get("status"))
        return True

    def zone(self, zid):
        return self.zones.get(zid)

    def zone_event(self, zid, t, event, status=None, price=None, detail=None):
        if zid not in self.zones:     # same rule as Postgres (analytics.zone_events.zone_id → analytics.zones)
            raise ValueError(f"zone event for unrecorded zone {zid} (foreign key)")
        key = (zid, str(t), event)
        if any((e["zone_id"], str(e["t"]), e["event"]) == key for e in self.zone_events[-500:]):
            return
        self.zone_events.append({"zone_id": zid, "t": t, "event": event, "status": status, "price": price,
                                 "detail": detail or {}})

    def zones_for(self, instrument, since=None, limit=500):
        return [z for z in self.zones.values() if z["instrument"] == instrument][-limit:]

    # analytics
    def put_regime(self, instrument, t, r):
        self.regimes.append({"instrument": instrument, "t": t, **r})

    def put_profile(self, instrument, session, kind, t, p):
        self.profiles.append({"instrument": instrument, "session": session, "kind": kind, "t": t, **p})

    def put_chain(self, instrument, chain, rows):
        self.chains.append({"instrument": instrument, "expiry": chain.expiry, "t": chain.received_at, "rows": rows})
        return len(self.chains)

    def put_option_metrics(self, instrument, m):
        self.option_metrics.append({"instrument": instrument, **m})

    def put_iv_daily(self, instrument, d, expiry, atm_iv, hv20, source):
        self.iv_days[(instrument, str(d))] = {"d": str(d), "atm_iv": atm_iv, "hv20": hv20, "expiry": expiry}

    def iv_history(self, instrument, days=400):
        return [v for (k, _), v in sorted(self.iv_days.items()) if k == instrument]

    def put_futures(self, instrument, s):
        self.futures.append({"instrument": instrument, **s})

    def futures_today(self, instrument, day):
        return [{k: v for k, v in f.items() if k != "instrument"} for f in self.futures
                if f["instrument"] == instrument and str(f["t"])[:10] == day.isoformat()]

    # signals
    def put_signal(self, sig, t):
        state = sig.get("state") or sig.get("status")
        if self._sig_state.get(sig["id"]) == state:
            return False
        self._sig_state[sig["id"]] = state
        self.signals.append({**sig, "_t": t})
        return True

    def signals_since(self, t):
        return [s for s in self.signals if pd.Timestamp(s["_t"]) >= pd.Timestamp(t)]

    # notifications
    def alert_status(self, key):
        a = self.alerts.get(key)
        return a["status"] if a else None

    def put_alert(self, key, kind, text, status, error=None, instrument=None, has_image=False):
        a = self.alerts.get(key)
        self.alerts[key] = {"key": key, "kind": kind, "text": text, "status": status, "error": error,
                            "instrument": instrument, "has_image": has_image,
                            "attempts": (a["attempts"] + 1) if a else 1,
                            "sent_at": datetime.now().astimezone().isoformat() if status == "sent" else (a or {}).get("sent_at"),
                            "created_at": (a or {}).get("created_at") or datetime.now().astimezone().isoformat()}

    def last_alert_sent(self):
        xs = [a["sent_at"] for a in self.alerts.values() if a["status"] == "sent" and a["sent_at"]]
        return max(xs) if xs else None

    def notifications(self, limit=100):
        return sorted(self.alerts.values(), key=lambda a: a["created_at"], reverse=True)[:limit]

    # ops
    def log(self, level, code, detail, instrument=None, extra=None):
        self.events.append({"t": datetime.now().astimezone().isoformat(), "level": level, "kind": code,
                            "text": detail, "instrument": instrument})
        self.events = self.events[-5000:]

    def set_state(self, k, v):
        self.state[k] = v

    def get_state(self, k, default=None):
        return self.state.get(k, default)

    def put_document(self, kind, generated_at, payload):
        self.documents[kind] = {"generated_at": generated_at, "payload": payload}

    def put_heartbeat(self, hb):
        self.heartbeats.append(hb)
        self.heartbeats = self.heartbeats[-200:]

    # paper
    def get_day(self, day):
        return self.days.get(day)

    def put_day(self, d):
        if self.fail_writes:
            raise PersistenceError("database unavailable (simulated)")
        self.days[d["date"]] = dict(d)

    def open_position(self, pos, order, exe, day):
        self._critical()
        if pos["setup_key"] in {p["setup_key"] for p in self.positions.values()}:
            return False
        if any(p["instrument"] == pos["instrument"] and p["status"] == "open" for p in self.positions.values()):
            return False
        if order["idempotency_key"] in {o["idempotency_key"] for o in self.orders.values()}:
            return False
        self.positions[pos["id"]] = dict(pos)
        self.orders[order["id"]] = dict(order)
        self.execs.append(dict(exe, order_id=order["id"], position_id=pos["id"]))
        self.days[day["date"]] = dict(day)
        return True

    def close_position(self, pos, order, exe, day, partial=False):
        if self.fail_writes:
            raise PersistenceError("database unavailable (simulated) — exit applied in memory, NOT yet persisted")
        if order["id"] in self.orders:
            return
        self.orders[order["id"]] = dict(order)
        self.execs.append(dict(exe, order_id=order["id"], position_id=pos["id"]))
        self.positions[pos["id"]] = dict(pos)
        self.days[day["date"]] = dict(day)

    def mark_positions(self, marks):
        for m in marks:
            p = self.positions.get(m["id"])
            if p and p["status"] == "open":
                p.update(mark_premium=m["mark_premium"], unrealized=m["unrealized"], marked_at=m["marked_at"],
                         trail_spot=m.get("trail_spot"))
                if m.get("target_spot") is not None:
                    p["target_spot"] = m["target_spot"]

    def open_positions(self):
        return [dict(p) for p in self.positions.values() if p["status"] == "open"]

    def positions_since(self, day):
        return [dict(p) for p in self.positions.values() if str(p["opened_at"])[:10] >= day]

    def executions(self, position_id):
        return [e for e in self.execs if e["position_id"] == position_id]

    def put_forward(self, f):
        self.forward[f["key"]] = dict(f)

    def forwards(self, since_day=None, status=None):
        return [dict(f) for f in self.forward.values()
                if (since_day is None or str(f["opened_at"])[:10] >= since_day) and (status is None or f["status"] == status)]

    def risk_event(self, kind, detail, instrument=None, signal_id=None, payload=None):
        self.risk_events.append({"kind": kind, "detail": detail, "instrument": instrument, "signal_id": signal_id,
                                 "payload": payload or {}})

    def put_portfolio(self, snap):
        self.portfolio.append(snap)

    # reports etc.
    def put_report(self, r):
        self.reports_[r["id"]] = dict(r)

    def reports(self, kind=None, limit=30):
        xs = [r for r in self.reports_.values() if kind is None or r["kind"] == kind]
        return sorted(xs, key=lambda r: str(r["t"]), reverse=True)[:limit]

    def put_news(self, items):
        for n in items:
            self.news.setdefault(n["id"], n)

    def put_economic_events(self, items):
        for e in items:
            self.econ[e["id"]] = e

    def get_config(self):
        return dict(self.config)

    def set_config(self, key, value, by="engine"):
        self.config[key] = value
        self.audit(by, "config.set", key, {"value": value})

    def audit(self, actor, action, target=None, detail=None):
        self.audit_log.append({"actor": actor, "action": action, "target": target, "detail": detail or {}})

    def put_strategy_perf(self, rows):
        self.perf.extend(rows)

    def put_strategy_configs(self, rows):
        for r in rows:
            self.strategy_cfg[r["strategy"]] = r

    def put_backtest(self, run):
        self.backtests.setdefault(run["id"], run)

    def retention(self):
        return {}
