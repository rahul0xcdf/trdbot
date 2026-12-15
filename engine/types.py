"""
Core data types. Every piece of market data carries where it came from, how
fresh it is and whether it may be used for a live decision.

  DataStatus.LIVE        exchange-sourced real-time feed (broker WebSocket / quote API)
  DataStatus.DELAYED     real data, but not real-time or not an authorised feed
                         (Yahoo intraday, scraped NSE pages)
  DataStatus.HISTORICAL  completed sessions only (backtests, structure context)
  DataStatus.CACHED      last good value served from local storage after a fetch failed
  DataStatus.UNAVAILABLE nothing usable

Only LIVE data may produce a BUY decision (engine/decision.py enforces it).
Candles are pandas DataFrames with an IST DatetimeIndex (bar OPEN time) and
columns Open, High, Low, Close, Volume (+ OI for derivatives). Metadata lives
in `BarSet`, never inferred from the frame.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum

import pandas as pd


class DataStatus(str, Enum):
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    HISTORICAL = "HISTORICAL"
    CACHED = "CACHED"
    UNAVAILABLE = "UNAVAILABLE"

    @property
    def tradable(self) -> bool:
        return self is DataStatus.LIVE


# Worst-first ordering, used to combine statuses ("a decision is only as good as its worst input").
_RANK = {DataStatus.UNAVAILABLE: 0, DataStatus.CACHED: 1, DataStatus.HISTORICAL: 2,
         DataStatus.DELAYED: 3, DataStatus.LIVE: 4}


def worst(*s: DataStatus) -> DataStatus:
    xs = [x for x in s if x is not None]
    return min(xs, key=lambda x: _RANK[x]) if xs else DataStatus.UNAVAILABLE


TIMEFRAMES = ("1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d")
TF_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 375}

COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


@dataclass
class BarSet:
    instrument: str
    timeframe: str
    bars: pd.DataFrame
    source: str                      # provider id: groww | kite | yahoo | nse_public | store
    status: DataStatus
    received_at: datetime            # when this process got the data (IST)
    exchange_ts: datetime | None = None   # timestamp of the newest bar/tick per the exchange, if known
    notes: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.bars is None or len(self.bars) == 0

    def last_bar_time(self) -> datetime | None:
        return None if self.empty else self.bars.index[-1].to_pydatetime()

    def meta(self) -> dict:
        return {"instrument": self.instrument, "timeframe": self.timeframe, "source": self.source,
                "status": self.status.value, "received_at": self.received_at.isoformat(),
                "exchange_ts": self.exchange_ts.isoformat() if self.exchange_ts else None,
                "bars": 0 if self.empty else len(self.bars),
                "last_bar": self.last_bar_time().isoformat() if not self.empty else None,
                "notes": self.notes}


@dataclass
class Quote:
    instrument: str                  # engine key, or an option/future trading symbol
    price: float | None
    source: str
    status: DataStatus
    received_at: datetime
    exchange_ts: datetime | None = None
    bid: float | None = None
    ask: float | None = None
    volume: float | None = None
    oi: float | None = None
    prev_close: float | None = None
    expiry: str | None = None          # ISO date, for futures (carry is measured over the future's own life)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        for k in ("received_at", "exchange_ts"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


@dataclass
class OptionLeg:
    strike: float
    kind: str                        # CE | PE
    symbol: str | None = None
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: float | None = None
    oi: float | None = None
    chg_oi: float | None = None
    iv: float | None = None          # % as published by the source (None if not published)
    greeks: dict | None = None       # as published by the source; engine/options recomputes its own
    bid_qty: float | None = None
    ask_qty: float | None = None


@dataclass
class ChainSnapshot:
    underlying: str
    expiry: str                      # YYYY-MM-DD
    spot: float | None
    legs: list[OptionLeg]
    source: str
    status: DataStatus
    received_at: datetime
    exchange_ts: datetime | None = None
    futures_price: float | None = None
    lot: int | None = None           # the exchange's lot for this expiry (broker instrument master); None = config

    def strikes(self) -> list[float]:
        return sorted({x.strike for x in self.legs})

    def leg(self, strike: float, kind: str) -> OptionLeg | None:
        for x in self.legs:
            if x.kind == kind and abs(x.strike - strike) < 1e-6:
                return x
        return None


@dataclass
class QualityIssue:
    code: str          # stale | gap | duplicate | out_of_order | jump | ohlc | missing_strikes | disconnected | holiday | short_history
    severity: str      # info | warn | block
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class DataQuality:
    status: DataStatus
    issues: list[QualityIssue] = field(default_factory=list)
    checked_at: datetime | None = None

    @property
    def blocking(self) -> bool:
        return any(i.severity == "block" for i in self.issues)

    def as_dict(self) -> dict:
        return {"status": self.status.value, "blocking": self.blocking,
                "issues": [i.as_dict() for i in self.issues],
                "checked_at": self.checked_at.isoformat() if self.checked_at else None}
