"""Integration: decision paths, paper lifecycle + recovery, Telegram policy, reports, charts, and the full
service loop offline (fake providers, memory store) — research mode can never produce a BUY."""

from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from engine import config as cfgmod
from engine import context as cx
from engine import decision, reports, risk, state as st
from engine.backtest.data import History, ReplayHub
from engine.clock import IST, Calendar
from engine.db.memstore import MemoryStore
from engine.market_data import candles
from engine.market_data.providers.base import Capabilities, Provider
from engine.options import pricing
from engine.paper import PaperBook, PaperConfig
from engine.strategies.base import Setup
from engine.types import BarSet, ChainSnapshot, DataStatus, OptionLeg, Quote
from tests.qengine import synth

T = pd.Timestamp("2026-12-10 11:00", tz=IST)


@pytest.fixture(autouse=True)
def _dry(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "1")


def _ctx(t=T):
    b5, h1, d1 = synth.history(30)
    h = History("NIFTY", b5, h1, d1, "synthetic")
    ctx = cx.build(ReplayHub(h, status_today=DataStatus.LIVE).frames(t), t)
    ctx.liquidity = {"events": [], "buy_side": [], "sell_side": []}
    ctx.options = None
    return ctx


def _chain(spot: float, now, expiry="2026-12-15", status=DataStatus.LIVE):
    t = pricing.years_to_expiry(expiry, now)
    atm = round(spot / 50) * 50
    legs = []
    for k in range(int(atm - 1000), int(atm + 1050), 50):
        for kind in ("CE", "PE"):
            p = pricing.price(spot, k, t, 0.13, kind)
            if p < 1:
                continue
            legs.append(OptionLeg(float(k), kind, symbol=f"N{k}{kind}", ltp=round(p, 1), bid=round(p - 0.25, 2),
                                  ask=round(p + 0.25, 2), volume=10000, oi=500000))
    return ChainSnapshot("NIFTY", expiry, spot, legs, "test", status, now)


def _setup(ctx, strategy="FAILED_BREAKDOWN_RECOVERY", direction="BULLISH"):
    bar = ctx.today5.index[-1]
    e = float(ctx.today5["Close"].iloc[-1])
    g = 1 if direction == "BULLISH" else -1
    return Setup(instrument="NIFTY", strategy=strategy, direction=direction, stage="CONFIRMED", t=ctx.t.isoformat(),
                 trigger="test trigger", entry_zone={"lo": e - 5, "hi": e + 5}, entry=e, confirm_t=bar.isoformat(), fresh=True,
                 stop={"price": e - g * 30, "basis": "test"},
                 targets=[{"price": e + g * 90, "basis": "zone"}, {"price": e + g * 140, "basis": "zone"}],
                 risk_pts=30.0, rr=3.0, key=f"NIFTY|{strategy}|{direction}|2026-12-10|test")


def _results(s, family="reversal"):
    return [{"strategy": s.strategy, "family": family, "eligible": True, "why": "", "setups": [s]}]


BIG = risk.RiskConfig(capital=10_000_000, risk_pct=1.0)


# ── decision paths ────────────────────────────────────────────────────────────

def test_research_or_delayed_data_never_produces_a_buy():
    ctx = _ctx()
    s = _setup(ctx)
    for status in ("DELAYED", "HISTORICAL", "CACHED", "UNAVAILABLE"):
        d = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()), risk_cfg=BIG,
                            day=risk.DayState(), data_quality={"status": status})
        assert d["decision"] != "BUY CE" and all(x["status"] not in ("BUY CE", "BUY PE") for x in d["signals"])
        assert d["signals"][0]["state"] == "CONFIRMED"


def test_live_data_with_every_gate_passing_is_a_paper_buy_with_evidence():
    ctx = _ctx()
    s = _setup(ctx)
    d = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()), risk_cfg=BIG,
                        day=risk.DayState(), data_quality={"status": "LIVE"})
    sig = d["signals"][0]
    assert sig["status"] == "BUY CE" and sig["state"] == "BUY CE", sig["reasons"]
    assert sig["validation"] == "UNVALIDATED"
    names = [g["gate"] for g in sig["gates"]]
    for gname in ("PRICE CONFIRMATION", "BACKTEST", "HIGHER TIMEFRAME", "ZONE", "VOLUME", "LIQUIDITY", "RISK/REWARD",
                  "OPTIONS CHAIN", "CONTRACT LIQUIDITY", "IV & GREEKS", "RISK GATE"):
        assert gname in names
    vol = next(g for g in sig["gates"] if g["gate"] == "VOLUME")
    assert "usual volume" in vol["detail"]                                # synthetic data carries real volume
    assert "supporting" in sig["evidence"] and "note" in sig["evidence"]
    ctx.indicators["rvol_5m"] = None                                       # an index without traded volume
    d2 = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()), risk_cfg=BIG,
                         day=risk.DayState(), data_quality={"status": "LIVE"})
    vol2 = next(g for g in d2["signals"][0]["gates"] if g["gate"] == "VOLUME")
    assert vol2["ok"] is None and "no real volume" in vol2["detail"]       # unavailable is said, not passed silently


def test_rejected_strategy_is_blocked_and_capital_insufficient_says_so():
    ctx = _ctx()
    s = _setup(ctx)
    lab = {s.strategy: {"NIFTY": {"verdict": "REJECTED", "trades": 50, "expectancy_r": -0.1}}}
    d = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()), risk_cfg=BIG,
                        day=risk.DayState(), data_quality={"status": "LIVE"}, lab=lab)
    sig = d["signals"][0]
    assert sig["status"] == "NO TRADE" and sig["validation"] == "REJECTED"
    assert any(g["gate"] == "BACKTEST" and g["ok"] is False for g in sig["gates"])
    small = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()),
                            risk_cfg=risk.RiskConfig(capital=20000, risk_pct=1.0), day=risk.DayState(),
                            data_quality={"status": "LIVE"})
    assert small["signals"][0]["status"] == "NO TRADE"
    assert any("CAPITAL INSUFFICIENT" in r for r in small["signals"][0]["reasons"])


def test_expiring_contract_is_rejected_but_next_week_is_chosen_by_the_hub():
    from engine.options.selection import choose_expiry
    xs = ["2026-12-15", "2026-12-22", "2026-12-29"]
    assert choose_expiry(xs, date(2026, 12, 15), 1) == "2026-12-22"      # expiry day → next week
    assert choose_expiry(xs, date(2026, 12, 14), 1) == "2026-12-15"
    assert choose_expiry(xs, date(2026, 12, 15), 0) == "2026-12-15"      # allow_expiry_day


def test_circuit_breaker_and_open_position_limits():
    ce = {"model": {"entry_premium": 100.0, "premium_at_stop": 80.0, "premium_at_t1": 150.0}}
    d = risk.DayState(circuit_breaker=True)
    r = risk.check(BIG, d, "NIFTY", ce, 65, 2.0)
    assert not r["ok"] and any("circuit breaker" in x for x in r["reasons"])
    r = risk.check(BIG, risk.DayState(open_positions={"SENSEX": "x"}), "NIFTY", ce, 65, 2.0)
    assert not r["ok"] and any("max open positions" in x for x in r["reasons"])


# ── paper lifecycle ───────────────────────────────────────────────────────────

def _sig(lots=2, entry=25000.0):
    return {"id": "S1", "key": "NIFTY|X|BULLISH|2026-12-10|1", "instrument": "NIFTY", "strategy": "X", "direction": "BULLISH",
            "entry": entry, "stop_loss": {"price": entry - 30}, "targets": [{"price": entry + 60}, {"price": entry + 120}],
            "contract": {"preferred": {"symbol": "NIFTY26D1525000CE", "strike": 25000.0, "kind": "CE", "bid": 119.5,
                                       "ask": 120.0, "iv": 13.0, "delta": 0.55}, "expiry": "2026-12-15"},
            "risk": {"ok": True, "lots": lots, "risk_per_lot": 1500.0}, "data_quality": {"status": "LIVE"}}


def test_paper_entry_refused_without_a_durable_store():
    book = PaperBook(MemoryStore(), now=datetime(2026, 12, 10, 10, 5, tzinfo=IST))
    assert book.open_desk(_sig(), datetime(2026, 12, 10, 10, 5, tzinfo=IST)) is None
    assert "refused" in book.last_refusal


def test_paper_partial_at_t1_trail_then_exit_and_restart_recovery():
    store = MemoryStore(allow_paper=True)
    t0 = datetime(2026, 12, 10, 10, 5, tzinfo=IST)
    book = PaperBook(store, PaperConfig(slippage_per_unit=0.5), now=t0)
    pos = book.open_desk(_sig(lots=2), t0)
    assert pos and pos["entry_premium"] == 120.5 and pos["qty"] == 130     # ask + slippage
    assert book.open_desk(_sig(lots=2), t0) is None                       # duplicate prevented
    # restart: the open position is restored from the store
    book2 = PaperBook(store, PaperConfig(), now=t0 + timedelta(minutes=5))
    assert [p["id"] for p in book2.open_positions()] == [pos["id"]] and book2.day.trades == 1
    ch = _chain(25065.0, t0 + timedelta(minutes=20))
    ev = book2.manage("NIFTY", 25065, 25066, 25040, t0 + timedelta(minutes=20), ch)
    assert ev and ev[0]["partial"] and ev[0]["open_qty"] == 65
    p = book2.open_positions()[0]
    assert p["stop_spot"] >= p["entry_spot"]                              # trailed after T1
    ev2 = book2.manage("NIFTY", p["stop_spot"] - 1, p["stop_spot"] + 2, p["stop_spot"] - 1, t0 + timedelta(minutes=40), ch)
    assert ev2 and not ev2[0]["partial"] and ev2[0]["status"] == "closed" and ev2[0]["exit_reason"] == "trail"
    assert len(store.execs) == 3                                          # entry + partial + final
    assert all(e["price_source"] in ("ask", "bid", "model") for e in store.execs)
    assert store.days["2026-12-10"]["realized"] == pytest.approx(book2.day.realized)


def test_exit_during_database_outage_is_kept_pending_then_persisted():
    store = MemoryStore(allow_paper=True)
    t0 = datetime(2026, 12, 10, 10, 5, tzinfo=IST)
    book = PaperBook(store, now=t0)
    pos = book.open_desk(_sig(lots=1), t0)
    store.fail_writes = True
    ev = book.manage("NIFTY", 24960, 25001, 24960, t0 + timedelta(minutes=10), None)
    assert ev[0]["exit_reason"] == "stop" and book.pending and ev[0].get("persist_error")
    assert store.positions[pos["id"]]["status"] == "open"                 # not pretended
    store.fail_writes = False
    book.retry_pending()
    assert not book.pending and store.positions[pos["id"]]["status"] == "closed"


# ── reports / charts / Telegram policy ───────────────────────────────────────

def _state(ctx=None):
    ctx = ctx or _ctx(pd.Timestamp("2026-12-10 15:20", tz=IST))
    d = decision.decide(ctx, [], risk_cfg=BIG, day=risk.DayState(), data_quality={"status": "DELAYED"})
    return st.instrument_state(ctx, d)


def _house_rules(text, limit=2600):
    import re
    assert len(text) <= limit
    plain = re.sub(r"<[^>]+>", "", text).lower()
    for w in ("capital", "website", "http", "www.", "dashboard", "% of"):
        assert w not in plain, w


def test_reports_follow_the_house_rules():
    s = _state()
    states = {"NIFTY": s, "SENSEX": s}
    now = datetime(2026, 12, 11, 8, 45, tzinfo=IST)
    pre = reports.premarket_text(states, reports.gather_context(now, fetch=False), now)
    _house_rules(pre)
    assert "BUY" not in pre and "map, not a call" in pre.lower()
    _house_rules(reports.premarket_caption("NIFTY", s), 1024)
    paper = {"desk_today": [], "forward_today": []}
    for txt in (reports.opening_text(states, now), reports.midday_text(states, paper, now),
                reports.eod_text(states, paper, now), reports.weekly_text([], [], now), reports.monthly_text({}, [], now)):
        _house_rules(txt)
    sc = reports.scenarios(s)
    for side in ("bullish", "bearish"):
        x = sc.get(side)
        if x:
            assert {"trigger", "confirmation", "entry_area", "stop", "t1", "t2", "invalidation", "rr", "evidence",
                    "cancel_if"} <= set(x)


def test_chart_images_render_from_the_published_state():
    from engine import charts
    s = _state()
    for mode in ("premarket", "live"):
        png = charts.render(s, mode)
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 20000
    sig = {"strategy": "REVERSAL_CONFIRMATION", "direction": "BULLISH", "state": "BUY CE", "entry": s["price"],
           "stop_loss": {"price": s["price"] - 30}, "targets": [{"price": s["price"] + 60}, {"price": s["price"] + 100}],
           "entry_zone": {"lo": s["price"] - 20, "hi": s["price"] - 5}, "confirm_t": None}
    assert charts.render(s, "signal", sig)[:4] == b"\x89PNG"


class FakeHistory(Provider):
    id = "fake"
    caps = Capabilities(intraday_history=True)

    def __init__(self, b5, h1, d1):
        self.data = {"5m": b5, "1h": h1, "1d": d1}

    def candles(self, instrument, timeframe, start, end):
        df = self.data.get(timeframe)
        if df is None:
            return self.unavailable(instrument, timeframe, "n/a")
        cut = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
        return BarSet(instrument, timeframe, cut, self.id, DataStatus.DELAYED, datetime.now(IST))


def _service(monkeypatch, store):
    b5, h1, d1 = synth.history(30)
    hist = FakeHistory(b5, h1, d1)
    cfg = cfgmod.load()
    cfg.instruments = ["NIFTY"]
    cfg.local_url = cfg.hosted_url = None
    cfg.telegram = {**cfg.telegram, "enabled": True, "token": None, "chat_id": None, "charts": False}
    from engine.service.runner import EngineService
    return EngineService(cfg, store=store, providers=(None, hist, None, ["test"]),
                         calendar=Calendar({}, {}, "test"))


def test_full_cycle_offline_research_mode_persists_and_never_buys(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=IST)
    svc.hub.sync_history("NIFTY", now, full=True)
    svc.cycle(now, force=True)
    s = svc.states["NIFTY"]
    assert s["status"] in ("DELAYED", "HISTORICAL")
    assert all(x["status"] not in ("BUY CE", "BUY PE") for x in s["decision"]["signals"])
    assert {"indicators", "profile", "liquidity", "options"} <= set(s)
    assert "engine" in store.documents and store.zones                       # state + zone ledger persisted
    assert not store.positions


def test_telegram_policy_dedupe_and_daily_cap(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    now = datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    assert svc.notify("setup", "k-setup", "x", now) is False                 # off by default
    assert svc.notify("entry", "k-entry", "x", now) is True
    assert svc.notify("entry", "k-entry", "x", now) is False                 # sent once
    svc.cfg.thresholds["max_alerts_per_day"] = 1
    assert svc.notify("zone", "z1", "x", now) is True
    assert svc.notify("zone", "z2", "x", now) is False and store.alerts["z2"]["status"] == "suppressed"
