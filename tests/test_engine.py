"""Unit tests for the deterministic trading rules (no network)."""
import os
import sys
import types
import unittest
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")
sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))

import pandas as pd  # noqa: E402
import pytz  # noqa: E402

from modules import calendar_events, levels as lv, options as opt, planner, telegram  # noqa: E402

IST = pytz.timezone("Asia/Kolkata")


def bars(rows, day="2026-11-25", start="09:15", freq="5min", w=None):
    idx = pd.date_range(f"{day} {start}", periods=len(rows), freq=freq, tz="Asia/Kolkata")
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)
    df["Volume"] = 0.0
    df["W"] = w if w is not None else 1.0
    return df


class Levels(unittest.TestCase):
    def test_pivots(self):
        p = lv.floor_pivots(110, 90, 100)
        self.assertEqual(p["P"], 100)
        self.assertEqual(p["R1"], 110)
        self.assertEqual(p["S1"], 90)
        self.assertEqual(p["R2"], 120)

    def test_vwap_weighted(self):
        df = bars([(100, 100, 100, 100), (110, 110, 110, 110)], w=[1.0, 3.0])
        self.assertAlmostEqual(lv.vwap_series(df).iloc[-1], 107.5)

    def test_value_area_centres_on_heavy_price(self):
        rows = [(100, 101, 99, 100)] * 10 + [(120, 121, 119, 120)]
        va = lv.value_area(bars(rows), step=1)
        self.assertTrue(99 <= va["poc"] <= 101)
        self.assertLessEqual(va["vah"], 102)

    def test_false_breakout_detected(self):
        rows = [(100, 101, 99, 100), (100, 103, 100, 102), (102, 102, 99, 100), (100, 100, 98, 99)]
        ev = lv.level_tests(bars(rows), 101.5, "PDH", confirm=2)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["direction"], "up")
        self.assertTrue(ev[0]["failed"])

    def test_held_breakout(self):
        rows = [(100, 101, 99, 100), (100, 103, 100, 102.5), (102.5, 104, 102, 103.5), (103.5, 105, 103, 104)]
        ev = lv.level_tests(bars(rows), 101.5, "PDH", confirm=2)
        self.assertFalse(ev[0]["failed"])

    def test_candles(self):
        self.assertEqual(lv.candle_pattern(100, 110, 99, 109.5)["name"], "bullish marubozu")
        self.assertEqual(lv.candle_pattern(100, 105, 95, 100.2)["name"], "doji")
        self.assertEqual(lv.candle_pattern(98, 106, 97, 105, 104, 105, 99, 99.5)["name"], "bullish engulfing")

    def test_opening_range(self):
        rows = [(100, 102, 99, 101), (101, 103, 100, 102), (102, 104, 101, 103), (103, 110, 102, 109)]
        o = lv.opening_range(bars(rows), 15)
        self.assertEqual((o["low"], o["high"]), (99, 104))
        self.assertTrue(o["complete"])

    def test_cluster(self):
        z = lv.cluster([("PDH", 100), ("R1", 100.5), ("VAH", 105)], tol=1)
        self.assertEqual(len(z), 2)
        self.assertEqual(z[0]["names"], ["PDH", "R1"])

    def test_trendline_rising_support(self):
        lows = [100, 98, 96, 99, 101, 103, 100, 98, 101, 104, 106, 105, 107, 109, 111]
        rows = [(l + 2, l + 4, l, l + 3) for l in lows]
        idx = pd.bdate_range("2026-10-01", periods=len(rows), tz="Asia/Kolkata")
        df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)
        tl = lv.trendlines(df, k=2)
        self.assertIn("support", tl)
        self.assertGreater(tl["support"]["slope_per_day"], 0)


class Options(unittest.TestCase):
    def test_put_call_parity_and_deltas(self):
        s, k, t, iv = 25000, 25000, 7 / 365, 13
        c, p = opt.bs(s, k, t, iv, "CE"), opt.bs(s, k, t, iv, "PE")
        import math
        self.assertAlmostEqual(c["price"] - p["price"], s - k * math.exp(-opt.RISK_FREE * t), places=4)
        self.assertTrue(0.45 < c["delta"] < 0.6)
        self.assertTrue(-0.55 < p["delta"] < -0.4)
        self.assertLess(c["theta"], 0)

    def test_sizing_uses_the_per_trade_target(self):
        s = opt.size_position(risk_pts=10, lot=65, capital=200000, risk_pct=1)
        self.assertEqual(s["budget"], 2000)
        self.assertEqual(s["lots"], 2)                # 750 per lot → 2 lots
        self.assertLessEqual(s["risk_total"], 2000)
        self.assertFalse(s["min_lot"])

    def test_sizing_zero_lots_when_one_lot_too_big_and_no_ceiling(self):
        s = opt.size_position(risk_pts=30, lot=65, capital=100000, risk_pct=1)
        self.assertEqual(s["lots"], 0)
        self.assertEqual(s["blocked"], "risk")
        self.assertGreater(s["capital_for_1_lot"], 100000)

    def test_small_account_gets_the_minimum_ticket_inside_the_daily_limit(self):
        # ₹20,000, 5% target (₹1,000), 10% daily limit (₹2,000); 1 lot risks 26×65+100 = ₹1,790
        s = opt.size_position(risk_pts=26, lot=65, capital=20000, risk_pct=5, ceiling_pct=10,
                              premium=150, max_capital_pct=80)
        self.assertEqual((s["lots"], s["min_lot"], s["blocked"]), (1, True, None))
        self.assertEqual(s["risk_total"], 1790)
        self.assertAlmostEqual(s["risk_pct_of_capital"], 8.95, delta=0.06)   # 1,790 / 20,000
        # above the daily limit → no trade
        s = opt.size_position(risk_pts=40, lot=65, capital=20000, risk_pct=5, ceiling_pct=10)
        self.assertEqual((s["lots"], s["blocked"]), (0, "risk"))

    def test_sizing_blocks_a_lot_the_account_cannot_pay_for(self):
        # BANK NIFTY monthly: ₹1,200 premium × 30 = ₹36,000 > 80% of ₹20,000
        s = opt.size_position(risk_pts=20, lot=30, capital=20000, risk_pct=5, ceiling_pct=10,
                              premium=1200, max_capital_pct=80)
        self.assertEqual((s["lots"], s["blocked"]), (0, "capital"))
        self.assertEqual(s["cost_per_lot"], 36000)

    def test_expiry_rolls_on_expiry_day(self):
        exps = [date(2026, 12, 1), date(2026, 12, 8)]
        e, dte, note = opt.choose_expiry(exps, date(2026, 12, 1), min_dte=1)
        self.assertEqual(e, date(2026, 12, 8))
        self.assertIn("skipped", note)
        e, dte, _ = opt.choose_expiry(exps, date(2026, 11, 30), min_dte=1)
        self.assertEqual((e, dte), (date(2026, 12, 1), 1))

    def test_pick_never_far_otm(self):
        rows = [{"strike": k, "CE": {"ltp": 10, "bid": 9.9, "ask": 10.1, "oi": 1000, "volume": 10, "iv": 13}}
                for k in range(24000, 26050, 50)]
        cands = opt.compare_strikes(rows, "CE", 25000, 25000, 5 / 365, 13, 50)
        self.assertEqual([c["label"] for c in cands], ["ATM", "1 ITM", "2 ITM", "1 OTM"])
        self.assertTrue(all(c["strike"] <= 25050 for c in cands))       # at most one strike OTM
        self.assertNotEqual(opt.pick(cands)["label"], "1 OTM")           # OTM is never the first choice
        self.assertEqual([c["label"] for c in opt.preference(cands)][:2], ["1 ITM", "ATM"])


class Planner(unittest.TestCase):
    def test_scenarios_and_rr_filter(self):
        named = [("PDH", 25200), ("R1", 25400), ("PDL", 24850), ("S1", 24840)]
        sc = planner.build_scenarios(25000, named, atr=250)
        self.assertEqual(sc["bull"]["entry"], 25200)
        self.assertEqual(sc["bull"]["t1"], 25400)
        self.assertTrue(sc["bull"]["rr_ok"])
        self.assertAlmostEqual(sc["bull"]["stop"], 25200 - 37.5)
        # 24,850 and 24,840 merge into one zone; nothing below it → measured 2R target
        self.assertEqual(sc["bear"]["trigger_zone"]["names"], ["S1", "PDL"])
        self.assertEqual(sc["bear"]["rr1"], 2.0)
        self.assertEqual((sc["no_trade"]["low"], sc["no_trade"]["high"]), (24845, 25200))

    def test_level_out_of_reach_is_not_a_plan(self):
        sc = planner.build_scenarios(25000, [("PDL", 24790)], atr=250)   # 210 pts > 0.8 ATR reach
        self.assertFalse(sc["bear"]["valid"])
        self.assertIn("within reach", sc["bear"]["reason"])

    def test_far_level_is_not_a_target(self):
        # 3 Dec 2026: the 27,000 call-OI wall became T1 from a ~26,000 entry (an "18R" setup).
        # Levels more than 1 daily ATR from the entry are not day-trade targets → measured 2R / 3R.
        sc = planner.build_scenarios(25850, [("PDH", 26000), ("call-OI wall", 27000), ("PDL", 25600)], atr=300)
        self.assertEqual(sc["bull"]["entry"], 26000)
        self.assertNotEqual(sc["bull"]["t1"], 27000)
        self.assertEqual(sc["bull"]["rr1"], 2.0)
        self.assertLessEqual(sc["bull"]["t2"] - sc["bull"]["entry"], 300)

    def test_open_context_is_facts_not_a_call(self):
        idx = pd.date_range("2026-10-01", periods=60, freq="B", tz="Asia/Kolkata")
        close = pd.Series([25000.0 + 20 * i for i in range(58)] + [26100.0, 25700.0], index=idx)
        daily = pd.DataFrame({"Open": close, "High": close + 80, "Low": close - 80, "Close": close})
        tech = planner._daily_tech(daily)
        self.assertEqual(tech["streak"], -2)   # 26,140 → 26,100 → 25,700
        snap = {"tech": tech, "prev": {"high": 25780.0, "low": 25620.0}}
        ctx = planner.open_context(snap, exp_open=25760.0, gap=0.6)
        self.assertIn("2 down days in a row", ctx[0])
        self.assertIn("under yesterday's high 25,780", ctx[1])
        self.assertIn("above yesterday's high", planner.open_context(snap, 25850.0, 0.6)[1])

    def test_poor_rr_is_no_trade(self):
        # Resistances every 50 pts with a 60-pt stop: no target pays 2R → NO TRADE
        named = [("PDH", 25100), ("R1", 25150), ("R2", 25200)]
        sc = planner.build_scenarios(25000, named, atr=400)
        self.assertFalse(sc["bull"]["rr_ok"])
        self.assertIn("below 1:2", sc["bull"]["reason"])

    def test_first_target_needs_1_to_2(self):
        # Trigger 25,100 (stop 60 pts), next resistance 25,200 = 1.67R: passed the old 1:1.5 rule, not 1:2
        sc = planner.build_scenarios(25000, [("PDH", 25100), ("R1", 25200), ("R2", 25240)], atr=400)
        self.assertEqual(planner.MIN_RR, 2.0)
        self.assertEqual(sc["bull"]["entry"], 25100)
        self.assertAlmostEqual(sc["bull"]["rr1"], 1.67, places=2)
        self.assertFalse(sc["bull"]["rr_ok"])
        self.assertIn("below 1:2", sc["bull"]["reason"])
        # room for 2R → a valid plan, T1 at least 2R away
        sc = planner.build_scenarios(25000, [("PDH", 25100), ("R1", 25225)], atr=400)
        self.assertTrue(sc["bull"]["rr_ok"])
        self.assertGreaterEqual(sc["bull"]["t1"] - sc["bull"]["entry"], 2 * sc["bull"]["risk_pts"])

    def test_close_level_reanchors_trigger(self):
        # 25,100 has 25,150 right above it (poor R:R) → trigger moves to 25,150, measured targets
        sc = planner.build_scenarios(25000, [("PDH", 25100), ("R1", 25150)], atr=400)
        self.assertEqual(sc["bull"]["entry"], 25150)
        self.assertTrue(sc["bull"]["rr_ok"])

    def test_evaluate_plan_retest_then_t1(self):
        sc = {"side": "bull", "entry": 100.0, "stop": 98.0, "t1": 104.0, "t2": 106.0}
        rows = ([(99, 99.5, 98.8, 99.2)] * 3 +                 # 9:15–9:30 below
                [(99.5, 101, 99.4, 100.8)] * 3 +               # 9:30–9:45 closes above → trigger
                [(100.8, 101, 100.2, 100.6)] +                 # retest within tolerance → fill
                [(100.6, 104.5, 100.5, 104.2)] +               # T1
                [(104.2, 104.4, 103.5, 103.8)])
        st = planner.evaluate_plan(sc, bars(rows), opening_range=False)
        self.assertEqual(st["status"], "T1 hit")

    def test_evaluate_plan_stop(self):
        sc = {"side": "bull", "entry": 100.0, "stop": 98.0, "t1": 104.0, "t2": 106.0}
        rows = [(99, 99.5, 98.8, 99.2)] * 3 + [(99.5, 101, 99.4, 100.8)] * 3 + [(100.8, 101, 100.2, 100.6)] + \
               [(100.6, 100.7, 97.5, 97.8)]
        self.assertEqual(planner.evaluate_plan(sc, bars(rows), opening_range=False)["status"], "stopped out")

    def test_opening_range_gate_skips_a_trigger_inside_the_opening_range(self):
        # 30 Nov 2026 in miniature: the 8:45 trigger (100) sits inside the 9:15–9:45 range (98.5–102).
        # Without the gate it fills at 9:45 and the 10:00 dip stops it out; with the gate the trigger
        # becomes the range high (102), fills on the later breakout and runs.
        sc = {"side": "bull", "entry": 100.0, "stop": 98.0, "t1": 103.0, "t2": 106.0}
        rows = ([(99.6, 100.8, 99.4, 100.5), (100.5, 102.0, 100.4, 101.6), (101.6, 101.8, 100.9, 101.0),   # 9:15
                 (101.0, 101.4, 100.3, 100.6), (100.6, 101.2, 100.2, 100.9), (100.9, 101.1, 100.1, 100.4),   # 9:30
                 (100.4, 100.6, 99.8, 100.1), (100.1, 100.2, 97.6, 97.9), (97.9, 99.0, 97.7, 98.8)]          # 9:45 → dip
                + [(98.8, 100.5, 98.6, 100.2)] * 3                                                            # 10:00
                + [(100.2, 102.4, 100.1, 102.3), (102.3, 102.6, 102.0, 102.4), (102.4, 102.7, 102.1, 102.5)]  # 10:15 close > 102
                + [(102.5, 102.6, 101.9, 102.4)]                                                              # 10:30 retest
                + [(102.4, 105.5, 102.3, 105.2)] * 3 + [(105.2, 106.4, 105.0, 106.2)])                        # → T1, T2
        day = bars(rows)
        self.assertEqual(planner.evaluate_plan(sc, day, opening_range=False)["status"], "stopped out")
        st = planner.evaluate_plan(sc, day)
        self.assertTrue(st["levels"]["gated"])
        self.assertEqual((st["levels"]["entry"], st["levels"]["stop"]), (102.0, 100.0))
        self.assertEqual(st["levels"]["t1"], 106.0)          # 103 was < 1R above 102 → measured 2R / 3R
        self.assertIn(st["status"], ("T1 hit", "T2 hit"))

    def test_conflict_means_no_best(self):
        good = {"side": "bull", "rr_ok": True, "rr1": 2.5, "sizing_ok": True, "option": {"x": 1}}
        bad = dict(good, side="bear")
        plans = {"NIFTY": {"bull": good, "bear": bad}, "BANKNIFTY": {"bull": good, "bear": bad}}
        biases = {"NIFTY": {"bias": "Bullish", "score": 3}, "BANKNIFTY": {"bias": "Bearish", "score": -3}}
        d = planner.decide(plans, biases, 14, "pre")
        self.assertTrue(d["conflict"])
        self.assertIsNone(d["best"])
        self.assertEqual(d["action"], "NO TRADE")

    def test_never_trade_against_bias_and_premarket_confidence_capped(self):
        good = {"side": "bull", "rr_ok": True, "rr1": 3, "sizing_ok": True, "option": {"x": 1}}
        bear = dict(good, side="bear")
        d = planner.decide({"NIFTY": {"bull": good, "bear": bear}}, {"NIFTY": {"bias": "Bullish", "score": 4}}, 13, "pre")
        self.assertEqual(d["best"][2], "bull")
        self.assertIn(d["confidence"], ("Low", "Medium"))   # never High before the open
        self.assertEqual(d["action"], "BUY CE on confirmation")

    def test_size_block_reason_is_the_real_reason(self):
        sz = opt.size_position(risk_pts=40, lot=65, capital=20000, risk_pct=5, ceiling_pct=10)
        blocked = {"side": "bull", "rr_ok": True, "rr1": 2, "sizing_ok": False,
                   "option": {"size": sz}, "size_reason": "one NIFTY 50 lot risks ₹2,700 — more than your daily loss limit"}
        d = planner.decide({"NIFTY": {"bull": blocked, "bear": {}}}, {"NIFTY": {"bias": "Bullish", "score": 3}}, 14, "pre")
        self.assertEqual(d["action"], "NO TRADE")
        self.assertIn("setup is valid", d["reason"])
        self.assertIn("₹2,700", d["reason"])

    def test_account_reads_settings_then_env_then_defaults(self):
        for k in ("TRADING_CAPITAL", "RISK_PCT", "DAILY_LOSS_PCT"):
            os.environ.pop(k, None)
        a = planner.account(saved={})
        self.assertEqual((a["capital"], a["risk_pct"], a["daily_loss_pct"]), (20000, 5, 10))
        self.assertTrue(a["capital_is_default"])
        os.environ["TRADING_CAPITAL"], os.environ["RISK_PCT"] = "50000", "3"
        try:
            a = planner.account(saved={})
            self.assertEqual((a["capital"], a["risk_pct"], a["source"]), (50000, 3, "repo variable"))
            a = planner.account(saved={"capital": 30000, "risk_per_trade_pct": 4, "daily_loss_limit_pct": 8})
            self.assertEqual((a["capital"], a["risk_pct"], a["daily_loss_pct"], a["source"]),
                             (30000, 4, 8, "website settings"))
        finally:
            del os.environ["TRADING_CAPITAL"], os.environ["RISK_PCT"]


class Calendar(unittest.TestCase):
    def test_december_2026(self):
        hol = [date(2026, 12, 25)]
        nexp = [date(2026, 12, d) for d in (1, 8, 15, 22, 29)]
        ev = calendar_events.month_calendar(2026, 12, hol, nexp, [date(2026, 12, 29)], [])
        by = {(e["date"], e["type"]) for e in ev}
        self.assertIn((date(2026, 12, 4), "rbi"), by)
        self.assertIn((date(2026, 12, 10), "fomc"), by)
        self.assertIn((date(2026, 12, 29), "expiry_monthly"), by)
        self.assertEqual(sum(1 for e in ev if e["type"] == "expiry_weekly"), 4)
        self.assertIn((date(2026, 12, 14), "in_cpi"), by)       # 12 Dec is a Saturday → Monday, est.
        self.assertEqual(sum(1 for e in ev if e["type"] == "us_cpi"), 1)   # fixed date wins over the rule
        rbi = next(e for e in ev if e["type"] == "rbi")
        self.assertEqual(rbi["impact"], "HIGH")
        self.assertFalse(rbi["est"])

    def test_expiry_fallback_moves_off_holiday(self):
        ev = calendar_events.month_calendar(2026, 11, [date(2026, 11, 24)], [], [], [], fixed=[])
        mon = [e for e in ev if e["type"] == "expiry_monthly"]
        self.assertEqual(mon[0]["date"], date(2026, 11, 23))   # Tuesday holiday → Monday
        self.assertTrue(mon[0]["est"])

    def test_first_trading_day(self):
        hol = set()
        self.assertTrue(calendar_events.is_first_trading_day(date(2026, 12, 1), hol))
        self.assertFalse(calendar_events.is_first_trading_day(date(2026, 12, 2), hol))
        self.assertTrue(calendar_events.is_first_trading_day(date(2026, 11, 2), hol))  # 1 Nov is a Sunday


class Schedule(unittest.TestCase):
    def test_slots(self):
        import chain
        n = lambda h, m, d=25: IST.localize(datetime(2026, 11, d, h, m))  # noqa: E731
        self.assertEqual(chain.next_slot(n(7, 0))[0], "premarket")
        self.assertEqual(chain.next_slot(n(7, 0))[1].strftime("%H:%M"), "08:45")
        self.assertEqual(chain.next_slot(n(9, 0))[0], "midday")
        self.assertEqual(chain.next_slot(n(9, 0))[1].strftime("%H:%M"), "11:45")
        self.assertEqual(chain.next_slot(n(12, 0))[0], "evening")
        nxt = chain.next_slot(n(18, 30, d=27))  # Friday evening → Monday 8:45
        self.assertEqual((nxt[0], nxt[1].day, nxt[1].strftime("%H:%M")), ("premarket", 30, "08:45"))

    def test_midday_window(self):
        import bot
        t = lambda h, m: IST.localize(datetime(2026, 11, 25, h, m))  # noqa: E731
        self.assertIsNone(bot._late_run_reason("midday", t(11, 45)))
        self.assertIsNotNone(bot._late_run_reason("midday", t(14, 30)))
        self.assertIsNone(bot._late_run_reason("premarket", t(8, 45)))


class Chunks(unittest.TestCase):
    def test_pre_block_never_split(self):
        table = "<pre>" + "\n".join("x" * 40 for _ in range(30)) + "</pre>"
        msg = "\n\n".join(["a" * 1500, "b" * 1500, table, "c" * 1500])
        for c in telegram._chunks(msg):
            self.assertEqual(c.count("<pre>"), c.count("</pre>"))
            self.assertLessEqual(len(c), telegram._TELEGRAM_MAX)


if __name__ == "__main__":
    unittest.main()
