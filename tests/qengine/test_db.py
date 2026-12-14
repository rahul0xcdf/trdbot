"""Neon store against a real PostgreSQL: migrations, idempotent ingestion, immutable zones,
transactional paper execution, duplicate prevention, recovery, outbox replay."""

from __future__ import annotations

import time
from datetime import datetime

import pandas as pd
import pytest

from engine.clock import IST
from engine.db import migrate
from engine.storage import PersistenceError


def _bars(n=5, start="2026-12-10 09:15"):
    idx = pd.date_range(start, periods=n, freq="5min", tz=IST)
    return pd.DataFrame({"Open": range(100, 100 + n), "High": range(101, 101 + n), "Low": range(99, 99 + n),
                         "Close": range(100, 100 + n), "Volume": [0.0] * n, "W": [10.0 + i for i in range(n)]}, index=idx)


def test_migrations_apply_once_and_share_the_web_table(pg_url):
    assert migrate.apply(pg_url, log=lambda *_: None) == []          # already applied by the fixture
    st = migrate.status(pg_url)
    assert not st["pending"]
    assert {"0001_init.sql", "0002_desk.sql", "0003_engine.sql"} <= {a["name"] for a in st["applied"]}


def test_candles_roundtrip_is_idempotent_and_keeps_proxy_weight(pg_store):
    df = _bars()
    assert pg_store.put_bars("NIFTY", "5m", df, "yahoo", "DELAYED") == 5
    pg_store.put_bars("NIFTY", "5m", df, "yahoo", "DELAYED")          # replay: no duplicates
    back = pg_store.get_bars("NIFTY", "5m")
    assert len(back) == 5 and list(back["Close"]) == list(df["Close"])
    assert "W" in back.columns and float(back["W"].iloc[-1]) == 14.0
    assert str(back.index.tz) == str(IST)
    with pytest.raises(Exception):                                     # unknown instrument → FK violation
        pg_store.db.execute("insert into market.candles (instrument, tf, t, o, h, l, c, source, status) "
                            "values ('BANKNIFTY','5m',now(),1,1,1,1,'x','LIVE')")


def test_zone_is_immutable_once_recorded(pg_store):
    z = {"id": "NIF-abc", "instrument": "NIFTY", "created_at": "2026-12-10T10:00:00+05:30", "lo": 100.0, "hi": 110.0,
         "role": "support", "score": 60, "grade": "strong", "sources": ["PDL"], "status": "fresh", "invalidation": "x"}
    assert pg_store.record_zone(z) is True
    assert pg_store.record_zone({**z, "lo": 50.0, "hi": 60.0}) is False
    assert pg_store.zone("NIF-abc")["lo"] == 100.0
    n = pg_store.db.execute("select count(*) from analytics.zone_events where zone_id='NIF-abc'", fetch="one")[0]
    assert n == 1


def test_signal_history_written_only_on_state_change_with_evidence(pg_store):
    sig = {"id": "S1", "instrument": "NIFTY", "strategy": "EMA_PULLBACK", "direction": "BULLISH", "state": "WATCH",
           "status": "WAIT", "stage": "OPPORTUNITY", "key": "k1", "targets": [], "stop_loss": {},
           "data_quality": {"status": "LIVE"}, "gates": [{"gate": "DATA QUALITY", "ok": True, "detail": "live"}],
           "evidence": {"supporting": [{"item": "4H bullish"}], "opposing": [{"item": "below VWAP"}]}}
    t = datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    assert pg_store.put_signal(sig, t) is True
    assert pg_store.put_signal(sig, t) is False                        # same state → not written again
    assert pg_store.put_signal({**sig, "state": "CONFIRMED"}, datetime(2026, 12, 10, 10, 5, tzinfo=IST)) is True
    rows = pg_store.db.execute("select state from analytics.signals where id='S1' order by t", fetch="all")
    assert [r[0] for r in rows] == ["WATCH", "CONFIRMED"]
    ev = pg_store.db.execute("select side from analytics.signal_evidence where signal_id='S1'", fetch="all")
    assert {"support", "oppose", "gate"} <= {r[0] for r in ev}


def test_notification_dedupe_and_delivery_log(pg_store):
    pg_store.put_alert("k", "SETUP", "hello", "failed", "HTTP 500", instrument="NIFTY")
    assert pg_store.alert_status("k") == "failed"
    pg_store.put_alert("k", "SETUP", "hello", "sent", None, instrument="NIFTY")
    row = pg_store.db.execute("select status, attempts, sent_at from ops.notifications where key='k'", fetch="one")
    assert row[0] == "sent" and row[1] == 2 and row[2] is not None


def _pos(key="NIFTY|S|BULLISH|2026-12-10|1", pid="D1", inst="NIFTY"):
    return {"id": pid, "setup_key": key, "signal_id": "S1", "instrument": inst, "strategy": "EMA_PULLBACK",
            "direction": "BULLISH", "symbol": "NIFTY26D1525900CE", "strike": 25900.0, "kind": "CE", "expiry": "2026-12-15",
            "lot_size": 65, "lots": 1, "qty": 65, "open_qty": 65, "status": "open", "entry_premium": 120.5,
            "entry_spot": 25910.0, "stop_spot": 25880.0, "target_spot": 25990.0, "opened_at": "2026-12-10T10:05:00+05:30",
            "data_status": "LIVE", "trail_note": "kept in payload"}


def _order(pid, oid, side="BUY", purpose="entry"):
    return ({"id": oid, "idempotency_key": f"{pid}:{purpose}", "position_id": pid, "instrument": "NIFTY",
             "symbol": "NIFTY26D1525900CE", "side": side, "qty": 65, "purpose": purpose},
            {"t": "2026-12-10T10:05:00+05:30", "side": side, "qty": 65, "price": 120.5, "price_source": "ask"})


def test_paper_entry_is_atomic_and_never_duplicated(pg_store):
    day = {"date": "2026-12-10", "trades": 1, "realized": 0.0, "consecutive_losses": 0}
    o, e = _order("D1", "O1")
    assert pg_store.open_position(_pos(), o, e, day) is True
    o2, e2 = _order("D2", "O2")
    assert pg_store.open_position(_pos(pid="D2"), o2, e2, day) is False             # same setup key
    o3, e3 = _order("D3", "O3")
    assert pg_store.open_position(_pos(key="other", pid="D3"), o3, e3, day) is False  # one open position per instrument
    assert [p["id"] for p in pg_store.open_positions()] == ["D1"]
    assert pg_store.open_positions()[0]["trail_note"] == "kept in payload"
    assert pg_store.get_day("2026-12-10")["trades"] == 1
    # exit: order + fill + position update in one transaction
    p = {**_pos(), "status": "closed", "open_qty": 0, "closed_at": "2026-12-10T10:40:00+05:30", "exit_reason": "target",
         "exit_premium": 150.0, "net": 1800.0, "gross": 1917.5, "charges": 117.5, "realized": 1800.0}
    xo, xe = _order("D1", "X1", side="SELL", purpose="target")
    pg_store.close_position(p, xo, {**xe, "price": 150.0, "price_source": "bid"},
                            {**day, "realized": 1800.0})
    pg_store.close_position(p, xo, {**xe, "price": 150.0, "price_source": "bid"}, {**day, "realized": 1800.0})  # replay: no-op
    assert pg_store.open_positions() == []
    closed = pg_store.db.execute("select count(*) from trading.paper_trades", fetch="one")[0]
    assert closed == 1
    assert len(pg_store.executions("D1")) == 2
    assert pg_store.get_day("2026-12-10")["realized"] == 1800.0


def test_paper_entry_refused_when_database_unavailable(pg_store):
    pg_store.db._ok = False
    pg_store.db._last_probe = time.time()             # within the probe interval: stays unavailable
    o, e = _order("D9", "O9")
    with pytest.raises(PersistenceError):
        pg_store.open_position(_pos(key="z", pid="D9"), o, e, {"date": "2026-12-10", "trades": 1, "realized": 0,
                                                                "consecutive_losses": 0})
    pg_store.db.ping()


def test_outbox_replays_queued_writes_in_order(pg_store):
    pg_store.db._ok = False
    pg_store.db._last_probe = time.time()
    pg_store.log("warn", "TEST", "while down 1")
    pg_store.log("warn", "TEST", "while down 2")
    assert len(pg_store.db.outbox) == 2
    assert pg_store.db.ping() is True                 # back → replayed
    rows = pg_store.db.execute("select text from ops.engine_events where kind='TEST' order by id", fetch="all")
    assert [r[0] for r in rows] == ["while down 1", "while down 2"]
    assert len(pg_store.db.outbox) == 0


def test_retention_function_runs(pg_store):
    out = pg_store.retention()
    assert "candles_1m" in out and "heartbeats" in out
