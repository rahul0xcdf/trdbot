"""Engine unit tests: candles, quality, pivots, zones, no look-ahead, options, risk, decision, signals, Telegram."""

from __future__ import annotations

import math
from datetime import date, datetime

import pandas as pd
import pytest

from engine import context as cx
from engine import decision, risk, signals, strategies
from engine.backtest.data import History, ReplayHub
from engine.clock import IST, Calendar
from engine.market_data import candles, quality
from engine.options import pricing, selection
from engine.structure import pivots, zones
from engine.types import BarSet, ChainSnapshot, DataStatus, OptionLeg
from tests.qengine import synth


def ts(s):
    return pd.Timestamp(s, tz=IST)


# ── candles ──────────────────────────────────────────────────────────────────

def test_resample_anchors_at_915_and_last_hour_is_short():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25100)])
    h1 = candles.resample(d, "1h")
    assert h1.index[0] == ts("2026-12-10 09:15")
    assert h1.index[-1] == ts("2026-12-10 15:15")
    assert len(h1) == 7
    b4 = candles.bars_4h(d)
    assert list(b4.index) == [ts("2026-12-10 09:15"), ts("2026-12-10 13:15")]
    assert b4["High"].iloc[0] == d[d.index < ts("2026-12-10 13:15")]["High"].max()


def test_closed_only_drops_the_forming_bar_any_time_unit():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25100)])
    for unit in ("ns", "us", "s"):
        dd = d.copy()
        dd.index = dd.index.as_unit(unit)
        c = candles.closed_only(candles.resample(dd, "15m"), "15m", ts("2026-12-10 09:40"))
        assert list(c.index) == [ts("2026-12-10 09:15")]          # 09:30 bar closes at 09:45
        c5 = candles.closed_only(dd, "5m", ts("2026-12-10 09:40"))
        assert c5.index[-1] == ts("2026-12-10 09:35")


def test_tick_builder_emits_closed_minutes_and_counts_out_of_order():
    tb = candles.TickBuilder()
    t0 = datetime(2026, 12, 10, 9, 15, 5, tzinfo=IST)
    assert tb.add(t0, 100.0) == []
    assert tb.add(t0.replace(second=30), 101.0) == []
    out = tb.add(t0.replace(minute=16, second=1), 99.0)
    assert len(out) == 1 and out[0]["High"] == 101.0 and out[0]["Close"] == 101.0
    assert tb.add(t0.replace(second=40), 98.0) == [] and tb.out_of_order == 1
    tb.add(t0.replace(minute=16, second=9), 99.5)
    tb.add(t0.replace(minute=16, second=9), 99.5)        # the same tick twice in a row
    assert tb.duplicates == 1


# ── quality ──────────────────────────────────────────────────────────────────

def _cal():
    return Calendar(holidays={date(2026, 12, 25): "Christmas"}, special={}, source="test")


def test_quality_flags_stale_gap_ohlc_and_holiday():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25100)])
    upto = d[d.index < ts("2026-12-10 11:00")]
    gappy = upto.drop(upto.index[10:14])
    bad = gappy.copy()
    bad.iloc[-1, bad.columns.get_loc("High")] = bad["Low"].iloc[-1] - 5
    bs = BarSet("NIFTY", "5m", bad, "test", DataStatus.LIVE, datetime(2026, 12, 10, 11, 30, tzinfo=IST))
    q = quality.check_bars(bs, datetime(2026, 12, 10, 11, 30, tzinfo=IST), _cal())
    codes = {i.code for i in q.issues}
    assert {"stale", "gap", "ohlc"} <= codes
    assert q.blocking and q.status is DataStatus.UNAVAILABLE
    assert _cal().phase(datetime(2026, 12, 25, 10, 0, tzinfo=IST)) == "closed"
    assert _cal().phase(datetime(2026, 12, 10, 10, 0, tzinfo=IST)) == "open"
    assert _cal().phase(datetime(2026, 12, 10, 15, 40, tzinfo=IST)) == "post"


def test_quality_missing_option_strikes():
    now = datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    legs = [OptionLeg(25050.0, "CE", bid=10, ask=11, oi=100, volume=5)]
    ch = ChainSnapshot("NIFTY", "2026-12-15", 25000.0, legs, "test", DataStatus.LIVE, now)
    q = quality.check_chain(ch, 25000.0, 50, now)
    assert q.blocking and any(i.code == "missing_strikes" for i in q.issues)


# ── structure ────────────────────────────────────────────────────────────────

def test_pivots_confirmed_only_and_developing_separate():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (60, 25150), (120, 25050), (180, 25200), (240, 25080),
                                                   (300, 25250), (375, 25240)], noise=1.0)
    s = pivots.analyse(d, "5m", k=2)
    n = len(d)
    assert all(p["confirmed_i"] <= n - 1 and p["confirmed_i"] - p["i"] >= 2 for p in s.pivots if not p.get("seed"))
    assert s.label == "BULLISH"
    assert all(x["needs_bars"] >= 1 for x in s.developing)


def _hist(last_day=None, n=30):
    b5, h1, d1 = synth.history(n, last_day=last_day)
    return History("NIFTY", b5, h1, d1, "synthetic")


def test_zones_have_provenance_and_invalidation():
    h = _hist()
    rh = ReplayHub(h)
    t = pd.Timestamp(h.b5.index[-1]) + pd.Timedelta(minutes=5)
    ctx = cx.build(rh.frames(t), t)
    zb = ctx.zones
    assert zb["zones"], "no zones built"
    for z in zb["zones"]:
        assert z.lo < z.hi and z.evidence and z.invalidation and z.id
        assert all(e.source for e in z.evidence)
    for z in zb["support"]:
        assert z.mid <= ctx.price
    for z in zb["resistance"]:
        assert z.mid > ctx.price


def test_reactions_count_one_continuous_move_once():
    idx = pd.date_range("2026-12-10 09:15", periods=12, freq="15min", tz=IST)
    # price dips into 100–102 three times in one leg without leaving by `move`, then rallies once
    closes = [110, 104, 101.5, 103, 101, 103.5, 101.2, 112, 115, 116, 117, 118]
    df = pd.DataFrame({"Open": closes, "High": [c + 0.5 for c in closes], "Low": [c - 0.6 for c in closes],
                       "Close": closes}, index=idx)
    r, b, _ = zones.reactions(df, 100, 102, move=8, buf=1)
    assert len(r) == 1 and not b


def test_no_lookahead_prefix_consistency():
    """Setups found at time t must be identical whether or not later candles exist."""
    last = synth.day_path(date(2026, 12, 10), 25300, [(0, 25300), (30, 25390), (90, 25250), (200, 25180), (375, 25120)], seed=5)
    full = _hist(last_day=last)
    t = ts("2026-12-10 12:00")
    cut = History("NIFTY", full.b5[full.b5.index < t], full.h1[full.h1.index < t], full.d1, "synthetic")
    a = cx.build(ReplayHub(full).frames(t), t)
    b = cx.build(ReplayHub(cut).frames(t), t)
    ka = sorted((s.key, s.stage, s.entry) for r in strategies.evaluate_all(a) for s in r["setups"])
    kb = sorted((s.key, s.stage, s.entry) for r in strategies.evaluate_all(b) for s in r["setups"])
    assert ka == kb
    assert [(z.lo, z.hi) for z in a.zones["zones"]] == [(z.lo, z.hi) for z in b.zones["zones"]]


# ── options ──────────────────────────────────────────────────────────────────

def test_black_scholes_textbook_and_parity():
    c = pricing.price(42, 40, 0.5, 0.2, "CE", r=0.10, q=0.0)
    p = pricing.price(42, 40, 0.5, 0.2, "PE", r=0.10, q=0.0)
    assert abs(c - 4.76) < 0.01 and abs(p - 0.81) < 0.01
    assert abs((c - p) - (42 - 40 * math.exp(-0.05))) < 1e-9


def test_greeks_match_finite_differences_and_iv_roundtrip():
    s, k, t, v = 25000.0, 25100.0, 5 / 365, 0.14
    g = pricing.greeks(s, k, t, v, "CE")
    h = 1.0
    d_num = (pricing.price(s + h, k, t, v, "CE") - pricing.price(s - h, k, t, v, "CE")) / (2 * h)
    g_num = (pricing.price(s + h, k, t, v, "CE") - 2 * pricing.price(s, k, t, v, "CE") + pricing.price(s - h, k, t, v, "CE")) / h ** 2
    assert abs(g["delta"] - d_num) < 1e-3 and abs(g["gamma"] - g_num) < 1e-5
    px = pricing.price(s, k, t, v, "PE")
    assert abs(pricing.implied_vol(px, s, k, t, "PE") - v) < 1e-4


def _chain(spread=0.5, expiry="2026-12-15", status=DataStatus.LIVE, now=None):
    now = now or datetime(2026, 12, 10, 10, 30, tzinfo=IST)
    legs = []
    spot = 25000.0
    t = pricing.years_to_expiry(expiry, now)
    for k in range(24500, 25550, 50):
        for kind in ("CE", "PE"):
            p = pricing.price(spot, k, t, 0.13, kind)
            legs.append(OptionLeg(float(k), kind, symbol=f"N{k}{kind}", ltp=round(p, 1), bid=round(p - spread / 2, 1),
                                  ask=round(p + spread / 2, 1), volume=10000, oi=500000))
    return ChainSnapshot("NIFTY", expiry, spot, legs, "test", status, now)


def test_contract_selection_rejects_wide_spread_and_expiry_day():
    now = datetime(2026, 12, 10, 10, 30, tzinfo=IST)
    ok = selection.evaluate(_chain(), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)
    assert ok["status"] == "OK" and ok["preferred"]["label"] in ("ATM", "1-ITM")
    wide = selection.evaluate(_chain(spread=8.0), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)
    assert wide["status"] == "REJECTED"
    expd = selection.evaluate(_chain(expiry="2026-12-10"), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)
    assert expd["status"] == "REJECTED" and any("expiry-day" in r for r in expd["reasons"])
    delayed = selection.evaluate(_chain(status=DataStatus.DELAYED), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)
    assert delayed["status"] == "REJECTED"


# ── risk ─────────────────────────────────────────────────────────────────────

def test_insufficient_capital_never_rounds_up():
    now = datetime(2026, 12, 10, 10, 30, tzinfo=IST)
    ce = selection.evaluate(_chain(), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)["preferred"]
    small = risk.check(risk.RiskConfig(capital=20000, risk_pct=1.0), risk.DayState(), "NIFTY", ce, 65, 2.0)
    assert not small["ok"] and small["lots"] == 0
    assert any("CAPITAL INSUFFICIENT" in r for r in small["reasons"])
    big = risk.check(risk.RiskConfig(capital=1_000_000, risk_pct=1.0), risk.DayState(), "NIFTY", ce, 65, 2.0)
    assert big["ok"] and big["lots"] >= 1
    assert big["lots"] * big["risk_per_lot"] <= big["budget"] + 1e-6


def test_daily_loss_and_streak_gates():
    now = datetime(2026, 12, 10, 10, 30, tzinfo=IST)
    ce = selection.evaluate(_chain(), "BULLISH", 25000, 25000, 24960, 25080, 50, 65, now)["preferred"]
    cfg = risk.RiskConfig(capital=1_000_000, risk_pct=1.0, max_daily_loss_pct=2.0)
    assert not risk.check(cfg, risk.DayState(realized=-25000), "NIFTY", ce, 65, 2.0)["ok"]
    assert not risk.check(cfg, risk.DayState(consecutive_losses=3), "NIFTY", ce, 65, 2.0)["ok"]
    assert not risk.check(cfg, risk.DayState(open_positions={"NIFTY": "x"}), "NIFTY", ce, 65, 2.0)["ok"]


# ── signals / decision ───────────────────────────────────────────────────────

def test_signal_validation_blocks_buy_without_gates():
    base = {k: None for k in signals.REQUIRED}
    base.update(id="x", instrument="NIFTY", strategy="S", direction="BULLISH", market_regime="TRENDING",
                timeframe_context={}, entry_zone={}, confirmation=[], stop_loss={"price": 1}, targets=[],
                invalidation=[], risk_reward=2.0, confidence={}, status="BUY CE", stage="CONFIRMED", reasons=[],
                gates=[], data_quality={"status": "LIVE"}, generated_at="t", entry=1)
    with pytest.raises(signals.SignalError):
        signals.validate(base)
    base.update(instrument="BANKNIFTY", status="WAIT")
    with pytest.raises(signals.SignalError):
        signals.validate(base)
