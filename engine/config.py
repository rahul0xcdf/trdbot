"""
Engine configuration: config/engine.toml, then environment overrides, then
validation. Invalid configuration stops the service at start-up with a clear
message (never a silent default for money settings).

Env overrides: ENGINE_PROVIDER, ENGINE_CAPITAL, ENGINE_RISK_PCT, WEB_INGEST_URL,
WEB_INGEST_TOKEN, ENGINE_LOCAL_INGEST_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from engine.decision import DecisionConfig
from engine.options.selection import ContractConfig
from engine.paper import PaperConfig
from engine.risk import RiskConfig

# Telegram alert kinds and their defaults. Rahul (11 Dec 2026): setup messages only for paper
# entries, plus exits, the briefing and end of day; WATCH-type alerts stay few and deduplicated.
ALERT_KINDS = {
    "premarket": True, "briefing": True, "midday": True, "eod": True, "weekly": True, "monthly": True,
    "entry": True, "exit": True, "risk": True, "feed": True,
    "zone": True,          # price entering a strong buyer / seller zone (WATCH, once per zone per day)
    "sweep": False,        # liquidity sweep detected (WATCH)
    "reversal": False,     # confirmed reversal setup that did NOT become a paper entry
    "setup": False,        # every other confirmed setup (NO TRADE / WAIT) — off: too many messages
    "invalidated": False,  # a setup you were told about failed (paper exits are always sent)
    "regime": False,
    "iv": True,            # IV expansion / crush warning (thresholds below)
    "oi": False,           # unusual OI movement
    "developing": False,
}

PATH = Path("config/engine.toml")
LOCAL = Path("config/engine.local.toml")     # written by `trdbot config set` / `trdbot setup`; git-ignored


def deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def read_raw(path: Path | str = PATH, local: Path | str | None = LOCAL) -> dict:
    p = Path(path)
    raw = tomllib.loads(p.read_text()) if p.exists() else {}
    if local is not None and Path(local).exists():
        raw = deep_merge(raw, tomllib.loads(Path(local).read_text()))
    return raw


class ConfigError(ValueError):
    pass


@dataclass
class EngineConfig:
    instruments: list[str]
    provider: str
    cycle_seconds: float
    chain_every: float
    futures_every: float
    publish_every: float
    risk: RiskConfig
    contract: ContractConfig
    decision: DecisionConfig
    enabled: set[str]
    local_url: str | None
    hosted_url: str | None
    token: str | None
    telegram: dict = field(default_factory=dict)
    paper: PaperConfig = field(default_factory=PaperConfig)
    alerts: dict = field(default_factory=lambda: dict(ALERT_KINDS))
    thresholds: dict = field(default_factory=dict)
    control_port: int = 8765
    heartbeat_every: float = 30.0
    raw: dict = field(default_factory=dict)

    def public(self) -> dict:
        """Settings safe to show on the website (no capital, no secrets)."""
        return {"instruments": self.instruments, "provider": self.provider, "cycle_seconds": self.cycle_seconds,
                "risk_pct": self.risk.risk_pct, "max_trades_per_day": self.risk.max_trades_per_day,
                "max_consecutive_losses": self.risk.max_consecutive_losses, "min_rr": self.risk.min_rr,
                "max_open_positions": self.risk.max_open_positions,
                "max_spread_pct": self.contract.max_spread_pct, "allow_expiry_day": self.contract.allow_expiry_day,
                "strategies_enabled": sorted(self.enabled), "cross_check": self.decision.cross_check,
                "plan_bias": self.decision.plan_bias,
                "block_validation": list(self.decision.block_validation),
                "paper": {"partial_at_t1": self.paper.partial_at_t1, "breakeven_at_r": self.paper.breakeven_at_r,
                          "flow_extend": self.paper.flow_extend},
                "alerts": dict(self.alerts), "thresholds": dict(self.thresholds),
                "telegram": {"enabled": bool(self.telegram.get("enabled")), "briefing_at": self.telegram.get("briefing_at"),
                             "eod_at": self.telegram.get("eod_at")}}


# Keys the website / supervisor may change (everything else needs config/engine.toml or `trdbot config set`).
EDITABLE_PREFIXES = ("risk.", "paper.", "telegram.alerts.", "telegram.thresholds.", "decision.block_validation",
                     "decision.block_losing_min_trades", "decision.cross_check", "decision.plan_bias", "options.allow_expiry_day",
                     "options.max_spread_pct", "options.max_spread_pts", "options.min_oi_share")
EDITABLE_KEYS = ("telegram.enabled", "telegram.charts", "telegram.premarket_at", "telegram.briefing_at",
                 "telegram.midday_at", "telegram.eod_at", "strategies.enabled", "engine.instruments",
                 "engine.cycle_seconds", "engine.chain_every_seconds", "engine.futures_every_seconds",
                 "engine.publish_every_seconds")


def editable(key: str) -> bool:
    return key in EDITABLE_KEYS or any(key.startswith(p) for p in EDITABLE_PREFIXES)


def apply_dotted(raw: dict, overrides: dict) -> dict:
    """Merge {"risk.capital": 50000, "telegram.alerts.zone": false} into a raw TOML dict (copy)."""
    import copy
    out = copy.deepcopy(raw)
    for key, val in (overrides or {}).items():
        parts = key.split(".")
        d = out
        for p_ in parts[:-1]:
            d = d.setdefault(p_, {})
            if not isinstance(d, dict):
                raise ConfigError(f"cannot set {key}: {p_} is not a section")
        d[parts[-1]] = val
    return out


def load(path: Path | str = PATH, local: Path | str | None = LOCAL, db: dict | None = None) -> EngineConfig:
    """defaults (engine.toml) < laptop overrides (engine.local.toml) < website overrides (Neon ops.system_config)."""
    raw = read_raw(path, local)
    if db:
        bad = [k for k in db if not editable(k)]
        if bad:
            raise ConfigError(f"database config has keys that may not be changed remotely: {bad}")
        raw = apply_dotted(raw, db)
    e, r, o, d, s, pub, tg, ctl, pp = (raw.get(k, {}) for k in ("engine", "risk", "options", "decision", "strategies",
                                                               "publish", "telegram", "control", "paper"))

    def num(v, name, lo, hi):
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise ConfigError(f"{name} must be a number (got {v!r})")
        if not lo <= x <= hi:
            raise ConfigError(f"{name}={x} outside [{lo}, {hi}]")
        return x

    env = os.environ.get
    risk = RiskConfig(
        capital=num(env("ENGINE_CAPITAL") or r.get("capital", 20000), "risk.capital", 1000, 1e9),
        risk_pct=num(env("ENGINE_RISK_PCT") or r.get("risk_pct", 1.0), "risk.risk_pct", 0.05, 10),
        max_daily_loss_pct=num(r.get("max_daily_loss_pct", 3.0), "risk.max_daily_loss_pct", 0.1, 25),
        max_trades_per_day=int(num(r.get("max_trades_per_day", 3), "risk.max_trades_per_day", 1, 20)),
        max_consecutive_losses=int(num(r.get("max_consecutive_losses", 3), "risk.max_consecutive_losses", 1, 20)),
        max_exposure_pct=num(r.get("max_exposure_pct", 60), "risk.max_exposure_pct", 1, 100),
        slippage_per_unit=num(r.get("slippage_per_unit", 0.5), "risk.slippage_per_unit", 0, 50),
        stop_execution_factor=num(r.get("stop_execution_factor", 1.15), "risk.stop_execution_factor", 1, 3),
        min_rr=num(r.get("min_rr", 1.5), "risk.min_rr", 0.5, 10),
        max_portfolio_exposure_pct=num(r.get("max_portfolio_exposure_pct", 80), "risk.max_portfolio_exposure_pct", 1, 100),
        max_open_positions=int(num(r.get("max_open_positions", 1), "risk.max_open_positions", 1, 10)))
    if risk.max_daily_loss_pct < risk.risk_pct:
        raise ConfigError("risk.max_daily_loss_pct must be ≥ risk.risk_pct")
    contract = ContractConfig(
        max_spread_pct=num(o.get("max_spread_pct", 1.0), "options.max_spread_pct", 0.05, 20),
        max_spread_pts=num(o.get("max_spread_pts", 3.0), "options.max_spread_pts", 0.05, 100),
        min_oi_share=num(o.get("min_oi_share", 0.2), "options.min_oi_share", 0, 1),
        allow_expiry_day=bool(o.get("allow_expiry_day", False)),
        hold_minutes=int(num(o.get("hold_minutes", 45), "options.hold_minutes", 1, 375)),
        iv_crush_pts=num(o.get("iv_crush_pts", 1.0), "options.iv_crush_pts", 0, 20),
        r=num(o.get("risk_free_rate", 0.065), "options.risk_free_rate", 0, 0.2),
        q=num(o.get("dividend_yield", 0.012), "options.dividend_yield", 0, 0.1))
    bv = d.get("block_validation", ["REJECTED"])
    if not isinstance(bv, list) or any(x not in ("REJECTED", "INSUFFICIENT EVIDENCE", "UNVALIDATED") for x in bv):
        raise ConfigError("decision.block_validation must be a list of REJECTED | INSUFFICIENT EVIDENCE | UNVALIDATED")
    pb = str(d.get("plan_bias", "with"))
    if pb not in ("with", "not_against", "off"):
        raise ConfigError("decision.plan_bias must be with | not_against | off")
    dec = DecisionConfig(require_live=bool(d.get("require_live", True)), cross_check=bool(d.get("cross_check", True)),
                         contract=contract, block_validation=tuple(bv), plan_bias=pb,
                         block_losing_min_trades=int(num(d.get("block_losing_min_trades", 0),
                                                         "decision.block_losing_min_trades", 0, 1000)))
    paper = PaperConfig(slippage_per_unit=risk.slippage_per_unit,
                        partial_at_t1=bool(pp.get("partial_at_t1", True)),
                        breakeven_at_r=num(pp.get("breakeven_at_r", 1.0), "paper.breakeven_at_r", 0, 10),
                        flow_extend=bool(pp.get("flow_extend", True)))
    al = dict(ALERT_KINDS)
    for k, v in (tg.get("alerts") or {}).items():
        if k not in ALERT_KINDS:
            raise ConfigError(f"unknown telegram.alerts kind {k!r} (known: {', '.join(ALERT_KINDS)})")
        al[k] = bool(v)
    th = {"zone_min_score": 55, "zone_near_atr": 0.08, "iv_change_pts": 2.5, "oi_change_pct": 15.0,
          "max_alerts_per_day": 30, **(tg.get("thresholds") or {})}
    for k in ("zone_min_score", "zone_near_atr", "iv_change_pts", "oi_change_pct", "max_alerts_per_day"):
        num(th[k], f"telegram.thresholds.{k}", 0, 1000)
    from engine import strategies
    enabled = set(s.get("enabled") or [x.id for x in strategies.ALL])
    unknown = enabled - set(strategies.BY_ID)
    if unknown:
        raise ConfigError(f"unknown strategies in config: {sorted(unknown)}")
    insts = [x.upper() for x in e.get("instruments", ["NIFTY", "SENSEX"])]
    bad = [x for x in insts if x not in ("NIFTY", "SENSEX")]
    if bad:
        raise ConfigError(f"instruments out of scope: {bad} (NIFTY / SENSEX only)")
    prov = (env("ENGINE_PROVIDER") or e.get("provider", "none")).lower()
    if prov not in ("groww", "kite", "none", "yahoo"):
        raise ConfigError(f"engine.provider must be groww | kite | none (got {prov!r})")
    return EngineConfig(
        instruments=insts, provider=prov, cycle_seconds=num(e.get("cycle_seconds", 20), "engine.cycle_seconds", 2, 300),
        chain_every=num(e.get("chain_every_seconds", 90), "engine.chain_every_seconds", 10, 900),
        futures_every=num(e.get("futures_every_seconds", 60), "engine.futures_every_seconds", 10, 900),
        publish_every=num(e.get("publish_every_seconds", 30), "engine.publish_every_seconds", 5, 600),
        risk=risk, contract=contract, decision=dec, enabled=enabled, paper=paper, alerts=al, thresholds=th,
        local_url=(env("ENGINE_LOCAL_INGEST_URL") or pub.get("local_ingest_url")) if pub.get("local", True) else None,
        hosted_url=env("WEB_INGEST_URL") if pub.get("hosted", True) else None,
        token=env("WEB_INGEST_TOKEN") or env("INGEST_TOKEN"),
        telegram={**tg, "token": env("TELEGRAM_BOT_TOKEN"), "chat_id": env("TELEGRAM_CHAT_ID")},
        control_port=int(num(ctl.get("port", 8765), "control.port", 1024, 65535)),
        heartbeat_every=num(e.get("heartbeat_seconds", 30), "engine.heartbeat_seconds", 5, 300), raw=raw)
