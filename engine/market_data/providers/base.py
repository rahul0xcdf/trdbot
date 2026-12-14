"""
Provider interface. A provider turns one data vendor's API into engine types.
The engine depends only on this interface, so the vendor can change without
touching analysis code.

Every method returns data with its source and DataStatus. A provider must
never fabricate: if it cannot get something it returns None / an empty BarSet
with status UNAVAILABLE and a note saying why.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from engine.clock import now as ist_now
from engine.market_data import candles
from engine.types import BarSet, ChainSnapshot, DataStatus, Quote


@dataclass
class Capabilities:
    live_quotes: bool = False        # authorised real-time quotes (LIVE)
    stream: bool = False             # push feed (WebSocket)
    intraday_history: bool = False
    history_days_5m: int = 0         # how far back 5-min candles go
    option_chain: bool = False
    greeks: bool = False
    futures_oi: bool = False
    instruments: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class ProviderError(RuntimeError):
    pass


class RateLimiter:
    """Token bucket: at most `per_second` calls/s and `per_minute` calls/min (blocking)."""

    def __init__(self, per_second: float, per_minute: float):
        self.per_second, self.per_minute = per_second, per_minute
        self.calls: list[float] = []

    def wait(self):
        while True:
            t = time.monotonic()
            self.calls = [c for c in self.calls if t - c < 60]
            last_s = [c for c in self.calls if t - c < 1]
            if len(last_s) < self.per_second and len(self.calls) < self.per_minute:
                self.calls.append(t)
                return
            time.sleep(0.05)


def retry(fn: Callable, attempts: int = 3, base_delay: float = 0.6, what: str = "call",
          fatal: Callable[[Exception], bool] | None = None):
    """Retry with exponential backoff; re-raises the last error. `fatal(e)` → stop at once (e.g. 401 / 403:
    asking again cannot succeed)."""
    err: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # vendor SDKs raise anything
            err = e
            if fatal is not None and fatal(e):
                break
            if i < attempts - 1:
                time.sleep(base_delay * (2 ** i))
    tries = i + 1
    raise ProviderError(f"{what} failed" + (f" after {tries} attempts" if tries > 1 else "") + f": {err}") from err


class Provider:
    id = "base"
    caps = Capabilities()
    auth_error: str | None = None      # live providers: why the login / token currently fails

    def probe(self):
        """Raise ProviderError if this provider logs in but cannot serve market data. Default: nothing to check."""
        return None

    # ── history ──────────────────────────────────────────────────────────
    def candles(self, instrument: str, timeframe: str, start: datetime, end: datetime) -> BarSet:
        raise NotImplementedError

    def daily(self, instrument: str, days: int = 400) -> BarSet:
        raise NotImplementedError

    # ── live ─────────────────────────────────────────────────────────────
    def quote(self, instrument: str) -> Quote:
        raise NotImplementedError

    def option_chain(self, underlying: str, expiry: str | None = None) -> ChainSnapshot | None:
        return None

    def futures(self, underlying: str) -> Quote | None:
        return None

    def expiries(self, underlying: str) -> list[str]:
        return []

    def start_stream(self, instruments: list[str], on_tick: Callable[[str, datetime, float, float, float | None], None]) -> bool:
        """Start a push feed; on_tick(instrument, exchange_ts, price, volume, oi). Returns False if unsupported."""
        return False

    def stop_stream(self):
        pass

    def stream_alive(self) -> bool | None:
        """True / False for a running / dead push feed; None when this provider has no stream."""
        return None

    def health(self) -> dict:
        return {"id": self.id, "caps": self.caps.as_dict()}

    def health_check(self, instruments: list[str]) -> dict:
        """Probe what this provider can deliver right now (quote, history, chain) — used by `trdbot doctor`
        and the website's provider health check. Never raises."""
        import time as _t
        from engine.clock import now as _now
        out: dict = {"provider": self.id, "checked_at": _now().isoformat(), "caps": self.caps.as_dict(), "items": {}}
        for k in instruments:
            r: dict = {}
            t0 = _t.time()
            try:
                q = self.quote(k)
                r["quote"] = {"ok": q.price is not None, "status": q.status.value, "price": q.price,
                              "latency_ms": round((_t.time() - t0) * 1000)}
            except Exception as e:
                r["quote"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            try:
                end = _now()
                bs = self.candles(k, "5m", end - __import__("datetime").timedelta(days=3), end)
                r["candles_5m"] = {"ok": not bs.empty, "status": bs.status.value, "bars": 0 if bs.empty else len(bs.bars),
                                   "notes": bs.notes}
            except Exception as e:
                r["candles_5m"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if self.caps.option_chain:
                try:
                    ch = self.option_chain(k)
                    r["chain"] = {"ok": bool(ch and ch.legs), "status": ch.status.value if ch else "UNAVAILABLE",
                                  "legs": len(ch.legs) if ch else 0, "expiry": ch.expiry if ch else None,
                                  "two_sided": sum(1 for lg in ch.legs if lg.bid and lg.ask) if ch else 0}
                except Exception as e:
                    r["chain"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            out["items"][k] = r
        out["ok"] = all(v.get("quote", {}).get("ok") or v.get("candles_5m", {}).get("ok") for v in out["items"].values())
        return out

    # ── helpers ──────────────────────────────────────────────────────────
    def unavailable(self, instrument: str, tf: str, why: str) -> BarSet:
        return BarSet(instrument, tf, candles.empty(), self.id, DataStatus.UNAVAILABLE, ist_now(), notes=[why])
