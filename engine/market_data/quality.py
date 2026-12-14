"""
Data-quality monitor. Runs on every BarSet / quote / chain before analysis.

Checks (each yields a QualityIssue with severity info | warn | block):
  stale            newest bar/tick older than the allowed age for its timeframe
                   while the market is open (block for LIVE decisions)
  gap              missing candles inside a session (expected grid vs actual)
  duplicate        repeated timestamps (kept last, reported)
  out_of_order     timestamps not increasing
  ohlc             High < max(Open, Close), Low > min(Open, Close), High < Low, ≤ 0 prices
  jump             a bar whose open/close moves more than N × median true range
                   from the previous close inside a session (bad tick / feed glitch)
  missing_strikes  option chain without the ATM ± n strikes, or legs without quotes
  disconnected     stream reports no data within its heartbeat window
  holiday          weekday with no session (calendar), reported as info
  short_history    not enough bars to compute structure for a timeframe

The monitor never repairs data. A blocking issue downgrades the status to
UNAVAILABLE for decisions (the bars may still be drawn, labelled).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from engine.clock import IST, Calendar
from engine.market_data.candles import bar_close_time
from engine.types import TF_MINUTES, BarSet, ChainSnapshot, DataQuality, DataStatus, QualityIssue

# Max age of the newest CLOSED bar while the market is open, in minutes, per timeframe.
# A 5-min bar that closed 09:40 is due at 09:45 + a 2-minute allowance.
STALE_GRACE_MIN = 2.0
JUMP_X_MEDIAN_TR = 8.0
MIN_BARS = {"1m": 30, "3m": 20, "5m": 30, "15m": 30, "30m": 20, "1h": 40, "4h": 40, "1d": 60}


def expected_grid(d, tf: str, upto: datetime | None = None) -> pd.DatetimeIndex:
    """Bar OPEN times NSE should produce on session day `d` for `tf` (< 1d), up to `upto`."""
    start = pd.Timestamp(datetime(d.year, d.month, d.day, 9, 15), tz=IST)
    end = pd.Timestamp(datetime(d.year, d.month, d.day, 15, 30), tz=IST)
    if tf == "4h":
        grid = pd.DatetimeIndex([start, start + pd.Timedelta(hours=4)])
    else:
        grid = pd.date_range(start, end - pd.Timedelta(minutes=1), freq=f"{TF_MINUTES[tf]}min", tz=IST)
    if upto is not None:
        grid = grid[grid + pd.Timedelta(minutes=TF_MINUTES.get(tf, 1) if tf != "4h" else 0) <= pd.Timestamp(upto)]
    return grid


def latest_due_close(tf: str, now: datetime, cal: Calendar) -> pd.Timestamp | None:
    """Close time of the newest `tf` bar that should exist by `now` (allowing STALE_GRACE_MIN for delivery).

    Counted in SESSION time: before today's first bar of this size has closed (09:17 for 1h at 10:15,
    13:17 for 4h) the newest due bar is the previous session's last one, so a morning 1h / 4h frame
    ending yesterday at 15:30 is current, not stale (13 Dec live replay: every entry was blocked until 13:15)."""
    nowt = pd.Timestamp(now).tz_convert(IST)
    grace = pd.Timedelta(minutes=STALE_GRACE_MIN)
    today = nowt.date()
    if cal.is_trading_day(today):
        due = [c for c in (bar_close_time(t, tf) for t in expected_grid(today, tf)) if c + grace <= nowt]
        if due:
            return due[-1]
    prev = cal.previous_trading_day(today)
    grid = expected_grid(prev, tf)
    return bar_close_time(grid[-1], tf) if len(grid) else None


def check_bars(bs: BarSet, now: datetime, cal: Calendar | None = None, raw: pd.DataFrame | None = None) -> DataQuality:
    issues: list[QualityIssue] = []
    df = bs.bars
    status = bs.status
    if bs.empty:
        return DataQuality(DataStatus.UNAVAILABLE, [QualityIssue("short_history", "block", f"no {bs.timeframe} bars")], now)

    # duplicates / ordering are checked on the raw provider frame when given (normalise() already fixed them)
    src = raw if raw is not None else df
    idx = pd.DatetimeIndex(src.index)
    if idx.has_duplicates:
        issues.append(QualityIssue("duplicate", "warn", f"{int(idx.duplicated().sum())} duplicate timestamps (kept the last)"))
    if not idx.is_monotonic_increasing:
        issues.append(QualityIssue("out_of_order", "warn", "timestamps arrived out of order (re-sorted)"))

    o, h, l, c = (df[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))
    bad = (h + 1e-9 < np.maximum(o, c)) | (l - 1e-9 > np.minimum(o, c)) | (h < l) | (np.minimum.reduce([o, h, l, c]) <= 0)
    if bad.any():
        issues.append(QualityIssue("ohlc", "block" if bad[-5:].any() else "warn",
                                   f"{int(bad.sum())} bars with impossible OHLC (e.g. {df.index[bad][0]:%d %b %H:%M})"))

    if len(df) > 20 and bs.timeframe != "1d":
        tr = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
        med = float(np.median(tr[tr > 0])) if (tr > 0).any() else 0.0
        same_day = np.array([a.date() == b.date() for a, b in zip(df.index[1:], df.index[:-1])])
        if med > 0:
            jumps = (np.abs(o[1:] - c[:-1]) > JUMP_X_MEDIAN_TR * med) & same_day
            if jumps.any():
                when = df.index[1:][jumps]
                issues.append(QualityIssue("jump", "block" if jumps[-3:].any() else "warn",
                                           f"{int(jumps.sum())} abnormal jumps (> {JUMP_X_MEDIAN_TR:g}× median range), "
                                           f"latest {when[-1]:%d %b %H:%M}"))

    if bs.timeframe not in ("1d",):
        last_day = df.index[-1].date()
        today = now.astimezone(IST).date()
        upto = now if last_day == today else None
        grid = expected_grid(last_day, bs.timeframe, upto)
        have = set(df.index[df.index.date == last_day])
        missing = [t for t in grid if t not in have]
        if missing:
            sev = "warn" if len(missing) <= 2 else "block" if last_day == today else "warn"
            issues.append(QualityIssue("gap", sev, f"{len(missing)} missing {bs.timeframe} candles on {last_day:%d %b} "
                                                   f"(first {missing[0]:%H:%M})"))

    if len(df) < MIN_BARS.get(bs.timeframe, 20):
        issues.append(QualityIssue("short_history", "warn", f"only {len(df)} {bs.timeframe} bars"))

    phase = cal.phase(now) if cal else None
    if phase == "open" and bs.timeframe in TF_MINUTES and bs.timeframe != "1d":
        last_close = bar_close_time(df.index[-1], bs.timeframe)
        expected = latest_due_close(bs.timeframe, now, cal)
        if expected is not None and last_close < expected:
            age = (pd.Timestamp(now) - last_close).total_seconds() / 60
            issues.append(QualityIssue("stale", "block", f"newest closed {bs.timeframe} bar ended {age:.0f} min ago"))
    if cal and cal.is_holiday(now.astimezone(IST).date()):
        issues.append(QualityIssue("holiday", "info", f"exchange holiday: {cal.is_holiday(now.astimezone(IST).date())}"))

    q = DataQuality(status, issues, now)
    if q.blocking:
        q.status = DataStatus.UNAVAILABLE if status is DataStatus.LIVE else status
    return q


def check_quote_age(received: datetime | None, exchange_ts: datetime | None, now: datetime,
                    max_age_s: float = 15.0) -> QualityIssue | None:
    t = exchange_ts or received
    if t is None:
        return QualityIssue("stale", "block", "no timestamp on quote")
    age = (now - t).total_seconds()
    if age > max_age_s:
        return QualityIssue("stale", "block", f"last tick {age:.0f}s old (limit {max_age_s:.0f}s)")
    return None


def check_chain(ch: ChainSnapshot | None, spot: float | None, step: float, now: datetime,
                need_each_side: int = 3, max_age_s: float = 180.0) -> DataQuality:
    if ch is None or not ch.legs:
        return DataQuality(DataStatus.UNAVAILABLE, [QualityIssue("missing_strikes", "block", "no option chain")], now)
    issues: list[QualityIssue] = []
    ref = spot or ch.spot
    if ref:
        atm = round(ref / step) * step
        want = [atm + i * step for i in range(-need_each_side, need_each_side + 1)]
        have = set(ch.strikes())
        miss = [k for k in want if k not in have]
        if miss:
            issues.append(QualityIssue("missing_strikes", "block" if atm in miss else "warn",
                                       f"chain missing strikes {', '.join(f'{k:,.0f}' for k in miss[:6])}"))
        for k in (atm,):
            for kind in ("CE", "PE"):
                lg = ch.leg(k, kind)
                if lg is not None and (lg.bid is None or lg.ask is None or not lg.bid or not lg.ask):
                    issues.append(QualityIssue("missing_strikes", "warn", f"{k:,.0f} {kind} has no bid/ask quote"))
    age = (now - (ch.exchange_ts or ch.received_at)).total_seconds()
    if age > max_age_s:
        issues.append(QualityIssue("stale", "block", f"option chain {age / 60:.1f} min old"))
    q = DataQuality(ch.status, issues, now)
    if q.blocking:
        q.status = DataStatus.UNAVAILABLE if ch.status is DataStatus.LIVE else ch.status
    return q


def heartbeat(last_msg_at: datetime | None, now: datetime, window_s: float = 20.0) -> QualityIssue | None:
    if last_msg_at is None or (now - last_msg_at) > timedelta(seconds=window_s):
        return QualityIssue("disconnected", "block", "stream silent" if last_msg_at else "stream not connected")
    return None
