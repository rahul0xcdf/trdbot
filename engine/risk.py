"""
Risk gate — independent of every strategy. Nothing reaches BUY CE / BUY PE
without passing `check()`, and no strategy can call around it (the decision
engine calls it last and only its verdict sets the decision).

Position risk is computed on the OPTION, not the index:
  risk per lot = (entry premium at the ASK − modelled premium at the underlying
                  stop, sold at the BID) × lot × stop-execution factor
                 + slippage on both legs × lot + round-trip charges
  * the premium at the stop is re-priced with the option model at the stop
    level after the expected holding time, with an IV-crush allowance
    (engine/options/selection.py) — a 30-pt index stop is not "30 pts × delta";
  * stop-execution factor (default 1.15) covers gaps / fast markets where the
    stop fills worse than planned;
  * charges use the repo's single F&O cost schedule (modules/paper.charges:
    ₹20/order, STT on the sell side, exchange, SEBI, stamp, GST).
Lots = floor(risk budget / risk per lot). Never rounded up: 0 lots →
"NO TRADE — CAPITAL INSUFFICIENT". Account gates: daily loss limit (and the
daily circuit breaker it trips), max trades per day, consecutive-loss stop,
max open positions, one open position per instrument, max premium exposure
per instrument and for the whole paper portfolio.

Paper trading only: nothing here can place an order.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field


@dataclass
class RiskConfig:
    capital: float = 20000.0
    risk_pct: float = 1.0                 # max planned loss per trade, % of capital
    max_daily_loss_pct: float = 3.0
    max_trades_per_day: int = 3
    max_consecutive_losses: int = 3
    max_exposure_pct: float = 60.0        # premium outlay of ONE position as % of capital (instrument exposure)
    max_portfolio_exposure_pct: float = 80.0   # premium outlay of ALL open positions as % of capital
    max_open_positions: int = 1
    slippage_per_unit: float = 0.5        # premium points per leg
    stop_execution_factor: float = 1.15
    min_rr: float = 1.5

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class DayState:
    date: str = ""
    trades: int = 0
    realized: float = 0.0
    consecutive_losses: int = 0
    open_positions: dict = field(default_factory=dict)   # instrument → trade id
    circuit_breaker: bool = False                        # tripped by the daily loss limit; no new entries today

    def as_dict(self) -> dict:
        return asdict(self)


def charges(buy_value: float, sell_value: float) -> float:
    from modules.paper import charges as _c   # one cost schedule for the whole repo
    return _c(buy_value, sell_value)


def daily_limit_hit(cfg: RiskConfig, day: DayState) -> bool:
    return -day.realized >= cfg.capital * cfg.max_daily_loss_pct / 100


def check(cfg: RiskConfig, day: DayState, instrument: str, contract: dict | None, lot: int,
          setup_rr: float | None, open_exposure: float = 0.0, min_rr: float | None = None) -> dict:
    out = {"ok": False, "lots": 0, "reasons": [], "budget": round(cfg.capital * cfg.risk_pct / 100, 2),
           "config": {"capital": cfg.capital, "risk_pct": cfg.risk_pct, "max_daily_loss_pct": cfg.max_daily_loss_pct}}
    daily_limit = cfg.capital * cfg.max_daily_loss_pct / 100
    if day.circuit_breaker:
        out["reasons"].append("daily circuit breaker on — no new entries today")
    elif -day.realized >= daily_limit:
        out["reasons"].append("daily loss limit reached")
    if len(day.open_positions) >= cfg.max_open_positions and instrument not in day.open_positions:
        out["reasons"].append(f"max open positions reached ({len(day.open_positions)})")
    if day.trades >= cfg.max_trades_per_day:
        out["reasons"].append(f"max trades per day reached ({day.trades})")
    if day.consecutive_losses >= cfg.max_consecutive_losses:
        out["reasons"].append(f"{day.consecutive_losses} losses in a row — stand aside")
    if instrument in day.open_positions:
        out["reasons"].append(f"already in a {instrument} position")
    need = cfg.min_rr if min_rr is None else min_rr       # the setup's own floor (scaled by the order flow)
    if setup_rr is None or setup_rr < need:
        out["reasons"].append(f"R:R 1:{setup_rr} below the 1:{need:g} minimum")
    m = (contract or {}).get("model")
    if not contract or not m:
        out["reasons"].append("no priced contract")
        return out
    entry, at_stop = m["entry_premium"], m["premium_at_stop"]
    loss_unit = max(entry - at_stop, 0.0) * cfg.stop_execution_factor + 2 * cfg.slippage_per_unit
    cost = charges(entry * lot, at_stop * lot)
    risk_lot = loss_unit * lot + cost
    gain_unit = m["premium_at_t1"] - entry - 2 * cfg.slippage_per_unit
    reward_lot = gain_unit * lot - charges(entry * lot, m["premium_at_t1"] * lot)
    remaining = max(daily_limit + min(day.realized, 0.0), 0.0)
    budget = min(cfg.capital * cfg.risk_pct / 100, remaining)
    lots_risk = math.floor(budget / risk_lot) if risk_lot > 0 else 0
    lots_cap = math.floor(cfg.capital * cfg.max_exposure_pct / 100 / (entry * lot)) if entry > 0 else 0
    port_room = max(cfg.capital * cfg.max_portfolio_exposure_pct / 100 - open_exposure, 0.0)
    lots_port = math.floor(port_room / (entry * lot)) if entry > 0 else 0
    lots = max(min(lots_risk, lots_cap, lots_port), 0)
    out.update({"risk_per_lot": round(risk_lot, 2), "reward_per_lot": round(reward_lot, 2),
                "option_rr": round(reward_lot / risk_lot, 2) if risk_lot > 0 else None,
                "premium_per_lot": round(entry * lot, 2), "budget": round(budget, 2), "lots": lots,
                "charges_round_trip": round(cost, 2)})
    per_trade = cfg.capital * cfg.risk_pct / 100
    if lots_risk < 1 and remaining < per_trade and risk_lot <= per_trade:
        # the per-trade budget would fit: what is left of today's loss allowance does not
        out["reasons"].append(f"NO TRADE — DAILY LOSS ALLOWANCE: one lot risks ₹{risk_lot:,.0f}, more than the "
                              f"₹{remaining:,.0f} left of today's ₹{daily_limit:,.0f} loss limit "
                              f"({cfg.max_daily_loss_pct:g}% of capital, ₹{-min(day.realized, 0.0):,.0f} lost so far)")
        out["daily_allowance_left"] = round(remaining, 2)
    elif lots_risk < 1:
        out["reasons"].append(f"NO TRADE — CAPITAL INSUFFICIENT: one lot risks ₹{risk_lot:,.0f}, more than the "
                              f"per-trade budget (₹{per_trade:,.0f}, {cfg.risk_pct:g}% of capital)")
        out["capital_needed"] = round(capital_needed(risk_lot, cfg.risk_pct), -2)
    elif lots_cap < 1:
        out["reasons"].append(f"NO TRADE — CAPITAL INSUFFICIENT: one lot costs ₹{entry * lot:,.0f}, above "
                              f"the {cfg.max_exposure_pct:g}% exposure limit")
    elif lots_port < 1:
        out["reasons"].append(f"portfolio exposure limit: ₹{open_exposure:,.0f} already deployed of "
                              f"{cfg.max_portfolio_exposure_pct:g}% of capital")
    if reward_lot <= 0:
        out["reasons"].append("after spread, slippage and charges the option gains nothing at T1")
    out["ok"] = not out["reasons"]
    if not out["ok"]:
        out["lots"] = 0
    return out


def capital_needed(risk_per_lot: float, risk_pct: float) -> float:
    """Capital at which one lot fits the per-trade budget."""
    return risk_per_lot / (risk_pct / 100) if risk_pct > 0 else math.inf
