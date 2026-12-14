"""
NSE website JSON (modules/nse_data.py) — research-only fallback.

These endpoints are the public website's own APIs, fetched with browser
headers. They are near-real-time but NOT an authorised data feed, they rate
limit and change without notice. Everything from here is therefore labelled
DELAYED: it can be shown and analysed, never used for a LIVE decision. NSE
does not publish the SENSEX chain (BSE does), so SENSEX is unavailable here.
"""

from __future__ import annotations

from engine import instruments as ins
from engine.clock import now as ist_now
from engine.market_data.providers.base import Capabilities, Provider
from engine.types import ChainSnapshot, DataStatus, OptionLeg, Quote


class NsePublicProvider(Provider):
    id = "nse_public"
    caps = Capabilities(live_quotes=False, option_chain=True, futures_oi=True, instruments=("NIFTY",),
                        notes=["scraped website JSON — DELAYED / research only", "no SENSEX (BSE) chain"])

    def expiries(self, underlying: str) -> list[str]:
        sym = ins.get(underlying).nse_symbol
        if not sym:
            return []
        from modules import nse_data
        try:
            return sorted(d.isoformat() if hasattr(d, "isoformat") else str(d)[:10] for d in nse_data.get_expiries(sym) or [])
        except Exception:
            return []

    def option_chain(self, underlying: str, expiry: str | None = None) -> ChainSnapshot | None:
        sym = ins.get(underlying).nse_symbol
        if not sym:
            return None
        from modules import nse_data
        exp = None
        if expiry:
            from datetime import date as _date
            exp = _date.fromisoformat(str(expiry)[:10])
        ch = nse_data.get_chain(sym, exp)
        if not ch:
            return None
        legs = []
        for r in ch.get("rows") or []:
            for kind in ("CE", "PE"):
                d = r.get(kind) or {}
                if d.get("ltp") is None and d.get("oi") is None:
                    continue
                legs.append(OptionLeg(strike=float(r["strike"]), kind=kind, ltp=d.get("ltp"), bid=d.get("bid"),
                                      ask=d.get("ask"), volume=d.get("volume"), oi=d.get("oi"),
                                      chg_oi=d.get("chg_oi"), iv=d.get("iv")))
        exp = ch["expiry"].isoformat() if hasattr(ch.get("expiry"), "isoformat") else str(ch.get("expiry"))
        return ChainSnapshot(underlying, exp, ch.get("spot"), legs, self.id, DataStatus.DELAYED, ist_now())

    def futures(self, underlying: str) -> Quote | None:
        sym = ins.get(underlying).nse_symbol
        if not sym:
            return None
        from modules import nse_data
        f = nse_data.get_index_futures(sym)
        if not f:
            return None
        exp = None
        try:
            from datetime import datetime as _dt
            exp = _dt.strptime(str(f.get("expiry")), "%d-%b-%Y").date().isoformat()
        except (TypeError, ValueError):
            pass
        return Quote(f"{underlying}_FUT", f.get("last"), self.id, DataStatus.DELAYED, ist_now(),
                     volume=f.get("volume"), oi=f.get("oi"), expiry=exp)

    def quote(self, instrument: str) -> Quote:
        return Quote(instrument, None, self.id, DataStatus.UNAVAILABLE, ist_now())
