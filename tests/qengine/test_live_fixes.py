"""Regression tests for the four bugs the 13 Dec live-Groww replay found (docs/SETUP_GUIDE.md):

1. 1h / 4h frames ending at the previous session's close were "stale" every morning → all entries blocked
2. a position opened after the newest closed 5-min bar was stopped by that (pre-entry) bar's range
3. the monthly future used as the WEEKLY chain's forward → call IV too low, put IV too high
4. a zone event written before its zone row → Postgres foreign-key error aborted the cycle
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from engine.clock import IST, Calendar
from engine.db.memstore import MemoryStore
from engine.market_data import candles, quality
from engine.options import pricing
from engine.paper import PaperBook, PaperConfig
from engine.types import BarSet, DataStatus
from tests.qengine import synth
from tests.qengine.test_service import _service, _sig


def _cal():
    return Calendar(holidays={}, special={}, source="test")


def _codes(bs, now):
    return {i.code for i in quality.check_bars(bs, now, _cal()).issues}


# ── 1. stale check in session time ───────────────────────────────────────────

@pytest.mark.parametrize("tf", ["1h", "4h"])
def test_previous_session_close_is_current_in_the_morning(tf):
    d = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25100)])        # Thursday
    bars = candles.bars_4h(d) if tf == "4h" else candles.resample(d, tf)
    bs = BarSet("NIFTY", tf, bars, "test", DataStatus.LIVE, datetime(2026, 12, 11, 9, 40, tzinfo=IST))
    assert "stale" not in _codes(bs, datetime(2026, 12, 11, 9, 40, tzinfo=IST))     # Friday 09:40
    first_due = datetime(2026, 12, 11, 10, 20, tzinfo=IST) if tf == "1h" else datetime(2026, 12, 11, 13, 20, tzinfo=IST)
    assert "stale" in _codes(bs, first_due)                       # today's first bar should exist by now


def test_monday_morning_accepts_friday_close_and_intraday_lag_still_blocks():
    fri = synth.day_path(date(2026, 12, 11), 25000, [(0, 25000), (375, 25100)])
    h1 = candles.resample(fri, "1h")
    mon = datetime(2026, 12, 14, 9, 50, tzinfo=IST)
    assert "stale" not in _codes(BarSet("NIFTY", "1h", h1, "test", DataStatus.LIVE, mon), mon)
    thu = synth.day_path(date(2026, 12, 10), 25000, [(0, 25000), (375, 25100)])
    upto = thu[thu.index < pd.Timestamp("2026-12-10 11:00", tz=IST)]
    late = datetime(2026, 12, 10, 11, 30, tzinfo=IST)
    assert "stale" in _codes(BarSet("NIFTY", "5m", upto, "test", DataStatus.LIVE, late), late)
    on_time = datetime(2026, 12, 10, 11, 1, tzinfo=IST)
    assert "stale" not in _codes(BarSet("NIFTY", "5m", upto, "test", DataStatus.LIVE, on_time), on_time)


# ── 2. stops only see prices after the entry ─────────────────────────────────

def test_confirmation_bar_range_cannot_stop_a_new_position():
    store = MemoryStore(allow_paper=True)
    entry_t = datetime(2026, 12, 10, 12, 30, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(), now=entry_t)
    pos = book.open_desk(_sig(lots=1, entry=25000.0), entry_t)           # stop 24970
    assert pos
    conf_close = pd.Timestamp("2026-12-10 12:30", tz=IST)                # bar 12:25–12:30, before the entry
    ev = book.manage("NIFTY", 25004, 25010, 24960, entry_t + timedelta(seconds=20), None, bar_close=conf_close)
    assert ev == [] and book.open_positions()                            # its low 24960 is pre-entry
    after = pd.Timestamp("2026-12-10 12:40", tz=IST)                     # bar 12:35–12:40, after the entry
    ev = book.manage("NIFTY", 24990, 25000, 24965, datetime(2026, 12, 10, 12, 40, 20, tzinfo=IST), None, bar_close=after)
    assert ev and ev[0]["exit_reason"] == "stop"


def test_live_price_through_the_stop_still_exits_right_after_entry():
    store = MemoryStore(allow_paper=True)
    entry_t = datetime(2026, 12, 10, 12, 30, 20, tzinfo=IST)
    book = PaperBook(store, PaperConfig(), now=entry_t)
    assert book.open_desk(_sig(lots=1, entry=25000.0), entry_t)
    ev = book.manage("NIFTY", 24965, 25010, 24965, entry_t + timedelta(seconds=40), None,
                     bar_close=pd.Timestamp("2026-12-10 12:30", tz=IST))
    assert ev and ev[0]["exit_reason"] == "stop"


# ── 3. carry from the future over its own life ───────────────────────────────

def test_weekly_iv_parity_with_carry_from_the_monthly_future():
    now = datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    spot, r, q_true, sigma = 26000.0, 0.065, 0.012, 0.12
    fut_exp, wk_exp = "2026-12-29", "2026-12-16"
    fut = pricing.forward_at(spot, pricing.years_to_expiry(fut_exp, now), r, q_true)
    q = pricing.carry_from_future(spot, fut, fut_exp, now, r)
    assert q == pytest.approx(q_true, abs=1e-6)
    t_wk = pricing.years_to_expiry(wk_exp, now)
    ce = pricing.price(spot, 26000, t_wk, sigma, "CE", r, q_true)
    pe = pricing.price(spot, 26000, t_wk, sigma, "PE", r, q_true)
    ivs = [pricing.evaluate_leg(spot, 26000, k, wk_exp, now, None, None, px, None, r, q)["iv"] for k, px in (("CE", ce), ("PE", pe))]
    assert ivs == pytest.approx([12.0, 12.0], abs=0.05)
    # the old behaviour, for the record: the monthly future as the weekly forward splits the two IVs apart
    old = [pricing.evaluate_leg(spot, 26000, k, wk_exp, now, None, None, px, fut, r)["iv"] for k, px in (("CE", ce), ("PE", pe))]
    assert old[1] - old[0] > 1.0
    # a decision priced on the weekly chain gets the forward for the WEEKLY expiry
    fwd_wk = pricing.forward_at(spot, t_wk, r, q)
    assert pricing.carry_from_forward(spot, fwd_wk, t_wk, r) == pytest.approx(q_true, abs=1e-6)


def test_carry_falls_back_without_a_usable_future():
    now = datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    assert pricing.carry_from_future(26000, None, "2026-12-29", now) == pricing.Q_DEFAULT
    assert pricing.carry_from_future(26000, 26100, None, now) == pricing.Q_DEFAULT
    assert pricing.carry_from_future(26000, 26100, "2026-12-15", now) == pricing.Q_DEFAULT      # last two days
    assert pricing.carry_from_future(26000, 29000, "2026-12-29", now) == pricing.Q_DEFAULT      # bad print


# ── 4. zone rows before zone events ──────────────────────────────────────────

def test_zone_alert_records_the_zone_before_its_event(monkeypatch, tmp_path):
    from engine.structure.zones import Zone
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=IST)
    svc.hub.sync_history("NIFTY", now, full=True)
    svc.cycle(now, force=True)
    ctx = svc.ctxs["NIFTY"]
    z = Zone(id="NIFTY-TEST-ZONE", instrument="NIFTY", lo=ctx.price - 5, hi=ctx.price + 5, evidence=[], score=90,
             grade="strong", role="support")
    ctx.zones = {**ctx.zones, "support": [z], "resistance": []}
    with pytest.raises(ValueError):                                     # the store enforces the FK, like Postgres
        store.zone_event("never-recorded", now, "touch")
    svc._zone_alerts("NIFTY", ctx, now)
    assert "NIFTY-TEST-ZONE" in store.zones
    assert [e["event"] for e in store.zone_events if e["zone_id"] == "NIFTY-TEST-ZONE"] == ["created", "touch"]


def test_paper_size_uses_the_contracts_own_lot():
    """Exchanges revise lots by expiry (SENSEX 20 → 25 from the 7 Jan 2027 expiry): the paper quantity follows the
    lot the chain reports for the contract, not the config number."""
    store = MemoryStore(allow_paper=True)
    t0 = datetime(2026, 12, 10, 10, 5, tzinfo=IST)
    book = PaperBook(store, PaperConfig(slippage_per_unit=0.5), now=t0)
    sig = _sig(lots=2)
    sig["contract"]["lot"] = 75
    pos = book.open_desk(sig, t0)
    assert pos and pos["lot_size"] == 75 and pos["qty"] == 150
    book2 = PaperBook(MemoryStore(allow_paper=True), PaperConfig(), now=t0)
    pos2 = book2.open_desk(_sig(lots=2), t0)                            # no lot from the chain → config (65)
    assert pos2["lot_size"] == 65 and pos2["qty"] == 130


def test_groww_lot_size_per_expiry_from_the_instrument_master(monkeypatch):
    from engine.market_data.providers import groww as gw
    df = pd.DataFrame([
        {"underlying_symbol": "SENSEX", "instrument_type": "CE", "expiry_date": "2026-12-31", "lot_size": "20"},
        {"underlying_symbol": "SENSEX", "instrument_type": "PE", "expiry_date": "2026-12-31", "lot_size": "20"},
        {"underlying_symbol": "SENSEX", "instrument_type": "CE", "expiry_date": "2027-01-07", "lot_size": "25"},
        {"underlying_symbol": "SENSEX", "instrument_type": "FUT", "expiry_date": "2027-01-07", "lot_size": "99"},
    ])
    p = gw.GrowwProvider.__new__(gw.GrowwProvider)
    p.api = type("A", (), {"get_all_instruments": lambda self: df})()
    assert p.lot_size("SENSEX", "2026-12-31") == 20
    assert p.lot_size("SENSEX", "2027-01-07") == 25
    assert p.lot_size("SENSEX", "2027-02-25") is None                    # unknown → the config lot is used
