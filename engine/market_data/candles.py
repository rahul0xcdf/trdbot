"""
Candle normalisation and construction.

  normalise()      any provider frame → IST index, Capitalised OHLCV columns,
                   numeric, sorted, de-duplicated, regular session only
  resample()       1m/5m → 3m/5m/15m/30m/1h anchored at 09:15 every session
                   (an NSE 1h candle is 09:15–10:15 … 15:15–15:30)
  bars_4h()        NSE-aligned 4H: 09:15–13:15 and 13:15–15:30 (TradingView's split)
  daily_from()     intraday → daily, with the official daily bar overriding the
                   close when a provider's last intraday bar disagrees (seen on
                   Yahoo: 30 Nov 2026 last 5-min 25,972 vs official 26,150.55)
  TickBuilder      live ticks → 1-minute candles (a bar is emitted only when its
                   minute has passed — never a forming candle as a closed one)
  closed_only()    drop the bar still forming at time t

Nothing here fills gaps: a missing minute stays missing and the quality
monitor reports it.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from engine.clock import IST
from engine.types import TF_MINUTES

OPEN_MIN, CLOSE_MIN, SPLIT_4H = 9 * 60 + 15, 15 * 60 + 30, 13 * 60 + 15
_ALIASES = {"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume",
            "oi": "OI", "open_interest": "OI", "o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"}


def empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"],
                        index=pd.DatetimeIndex([], tz=IST))


def normalise(df: pd.DataFrame | None, session_only: bool = True) -> pd.DataFrame:
    if df is None or len(df) == 0:
        return empty()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    out = out.rename(columns={c: _ALIASES.get(str(c).lower(), c) for c in out.columns})
    keep = [c for c in ("Open", "High", "Low", "Close", "Volume", "OI") if c in out.columns]
    out = out[keep].apply(pd.to_numeric, errors="coerce").dropna(subset=["Open", "High", "Low", "Close"])
    if "Volume" not in out.columns:
        out["Volume"] = 0.0
    out["Volume"] = out["Volume"].fillna(0.0)
    idx = pd.DatetimeIndex(out.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    out.index = idx
    out = out[~out.index.duplicated(keep="last")].sort_index()
    if session_only and len(out):
        m = out.index.hour * 60 + out.index.minute
        daily = bool(((out.index.hour == 0) & (out.index.minute == 0)).all()) or \
            (len(out) > 1 and bool((out.index.to_series().diff().dropna() >= pd.Timedelta(hours=23)).all()))
        if not daily:
            out = out[(m >= OPEN_MIN) & (m < CLOSE_MIN)]
    return out


def _agg(df: pd.DataFrame) -> dict:
    a = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    if "OI" in df.columns:
        a["OI"] = "last"
    if "W" in df.columns:
        a["W"] = "sum"
    if "Delta" in df.columns:
        a["Delta"] = "sum"
    return a


def resample(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Session-anchored resample of intraday bars to `tf` (≤ 1h). Bars are labelled by their OPEN time."""
    if len(df) == 0:
        return df
    if tf == "4h":
        return bars_4h(df)
    if tf == "1d":
        return daily_from(df)
    minutes = TF_MINUTES[tf]
    idx = df.index
    mins = idx.hour * 60 + idx.minute
    bucket = ((mins - OPEN_MIN) // minutes) * minutes + OPEN_MIN
    day0 = idx.normalize()
    label = day0 + pd.to_timedelta(np.asarray(bucket), unit="m")
    out = df.groupby(label, sort=True).agg(_agg(df))
    out.index = pd.DatetimeIndex(out.index).tz_convert(IST) if out.index.tz is not None else pd.DatetimeIndex(out.index).tz_localize(IST)
    out.index.name = None
    return out.dropna(subset=["Close"])


def bars_4h(df: pd.DataFrame) -> pd.DataFrame:
    if len(df) == 0:
        return df
    m = df.index.hour * 60 + df.index.minute
    g = df.assign(_d=df.index.date, _h=(m >= SPLIT_4H).astype(int), _t=df.index)
    agg = _agg(df)
    out = g.groupby(["_d", "_h"], sort=True).agg(**{k: (k, v) for k, v in agg.items()}, t=("_t", "first"))
    out = out.reset_index(drop=True)
    # label each 4H bar by its nominal open (09:15 or 13:15)
    out["t"] = [pd.Timestamp(datetime(t.year, t.month, t.day, 9 if (t.hour * 60 + t.minute) < SPLIT_4H else 13, 15), tz=IST)
                for t in out["t"]]
    return out.set_index("t").rename_axis(None)[list(agg)]


def daily_from(df: pd.DataFrame, official: pd.DataFrame | None = None) -> pd.DataFrame:
    """Intraday → daily bars. `official` daily bars (provider's EOD) override O/H/L/C where present."""
    if len(df) == 0:
        return df
    g = df.groupby(df.index.date)
    out = g.agg(_agg(df))
    out.index = pd.DatetimeIndex([pd.Timestamp(datetime(d.year, d.month, d.day), tz=IST) for d in out.index])
    if official is not None and len(official):
        off = normalise(official, session_only=False)
        offd = {t.date(): r for t, r in off.iterrows()}
        for t in out.index:
            r = offd.get(t.date())
            if r is not None:
                out.loc[t, "Close"] = r["Close"]
                out.loc[t, "Open"] = r["Open"]
                out.loc[t, "High"] = max(out.loc[t, "High"], r["High"])
                out.loc[t, "Low"] = min(out.loc[t, "Low"], r["Low"])
    return out


def daily_with_intraday(d1: pd.DataFrame, b5: pd.DataFrame) -> pd.DataFrame:
    """Daily bars where every day the 5-min series covers takes its Open/High/Low from those candles and only
    the CLOSE from the provider's daily bar (the official close, e.g. NIFTY 14 Dec 25,931.50 vs the last 5-min
    close 25,885.85). Groww's daily candle fetched after midnight carried a different High/Low (NIFTY 14 Dec
    low 25,539 — the 5-min low was 25,798), which moved PDH/PDL and the plan's levels (fixed 15 Dec)."""
    if b5 is None or not len(b5):
        return d1
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in b5.columns]
    dd = daily_from(b5[cols])
    if not len(dd):
        return d1
    if d1 is not None and len(d1):
        off = {t.date(): r for t, r in d1.iterrows()}
        for t in dd.index:
            r = off.get(t.date())
            if r is not None and pd.notna(r.get("Close")):
                dd.loc[t, "Close"] = float(r["Close"])
        have = set(dd.index.date)
        keep = d1[[t.date() not in have for t in d1.index]]
        dd = pd.concat([keep, dd]).sort_index()
    return dd


def bar_close_time(t: pd.Timestamp, tf: str) -> pd.Timestamp:
    """When a bar that OPENED at t closes (the last 1h / 4h bar of a session ends at 15:30)."""
    if tf == "1d":
        return pd.Timestamp(datetime(t.year, t.month, t.day, 15, 30), tz=IST)
    if tf == "4h":
        return t + (pd.Timedelta(hours=4) if t.hour == 9 else pd.Timedelta(minutes=135))
    end = t + pd.Timedelta(minutes=TF_MINUTES[tf])
    cap = pd.Timestamp(datetime(t.year, t.month, t.day, 15, 30), tz=IST)
    return min(end, cap)


def close_times(index: pd.DatetimeIndex, tf: str) -> np.ndarray:
    """Vectorised bar_close_time for a whole index (int64 ns)."""
    if not len(index):
        return np.array([], dtype="int64")
    index = pd.DatetimeIndex(index).as_unit("ns")   # pandas 3 may store µs: never mix units
    day_close = (index.normalize() + pd.Timedelta(hours=15, minutes=30)).as_unit("ns").asi8
    if tf == "1d":
        return day_close
    if tf == "4h":
        step = np.where(index.hour == 9, 4 * 60, 135) * 60_000_000_000
        return index.asi8 + step
    end = index.asi8 + TF_MINUTES[tf] * 60_000_000_000
    return np.minimum(end, day_close)


def closed_only(df: pd.DataFrame, tf: str, t: datetime) -> pd.DataFrame:
    """Bars whose close time is ≤ t. The bar still forming at t is removed (no look-ahead)."""
    if len(df) == 0:
        return df
    t = pd.Timestamp(t)
    t = (t.tz_convert(IST) if t.tzinfo else t.tz_localize(IST)).as_unit("ns")
    return df[close_times(df.index, tf) <= t.value]


class TickBuilder:
    """Live ticks → closed 1-minute candles. Out-of-order ticks for an already-emitted minute are dropped and counted."""

    def __init__(self):
        self.cur: dict | None = None
        self.out_of_order = 0
        self.duplicates = 0
        self._last_key: tuple | None = None

    def add(self, ts: datetime, price: float, volume: float = 0.0, oi: float | None = None) -> list[dict]:
        ts = ts.astimezone(IST)
        key = (ts, price, volume)
        if key == self._last_key:
            self.duplicates += 1
            return []
        self._last_key = key
        minute = ts.replace(second=0, microsecond=0)
        emitted: list[dict] = []
        if self.cur is not None and minute < self.cur["t"]:
            self.out_of_order += 1
            return []
        if self.cur is not None and minute > self.cur["t"]:
            emitted.append(self.cur)
            self.cur = None
        if self.cur is None:
            self.cur = {"t": minute, "Open": price, "High": price, "Low": price, "Close": price,
                        "Volume": volume, "OI": oi}
        else:
            c = self.cur
            c["High"], c["Low"], c["Close"] = max(c["High"], price), min(c["Low"], price), price
            c["Volume"] += volume
            if oi is not None:
                c["OI"] = oi
        return emitted

    def flush_if_due(self, now: datetime) -> list[dict]:
        """Emit the current minute once the clock has moved past it (quiet markets send no next tick)."""
        if self.cur is not None and now.astimezone(IST) >= self.cur["t"] + timedelta(minutes=1, seconds=2):
            c, self.cur = self.cur, None
            return [c]
        return []


def frame_from_rows(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return empty()
    df = pd.DataFrame(rows).set_index("t")
    return normalise(df)


def higher(d1: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Weekly ('1w', Monday-labelled) or monthly ('1mo') candles from COMPLETED daily bars."""
    if d1 is None or not len(d1):
        return empty()
    rule = {"1w": "W-FRI", "1mo": "ME"}[tf]
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in d1.columns:
        agg["Volume"] = "sum"
    out = d1.resample(rule, label="left", closed="right").agg(agg).dropna(subset=["Open"])
    if tf == "1w":
        out.index = out.index + pd.Timedelta(days=3)          # Friday-left label → the week's Monday
    else:
        out.index = out.index + pd.Timedelta(days=1)          # month-end label → the 1st of the month
    return out
