"""
Neon PostgreSQL access for the engine (psycopg 3 + psycopg_pool).

  Database      a small connection pool with
                  * prepare_threshold=None — Neon's pooled endpoint (PgBouncer, transaction
                    mode) cannot keep server-side prepared statements between transactions;
                  * retries with exponential backoff for connection-class errors only
                    (a constraint violation is a real answer and is never retried);
                  * a circuit breaker: after a failure the database is marked UNAVAILABLE and
                    probed at most every `probe_s` seconds instead of on every write;
                  * an outbox: non-critical writes (events, signals, candles, notifications…)
                    made while the database is down are queued in memory (bounded) and
                    replayed in order when it comes back.
                Critical writes (paper entries / exits) never go to the outbox silently: the
                caller gets PersistenceError and must not pretend the trade was stored.

The URL comes from ENGINE_DATABASE_URL or DATABASE_URL (never from config files or code).
"""

from __future__ import annotations

import collections
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

from engine.storage import PersistenceError

try:
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import ConnectionPool
except ImportError:  # the engine still runs (memory store) without the driver
    psycopg = None
    Jsonb = None
    ConnectionPool = None

RETRYABLE = ("OperationalError", "InterfaceError", "PoolTimeout", "ConnectionTimeout", "AdminShutdown")


def jsonb(x: Any):
    import json
    return Jsonb(x, dumps=lambda o: json.dumps(o, default=str))


def redact(url: str) -> str:
    """postgresql://user:****@host/db — for logs and the status page."""
    import re
    return re.sub(r"(//[^:/@]+:)[^@]*@", r"\1****@", url or "")


class Database:
    def __init__(self, url: str, min_size: int = 1, max_size: int = 4, probe_s: float = 15.0,
                 outbox_max: int = 20000, log: Callable = print, connect_timeout: float = 10.0):
        if psycopg is None:
            raise PersistenceError("psycopg is not installed — pip install 'psycopg[binary]' psycopg-pool")
        self.url = url
        self.log = log
        self.probe_s = probe_s
        self.pool = ConnectionPool(url, min_size=min_size, max_size=max_size, open=False, timeout=connect_timeout,
                                   kwargs={"autocommit": True, "prepare_threshold": None,
                                           "connect_timeout": int(connect_timeout)},
                                   name="trdbot-engine")
        self._ok = False
        self._last_probe = 0.0
        self.last_error: str | None = None
        self.last_ok_at: float | None = None
        self.outbox: collections.deque = collections.deque(maxlen=outbox_max)
        self.dropped = 0
        self._lock = threading.RLock()
        try:
            self.pool.open(wait=True, timeout=connect_timeout)
            self.ping()
        except Exception as e:
            self._fail(e)

    # ── health ───────────────────────────────────────────────────────────
    @property
    def available(self) -> bool:
        if not self._ok and time.time() - self._last_probe >= self.probe_s:
            self.ping()
        return self._ok

    def ping(self) -> bool:
        self._last_probe = time.time()
        try:
            with self.pool.connection(timeout=5) as c:
                c.execute("select 1")
            was = self._ok
            self._ok, self.last_ok_at = True, time.time()
            if not was:
                self.flush_outbox()
            return True
        except Exception as e:
            self._fail(e)
            return False

    def _fail(self, e: Exception):
        if self._ok:
            self.log(f"[WARN] database unavailable: {type(e).__name__}: {str(e)[:200]}")
        self._ok = False
        self.last_error = f"{type(e).__name__}: {str(e)[:300]}"
        self._last_probe = time.time()

    def health(self) -> dict:
        return {"available": self._ok, "url": redact(self.url), "last_error": self.last_error,
                "last_ok_at": self.last_ok_at, "outbox": len(self.outbox), "outbox_dropped": self.dropped}

    # ── execution ────────────────────────────────────────────────────────
    @staticmethod
    def _retryable(e: Exception) -> bool:
        return type(e).__name__ in RETRYABLE or (psycopg is not None and isinstance(e, psycopg.OperationalError))

    def run(self, fn: Callable, attempts: int = 3, what: str = "db"):
        """fn(conn) with retries on connection errors; raises the last error."""
        delay = 0.4
        err: Exception | None = None
        for i in range(attempts):
            try:
                with self.pool.connection(timeout=8) as c:
                    out = fn(c)
                self._ok, self.last_ok_at = True, time.time()
                return out
            except Exception as e:
                err = e
                if not self._retryable(e):
                    raise
                self._fail(e)
                if i < attempts - 1:
                    time.sleep(delay)
                    delay = min(delay * 2.5, 5.0)
        raise err  # type: ignore[misc]

    @contextmanager
    def tx(self):
        """One transaction on one connection (commit on success, rollback on error)."""
        with self.pool.connection(timeout=8) as c:
            with c.transaction():
                yield c

    def execute(self, sql: str, params: tuple | list | None = None, fetch: str | None = None):
        def go(c):
            cur = c.execute(sql, params)
            if fetch == "one":
                return cur.fetchone()
            if fetch == "all":
                return cur.fetchall()
            return cur.rowcount
        return self.run(go)

    def executemany(self, sql: str, rows: list):
        if not rows:
            return 0

        def go(c):
            with c.cursor() as cur:
                cur.executemany(sql, rows)
            return len(rows)
        return self.run(go)

    # ── outbox (non-critical writes while the database is down) ──────────
    def write(self, sql: str, params=None, many: bool = False, what: str = "write") -> bool:
        """Best-effort write: executed now, or queued for replay. Returns True if executed now."""
        if not self._ok and not self.available:
            self._queue(sql, params, many)
            return False
        try:
            (self.executemany if many else self.execute)(sql, params)
            return True
        except Exception as e:
            if self._retryable(e):
                self._queue(sql, params, many)
                return False
            self.log(f"[ERROR] {what}: {type(e).__name__}: {str(e)[:300]}")
            raise

    def _queue(self, sql, params, many):
        with self._lock:
            if len(self.outbox) == self.outbox.maxlen:
                self.dropped += 1
            self.outbox.append((sql, params, many))

    def flush_outbox(self) -> int:
        n = 0
        with self._lock:
            while self.outbox:
                sql, params, many = self.outbox[0]
                try:
                    (self.executemany if many else self.execute)(sql, params)
                except Exception as e:
                    if self._retryable(e):
                        return n
                    self.log(f"[ERROR] outbox replay dropped a write: {type(e).__name__}: {str(e)[:200]}")
                self.outbox.popleft()
                n += 1
        if n:
            self.log(f"database back: replayed {n} queued write(s)")
        return n

    def close(self):
        try:
            self.pool.close(timeout=5)
        except Exception:
            pass
