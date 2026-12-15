"""
Order flow from index-futures volume (engine/analytics/orderflow.py), the volume-zone strategy, the
flow-scaled R:R floor and the paper book's T1 roll — the fixes after the 14 Dec 2026 session, where a
bullish opening-range-failure long (10:15) was taken with sellers in control and its target sat inside the
morning's selling; the trades that worked were the absorption at 25,800 and the rejection under 25,900.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd

from engine import context as cx
from engine.analytics import orderflow as of
from engine.backtest.data import History, ReplayHub
from engine.clock import IST
from engine.db.memstore import MemoryStore
from engine.paper import PaperBook, PaperConfig
from engine.strategies.volume import VolumeZoneReversal
from engine.types import DataStatus
from tests.qengine import synth
from tests.qengine.test_service import _sig


def _bars(rows, start="2026-12-14 09:15"):
    t0 = pd.Timestamp(start, tz=IST)
    idx = pd.DatetimeIndex([t0 + pd.Timedelta(minutes=5 * i) for i in range(len(rows))])
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx).astype(float)


# ── volume onto index candles ────────────────────────────────────────────────

def test_delta_is_signed_by_where_the_candle_closes():
    df = _bars([(100, 110, 100, 110, 50), (110, 110, 100, 100, 40), (100, 110, 100, 105, 30), (100, 100, 100, 100, 9)])
    assert of.bar_delta(df).tolist() == [50.0, -40.0, 0.0, 0.0]


def test_attach_futures_brings_volume_and_one_minute_delta_onto_index_bars():
    idx = _bars([(25000, 25010, 24990, 25005, 0), (25005, 25020, 25000, 25015, 0)])
    fut = idx.copy()
    fut[["Open", "High", "Low", "Close"]] += 70                         # futures trade at a premium
    fut["Volume"] = [1000.0, 500.0]
    t0 = idx.index[0]
    m1 = pd.DataFrame({"Open": [1] * 5, "High": [2] * 5, "Low": [0] * 5, "Close": [2, 2, 2, 0, 1],
                       "Volume": [100.0] * 5}, index=[t0 + pd.Timedelta(minutes=i) for i in range(5)])
    out = of.attach_futures(idx, fut, m1)
    assert out["Volume"].tolist() == [1000.0, 500.0]
    assert out["Delta"].iloc[0] == 200.0                                # Σ 1-min deltas: +100+100+100−100+0
    assert out["Delta"].iloc[1] == of.bar_delta(fut).iloc[1]            # no complete 1-min set: the 5-min bar
    assert out["W"].tolist() == [1000.0, 500.0]                          # VWAP weights = futures volume


def test_a_session_without_futures_volume_keeps_equal_vwap_weights():
    idx = _bars([(1, 2, 0, 1, 0)] * 3)
    fut = _bars([(1, 2, 0, 1, 7)] * 3, start="2026-12-11 09:15")        # another day only
    out = of.attach_futures(idx, fut)
    assert out["Volume"].sum() == 0 and out["W"].tolist() == [1.0, 1.0, 1.0]


def test_relative_volume_skips_sessions_before_the_contract_was_the_front_month():
    rows = []
    for d, v in (("2026-12-08", 10.0), ("2026-12-09", 1000.0), ("2026-12-10", 1000.0), ("2026-12-11", 1000.0),
                 ("2026-12-14", 1500.0)):
        rows.append(_bars([(1, 2, 0, 1, v)] * 3, start=f"{d} 09:15"))
    b5 = pd.concat(rows)
    rv = of.rvol_series(b5, pd.Timestamp("2026-12-14").date())
    assert rv.round(2).tolist() == [1.5, 1.5, 1.5]                       # the thin 8 Dec session is ignored


# ── zones ────────────────────────────────────────────────────────────────────

def test_a_turn_on_heavy_volume_becomes_a_seller_zone_only_after_price_moved_away():
    day = _bars([(100, 105, 98, 104, 10), (104, 112, 103, 110, 10), (110, 130, 109, 112, 30), (112, 113, 100, 101, 20),
                 (101, 102, 90, 92, 10)])
    rv = pd.Series([0.5, 0.5, 2.0, 1.5, 1.0], index=day.index)          # only the turn traded heavy
    z = of.turns(day, rv, atr_d=100)                                     # react = 12 pts
    assert [(x["side"], x["hi"]) for x in z] == [("SELLERS", 130.0)]
    assert z[0]["lo"] == 112.0                                           # body top of the turn candle
    assert of.turns(day.iloc[:4], rv.iloc[:4], atr_d=100) == []          # 2 candles after + the move: no look-ahead
    quiet = pd.Series(0.5, index=day.index)
    assert of.turns(day, quiet, atr_d=100) == []                         # no volume, no zone


def test_required_rr_scales_with_who_controls_the_session():
    sellers = {"available": True, "pressure": "SELLERS", "recent_pressure": "BUYERS"}
    assert of.required_rr(sellers, "BULLISH", 1.5)[0] == 2.0             # against the flow: more reward needed
    assert of.required_rr(sellers, "BEARISH", 1.5)[0] == 1.5             # with it, but the last 30 min against
    assert of.required_rr({**sellers, "recent_pressure": "SELLERS"}, "BEARISH", 1.5)[0] == 1.2
    assert of.required_rr({"available": False}, "BULLISH", 1.5)[0] == 1.5


def test_the_opposite_sides_volume_zone_is_the_first_target():
    from engine.strategies.base import targets
    flow = {"available": True, "zones": [{"side": "SELLERS", "lo": 25927.0, "hi": 25950.0, "why": "09:40 turn"}],
            "hvn": []}
    ctx = SimpleNamespace(zones={"zones": []}, flow=flow)
    tg, rr, _ = targets(ctx, "BULLISH", 25917.9, 47.08, 1.5)             # the 14 Dec 10:15 long
    assert tg[0]["price"] == 25927.0 and "seller volume zone" in tg[0]["basis"] and rr < 0.5


# ── the strategy ─────────────────────────────────────────────────────────────

def _absorption_day():
    d = synth.sessions(25)[-1]
    df = synth.day_path(d, 25000, [(0, 25000), (165, 24880), (375, 24900)], noise=2.0, seed=3)
    df = df[df.index < pd.Timestamp(datetime(d.year, d.month, d.day, 12, 15), tz=IST)].copy()
    df["Volume"] = 1000.0
    lo = float(df["Low"].min())
    # 12:00 and 12:05: heavy selling into new lows; 12:10 holds the low and closes in its upper part
    climax = [(lo + 10, lo + 12, lo - 12, lo - 10, 6000.0), (lo - 10, lo - 6, lo - 20, lo - 18, 5000.0),
              (lo - 18, lo - 2, lo - 21, lo - 5, 2500.0)]
    for t, row in zip([pd.Timestamp(datetime(d.year, d.month, d.day, 12, m), tz=IST) for m in (0, 5, 10)], climax):
        df.loc[t] = row
    return df.sort_index(), lo - 21


def _ctx_with_futures(last_day):
    b5, h1, d1 = synth.history(25, last_day=last_day)
    b5 = b5.copy()
    b5.loc[b5.index.date < last_day.index[0].date(), "Volume"] = 1000.0
    fut = b5[["Open", "High", "Low", "Close", "Volume"]].copy()
    idx = b5.assign(Volume=0.0)
    h = History("NIFTY", of.attach_futures(idx, fut), h1, d1, "test")
    t = last_day.index[-1] + pd.Timedelta(minutes=5)
    return cx.build(ReplayHub(h, status_today=DataStatus.LIVE).frames(t), t)


def test_absorption_at_a_new_low_is_a_bullish_volume_zone_reversal():
    day, low = _absorption_day()
    ctx = _ctx_with_futures(day)
    assert ctx.real_volume and ctx.flow["available"] and ctx.flow["absorption"]["side"] == "BUYERS"
    setups = VolumeZoneReversal().evaluate(ctx)
    s = [x for x in setups if x.direction == "BULLISH"][0]
    assert s.stage == "CONFIRMED" and s.fresh and s.stop["price"] < low and s.volume_x >= of.CLIMAX_RVOL


def test_without_futures_volume_the_strategy_is_not_eligible():
    b5, h1, d1 = synth.history(25)
    h = History("NIFTY", b5.assign(Volume=0.0), h1, d1, "test")
    t = b5.index[-1] + pd.Timedelta(minutes=5)
    ctx = cx.build(ReplayHub(h).frames(t), t)
    ok, why = VolumeZoneReversal().eligible(ctx)
    assert not ok and "volume" in why and ctx.flow["available"] is False


# ── decision: a numpy boolean can never pass a gate ───────────────────────────

def test_a_numpy_false_fails_the_risk_reward_gate():
    from engine import decision, risk as riskmod
    day, _ = _absorption_day()
    ctx = _ctx_with_futures(day)
    s = [x for x in VolumeZoneReversal().evaluate(ctx) if x.direction == "BULLISH"][0]
    s.rr, s.min_rr = np.float64(0.2), 2.0                               # zone prices are numpy floats
    ctx.plan = {}                                                       # this test is about R:R, not the plan bias
    res = [{"strategy": s.strategy, "family": "reversal", "eligible": True, "why": "eligible", "setups": [s]}]
    dd = decision.decide(ctx, res, risk_cfg=riskmod.RiskConfig(), day=riskmod.DayState(date="2026-12-10"),
                         data_quality={"status": "LIVE"})
    sig = dd["signals"][0]
    assert sig["status"] == "NO TRADE"
    rr_gate = [g for g in sig["gates"] if g["gate"] == "RISK/REWARD"]
    assert rr_gate and rr_gate[0]["ok"] is False and sig["gates"][-1]["gate"] == "RISK/REWARD"


# ── paper: T1 is not a fixed exit when the volume still presses ───────────────

def _flow(ratio, recent="BUYERS"):
    return {"available": True, "last": {"ratio": ratio}, "recent_pressure": recent}


def test_t1_rolls_to_t2_while_buyers_still_press_and_locks_half_the_move():
    store = MemoryStore(allow_paper=True)
    t0 = datetime(2026, 12, 10, 12, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(), now=t0)
    pos = book.open_desk(_sig(lots=1, entry=25000.0), t0)                # stop 24970, T1 25060, T2 25120
    ev = book.manage("NIFTY", 25061, 25062, 25040, t0 + timedelta(minutes=15), None, flow=_flow(0.4))
    assert ev == [] and pos["target_spot"] == 25120 and pos["stop_spot"] == 25030.0
    assert store.positions[pos["id"]]["target_spot"] == 25120               # persisted with the marks
    ev = book.manage("NIFTY", 25029, 25040, 25029, t0 + timedelta(minutes=25), None, flow=_flow(-0.5, "SELLERS"))
    assert ev and ev[0]["exit_reason"] == "trail" and ev[0]["pts"] == 30.0  # locked half of the 60-pt move


def test_t1_exits_when_the_volume_turns_or_is_unknown():
    for flow in (_flow(-0.3), _flow(0.5, "SELLERS"), None):
        store = MemoryStore(allow_paper=True)
        t0 = datetime(2026, 12, 10, 12, 20, tzinfo=IST)
        book = PaperBook(store, PaperConfig(), now=t0)
        book.open_desk(_sig(lots=1, entry=25000.0), t0)
        ev = book.manage("NIFTY", 25061, 25062, 25040, t0 + timedelta(minutes=15), None, flow=flow)
        assert ev and ev[0]["exit_reason"] == "target"


def test_restart_restores_a_trailed_stop():
    store = MemoryStore(allow_paper=True)
    t0 = datetime(2026, 12, 10, 12, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(breakeven_at_r=1.0), now=t0)
    pos = book.open_desk(_sig(lots=1, entry=25000.0), t0)
    book.manage("NIFTY", 25031, 25031, 25010, t0 + timedelta(minutes=10), None)   # +1R → stop to entry
    assert pos["stop_spot"] == 25000.0
    book2 = PaperBook(store, PaperConfig(), now=t0 + timedelta(minutes=11))
    assert book2.open_positions()[0]["stop_spot"] == 25000.0


# ── forward tests: two setups confirming in the same second ──────────────────

def test_forward_ids_are_unique_per_setup():
    book = PaperBook(None, PaperConfig())
    now = datetime(2026, 12, 14, 11, 0, 8, tzinfo=IST)
    mk = lambda key: SimpleNamespace(entry=25893.0, targets=[{"price": 25986.0}], stop={"price": 25870.0},
                                     key=key, instrument="NIFTY", strategy="LIQUIDITY_SWEEP_RECLAIM",
                                     direction="BULLISH", risk_pts=23.0, rr=4.0)
    a = book.record_forward(mk("NIFTY|LSR|BULLISH|2026-12-14|PDL|x"), "LIVE", now)
    b = book.record_forward(mk("NIFTY|LSR|BULLISH|2026-12-14|OR low|y"), "LIVE", now)
    assert a["id"] != b["id"]
