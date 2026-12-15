"""
DataHub — the one place analysis code gets market data from.

Live/research service: `DataHub(live, history, chain, store, cal)`
  * history is fetched once at start (and after a sleep/reconnect gap) into the
    local store, then the current session is refreshed every cycle;
  * `frames(instrument, now)` returns CLOSED candles for every timeframe
    (1m 5m 15m 30m 1h 4h 1d), each a BarSet with source + status, plus a
    DataQuality per timeframe and the combined status;
  * `quote()` / `chain()` / `futures()` go to the live provider when there is
    one, else to the labelled fallbacks.
Replays and backtests use `ReplayHub` (engine/backtest) with the same
`frames()` contract, cutting the stored history at the simulated time.

Timeframe sources: 5m is the base intraday series (15m/30m/1h for the current
session are built from it); the provider's own 1h and 1d series give long
history (4H is built from 1h, anchored 09:15 / 13:15).
"""

from __future__ import annotations

import inspect
import queue
import threading
import time
from collections import deque

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from engine.clock import IST, Calendar
from engine.market_data import candles, quality
from engine.market_data.providers.base import Provider
from engine.storage import StoreBase
from engine.types import BarSet, ChainSnapshot, DataQuality, DataStatus, Quote, worst

HISTORY_DAYS = {"5m": 59, "1h": 700, "1d": 1500, "1m": 5}
# front-month futures candles joined onto the index candles for volume (engine/analytics/orderflow.py)
FUTURES_DAYS = {"5m": 30, "1m": 2}


@dataclass
class Frames:
    instrument: str
    t: datetime
    sets: dict[str, BarSet]
    quality: dict[str, DataQuality]
    status: DataStatus                    # worst status among the timeframes that decide entries (5m, 15m)
    notes: list[str] = field(default_factory=list)

    def df(self, tf: str) -> pd.DataFrame:
        bs = self.sets.get(tf)
        return bs.bars if bs is not None else candles.empty()

    def meta(self) -> dict:
        return {"t": self.t.isoformat(), "status": self.status.value, "notes": self.notes,
                "timeframes": {tf: {**bs.meta(), "quality": self.quality[tf].as_dict()} for tf, bs in self.sets.items()}}


def build_frames(instrument: str, t: datetime, base5: pd.DataFrame, h1: pd.DataFrame, d1: pd.DataFrame,
                 m1: pd.DataFrame | None, source: str, status_today: DataStatus,
                 cal: Calendar | None, received_at: datetime, check: bool = True,
                 h1_live: bool = False) -> Frames:
    """Closed candles of every timeframe as of `t` (no bar that is still forming)."""
    t = pd.Timestamp(t).tz_convert(IST) if pd.Timestamp(t).tzinfo else pd.Timestamp(t, tz=IST)
    today = t.date()
    b5 = candles.closed_only(base5[base5.index <= t], "5m", t)
    # 1h: rebuilt from 5m (NSE-aligned 09:15, 10:15 … 15:15) for every day the 5m series covers; the
    # provider's own 1h only for older days. Groww's 1h candles are clock-aligned (10:00, 11:00 …) and
    # its 09:00 bar is dropped by the session filter, so mixing them with Yahoo's 09:15 bars gave two
    # interleaved 1h series and a missing first hour — which corrupted 1h/4h structure (fixed 15 Dec).
    h1_hist = h1[(h1.index.minute == 15)] if len(h1) else h1
    h1_from5 = candles.resample(b5, "1h") if len(b5) else candles.empty()
    if len(h1_from5):
        days5 = set(b5.index.date)
        h1_hist = h1_hist[[d not in days5 for d in h1_hist.index.date]] if len(h1_hist) else h1_hist
    h1_all = pd.concat([h1_hist, h1_from5]).sort_index() if len(h1_from5) else h1_hist
    h1c = candles.closed_only(h1_all, "1h", t)
    h4 = candles.closed_only(candles.bars_4h(h1_all), "4h", t)
    d1 = candles.daily_with_intraday(d1, b5[b5.index.date < today] if len(b5) else b5)
    d_hist = d1[d1.index.date < today] if len(d1) else d1
    sets: dict[str, BarSet] = {}
    st_hist = DataStatus.HISTORICAL
    st_now = status_today

    def mk(tf, df):
        live_today = len(df) and df.index[-1].date() == today
        return BarSet(instrument, tf, df, source, st_now if live_today else st_hist, received_at,
                      exchange_ts=None)

    sets["5m"] = mk("5m", b5)
    sets["15m"] = mk("15m", candles.closed_only(candles.resample(b5, "15m"), "15m", t))
    sets["30m"] = mk("30m", candles.closed_only(candles.resample(b5, "30m"), "30m", t))
    sets["1h"] = mk("1h", h1c)
    sets["4h"] = mk("4h", h4)
    sets["1d"] = BarSet(instrument, "1d", d_hist, source, st_hist, received_at)
    if m1 is not None and len(m1):
        sets["1m"] = mk("1m", candles.closed_only(m1[m1.index <= t], "1m", t))
    q = {tf: (quality.check_bars(bs, t.to_pydatetime(), cal) if check else DataQuality(bs.status, [], t.to_pydatetime()))
         for tf, bs in sets.items()}
    decide_tfs = [tf for tf in ("5m", "15m") if tf in q]
    status = worst(*(q[tf].status for tf in decide_tfs))
    return Frames(instrument, t.to_pydatetime(), sets, q, status)


def merge_bars(old: pd.DataFrame | None, new: pd.DataFrame, keep_after: pd.Timestamp | None = None) -> pd.DataFrame:
    """Union of two candle frames, newest version of a bar wins, sorted, optionally trimmed."""
    if old is None or not len(old):
        out = new
    else:
        out = pd.concat([old, new])
        out = out[~out.index.duplicated(keep="last")].sort_index()
    if keep_after is not None and len(out):
        out = out[out.index >= keep_after]
    return out


class DataHub:
    def __init__(self, live: Provider | None, history: Provider, chain: Provider | None,
                 store: StoreBase, cal: Calendar, log=print, min_dte: int = 1):
        self.live, self.history, self.chain_p, self.store, self.cal, self.log = live, history, chain, store, cal, log
        self.min_dte = min_dte                    # 1 = never trade/analyse the contract that expires today
        self.mem: dict[tuple[str, str], pd.DataFrame] = {}    # in-memory candles (the hot path never reads the DB)
        self._expiries: dict[str, tuple[str, list[str]]] = {}  # instrument → (date fetched, expiries)
        self.last_history_sync: dict[str, datetime] = {}
        self.last_tick: dict[str, tuple[datetime, float]] = {}
        self.last_chain: dict[str, ChainSnapshot] = {}
        self.events: list[str] = []
        self.quote_extra: dict[str, set[float]] = {}           # strikes to quote besides ATM±2 (open positions)
        self.fut: dict[tuple[str, str], pd.DataFrame] = {}     # front-month futures candles (volume source)
        self.fut_note: dict[str, str] = {}
        # ── tick fast path (stream thread → engine loop / website) ──
        self.wake = threading.Event()                          # set when a tick crosses a watched level
        self.watch: dict[str, list[float]] = {}                # instrument → stop / target / trigger prices
        self.tick_log: dict[str, deque] = {}                   # instrument → (ts, price) of the last ~20 min
        self.tick_count: dict[str, int] = {}
        self.subs: list[queue.Queue] = []                      # SSE subscribers (control API /ticks)
        self._tick_lock = threading.Lock()

    # ── history ──────────────────────────────────────────────────────────
    def sync_history(self, instrument: str, now: datetime, full: bool = False):
        """
        Bring the in-memory candles up to date and persist what was fetched.
        full=True (start-up / after a sleep): warm from the store first, then fetch only the
        missing span from the provider; otherwise fetch the recent window only.
        """
        for tf, days in HISTORY_DAYS.items():
            if tf == "1m" and self.live is None:
                continue
            key = (instrument, tf)
            recent = 3 if tf in ("5m", "1m") else 10
            if full and key not in self.mem:
                warm = self.store.get_bars(instrument, tf, now - timedelta(days=days), now)
                if len(warm):
                    self.mem[key] = warm
            have = self.mem.get(key)
            span = days if full else recent
            if full and have is not None and len(have):
                span = min(days, max((pd.Timestamp(now) - have.index[-1]).days + 3, recent))
            bs = self.history.candles(instrument, tf, now - timedelta(days=span), now)
            if tf == "1h" and not bs.empty and (bs.bars.index.minute != 15).any():
                # clock-aligned provider 1h (Groww): store the NSE-aligned 1h rebuilt from 5m instead
                b5 = self.mem.get((instrument, "5m"))
                if b5 is not None and len(b5):
                    b5 = b5[b5.index >= bs.bars.index[0].normalize()]
                    bs.bars = candles.resample(b5[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in b5.columns]], "1h")
                else:
                    bs.bars = bs.bars[bs.bars.index.minute == 15]
            if bs.empty:
                self.log(f"[WARN] history {instrument} {tf}: {'; '.join(bs.notes) or 'empty'}")
                self.store.log("warn", "history_empty", f"{instrument} {tf}: {'; '.join(bs.notes)}", instrument)
                continue
            self.store.put_bars(instrument, tf, bs.bars, bs.source, bs.status.value)
            self.mem[key] = merge_bars(have, bs.bars, keep_after=pd.Timestamp(now) - timedelta(days=days + 2))
        self.sync_futures(instrument, now, full=full)
        self.last_history_sync[instrument] = now

    def sync_futures(self, instrument: str, now: datetime, full: bool = False):
        """Front-month futures candles (memory only; refetched after a restart) — the index's volume."""
        fn = getattr(self.live, "futures_candles", None) if self.live is not None else None
        if fn is None:
            return
        for tf, days in FUTURES_DAYS.items():
            key = (instrument, tf)
            have = self.fut.get(key)
            span = days if (full or have is None or not len(have)) else (2 if tf == "5m" else 1)
            try:
                bs = fn(instrument, tf, now - timedelta(days=span), now)
            except Exception as e:  # volume is evidence, never a reason to stop the cycle
                self.log(f"[WARN] futures candles {instrument} {tf}: {e}")
                continue
            if bs.empty:
                self.fut_note[instrument] = "; ".join(bs.notes) or "no futures candles"
                continue
            self.fut_note[instrument] = "; ".join(bs.notes)
            cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in bs.bars.columns]
            self.fut[key] = merge_bars(have, bs.bars[cols], keep_after=pd.Timestamp(now) - timedelta(days=days + 2))

    def _load(self, instrument: str, tf: str, days: int, now: datetime) -> pd.DataFrame:
        key = (instrument, tf)
        if key not in self.mem:
            self.mem[key] = self.store.get_bars(instrument, tf, now - timedelta(days=days), now)
        df = self.mem[key]
        if not len(df):
            return df
        df = df[df.index >= pd.Timestamp(now) - timedelta(days=days)]
        if "W" not in df.columns or df["W"].isna().all():
            df = df.assign(W=df["Volume"] if df["Volume"].sum() > 0 else 1.0)
        return df

    def frames(self, instrument: str, now: datetime, check: bool = True) -> Frames:
        from engine.analytics.orderflow import attach_futures
        b5 = self._load(instrument, "5m", HISTORY_DAYS["5m"], now)
        h1 = self._load(instrument, "1h", HISTORY_DAYS["1h"], now)
        d1 = self._load(instrument, "1d", HISTORY_DAYS["1d"], now)
        m1 = self._load(instrument, "1m", 3, now) if self.live is not None else None
        f5, f1 = self.fut.get((instrument, "5m")), self.fut.get((instrument, "1m"))
        if f5 is not None and len(f5):
            b5 = attach_futures(b5, f5, f1, minutes=5)
        if m1 is not None and len(m1) and f1 is not None and len(f1):
            m1 = attach_futures(m1, f1, None, minutes=1)
        today_status = DataStatus.LIVE if self.live is not None else DataStatus.DELAYED
        src = self.history.id
        f = build_frames(instrument, now, b5, h1, d1, m1, src, today_status, self.cal, now, check=check)
        if self.live is None:
            f.notes.append("research mode: no authorised live feed — decisions capped at WAIT")
        tick = self.last_tick.get(instrument)
        if self.live is not None and self.cal.phase(now) == "open":
            issue = quality.check_quote_age(tick[0] if tick else None, None, now, max_age_s=20)
            if issue:
                f.quality["5m"].issues.append(issue)
                f.status = DataStatus.UNAVAILABLE
        return f

    # ── live inputs ──────────────────────────────────────────────────────
    def on_tick(self, instrument: str, ts: datetime, price: float, volume: float = 0.0, oi=None):
        """Called from the stream thread for every tick: record it, wake the engine loop at once when the
        price crosses a watched level (open position's stop / target, armed trigger), and push it to the
        website's live stream — no 20-second cycle in between."""
        ts = ts.astimezone(IST)
        price = float(price)
        prev = self.last_tick.get(instrument)
        self.last_tick[instrument] = (ts, price)
        with self._tick_lock:
            dq = self.tick_log.get(instrument)
            if dq is None:
                dq = self.tick_log[instrument] = deque(maxlen=8000)
            dq.append((ts, price))
            self.tick_count[instrument] = self.tick_count.get(instrument, 0) + 1
        if prev is not None and prev[1] != price:
            p0 = float(prev[1])
            for lv in self.watch.get(instrument, ()):
                if lv is not None and (p0 - lv) * (price - lv) <= 0:
                    self.wake.set()
                    break
        self.broadcast({"i": instrument, "p": round(price, 2), "t": int(ts.timestamp() * 1000),
                        "rx": int(time.time() * 1000)})

    def broadcast(self, msg: dict):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=2000)
        self.subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        try:
            self.subs.remove(q)
        except ValueError:
            pass

    def tick_range(self, instrument: str, since: datetime) -> tuple[float, float] | None:
        """(high, low) of the ticks received after `since` — so a stop or target touched BETWEEN engine cycles
        is still seen, and nothing from before an entry is."""
        with self._tick_lock:
            dq = self.tick_log.get(instrument)
            xs = [p for t, p in dq if t > since] if dq else []
        return (max(xs), min(xs)) if xs else None

    def quote(self, instrument: str) -> Quote | None:
        if self.live is None:
            return None
        q = self.live.quote(instrument)
        if q.price is not None:
            self.last_tick[instrument] = (q.exchange_ts or q.received_at, q.price)
        return q

    def chain(self, underlying: str, now: datetime, max_age_s: float = 150) -> ChainSnapshot | None:
        old = self.last_chain.get(underlying)
        if old is not None and (now - old.received_at).total_seconds() < max_age_s:
            return old
        if self.chain_p is None:
            return None
        try:
            exp = self.expiry_for(underlying, now)
            kw = {}
            extra = self.quote_extra.get(underlying)
            if extra and "extra_strikes" in inspect.signature(self.chain_p.option_chain).parameters:
                kw["extra_strikes"] = sorted(extra)
            ch = self.chain_p.option_chain(underlying, exp, **kw) if exp else self.chain_p.option_chain(underlying, **kw)
        except Exception as e:
            self.log(f"[WARN] chain {underlying}: {e}")
            ch = None
        if ch is not None:
            self.last_chain[underlying] = ch
            return ch
        if old is not None:
            old.status = DataStatus.CACHED
        return old

    def expiries(self, underlying: str, now: datetime) -> list[str]:
        """The provider's expiry list, fetched once per day."""
        d = now.date().isoformat()
        hit = self._expiries.get(underlying)
        if hit and hit[0] == d:
            return hit[1]
        try:
            xs = sorted(self.chain_p.expiries(underlying)) if self.chain_p is not None else []
        except Exception as e:
            self.log(f"[WARN] expiries {underlying}: {e}")
            xs = []
        self._expiries[underlying] = (d, xs)
        return xs

    def expiry_for(self, underlying: str, now: datetime) -> str | None:
        """
        Nearest expiry at least `min_dte` calendar days away: on an expiry day the NEXT weekly
        contract is analysed and traded instead of the one expiring today (none of the strategies
        is tested on expiry-day option behaviour). None → the provider's default (nearest).
        """
        from engine.options.selection import choose_expiry
        xs = self.expiries(underlying, now)
        return choose_expiry(xs, now.date(), self.min_dte) if xs else None

    def futures(self, underlying: str) -> Quote | None:
        p = self.live or self.chain_p
        try:
            return p.futures(underlying) if p else None
        except Exception as e:
            self.log(f"[WARN] futures {underlying}: {e}")
            return None
