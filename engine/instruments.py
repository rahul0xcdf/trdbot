"""
Instrument registry. Only NIFTY 50 and SENSEX are traded/analysed; India VIX
and the NIFTY front-month future are context inputs. BANK NIFTY is out of
scope (removed from active analysis — see docs/ENGINE_AUDIT.md §2.10).

Each instrument keeps its own levels, structure and setups: NIFTY and SENSEX
prices are never mixed.

Lot sizes and expiry weekdays change with exchange circulars — override with
env NIFTY_LOT / SENSEX_LOT and config/engine.toml rather than editing code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Instrument:
    key: str                     # engine key: NIFTY | SENSEX | INDIAVIX | NIFTY_FUT
    label: str
    exchange: str                # NSE | BSE
    kind: str                    # index | future | vol_index
    tradable_options: bool       # do we research CE/PE buying on it?
    strike_step: float = 50.0
    lot: int = 1
    expiry_weekday: int | None = None   # Mon=0 … Sun=6 (weekly options expiry)
    round_step: float = 100.0    # "round number" spacing used as weak evidence
    yahoo: str | None = None
    yahoo_volume_proxy: str | None = None   # ETF whose volume stands in for the index (Yahoo has none)
    groww: dict = field(default_factory=dict)  # {trading_symbol, groww_symbol, feed_token, exchange, segment}
    kite: dict = field(default_factory=dict)   # {tradingsymbol, instrument_token}
    nse_symbol: str | None = None             # nse_data chain symbol (research fallback)


INSTRUMENTS: dict[str, Instrument] = {
    "NIFTY": Instrument(
        key="NIFTY", label="NIFTY 50", exchange="NSE", kind="index", tradable_options=True,
        strike_step=50, lot=_env_int("NIFTY_LOT", 65), expiry_weekday=1,   # NSE weekly expiry: Tuesday
        round_step=100, yahoo="^NSEI", yahoo_volume_proxy="NIFTYBEES.NS",
        groww={"trading_symbol": "NIFTY", "groww_symbol": "NSE-NIFTY", "feed_token": "NIFTY",
               "exchange": "NSE", "segment": "CASH", "underlying": "NIFTY"},
        kite={"tradingsymbol": "NSE:NIFTY 50", "instrument_token": 256265, "name": "NIFTY", "exchange": "NFO"},
        nse_symbol="NIFTY",
    ),
    "SENSEX": Instrument(
        key="SENSEX", label="SENSEX", exchange="BSE", kind="index", tradable_options=True,
        strike_step=100, lot=_env_int("SENSEX_LOT", 20), expiry_weekday=3,  # BSE weekly expiry: Thursday
        round_step=500, yahoo="^BSESN", yahoo_volume_proxy=None,
        groww={"trading_symbol": "SENSEX", "groww_symbol": "BSE-SENSEX", "feed_token": "1",
               "exchange": "BSE", "segment": "CASH", "underlying": "SENSEX"},
        kite={"tradingsymbol": "BSE:SENSEX", "instrument_token": 265, "name": "SENSEX", "exchange": "BFO"},
        nse_symbol=None,   # NSE does not publish the SENSEX chain
    ),
    "INDIAVIX": Instrument(
        key="INDIAVIX", label="INDIA VIX", exchange="NSE", kind="vol_index", tradable_options=False,
        yahoo="^INDIAVIX",
        groww={"trading_symbol": "INDIAVIX", "groww_symbol": "NSE-INDIAVIX", "feed_token": "INDIAVIX",
               "exchange": "NSE", "segment": "CASH"},
        kite={"tradingsymbol": "NSE:INDIA VIX", "instrument_token": 264969},
    ),
}

TRADED = ("NIFTY", "SENSEX")


def get(key: str) -> Instrument:
    k = key.strip().upper().replace(" ", "")
    aliases = {"NIFTY50": "NIFTY", "^NSEI": "NIFTY", "^BSESN": "SENSEX", "VIX": "INDIAVIX"}
    k = aliases.get(k, k)
    if k not in INSTRUMENTS:
        raise KeyError(f"unknown instrument {key!r} — engine scope is NIFTY / SENSEX (+ INDIAVIX context)")
    return INSTRUMENTS[k]
