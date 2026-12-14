"""Analytics: indicators, volume profile, liquidity map, option analytics, extended Greeks."""

from __future__ import annotations

import math
from datetime import date, datetime

import numpy as np
import pandas as pd

from engine import context as cx
from engine.analytics import indicators, liquidity, options as oa, volume_profile as vp
from engine.backtest.data import History, ReplayHub
from engine.clock import IST
from engine.options import pricing
from engine.types import ChainSnapshot, DataStatus, OptionLeg
from modules import levels as lv
from tests.qengine import synth


def _chain(iv_fn=lambda k, kind: 0.13, spot=25000.0, expiry="2026-12-15", oi_fn=lambda k, kind: 500000,
           now=datetime(2026, 12, 10, 10, 30, tzinfo=IST)):
    t = pricing.years_to_expiry(expiry, now)
    legs = []
    for k in range(24000, 26050, 50):
        for kind in ("CE", "PE"):
            p = pricing.price(spot, k, t, iv_fn(k, kind), kind)
            if p < 0.5:
                continue
            legs.append(OptionLeg(float(k), kind, symbol=f"N{k}{kind}", ltp=round(p, 2), bid=round(p - 0.25, 2),
                                  ask=round(p + 0.25, 2), volume=1000, oi=oi_fn(k, kind)))
    return ChainSnapshot("NIFTY", expiry, spot, legs, "test", DataStatus.LIVE, now), now


def test_extended_greeks_match_finite_differences():
    s, k, t, v = 25000.0, 25200.0, 6 / 365, 0.15
    g = pricing.greeks_ext(s, k, t, v, "CE")
    dv = 0.005      # 0.5 vol point: deltas are rounded to 4 decimals
    d_up = pricing.greeks(s, k, t, v + dv, "CE")["delta"]
    d_dn = pricing.greeks(s, k, t, v - dv, "CE")["delta"]
    vanna_num = (d_up - d_dn) / (2 * dv) / 100
    assert abs(g["vanna"] - vanna_num) < 2e-4
    h = 0.25 / 365                                   # central difference over ±6 hours, per calendar day
    charm_num = (pricing.greeks(s, k, t - h, v, "CE")["delta"] - pricing.greeks(s, k, t + h, v, "CE")["delta"]) / (2 * h) / 365
    assert g["charm"] < 0                             # an OTM call loses delta as time passes
    assert abs(g["charm"] - charm_num) < 1e-3
    r_up = pricing.price(s, k, t, v, "CE", r=pricing.R_DEFAULT + 0.0001)
    rho_num = (r_up - pricing.price(s, k, t, v, "CE")) / 0.0001 / 100
    assert abs(g["rho"] - rho_num) < 1e-2


def test_option_analytics_flat_vol_recovers_iv_and_zero_skew():
    ch, now = _chain()
    a = oa.analyse(ch, 25000.0, now, 50, 65)
    assert abs(a["atm_iv"] - 13.0) < 0.3
    assert a["skew"] is not None and abs(a["skew"]) < 0.5
    assert a["pcr_oi"] is not None and a["max_pain"] is not None
    assert a["straddle"] and a["expected_move"]["iv_to_expiry"]
    assert "Estimate only" in a["gex"]["assumption"]
    assert a["iv_rank"]["rank"] is None and "needs" in a["iv_rank"]["note"]      # no history → says so, not 0


def test_option_analytics_put_skew_walls_and_rank():
    skewed = lambda k, kind: 0.13 + max(25000 - k, 0) / 25000 * 2.0     # puts below spot richer
    oi = lambda k, kind: 2_000_000 if (kind == "CE" and k == 25500) or (kind == "PE" and k == 24500) else 300_000
    ch, now = _chain(iv_fn=skewed, oi_fn=oi)
    hist = [{"d": f"d{i}", "atm_iv": 10 + i * 0.2} for i in range(30)]
    a = oa.analyse(ch, 25000.0, now, 50, 65, iv_history=hist)
    assert a["skew"] > 1.0 and a["put_skew"] > 0
    assert a["call_wall"] == 25500 and a["put_wall"] == 24500
    assert a["iv_rank"]["percentile"] is not None and a["iv_rank"]["days"] == 30


def test_option_buildup_classification_against_previous_snapshot():
    assert oa.buildup(+2.0, +1000) == "long buildup"
    assert oa.buildup(-2.0, +1000) == "short buildup"
    assert oa.buildup(+2.0, -1000) == "short covering"
    assert oa.buildup(-2.0, -1000) == "long unwinding"
    assert oa.buildup(None, 5) is None


def test_volume_profile_matches_value_area_and_labels_source():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (120, 25080), (240, 24990), (375, 25060)])
    p = vp.profile(d.drop(columns=["Volume"]).assign(Volume=0.0), 10, "x")
    assert p["volume_source"] == "time" and "no volume" in p["note"]
    ref = lv.value_area(d.assign(W=1.0), 10)
    assert (p["poc"], p["vah"], p["val"]) == (ref["poc"], ref["vah"], ref["val"])
    real = vp.profile(d, 10, "real")
    assert real["volume_source"] == "real"


def test_volume_profile_finds_hvn_and_lvn_in_a_two_humped_session():
    idx = pd.date_range("2026-12-10 09:15", periods=60, freq="5min", tz=IST)
    prices = [25000 + (i % 3) for i in range(25)] + [25050 + (i % 2) * 2 for i in range(10)] + [25100 + (i % 3) for i in range(25)]
    df = pd.DataFrame({"Open": prices, "High": [p + 3 for p in prices], "Low": [p - 3 for p in prices],
                       "Close": prices, "Volume": [1000.0 + (i % 5) for i in range(60)]}, index=idx)
    walk = pd.DataFrame({"Open": [25010, 25060], "High": [25060, 25110], "Low": [25005, 25040], "Close": [25060, 25100],
                         "Volume": [1000.0, 1000.0]}, index=pd.date_range("2026-12-10 14:15", periods=2, freq="5min", tz=IST))
    p = vp.profile(pd.concat([df, walk]).sort_index(), 5, "two humps")
    assert len(p["hvn"]) >= 2
    assert any(25010 < x["price"] < 25095 for x in p["lvn"])
    dev = vp.developing_poc(df, 5)
    assert len(dev) == len(df)


def test_indicators_snapshot_and_supertrend():
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25300)], noise=2.0)
    s = indicators.snapshot(d, "5m", series_tail=20)
    assert s["ema9"] and s["ema20"] and s["ema50"] and s["ema200"] is None    # 75 bars: no EMA 200, says so (None)
    assert s["supertrend"]["dir"] == 1
    assert "series" in s and s["series"]["ema20"]
    pv = indicators.pivots({"high": 110, "low": 90, "close": 100, "date": "2026-12-09"})
    assert pv["P"] == 100 and pv["inputs"]["close"] == 100


def test_liquidity_detects_sell_side_sweep_and_reclaim():
    from engine.market_data import candles
    b5, h1, d1 = synth.history(24)                      # sessions up to Wed 10 Dec
    prev_low = float(d1["Low"].iloc[-1])
    start = float(d1["Close"].iloc[-1])
    path = [(0, start), (40, prev_low + 15), (55, prev_low - 25), (60, prev_low + 5), (150, prev_low + 60),
            (375, prev_low + 80)]
    last = synth.day_path(date(2026, 12, 11), start, path, noise=1.0, seed=9)
    b5x = pd.concat([b5, last])
    h = History("NIFTY", b5x, candles.resample(b5x, "1h"), candles.daily_from(b5x), "synthetic")
    t = pd.Timestamp("2026-12-11 12:00", tz=IST)
    ctx = cx.build(ReplayHub(h).frames(t), t)
    assert abs(ctx.prev["low"] - prev_low) < 1e-6
    liq = liquidity.build(ctx)
    assert liq["sell_side"] or liq["buy_side"]
    ev = [e for e in liq["events"] if e["side"] == "sell_side" and e["event"] in ("sweep", "failed_breakdown")]
    assert ev, liq["events"]
    assert all(e["t"] <= t.isoformat() for e in liq["events"])       # nothing from the future
