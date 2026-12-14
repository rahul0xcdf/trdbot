"""
Yahoo Finance (yfinance) — HISTORICAL / DELAYED only.

Yahoo is not an authorised NSE/BSE real-time feed: intraday index bars run
behind the exchange and have been seen frozen for the last ~15 minutes of a
session. The engine therefore uses Yahoo for history and structure context,
and labels anything from the current session DELAYED (never LIVE). It has no
option chain, no futures OI and no index volume (NIFTY bars carry the
NIFTYBEES ETF's volume as a separate weight column "W", labelled as a proxy).

History depth (Yahoo limits): 1m ≈ 7 days per request (≤ 30 days back),
5m/15m/30m ≈ 60 days, 1h ≈ 730 days, 1d many years.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from engine import instruments as ins
from engine.clock import IST, now as ist_now
from engine.market_data import candles
from engine.market_data.providers.base import Capabilities, Provider, ProviderError, RateLimiter, retry
from engine.types import BarSet, DataStatus, Quote

_INTERVAL = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "60m", "1d": "1d"}
_MAX_DAYS = {"1m": 7, "5m": 59, "15m": 59, "30m": 59, "1h": 720, "1d": 3650}


class YahooProvider(Provider):
    id = "yahoo"
    caps = Capabilities(live_quotes=False, stream=False, intraday_history=True, history_days_5m=59,
                        option_chain=False, greeks=False, futures_oi=False,
                        instruments=("NIFTY", "SENSEX", "INDIAVIX"),
                        notes=["delayed, unofficial; history + structure context only",
                               "index volume = tracking-ETF proxy (NIFTYBEES) where available"])

    def __init__(self):
        self.rl = RateLimiter(2, 60)

    def _yf(self):
        import yfinance as yf  # imported lazily: tests run without network
        return yf

    def _download(self, symbol: str, interval: str, start: datetime, end: datetime) -> pd.DataFrame | None:
        yf = self._yf()

        def call():
            self.rl.wait()
            df = yf.Ticker(symbol).history(start=start, end=end, interval=interval, auto_adjust=False)
            return df

        return retry(call, attempts=3, what=f"yahoo {symbol} {interval}")

    def candles(self, instrument: str, timeframe: str, start: datetime, end: datetime) -> BarSet:
        inst = ins.get(instrument)
        if not inst.yahoo:
            return self.unavailable(instrument, timeframe, "no Yahoo symbol")
        base_tf = timeframe if timeframe in _INTERVAL else ("5m" if timeframe in ("3m",) else "1h" if timeframe == "4h" else "5m")
        if timeframe == "3m":
            base_tf = "1m"
        lim = _MAX_DAYS[base_tf]
        start = max(start, ist_now() - timedelta(days=lim))
        try:
            raw = self._download(inst.yahoo, _INTERVAL[base_tf], start, end + timedelta(days=1))
        except ProviderError as e:
            return self.unavailable(instrument, timeframe, str(e))
        df = candles.normalise(raw)
        notes = []
        if inst.yahoo_volume_proxy and base_tf != "1d" and len(df):
            try:
                praw = self._download(inst.yahoo_volume_proxy, _INTERVAL[base_tf], start, end + timedelta(days=1))
                p = candles.normalise(praw)
                w = p["Volume"].reindex(df.index).fillna(0.0)
                if w.sum() > 0:
                    floor = max(float(w[w > 0].median()) * 0.05, 1.0)
                    df["W"] = w.clip(lower=floor)
                    notes.append(f"volume weights = {inst.yahoo_volume_proxy} (ETF proxy)")
            except ProviderError as e:
                notes.append(f"no proxy volume: {e}")
        if timeframe != base_tf and len(df):
            df = candles.resample(df, timeframe)
        df = df[(df.index >= pd.Timestamp(start).tz_convert(IST) if pd.Timestamp(start).tzinfo else df.index >= pd.Timestamp(start, tz=IST))]
        now = ist_now()
        status = DataStatus.HISTORICAL
        if len(df) and df.index[-1].date() == now.date():
            status = DataStatus.DELAYED
            notes.append("current session from Yahoo = delayed, not a trading feed")
        return BarSet(instrument, timeframe, df, self.id, status, now,
                      exchange_ts=None, notes=notes)

    def daily(self, instrument: str, days: int = 400) -> BarSet:
        end = ist_now()
        return self.candles(instrument, "1d", end - timedelta(days=days), end)

    def quote(self, instrument: str) -> Quote:
        inst = ins.get(instrument)
        now = ist_now()
        try:
            df = self._download(inst.yahoo, "1m", now - timedelta(days=4), now + timedelta(days=1))
            d = candles.normalise(df)
            if not len(d):
                raise ProviderError("empty")
            last_t = d.index[-1].to_pydatetime()
            prev = d[d.index.date < last_t.date()]
            return Quote(instrument, float(d["Close"].iloc[-1]), self.id, DataStatus.DELAYED, now,
                         exchange_ts=last_t + timedelta(minutes=1),
                         prev_close=float(prev["Close"].iloc[-1]) if len(prev) else None)
        except ProviderError:
            return Quote(instrument, None, self.id, DataStatus.UNAVAILABLE, now)
