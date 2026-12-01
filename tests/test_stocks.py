"""Stock options radar (modules/stocks.py) on synthetic data — no network."""
import os
import sys
import types
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from modules import stocks  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 12, 1)
EXP = date(2026, 12, 29)


def daily(drift: float, n: int = 300, seed: int = 0, vol: float = 1e6) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp(TODAY - timedelta(days=1)), periods=n)
    close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.012, n)))
    o = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({"Open": o, "High": np.maximum(o, close) * 1.004, "Low": np.minimum(o, close) * 0.996,
                         "Close": close, "Volume": vol * (1 + rng.random(n))}, index=idx)


def fo_stock(spot: float, oi_now: float, oi_chg: float, px_prev: float, lot: int = 500,
             ce_vol: float = 4000, pe_oi_chg: float = 0, ce_oi_chg: float = 0) -> dict:
    step = round(spot * 0.02, 0) or 1
    strikes = [round(spot / step) * step + i * step for i in range(-5, 6)]
    opt = []
    for k in strikes:
        for kind in ("CE", "PE"):
            itm = (spot - k) if kind == "CE" else (k - spot)
            opt.append({"expiry": EXP, "strike": k, "kind": kind, "close": max(itm, 0) + spot * 0.02,
                        "oi": 50_000.0 * (3 if (kind == "CE" and k > spot + step) or (kind == "PE" and k < spot - step) else 1),
                        "chg_oi": pe_oi_chg if kind == "PE" else ce_oi_chg, "vol": ce_vol})
    return {"lot": lot, "spot": spot, "opt": opt,
            "fut": [{"expiry": EXP, "close": spot, "prev": px_prev, "oi": oi_now, "chg_oi": oi_chg, "vol": 1000.0}]}


class Pieces(unittest.TestCase):
    def test_option_liquidity_pcr_and_walls(self):
        o = stocks.opt_flow(fo_stock(1000.0, 1e6, 0, 990.0), TODAY)
        self.assertEqual(o["liquidity"], "A")
        self.assertEqual(o["atm"], 1000.0)
        self.assertGreater(o["call_wall"], 1000.0)
        self.assertLess(o["put_wall"], 1000.0)
        thin = stocks.opt_flow(fo_stock(1000.0, 1e6, 0, 990.0, ce_vol=3), TODAY)
        self.assertEqual(thin["liquidity"], "C")

    def test_futures_buildup(self):
        now = fo_stock(1000.0, 1.1e6, 1e5, 980.0)
        old = fo_stock(960.0, 1.0e6, 0, 950.0)
        f = stocks.fut_flow(now, old, False, None, None)
        self.assertEqual(f["day"]["label"], "long buildup")
        self.assertEqual(f["week"]["label"], "long buildup")
        short = stocks.fut_flow(fo_stock(950.0, 1.1e6, 1e5, 980.0), None, False, None, None)
        self.assertEqual(short["day"]["label"], "short buildup")
        # live OI overrides the last session during market hours
        live = stocks.fut_flow(now, old, False, {"oi": 900.0, "prev_oi": 1000.0}, 1.2)
        self.assertEqual(live["day"]["label"], "short covering")
        self.assertTrue(live["day"]["live"])

    def test_move_quality_flags_shorts_into_a_rally(self):
        t = {"buyers_pct": 55}
        q = stocks.move_quality(t, {"week": {"label": "short buildup"}}, "up")
        self.assertEqual(q["tone"], "warn")
        self.assertIn("55%", q["text"])
        self.assertEqual(stocks.move_quality(t, {"week": {"label": "long buildup"}}, "up")["tone"], "good")

    def test_keyword_fallback_is_cautious(self):
        one = [{"title": "Company bags big order"}]
        self.assertEqual(stocks.keyword_tone(one, []), 0)
        two = one + [{"title": "Shares jump to record high"}]
        self.assertEqual(stocks.keyword_tone(two, []), 1)
        self.assertEqual(stocks.keyword_tone([{"title": "SEBI probe"}, {"title": "Stock plunges"}], []), -1)

    def test_month_model_orders_by_its_inputs(self):
        def row(sym, mom, fut, pcr, adx):
            return {"symbol": sym, "tech": {"mom_12_1": mom, "adx": adx}, "opt": {"pcr": pcr},
                    "layers": {"futures_week": {"v": fut}}}
        rows = [row("WIN", 60, 0.8, 1.1, 35), row("MID", 10, 0.0, 0.7, 20), row("LOSE", -30, -0.8, 0.4, 15)]
        mm = stocks.month_model(rows)
        self.assertGreater(mm["WIN"]["score"], mm["MID"]["score"])
        self.assertGreater(mm["MID"]["score"], mm["LOSE"]["score"])
        self.assertTrue(-100 <= mm["LOSE"]["score"] <= 100)


class Build(unittest.TestCase):
    def test_build_payload(self):
        syms = [f"S{i:02d}" for i in range(30)]
        px = {s: daily(0.002 - i * 0.00015, seed=i) for i, s in enumerate(syms)}
        px["NIFTY"] = daily(0.0005, seed=99)
        fo_now = {s: fo_stock(float(px[s]["Close"].iloc[-1]), 1e6 + i * 1e4, (i - 15) * 5e3,
                              float(px[s]["Close"].iloc[-2]), ce_vol=4000 if i != 3 else 2) for i, s in enumerate(syms)}
        fo_old = {s: fo_stock(float(px[s]["Close"].iloc[-6]), 1e6, 0, float(px[s]["Close"].iloc[-7])) for s in syms}
        sessions = [d.date() for d in px["NIFTY"].index]

        def fo_day(d):
            return fo_now if d == sessions[-1] else fo_old if d == sessions[-6] else None
        patches = [
            mock.patch.object(stocks, "fo_day", side_effect=fo_day),
            mock.patch.object(stocks, "prices", return_value=px),
            mock.patch.object(stocks, "delivery_history", return_value=[(sessions[-1], {s: {"pct": 50.0, "qty": 1} for s in syms}),
                                                                       (sessions[-2], {s: {"pct": 40.0, "qty": 1} for s in syms})]),
            mock.patch.object(stocks, "company_info", return_value={s: {"name": f"Co {s}", "industry": "Tech" if i % 2 else "Bank"}
                                                                    for i, s in enumerate(syms)}),
            mock.patch.object(stocks, "ban_list", return_value=(TODAY, {"S00"})),
            mock.patch.object(stocks, "announcements", return_value={"S05": [{"date": "2026-11-30 18:00", "what": "Bagging/Receiving of orders",
                                                                              "text": "Order win", "link": None}]}),
            mock.patch.object(stocks, "results_calendar", return_value={"S01": {"date": "2026-12-10", "what": "Financial Results"}}),
            mock.patch.object(stocks, "live_oi", return_value={}),
            mock.patch.object(stocks, "load_track", return_value=None),
        ]
        for p in patches:
            p.start()
        try:
            news = lambda sym, name: [{"title": f"{name} bags order", "source": "T", "link": None, "date": "2026-11-30"},  # noqa: E731
                                      {"title": f"{name} shares jump", "source": "T", "link": None, "date": "2026-11-30"}]
            out = stocks.build(datetime(2026, 12, 1, 18, 5, tzinfo=IST), "evening", use_ai=False, news_fetch=news)
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertTrue(out["ok"])
        self.assertEqual(out["market"]["total"], 30)
        for h in ("month", "week", "news"):
            for side in ("up", "down"):
                L = out["lists"][h][side]
                self.assertLessEqual(len(L), 10)
                self.assertNotIn("S00", L, "banned stocks never make a list")
                self.assertNotIn("S03", L, "illiquid options never make a list")
                for s in L:
                    self.assertIn(s, out["stocks"])
        self.assertEqual(len(out["lists"]["month"]["up"]), 10)
        m = out["stocks"][out["lists"]["month"]["up"][0]]
        self.assertGreater(m["month"]["score"], out["stocks"][out["lists"]["month"]["down"][0]]["month"]["score"])
        self.assertEqual(m["ideas"]["month"]["kind"], "CE")
        self.assertTrue(all(out["stocks"][s]["tech"]["ret_1w"] > 0 for s in out["lists"]["week"]["up"]))
        self.assertTrue(out["lists"]["news"]["up"], "positive headlines put stocks on the news list")
        u = {r["symbol"]: r for r in out["universe"]}
        self.assertTrue(u["S00"]["banned"])
        self.assertEqual(u["S01"]["event"], "2026-12-10")
        self.assertIsNotNone(u["S10"]["deliv_avg"])

        # the Telegram version: one short message, phone-width tables, no capital figures
        import re
        from modules import telegram
        msg = stocks.telegram_summary(out)
        self.assertEqual(len(telegram._chunks(msg)), 1)
        self.assertLessEqual(len(msg), 1500)
        self.assertIn(out["lists"]["month"]["up"][0], msg)
        self.assertIn(out["lists"]["month"]["down"][0], msg)
        for block in re.findall(r"<pre>(.*?)</pre>", msg, re.S):
            self.assertTrue(all(len(x) <= 32 for x in block.split("\n")))
        self.assertNotIn("capital", msg.lower())


if __name__ == "__main__":
    unittest.main()
