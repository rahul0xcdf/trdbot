"""
Groww Trade API — the recommended LIVE provider (Rahul trades on Groww).

  pip install growwapi pyotp
  env GROWW_API_KEY + GROWW_TOTP_SECRET   (TOTP flow: token does not need a daily approval)
   or GROWW_API_KEY + GROWW_API_SECRET    (API-key flow: approve once a day on Groww Cloud)
   or GROWW_ACCESS_TOKEN                  (a token you generated yourself)
  Subscription: Trading API plan with live data (₹499/month + GST, Dec 2026).

What it provides (python SDK docs, groww.in/trade-api/docs/python-sdk):
  get_quote(exchange, segment, trading_symbol)        LTP, depth, OI, volume, last_trade_time (epoch ms)
  get_option_chain(exchange, underlying, expiry_date) per-strike CE/PE ltp, OI, volume, greeks{delta,gamma,theta,vega,rho,iv}
  get_historical_candles(exchange, segment, groww_symbol, start_time, end_time, candle_interval)
       candles [[ts, o, h, l, c, volume, oi]] since 2020 (equity, index, F&O)
  get_expiries(exchange, underlying_symbol, year, month)
  GrowwFeed(groww).subscribe_index_value / subscribe_ltp  (≤ 1,000 instruments, tsInMillis per update)
Rate limits: live data 10/s, 300/min (enforced here).

Notes the docs leave open and how this adapter handles them:
  * get_option_chain returns no bid/ask: the adapter fetches get_quote for the
    strikes the engine actually ranks (ATM ± 2) to get executable prices.
  * India VIX symbol is undocumented: resolved from the instruments CSV at
    start-up (trading_symbol containing "VIX"); UNAVAILABLE otherwise.
  * Feed timestamps are documented as epoch ms but one example shows seconds:
    both are accepted (values < 1e11 are treated as seconds).
This adapter has not been run against a live Groww account from this repo
yet (no credentials here): the first `python main.py health --provider groww`
run is the acceptance test.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta

import pandas as pd

from engine import instruments as ins
from engine.clock import IST, now as ist_now
from engine.market_data import candles
from engine.market_data.providers.base import Capabilities, Provider, ProviderError, RateLimiter, retry

KEYS_PAGE = "groww.in/trade-api/api-keys"
RELOGIN_EVERY_S = 300          # while the token is expired / not approved: one login attempt per 5 min


def top_of_book(q: dict) -> tuple[float | None, float | None]:
    """Best bid / ask from a Groww quote. Groww leaves `bid_price` / `offer_price` null for F&O contracts and
    puts the book in `depth` (5 levels each side; 14 Dec 2026), so without this every option had no bid/ask and
    no setup could pass the contract-liquidity check or get a paper fill."""
    def best(flat, side):
        if flat:
            return float(flat)
        for lvl in ((q.get("depth") or {}).get(side) or []):
            px = (lvl or {}).get("price")
            if px and float(px) > 0 and ((lvl or {}).get("quantity") or 0) > 0:
                return float(px)
        return None
    return best(q.get("bid_price"), "buy"), best(q.get("offer_price"), "sell")


def _code(e: Exception) -> str:
    return str(getattr(e, "code", "") or "")


def explain(e: Exception, where: str) -> str:
    """Groww's errors in words the owner can act on."""
    code, msg = _code(e), str(e)
    if where == "login":
        if code == "403" or "permission" in msg.lower():
            return (f"Groww refused the login (403): approve today's API key on {KEYS_PAGE} (approvals reset at "
                    "06:00 IST), or switch to a TOTP key (GROWW_TOTP_SECRET), which needs no daily approval")
        if code == "401":
            return "Groww rejected the API key (401): check GROWW_API_KEY with its secret / TOTP secret"
        return f"Groww login failed: {type(e).__name__}: {msg[:160]}"
    if code == "403" or "forbidden" in msg.lower():
        return ("Groww market data is not enabled on this account (403 on live-data / historical): "
                "subscribe to the Trading API data plan on Groww")
    if code == "401":
        return "Groww access token rejected (401): logging in again"
    return f"Groww {where}: {type(e).__name__}: {msg[:160]}"
from engine.types import BarSet, ChainSnapshot, DataStatus, OptionLeg, Quote

_IV = {"1m": "1minute", "3m": "3minute", "5m": "5minute", "15m": "15minute", "30m": "30minute",
       "1h": "1hour", "4h": "4hour", "1d": "1day"}
_SPAN_DAYS = {"1m": 29, "3m": 29, "5m": 29, "15m": 89, "30m": 89, "1h": 179, "4h": 179, "1d": 179}


def _ts(v) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        x = float(v)
        return datetime.fromtimestamp(x / 1000.0 if x > 1e11 else x, IST)
    try:
        t = pd.Timestamp(str(v).replace("T", " "))
        return (t.tz_localize(IST) if t.tzinfo is None else t.tz_convert(IST)).to_pydatetime()
    except Exception:
        return None


class GrowwProvider(Provider):
    id = "groww"
    caps = Capabilities(live_quotes=True, stream=True, intraday_history=True, history_days_5m=365 * 6,
                        option_chain=True, greeks=True, futures_oi=True,
                        instruments=("NIFTY", "SENSEX", "INDIAVIX"),
                        notes=["authorised broker feed", "option chain without bid/ask: quotes fetched per ranked strike"])

    def __init__(self, client=None):
        self._token_at: datetime | None = None      # None = injected client (tests): never renewed
        self._last_login_try = 0.0
        self.auth_error: str | None = None          # set while the token is expired and a new login fails
        self.api = client or self._login()
        self.rl = RateLimiter(9, 280)
        self.feed = None
        self._feed_thread: threading.Thread | None = None
        self._vix_symbol: str | None = None

    # ── auth ─────────────────────────────────────────────────────────────
    def _login(self):
        """A fresh access token. Groww expires every token at 06:00 IST; the approval-key flow also needs the
        key approved on the Groww website each day after 06:00 (the TOTP flow does not)."""
        try:
            from growwapi import GrowwAPI
        except ImportError as e:
            raise ProviderError("growwapi is not installed — pip install growwapi pyotp") from e
        self._last_login_try = time.time()
        tok = os.environ.get("GROWW_ACCESS_TOKEN", "").strip()
        key = os.environ.get("GROWW_API_KEY", "").strip()
        try:
            if not tok and key and os.environ.get("GROWW_TOTP_SECRET", "").strip():
                import pyotp
                totp = pyotp.TOTP(os.environ["GROWW_TOTP_SECRET"].strip()).now()
                tok = GrowwAPI.get_access_token(api_key=key, totp=totp)
            elif not tok and key and os.environ.get("GROWW_API_SECRET", "").strip():
                tok = GrowwAPI.get_access_token(api_key=key, secret=os.environ["GROWW_API_SECRET"].strip())
        except Exception as e:  # the SDK raises its own exception types
            self.auth_error = explain(e, "login")
            raise ProviderError(self.auth_error) from e
        if isinstance(tok, dict):  # the docs do not pin the return type
            tok = tok.get("access_token") or tok.get("token") or ""
        if not tok:
            self.auth_error = ("Groww credentials missing: set GROWW_API_KEY + GROWW_TOTP_SECRET "
                               "(or GROWW_API_SECRET, or GROWW_ACCESS_TOKEN)")
            raise ProviderError(self.auth_error)
        self._token_at = ist_now()
        self.auth_error = None
        return GrowwAPI(tok)

    @staticmethod
    def last_reset(now: datetime) -> datetime:
        """The most recent 06:00 IST token reset at or before `now`."""
        now = now.astimezone(IST)
        r = now.replace(hour=6, minute=0, second=0, microsecond=0)
        return r if now >= r else r - timedelta(days=1)

    def token_expired(self, now: datetime | None = None) -> bool:
        return self._token_at is not None and self._token_at < self.last_reset(now or ist_now())

    def _renew(self, force: bool = False):
        """Log in again after the 06:00 reset (or a 401), at most once per RELOGIN_EVERY_S while it fails."""
        if not force and not self.token_expired():
            return
        if self._token_at is None and not force:
            return
        if time.time() - self._last_login_try < RELOGIN_EVERY_S:
            raise ProviderError(self.auth_error or "Groww token expired at 06:00 IST: new login pending")
        self.api = self._login()                      # raises ProviderError (auth_error set) when refused
        if self.feed is not None:                     # the stream holds the old token: the watchdog restarts it
            self.stop_stream()

    def _call(self, fn, what: str):
        self._renew()

        def go():
            self.rl.wait()
            try:
                return fn()
            except Exception as e:
                if _code(e) == "401" and self._token_at is not None:
                    self._renew(force=True)           # token revoked mid-day: one fresh login, then retry
                    self.rl.wait()
                    return fn()
                raise

        try:
            return retry(go, attempts=3, what=f"groww {what}",
                         fatal=lambda e: _code(e) in ("401", "403") or isinstance(e, ProviderError))
        except ProviderError as e:
            cause = e.__cause__ or e
            if _code(cause) in ("401", "403"):
                raise ProviderError(explain(cause, what)) from cause
            raise

    def probe(self):
        """One market-data call: raises ProviderError when the login works but data is refused
        (no data plan on the account), so the engine falls back to research data instead of having none."""
        g = ins.get("NIFTY").groww
        try:
            self._renew()
            self.rl.wait()
            self.api.get_quote(exchange=g.get("exchange", "NSE"), segment=g.get("segment", "CASH"),
                               trading_symbol=g.get("trading_symbol"))
        except ProviderError:
            raise
        except Exception as e:
            if _code(e) in ("401", "403") or "forbidden" in str(e).lower():
                raise ProviderError(explain(e, "market data")) from e
            # timeouts / 5xx: the account is fine, the call just failed now

    # ── history ──────────────────────────────────────────────────────────
    def candles(self, instrument: str, timeframe: str, start: datetime, end: datetime,
                groww_symbol: str | None = None, segment: str | None = None, exchange: str | None = None) -> BarSet:
        g = ins.get(instrument).groww if not groww_symbol else {}
        sym = groww_symbol or g.get("groww_symbol")
        if not sym:
            return self.unavailable(instrument, timeframe, "no Groww symbol")
        exch = exchange or g.get("exchange", "NSE")
        seg = segment or g.get("segment", "CASH")
        rows: list = []
        span = timedelta(days=_SPAN_DAYS[timeframe])
        t0 = start
        try:
            while t0 < end:
                t1 = min(t0 + span, end)
                r = self._call(lambda: self.api.get_historical_candles(
                    exchange=exch, segment=seg, groww_symbol=sym,
                    start_time=t0.strftime("%Y-%m-%d %H:%M:%S"), end_time=t1.strftime("%Y-%m-%d %H:%M:%S"),
                    candle_interval=_IV[timeframe]), f"candles {sym} {timeframe}")
                rows += (r or {}).get("candles") or []
                t0 = t1
        except ProviderError as e:
            return self.unavailable(instrument, timeframe, str(e))
        recs = []
        for c in rows:
            if not c or len(c) < 5:
                continue
            t = _ts(c[0])
            if t is None:
                continue
            recs.append({"t": t, "Open": c[1], "High": c[2], "Low": c[3], "Close": c[4],
                         "Volume": c[5] if len(c) > 5 and c[5] is not None else 0.0,
                         "OI": c[6] if len(c) > 6 else None})
        df = candles.normalise(pd.DataFrame(recs).set_index("t") if recs else None, session_only=timeframe != "1d")
        if "OI" in df.columns and df["OI"].isna().all():
            df = df.drop(columns=["OI"])
        now = ist_now()
        live_today = len(df) and df.index[-1].date() == now.date()
        return BarSet(instrument, timeframe, df, self.id,
                      DataStatus.LIVE if live_today else DataStatus.HISTORICAL, now,
                      exchange_ts=df.index[-1].to_pydatetime() if len(df) else None)

    def daily(self, instrument: str, days: int = 400) -> BarSet:
        end = ist_now()
        return self.candles(instrument, "1d", end - timedelta(days=days), end)

    # ── quotes ───────────────────────────────────────────────────────────
    def _vix(self) -> str | None:
        if self._vix_symbol is None:
            try:
                df = self.api.get_all_instruments()
                hit = df[df["trading_symbol"].astype(str).str.upper().str.contains("VIX")]
                self._vix_symbol = str(hit.iloc[0]["trading_symbol"]) if len(hit) else ""
            except Exception:
                self._vix_symbol = ""
        return self._vix_symbol or None

    def quote(self, instrument: str, trading_symbol: str | None = None, exchange: str | None = None,
              segment: str | None = None) -> Quote:
        now = ist_now()
        if trading_symbol is None:
            g = ins.get(instrument).groww
            trading_symbol = self._vix() if instrument == "INDIAVIX" else g.get("trading_symbol")
            exchange, segment = g.get("exchange", "NSE"), g.get("segment", "CASH")
        if not trading_symbol:
            return Quote(instrument, None, self.id, DataStatus.UNAVAILABLE, now)
        try:
            q = self._call(lambda: self.api.get_quote(exchange=exchange, segment=segment, trading_symbol=trading_symbol),
                           f"quote {trading_symbol}")
        except ProviderError:
            return Quote(instrument, None, self.id, DataStatus.UNAVAILABLE, now)
        q = q or {}
        ohlc = q.get("ohlc") or {}
        bid, ask = top_of_book(q)
        return Quote(instrument, q.get("last_price"), self.id, DataStatus.LIVE, now,
                     exchange_ts=_ts(q.get("last_trade_time")), bid=bid, ask=ask,
                     volume=q.get("volume"), oi=q.get("open_interest"), prev_close=ohlc.get("close"))

    def expiries(self, underlying: str) -> list[str]:
        g = ins.get(underlying).groww
        now = ist_now()
        out: list[str] = []
        for m in (now.month, now.month % 12 + 1):
            y = now.year + (1 if m < now.month else 0)
            try:
                r = self._call(lambda: self.api.get_expiries(exchange=g["exchange"], underlying_symbol=g["underlying"],
                                                             year=y, month=m), "expiries")
                out += (r or {}).get("expiries") or []
            except ProviderError:
                continue
        return sorted({e for e in out if e >= now.date().isoformat()})

    def option_chain(self, underlying: str, expiry: str | None = None, quote_strikes: int = 2,
                     extra_strikes=()) -> ChainSnapshot | None:
        g = ins.get(underlying).groww
        inst = ins.get(underlying)
        exp = expiry or next(iter(self.expiries(underlying)), None)
        if not exp:
            return None
        try:
            r = self._call(lambda: self.api.get_option_chain(exchange=g["exchange"], underlying=g["underlying"],
                                                             expiry_date=exp), f"chain {underlying} {exp}")
        except ProviderError:
            return None
        now = ist_now()
        spot = (r or {}).get("underlying_ltp")
        legs: list[OptionLeg] = []
        for k, sides in ((r or {}).get("strikes") or {}).items():
            try:
                strike = float(k)
            except ValueError:
                continue
            for kind in ("CE", "PE"):
                d = (sides or {}).get(kind)
                if not d:
                    continue
                gk = d.get("greeks") or {}
                legs.append(OptionLeg(strike=strike, kind=kind, symbol=d.get("trading_symbol"), ltp=d.get("ltp"),
                                      volume=d.get("volume"), oi=d.get("open_interest"),
                                      iv=gk.get("iv"), greeks=gk or None))
        ch = ChainSnapshot(underlying, exp, spot, legs, self.id, DataStatus.LIVE, now, lot=self.lot_size(underlying, exp))
        # executable prices for the strikes the engine will rank, plus open positions' strikes (their exits)
        if spot:
            atm = round(spot / inst.strike_step) * inst.strike_step
            want = {atm + i * inst.strike_step for i in range(-quote_strikes, quote_strikes + 1)}
            for s in sorted(want | {float(x) for x in extra_strikes or ()}):
                for kind in ("CE", "PE"):
                    lg = ch.leg(s, kind)
                    if lg and lg.symbol:
                        q = self.quote(underlying, lg.symbol, g["exchange"], "FNO")
                        lg.bid, lg.ask = q.bid, q.ask
                        if q.price:
                            lg.ltp = q.price
                        if q.oi is not None:
                            lg.oi = q.oi
        return ch

    def lot_size(self, underlying: str, expiry: str) -> int | None:
        """The lot of this underlying's options for one expiry, from Groww's instrument master. Exchanges revise
        lots between expiries (SENSEX: 20 for December 2026, 25 from the 7 Jan 2027 expiry), so a fixed config
        number goes wrong at the switch."""
        try:
            df = self.api.get_all_instruments()
            g = ins.get(underlying).groww
            m = df[(df["underlying_symbol"].astype(str) == g["underlying"]) & df["instrument_type"].isin(["CE", "PE"])
                   & (df["expiry_date"].astype(str).str[:10] == str(expiry)[:10])]
            lots = {int(float(x)) for x in m["lot_size"].dropna().unique()}
            return lots.pop() if len(lots) == 1 else None
        except Exception:
            return None

    def front_future(self, underlying: str) -> dict | None:
        """The nearest-expiry futures contract that has not expired (from the cached instrument master)."""
        g = ins.get(underlying).groww
        now = ist_now()
        try:
            df = self.api.get_all_instruments()
            f = df[(df["underlying_symbol"].astype(str) == g["underlying"]) & (df["instrument_type"] == "FUT")
                   & (df["expiry_date"].astype(str) >= now.date().isoformat())].sort_values("expiry_date")
            if not len(f):
                return None
            r = f.iloc[0]
            return {"trading_symbol": str(r["trading_symbol"]), "groww_symbol": str(r.get("groww_symbol") or ""),
                    "expiry": str(r["expiry_date"])[:10], "exchange": g["exchange"]}
        except Exception:
            return None

    def futures(self, underlying: str) -> Quote | None:
        f = self.front_future(underlying)
        if not f:
            return None
        q = self.quote(f"{underlying}_FUT", f["trading_symbol"], f["exchange"], "FNO")
        q.expiry = f["expiry"]
        return q

    def futures_candles(self, underlying: str, timeframe: str, start: datetime, end: datetime) -> BarSet:
        """Candles of the front-month futures contract — the index's traded volume comes from here."""
        f = self.front_future(underlying)
        if not f or not f["groww_symbol"]:
            return self.unavailable(underlying, timeframe, "no futures contract in the instrument master")
        bs = self.candles(underlying, timeframe, start, end, groww_symbol=f["groww_symbol"], segment="FNO",
                          exchange=f["exchange"])
        bs.notes.append(f"futures {f['trading_symbol']}")
        return bs

    # ── stream ───────────────────────────────────────────────────────────
    def start_stream(self, instruments, on_tick) -> bool:
        try:
            from growwapi import GrowwFeed
        except ImportError:
            return False
        self.feed = GrowwFeed(self.api)
        subs = [{"exchange": ins.get(k).groww["exchange"], "segment": "CASH", "exchange_token": ins.get(k).groww["feed_token"]}
                for k in instruments if ins.get(k).groww.get("feed_token")]
        by_token = {ins.get(k).groww["feed_token"]: k for k in instruments if ins.get(k).groww.get("feed_token")}

        def on_data(meta):
            feed = self.feed
            if feed is None:          # a last message after stop_stream (engine shutting down)
                return
            try:
                data = feed.get_index_value() or {}
                for exch, segs in data.items():
                    for _seg, toks in (segs or {}).items():
                        for tok, v in (toks or {}).items():
                            k = by_token.get(str(tok))
                            if k and v and v.get("value") is not None:
                                on_tick(k, _ts(v.get("tsInMillis")) or ist_now(), float(v["value"]), 0.0, None)
            except Exception as e:  # never let a parse error kill the feed thread
                print(f"[WARN] groww feed: {e}")

        self.feed.subscribe_index_value(subs, on_data_received=on_data)
        self._feed_thread = threading.Thread(target=self.feed.consume, name="groww-feed", daemon=True)
        self._feed_thread.start()
        return True

    def stream_alive(self) -> bool | None:
        if self.feed is None:
            return False
        return bool(self._feed_thread and self._feed_thread.is_alive())

    def stop_stream(self):
        try:
            if self.feed is not None:
                self.feed.unsubscribe_index_value([])
        except Exception:
            pass
        self.feed = None
