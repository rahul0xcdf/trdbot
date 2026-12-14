"""
Provider registry. `select(cfg)` returns (live, history, chain) providers:

  live     the authorised feed for quotes / stream (groww | kite) — None if no
           credentials, in which case the engine runs in research mode and
           every decision is capped at WAIT (data not LIVE)
  history  where candles come from: the live provider when it has history,
           else Yahoo (HISTORICAL/DELAYED)
  chain    option chain: the live provider, else NSE public (DELAYED, NIFTY only)
"""

from __future__ import annotations

from engine.market_data.providers.base import Provider, ProviderError


def make(name: str) -> Provider:
    name = (name or "").strip().lower()
    if name == "groww":
        from engine.market_data.providers.groww import GrowwProvider
        return GrowwProvider()
    if name == "kite":
        from engine.market_data.providers.kite import KiteProvider
        return KiteProvider()
    if name == "yahoo":
        from engine.market_data.providers.yahoo import YahooProvider
        return YahooProvider()
    if name in ("nse", "nse_public"):
        from engine.market_data.providers.nse_public import NsePublicProvider
        return NsePublicProvider()
    raise ProviderError(f"unknown provider {name!r} (groww | kite | yahoo | nse_public)")


def select(live_name: str | None, log=print) -> tuple[Provider | None, Provider, Provider | None, list[str]]:
    notes: list[str] = []
    live = None
    if live_name and live_name.lower() not in ("", "none", "yahoo"):
        try:
            live = make(live_name)
            live.probe()            # logged in but no market data (no data plan) → research data, not none
        except Exception as e:      # vendor SDKs raise their own types; the engine must still start
            live = None
            notes.append(f"live provider '{live_name}' unavailable: {e} — research mode (no BUY decisions); "
                         "the engine retries every 5 min and switches to live data by itself")
            log(f"[WARN] {notes[-1]}")
    else:
        notes.append("no live provider configured — research mode (no BUY decisions)")
    history = live if live is not None and live.caps.intraday_history else make("yahoo")
    chain = live if live is not None and live.caps.option_chain else make("nse_public")
    if live is None:
        notes.append("history: Yahoo (delayed/unofficial); chain: NSE website (delayed, NIFTY only)")
    return live, history, chain, notes
