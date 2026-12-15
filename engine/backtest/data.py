"""
Historical data for replays and backtests.

`load(instrument, provider, store)` fills the local store with everything the
provider can give (Yahoo: ≈59 days of 5-min, ≈2 years of 1-hour, 5 years of
daily; Groww/Kite: years of 5-min) and returns in-memory frames.
`ReplayHub.frames(t)` then serves exactly what was knowable at t — closed
candles only — through the same `build_frames` the live service uses, so a
replay and the live engine see identical inputs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from engine.clock import IST, Calendar, now as ist_now
from engine.market_data import candles
from engine.market_data.hub import Frames, build_frames
from engine.storage import BarCache, StoreBase
from engine.types import DataStatus

DAYS = {"5m": 59, "1h": 720, "1d": 1800}


@dataclass
class History:
    instrument: str
    b5: pd.DataFrame
    h1: pd.DataFrame
    d1: pd.DataFrame
    source: str

    def sessions(self) -> list:
        return sorted(set(self.b5.index.date))


def _with_weights(df: pd.DataFrame) -> pd.DataFrame:
    """W = the labelled proxy weight stored with the candles; real volume when present; else equal weights."""
    if not len(df):
        return df
    df = df.copy()
    if "W" not in df.columns or df["W"].isna().all():
        df["W"] = df["Volume"] if df["Volume"].sum() > 0 else 1.0
    return df


def load(instrument: str, provider=None, store: StoreBase | None = None, refresh: bool = True,
         end: datetime | None = None) -> History:
    """History for research. Default store: the local candle cache (data/engine/cache.db)."""
    store = store or BarCache()
    end = end or ist_now()
    src = "store"
    if refresh:
        if provider is None:
            from engine.market_data.providers.yahoo import YahooProvider
            provider = YahooProvider()
        for tf, days in DAYS.items():
            bs = provider.candles(instrument, tf, end - timedelta(days=days), end)
            if not bs.empty:
                store.put_bars(instrument, tf, bs.bars, bs.source, bs.status.value)
        src = provider.id
    start = end - timedelta(days=max(DAYS.values()) + 5)
    b5 = _with_weights(store.get_bars(instrument, "5m", start, end))
    h1 = store.get_bars(instrument, "1h", start, end)
    d1 = store.get_bars(instrument, "1d", start, end)
    return History(instrument, b5, h1, d1, src)


class ReplayHub:
    """
    frames(t) = what the live engine would have seen at t (closed candles only).

    Every timeframe is resampled ONCE from the full history and then cut at t
    with closed_only(): the bucket that contains t is still forming and is
    dropped, every earlier bucket is complete — identical to resampling only the
    data known at t, without the per-bar cost.
    """

    def __init__(self, hist: History, cal: Calendar | None = None, status_today: DataStatus = DataStatus.HISTORICAL):
        self.h = hist
        self.cal = cal
        self.status_today = status_today
        b5 = hist.b5
        h1 = hist.h1
        h1_from5 = candles.resample(b5, "1h") if len(b5) else candles.empty()
        d5 = set(b5.index.date) if len(b5) else set()
        h1 = h1[h1.index.minute == 15] if len(h1) else h1     # NSE-aligned only (Groww 1h is clock-aligned)
        h1_old = h1[[d not in d5 for d in h1.index.date]] if len(h1) else h1
        h1_all = pd.concat([h1_old, h1_from5]).sort_index() if len(h1_from5) else h1
        if "W" in h1_all.columns:
            h1_all = h1_all.drop(columns=["W"])
        self.series = {"5m": b5, "15m": candles.resample(b5, "15m"), "30m": candles.resample(b5, "30m"),
                       "1h": h1_all, "4h": candles.bars_4h(h1_all), "1d": candles.daily_with_intraday(hist.d1, b5)}

    def frames(self, t: datetime, check: bool = False) -> Frames:
        from engine.market_data import quality
        from engine.market_data.hub import Frames as F
        from engine.types import BarSet, DataQuality
        t = pd.Timestamp(t)
        t = t.tz_localize(IST) if t.tzinfo is None else t.tz_convert(IST)
        today = t.date()
        lo = t - pd.Timedelta(days=60)
        sets = {}
        for tf, df in self.series.items():
            if tf == "1d":
                cut = df[df.index.date < today]
            else:
                cut = candles.closed_only(df[df.index <= t], tf, t)
                if tf in ("5m", "15m", "30m"):
                    cut = cut[cut.index >= lo]
            live_today = len(cut) and tf != "1d" and cut.index[-1].date() == today
            sets[tf] = BarSet(self.h.instrument, tf, cut, self.h.source,
                              self.status_today if live_today else DataStatus.HISTORICAL, t.to_pydatetime())
        q = {tf: (quality.check_bars(bs, t.to_pydatetime(), self.cal) if check else DataQuality(bs.status, [], t.to_pydatetime()))
             for tf, bs in sets.items()}
        from engine.types import worst
        return F(self.h.instrument, t.to_pydatetime(), sets, q, worst(q["5m"].status, q["15m"].status))
