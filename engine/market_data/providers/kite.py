"""
Zerodha Kite Connect — alternative LIVE provider (Connect plan, ₹500/month).

  pip install kiteconnect
  env KITE_API_KEY, KITE_ACCESS_TOKEN (generated each morning by the Kite login
  flow: kite.generate_session(request_token, api_secret)["access_token"])

Kite publishes quotes, depth and OI but no Greeks or IV — engine/options
computes them (Black-76, documented there). Historical candles include OI
with oi=True. Index instrument tokens: NIFTY 50 = 256265, SENSEX = 265,
INDIA VIX = 264969. Options are looked up from kite.instruments("NFO"/"BFO").
Untested against a live account from this repo (no credentials here).
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta

import pandas as pd

from engine import instruments as ins
from engine.clock import IST, now as ist_now
from engine.market_data import candles
from engine.market_data.providers.base import Capabilities, Provider, ProviderError, RateLimiter, retry
from engine.types import BarSet, ChainSnapshot, DataStatus, OptionLeg, Quote

_IV = {"1m": "minute", "3m": "3minute", "5m": "5minute", "15m": "15minute", "30m": "30minute",
       "1h": "60minute", "1d": "day"}
_SPAN = {"1m": 59, "3m": 99, "5m": 99, "15m": 199, "30m": 199, "1h": 399, "1d": 1999}


class KiteProvider(Provider):
    id = "kite"
    caps = Capabilities(live_quotes=True, stream=True, intraday_history=True, history_days_5m=365 * 5,
                        option_chain=True, greeks=False, futures_oi=True, instruments=("NIFTY", "SENSEX", "INDIAVIX"),
                        notes=["authorised broker feed", "no Greeks/IV from Kite — computed locally"])

    def __init__(self, client=None):
        if client is None:
            try:
                from kiteconnect import KiteConnect
            except ImportError as e:
                raise ProviderError("kiteconnect is not installed — pip install kiteconnect") from e
            key, tok = os.environ.get("KITE_API_KEY", "").strip(), os.environ.get("KITE_ACCESS_TOKEN", "").strip()
            if not key or not tok:
                raise ProviderError("Kite credentials missing: KITE_API_KEY + KITE_ACCESS_TOKEN")
            client = KiteConnect(api_key=key)
            client.set_access_token(tok)
        self.kite = client
        self.rl = RateLimiter(3, 170)
        self._ins: dict[str, list[dict]] = {}
        self.ticker = None

    def _call(self, fn, what):
        def go():
            self.rl.wait()
            return fn()
        return retry(go, what=f"kite {what}")

    def _instruments(self, exch: str) -> list[dict]:
        if exch not in self._ins:
            self._ins[exch] = self._call(lambda: self.kite.instruments(exch), f"instruments {exch}") or []
        return self._ins[exch]

    def candles(self, instrument: str, timeframe: str, start: datetime, end: datetime, token: int | None = None) -> BarSet:
        tok = token or ins.get(instrument).kite.get("instrument_token")
        if not tok:
            return self.unavailable(instrument, timeframe, "no Kite token")
        base = timeframe if timeframe in _IV else "1h"
        rows, t0 = [], start
        try:
            while t0 < end:
                t1 = min(t0 + timedelta(days=_SPAN[base]), end)
                rows += self._call(lambda: self.kite.historical_data(tok, t0, t1, _IV[base], oi=True), "history") or []
                t0 = t1
        except ProviderError as e:
            return self.unavailable(instrument, timeframe, str(e))
        df = pd.DataFrame(rows)
        if len(df):
            df = df.set_index("date")
        df = candles.normalise(df, session_only=base != "1d")
        if timeframe != base:
            df = candles.resample(df, timeframe)
        now = ist_now()
        st = DataStatus.LIVE if len(df) and df.index[-1].date() == now.date() else DataStatus.HISTORICAL
        return BarSet(instrument, timeframe, df, self.id, st, now,
                      exchange_ts=df.index[-1].to_pydatetime() if len(df) else None)

    def daily(self, instrument: str, days: int = 400) -> BarSet:
        e = ist_now()
        return self.candles(instrument, "1d", e - timedelta(days=days), e)

    def quote(self, instrument: str, symbol: str | None = None) -> Quote:
        now = ist_now()
        sym = symbol or ins.get(instrument).kite.get("tradingsymbol")
        try:
            q = (self._call(lambda: self.kite.quote([sym]), f"quote {sym}") or {}).get(sym) or {}
        except ProviderError:
            return Quote(instrument, None, self.id, DataStatus.UNAVAILABLE, now)
        depth = q.get("depth") or {}
        bid = ((depth.get("buy") or [{}])[0] or {}).get("price") or None
        ask = ((depth.get("sell") or [{}])[0] or {}).get("price") or None
        ts = q.get("last_trade_time") or q.get("timestamp")
        if isinstance(ts, datetime) and ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        return Quote(instrument, q.get("last_price"), self.id, DataStatus.LIVE, now, exchange_ts=ts,
                     bid=bid, ask=ask, volume=q.get("volume"), oi=q.get("oi"),
                     prev_close=(q.get("ohlc") or {}).get("close"))

    def _contracts(self, underlying: str) -> list[dict]:
        k = ins.get(underlying).kite
        return [r for r in self._instruments(k["exchange"]) if r.get("name") == k["name"]]

    def expiries(self, underlying: str) -> list[str]:
        today = ist_now().date()
        return sorted({r["expiry"].isoformat() for r in self._contracts(underlying)
                       if r.get("instrument_type") in ("CE", "PE") and r.get("expiry") and r["expiry"] >= today})

    def option_chain(self, underlying: str, expiry: str | None = None, width: int = 10) -> ChainSnapshot | None:
        inst = ins.get(underlying)
        exp = expiry or next(iter(self.expiries(underlying)), None)
        spot_q = self.quote(underlying)
        if not exp or not spot_q.price:
            return None
        atm = round(spot_q.price / inst.strike_step) * inst.strike_step
        lo, hi = atm - width * inst.strike_step, atm + width * inst.strike_step
        rows = [r for r in self._contracts(underlying) if r.get("expiry") and r["expiry"].isoformat() == exp
                and r.get("instrument_type") in ("CE", "PE") and lo <= float(r.get("strike") or 0) <= hi]
        syms = [f"{inst.kite['exchange']}:{r['tradingsymbol']}" for r in rows]
        quotes: dict = {}
        for i in range(0, len(syms), 200):
            quotes.update(self._call(lambda: self.kite.quote(syms[i:i + 200]), "chain quotes") or {})
        legs = []
        for r, s in zip(rows, syms):
            q = quotes.get(s) or {}
            d = q.get("depth") or {}
            legs.append(OptionLeg(strike=float(r["strike"]), kind=r["instrument_type"], symbol=r["tradingsymbol"],
                                  ltp=q.get("last_price"), bid=((d.get("buy") or [{}])[0] or {}).get("price") or None,
                                  ask=((d.get("sell") or [{}])[0] or {}).get("price") or None,
                                  volume=q.get("volume"), oi=q.get("oi"),
                                  chg_oi=(q.get("oi") - q.get("oi_day_low")) if q.get("oi") and q.get("oi_day_low") else None))
        return ChainSnapshot(underlying, exp, spot_q.price, legs, self.id, DataStatus.LIVE, ist_now(),
                             exchange_ts=spot_q.exchange_ts)

    def futures(self, underlying: str) -> Quote | None:
        today = ist_now().date()
        fut = sorted((r for r in self._contracts(underlying) if r.get("instrument_type") == "FUT"
                      and r.get("expiry") and r["expiry"] >= today), key=lambda r: r["expiry"])
        if not fut:
            return None
        q = self.quote(f"{underlying}_FUT", f"{ins.get(underlying).kite['exchange']}:{fut[0]['tradingsymbol']}")
        if q is not None:
            q.expiry = str(fut[0]["expiry"])[:10]
        return q

    def start_stream(self, instruments, on_tick) -> bool:
        try:
            from kiteconnect import KiteTicker
        except ImportError:
            return False
        toks = {ins.get(k).kite["instrument_token"]: k for k in instruments if ins.get(k).kite.get("instrument_token")}
        self.ticker = KiteTicker(os.environ["KITE_API_KEY"], os.environ["KITE_ACCESS_TOKEN"])

        def on_ticks(ws, ticks):
            for t in ticks:
                k = toks.get(t.get("instrument_token"))
                if k and t.get("last_price") is not None:
                    ts = t.get("exchange_timestamp") or t.get("last_trade_time") or ist_now()
                    if isinstance(ts, datetime) and ts.tzinfo is None:
                        ts = ts.replace(tzinfo=IST)
                    on_tick(k, ts, float(t["last_price"]), float(t.get("volume_traded") or 0), t.get("oi"))

        def on_connect(ws, _resp):
            ws.subscribe(list(toks))
            ws.set_mode(ws.MODE_FULL, list(toks))

        self.ticker.on_ticks = on_ticks
        self.ticker.on_connect = on_connect
        self.ticker.connect(threaded=True)   # KiteTicker reconnects on its own (exponential backoff)
        return True

    def stop_stream(self):
        try:
            if self.ticker:
                self.ticker.close()
        except Exception:
            pass
