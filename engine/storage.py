"""
Engine storage.

Neon PostgreSQL is the ONLY persistent store for engine records (engine/db/pgstore.py):
zones, signals, notifications, events, service state, paper orders / positions /
executions, reports, option analytics, configuration and audit.

This module holds:
  StoreBase   the interface every store implements (the service, hub and paper book
              depend only on it)
  BarCache    a local SQLite candle cache (data/engine/cache.db) used by research
              commands (backtest, replay, studies) so years of history are not
              re-downloaded. It stores candles ONLY, is safe to delete, and is never a
              source of truth for trading records.

`open_store(cfg)` picks Neon when DATABASE_URL is set and reachable, else an
in-memory store (engine/db/memstore.py) in which paper entries are refused because
nothing could be persisted.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

import pandas as pd

from engine.clock import IST

CACHE_DB = Path("data/engine/cache.db")


class PersistenceError(RuntimeError):
    """A write that must be durable (paper entry / exit) could not be committed."""


def frame_rows(df: pd.DataFrame) -> list[tuple]:
    """(t, o, h, l, c, v, oi, w) tuples from a candle frame (W = labelled proxy weight)."""
    has_oi, has_w = "OI" in df.columns, "W" in df.columns
    out = []
    for t, r in df.iterrows():
        oi = float(r["OI"]) if has_oi and pd.notna(r["OI"]) else None
        w = float(r["W"]) if has_w and pd.notna(r["W"]) else None
        v = r.get("Volume")
        out.append((t, float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]),
                    float(v) if v is not None and pd.notna(v) else None, oi, w))
    return out


def rows_frame(rows: list[tuple]) -> pd.DataFrame:
    """Inverse of frame_rows (+ source): IST index, Open..Volume, OI / W only when present."""
    if not rows:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
    df = pd.DataFrame(rows, columns=["t", "Open", "High", "Low", "Close", "Volume", "OI", "W", "source"])
    idx = pd.to_datetime(df.pop("t"), utc=True)
    df.index = pd.DatetimeIndex(idx).tz_convert(IST)
    df["Volume"] = df["Volume"].fillna(0.0)
    if df["OI"].isna().all():
        df = df.drop(columns=["OI"])
    if df["W"].isna().all():
        df = df.drop(columns=["W"])
    df.attrs["sources"] = sorted(set(df.pop("source").dropna()))
    return df


class StoreBase:
    """Interface. Every method that is not about candles is a no-op on the BarCache."""
    kind = "base"
    durable = False                 # True only when records survive a restart (Neon)

    @property
    def available(self) -> bool:
        return True

    def health(self) -> dict:
        return {"kind": self.kind, "durable": self.durable, "available": self.available}

    # candles
    def put_bars(self, instrument: str, tf: str, df: pd.DataFrame, source: str, status: str = "HISTORICAL") -> int:
        raise NotImplementedError

    def get_bars(self, instrument: str, tf: str, start: datetime | None = None, end: datetime | None = None) -> pd.DataFrame:
        raise NotImplementedError

    def close(self):
        pass


class BarCache(StoreBase):
    """Local SQLite candle cache for research commands. Delete the file at any time."""
    kind = "sqlite-cache"

    SCHEMA = """
    create table if not exists bars (
      instrument text not null, tf text not null, t text not null,
      o real, h real, l real, c real, v real, oi real, w real, source text,
      primary key (instrument, tf, t)
    );
    """

    def __init__(self, path: Path | str = CACHE_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(self.SCHEMA)
        self.db.commit()
        if self.path == CACHE_DB:
            self.import_legacy()

    def import_legacy(self, legacy: Path = Path("data/engine/engine.db")) -> int:
        """One-time copy of candles from the pre-Neon engine.db (its `tf:w` proxy rows become the W column)."""
        if not legacy.exists() or self.db.execute("select count(*) from bars").fetchone()[0]:
            return 0
        try:
            src = sqlite3.connect(str(legacy))
            rows = src.execute("select instrument, tf, t, o, h, l, c, v, oi, source from bars where tf not like '%:w'").fetchall()
            w = {(i, tf[:-2], t): v for i, tf, t, v in
                 src.execute("select instrument, tf, t, v from bars where tf like '%:w'").fetchall()}
            src.close()
        except sqlite3.Error:
            return 0
        out = [(i, tf, t, o, h, l, c, v, oi, w.get((i, tf, t)), s) for i, tf, t, o, h, l, c, v, oi, s in rows]
        with self._lock:
            self.db.executemany("insert or ignore into bars values (?,?,?,?,?,?,?,?,?,?,?)", out)
            self.db.commit()
        return len(out)

    def put_bars(self, instrument: str, tf: str, df: pd.DataFrame, source: str, status: str = "HISTORICAL") -> int:
        if df is None or not len(df):
            return 0
        rows = [(instrument, tf, t.isoformat(), o, h, l, c, v, oi, w, source)
                for t, o, h, l, c, v, oi, w in frame_rows(df)]
        with self._lock:
            self.db.executemany("insert or replace into bars values (?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.db.commit()
        return len(rows)

    def get_bars(self, instrument: str, tf: str, start: datetime | None = None, end: datetime | None = None) -> pd.DataFrame:
        q = "select t, o, h, l, c, v, oi, w, source from bars where instrument=? and tf=?"
        args: list = [instrument, tf]
        if start is not None:
            q += " and t >= ?"
            args.append(pd.Timestamp(start).isoformat())
        if end is not None:
            q += " and t <= ?"
            args.append(pd.Timestamp(end).isoformat())
        q += " order by t"
        with self._lock:
            rows = self.db.execute(q, args).fetchall()
        return rows_frame(rows)

    def close(self):
        with self._lock:
            self.db.close()


def open_store(database_url: str | None = None, log=print):
    """Neon (durable) when configured and reachable, else memory (not durable: paper entries refused)."""
    import os
    from engine.db.memstore import MemoryStore
    url = database_url if database_url is not None else (os.environ.get("ENGINE_DATABASE_URL")
                                                         or os.environ.get("DATABASE_URL") or "")
    if url:
        from engine.db.pgstore import PgStore
        try:
            st = PgStore(url, log=log)      # never fails on connectivity: it starts UNAVAILABLE and reconnects
        except PersistenceError as e:       # driver missing
            log(f"[WARN] {e} — running WITHOUT persistence; paper entries are blocked")
            return MemoryStore(note=str(e))
        if not st.available:
            log(f"[WARN] Neon not reachable yet ({st.db.last_error}) — retrying in the background; "
                "paper entries stay blocked until it is")
        return st
    return MemoryStore(note="DATABASE_URL not set — nothing is persisted; paper entries are blocked")
