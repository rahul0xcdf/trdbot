"""15 Dec 2026: the plan (4H/1H/30m structure), PLAN_LEVEL, the 1h alignment fix and the tick fast path.

1. Groww's clock-aligned 1h candles (10:00, 11:00 …, first hour dropped) must never mix with NSE 09:15 bars
2. plan bias follows 4H/1H/30m structure; levels sit on both sides of price; targets run outward in order
3. PLAN_LEVEL acts only on the 5-min close that completes a 15-min candle through a plan level
4. a stop touched by a tick BETWEEN cycles exits the position (ticks before the entry never do)
5. a tick crossing a watched level wakes the engine loop and reaches SSE subscribers
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from engine.clock import IST
from engine.db.memstore import MemoryStore
from engine.market_data import candles
from engine.market_data.hub import DataHub, build_frames
from engine.paper import PaperBook, PaperConfig
from engine.plan import _scenario, bias, sr_levels
from engine.strategies.plan_level import PlanLevel
from engine.structure.pivots import TFStructure
from engine.types import DataStatus
from tests.qengine import synth
from tests.qengine.test_service import _sig


# ── 1. 1h alignment ──────────────────────────────────────────────────────────

def test_clock_aligned_provider_1h_is_replaced_by_nse_aligned_bars():
    d = synth.day_path(date(2026, 12, 11), 25000, [(0, 25000), (375, 25100)])
    good = candles.resample(d, "1h")                                     # 09:15 … 15:15
    clock = good.copy()
    clock.index = clock.index + pd.Timedelta(minutes=45)                 # 10:00 … 16:00 (Groww-style)
    clock = clock[clock.index.hour < 16]
    mixed = pd.concat([good, clock]).sort_index()
    t = datetime(2026, 12, 14, 9, 20, tzinfo=IST)
    f = build_frames("NIFTY", t, d, mixed, candles.empty(), None, "test", DataStatus.LIVE, None, t, check=False)
    h1 = f.df("1h")
    assert len(h1) == 7 and set(h1.index.minute) == {15}
    assert h1.index[0].hour == 9                                         # the first hour is kept


# ── 2. plan ──────────────────────────────────────────────────────────────────

def _st(tf, label, pivots, atr=80.0):
    trend = 1 if label == "BULLISH" else -1 if label == "BEARISH" else 0
    return TFStructure(tf, trend, label, "moderate", pivots, [], [], None, None, None, atr, None)


def _pv(t, price, kind, label=""):
    return {"t": pd.Timestamp(t, tz=IST), "price": price, "kind": kind, "label": label, "i": 0}


def test_bias_weights_4h_1h_30m():
    st = {"4h": _st("4h", "BEARISH", []), "1h": _st("1h", "BEARISH", []), "30m": _st("30m", "BULLISH", [])}
    b = bias(st)
    assert b["label"] == "BEARISH" and b["score"] == -4 and "30M against" in b["words"]
    st["1h"] = _st("1h", "BULLISH", [])
    assert bias(st)["label"] == "RANGE"                                  # 4H down vs 1H + 30m up → two-sided


def test_levels_cluster_and_sit_on_both_sides():
    piv = [_pv("2026-12-10 10:15", 26000, "H", "LH"), _pv("2026-12-11 10:15", 26010, "H", "LH"),
           _pv("2026-12-10 13:15", 25800, "L", "HL"), _pv("2026-12-11 13:15", 25790, "L", "LL")]
    st = {"4h": _st("4h", "BEARISH", piv), "1h": _st("1h", "BEARISH", piv), "30m": _st("30m", "BEARISH", [])}
    lv = sr_levels(st, 25900, {"high": 26100, "low": 25700}, 80.0)
    R = [x for x in lv if x["role"] == "R"]
    S = [x for x in lv if x["role"] == "S"]
    assert R and S and all(x["price"] > 25900 for x in R) and all(x["price"] < 25900 for x in S)
    assert R[0]["name"] == "R1" and 25990 < R[0]["price"] < 26020 and R[0]["touches"] >= 4


def test_scenario_targets_run_outward_and_rr_uses_t1():
    sc = _scenario("break", "SHORT", 25900, 25893, 25935, [25700, 25800, 25750], "x", True, "c")
    assert sc["t1"] == 25800 and sc["t2"] == 25750 and sc["rr"] == round((25893 - 25800) / 42, 2) and sc["ok"]
    sc = _scenario("break", "LONG", 26000, 26007, 25967, [], "x", False, "c")
    assert sc["t1"] == 26007 + 80 and sc["t2"] == 26007 + 120             # measured 2R / 3R only when no level


# ── 3. PLAN_LEVEL fires on the completed 15-min close only ───────────────────

class _Ctx:
    def __init__(self, f15, f5, plan, t):
        self.today15, self.today5, self.plan, self.t = f15, f5, plan, pd.Timestamp(t)
        self.instrument, self.struct, self.atr_15m, self.flow = "NIFTY", {}, 30.0, {}
        self.zones = {"zones": []}


def _bars(rows, tf_min):
    idx = [pd.Timestamp(t, tz=IST) for t, *_ in rows]
    return pd.DataFrame([r[1:] for r in rows], index=idx, columns=["Open", "High", "Low", "Close"]).assign(Volume=0.0)


def _plan(label="BEARISH"):
    return {"atr_1h": 80.0, "bias": {"label": label, "words": "test"},
            "levels": [{"price": 25900.0, "role": "S"}, {"price": 25800.0, "role": "S"}, {"price": 26000.0, "role": "R"}]}


def test_plan_level_break_short_on_completed_15m_close():
    f15 = _bars([("2026-12-15 10:00", 25920, 25930, 25905, 25910), ("2026-12-15 10:15", 25910, 25912, 25870, 25875)], 15)
    f5 = _bars([("2026-12-15 10:15", 25910, 25912, 25890, 25895), ("2026-12-15 10:20", 25895, 25896, 25880, 25882),
                ("2026-12-15 10:25", 25882, 25884, 25870, 25875)], 5)
    out = PlanLevel().evaluate(_Ctx(f15, f5, _plan(), "2026-12-15 10:30"))
    assert len(out) == 1
    s = out[0]
    assert s.direction == "BEARISH" and s.stage == "CONFIRMED" and s.fresh and s.entry == 25875
    assert s.stop["price"] > 25900 and s.targets[0]["price"] == 25800 and s.rr is not None


def test_plan_level_waits_for_the_15m_candle_and_respects_bias():
    f15 = _bars([("2026-12-15 10:00", 25920, 25930, 25905, 25910), ("2026-12-15 10:15", 25910, 25912, 25870, 25875)], 15)
    mid = _bars([("2026-12-15 10:15", 25910, 25912, 25890, 25895), ("2026-12-15 10:20", 25895, 25896, 25880, 25882)], 5)
    assert PlanLevel().evaluate(_Ctx(f15, mid, _plan(), "2026-12-15 10:25")) == []     # 15m candle not complete
    f5 = _bars([("2026-12-15 10:15", 25910, 25912, 25890, 25895), ("2026-12-15 10:20", 25895, 25896, 25880, 25882),
                ("2026-12-15 10:25", 25882, 25884, 25870, 25875)], 5)
    assert PlanLevel().evaluate(_Ctx(f15, f5, _plan("BULLISH"), "2026-12-15 10:30")) == []  # no short against the bias


# ── 4. ticks between cycles ──────────────────────────────────────────────────

def test_stop_touched_by_a_tick_between_cycles_exits():
    store = MemoryStore(allow_paper=True)
    entry_t = datetime(2026, 12, 10, 12, 30, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(), now=entry_t)
    assert book.open_desk(_sig(lots=1, entry=25000.0), entry_t)            # long, stop 24970
    ticks = [(entry_t - timedelta(seconds=10), 24900.0),                    # before the entry: ignored
             (entry_t + timedelta(seconds=5), 24968.0),                     # touched the stop between cycles
             (entry_t + timedelta(seconds=15), 24990.0)]

    def tr(since):
        xs = [p for t, p in ticks if t > since]
        return (max(xs), min(xs)) if xs else None
    bc = pd.Timestamp("2026-12-10 12:30", tz=IST)
    ev = book.manage("NIFTY", 24990, 24995, 24985, entry_t + timedelta(seconds=20), None, bar_close=bc, tick_range=tr)
    assert ev and ev[0]["exit_reason"] == "stop"


def test_pre_entry_ticks_never_stop_a_position():
    store = MemoryStore(allow_paper=True)
    entry_t = datetime(2026, 12, 10, 12, 30, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(), now=entry_t)
    assert book.open_desk(_sig(lots=1, entry=25000.0), entry_t)
    ticks = [(entry_t - timedelta(seconds=10), 24900.0), (entry_t + timedelta(seconds=5), 25004.0)]

    def tr(since):
        xs = [p for t, p in ticks if t > since]
        return (max(xs), min(xs)) if xs else None
    ev = book.manage("NIFTY", 25004, 25004, 25004, entry_t + timedelta(seconds=20), None,
                     bar_close=pd.Timestamp("2026-12-10 12:30", tz=IST), tick_range=tr)
    assert ev == [] and book.open_positions()


# ── 5. wake + broadcast ──────────────────────────────────────────────────────

def test_tick_through_a_watched_level_wakes_and_broadcasts():
    hub = DataHub(None, None, None, MemoryStore(), None, log=lambda *a: None)
    q = hub.subscribe()
    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=IST)
    hub.watch["NIFTY"] = [25900.0]
    hub.on_tick("NIFTY", t0, 25905.0)
    assert not hub.wake.is_set()
    hub.on_tick("NIFTY", t0 + timedelta(milliseconds=300), 25898.5)
    assert hub.wake.is_set()
    msgs = [q.get_nowait() for _ in range(2)]
    assert msgs[-1]["p"] == 25898.5 and msgs[-1]["i"] == "NIFTY"
    assert hub.tick_range("NIFTY", t0) == (25898.5, 25898.5)
    hub.unsubscribe(q)
    assert not hub.subs


def test_single_far_level_still_gives_two_targets():
    sc = _scenario("break", "LONG", 84659, 84682, 84515, [85400], "x", False, "c")       # only level is ~4.3R away
    assert sc["t1"] == 85400 and sc["t2"] == round(85400 + (84682 - 84515), 2) and sc["ok"]


def test_daily_high_low_come_from_the_days_own_5m_candles_close_from_the_provider():
    d = synth.day_path(date(2026, 12, 14), 25990, [(0, 25990), (100, 25800), (375, 25886)])
    bad = pd.DataFrame({"Open": [25921.8], "High": [26045.05], "Low": [25539.35], "Close": [25931.5], "Volume": [0.0]},
                       index=[pd.Timestamp("2026-12-14", tz=IST)])
    out = candles.daily_with_intraday(bad, d)
    r = out.iloc[-1]
    assert r["Close"] == 25931.5                                       # official close kept
    assert r["Low"] == float(d["Low"].min()) and r["High"] == float(d["High"].max()) and r["Open"] == float(d["Open"].iloc[0])


# ── 6. PLAN BIAS gate ────────────────────────────────────────────────────────

def _decide_with_bias(label, strategy="FAILED_BREAKDOWN_RECOVERY", direction="BULLISH", mode="with"):
    from engine import decision, risk
    from tests.qengine.test_service import BIG, _chain, _ctx, _results, _setup
    ctx = _ctx()
    ctx.plan = {"bias": {"label": label}}
    s = _setup(ctx, strategy=strategy, direction=direction)
    cfg = decision.DecisionConfig(plan_bias=mode)
    d = decision.decide(ctx, _results(s), chain=_chain(ctx.price, ctx.t.to_pydatetime()), risk_cfg=BIG,
                        day=risk.DayState(), data_quality={"status": "LIVE"}, cfg=cfg)
    sig = d["signals"][0]
    gate = next((g for g in sig["gates"] if g["gate"] == "PLAN BIAS"), None)
    return sig, gate


def test_plan_bias_gate_blocks_a_long_in_a_bearish_structure():
    sig, gate = _decide_with_bias("BEARISH")                         # 14 Dec: ORF long against 4H/1H bear
    assert sig["status"] == "NO TRADE" and gate and gate["ok"] is False and "against" in gate["detail"]
    sig, gate = _decide_with_bias("BULLISH")
    assert gate and gate["ok"] is True


def test_two_sided_day_only_trades_the_plan_range_break():
    sig, gate = _decide_with_bias("RANGE")
    assert sig["status"] == "NO TRADE" and gate["ok"] is False
    sig, gate = _decide_with_bias("RANGE", strategy="PLAN_LEVEL")
    assert gate["ok"] is True
    sig, gate = _decide_with_bias("RANGE", mode="not_against")
    assert gate["ok"] is True
    sig, gate = _decide_with_bias("BEARISH", mode="off")
    assert gate is None


def test_live_replan_flips_level_roles_with_the_tick_price():
    from engine import plan as planmod
    piv = [_pv("2026-12-10 10:15", 26000, "H", "LH"), _pv("2026-12-11 10:15", 26005, "H", "LH"),
           _pv("2026-12-10 13:15", 25800, "L", "HL"), _pv("2026-12-11 13:15", 25795, "L", "LL")]
    st = {"4h": _st("4h", "BEARISH", piv), "1h": _st("1h", "BEARISH", piv), "30m": _st("30m", "BEARISH", piv)}

    class C:
        struct, prev, atr_15m, price = st, {}, 30.0, 25900.0
        t = pd.Timestamp("2026-12-15 10:00", tz=IST)
    base = planmod.build(C)
    assert [x["name"] for x in base["levels"] if 25990 < x["price"] < 26020] == ["R1"]
    live = planmod.build(C, price=26040.0, at=pd.Timestamp("2026-12-15 10:03:12", tz=IST))
    lvl = next(x for x in live["levels"] if 25990 < x["price"] < 26020)
    assert lvl["role"] == "S" and lvl["name"] == "S1" and live["price"] == 26040.0
    assert live["t"].startswith("2026-12-15T10:03:12") and live["candles_as_of"].startswith("2026-12-15T10:00")
