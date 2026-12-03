"""Tests for the live desk: 4H structure, order flow, strategies and the paper books (no network)."""
import os
import sys
import types
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from modules import lab, levels as lv, orderflow as of, paper, strategies, structure  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def ohlc(closes, start="2026-09-01 09:15", freq="5min", spread=0.0015):
    idx = pd.date_range(start, periods=len(closes), freq=freq, tz="Asia/Kolkata")
    c = np.asarray(closes, float)
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) * (1 + spread / 3)
    l = np.minimum(o, c) * (1 - spread / 3)
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 0.0}, index=idx)


def session_bars(days, closes_per_day):
    frames = []
    for d, cl in zip(days, closes_per_day):
        frames.append(ohlc(cl, start=f"{d} 09:15"))
    df = pd.concat(frames)
    df["W"] = 1.0
    return df


class Structure(unittest.TestCase):
    def test_4h_alignment_and_official_close(self):
        idx = pd.date_range("2026-11-30 09:15", periods=7, freq="60min", tz="Asia/Kolkata")
        h1 = pd.DataFrame({"Open": range(100, 107), "High": range(101, 108), "Low": range(99, 106),
                           "Close": range(100, 107), "Volume": 0.0}, index=idx)
        daily = pd.DataFrame({"Open": [100.0], "High": [120.0], "Low": [99.0], "Close": [120.0], "Volume": [0.0]},
                             index=pd.DatetimeIndex([pd.Timestamp("2026-11-30", tz="Asia/Kolkata")]))
        b4 = structure.bars_4h(h1, daily)
        self.assertEqual([t.strftime("%H:%M") for t in b4.index], ["09:15", "13:15"])
        self.assertEqual(b4["Close"].iloc[0], 103)          # 9:15..12:15 → last close 103
        self.assertEqual(b4["Close"].iloc[-1], 120.0)       # patched to the official close
        self.assertEqual(b4["High"].iloc[-1], 120.0)

    def test_uptrend_swings_and_bos(self):
        # zig-zag up: higher highs and higher lows
        legs = []
        p = 100.0
        for i in range(8):
            legs += list(np.linspace(p, p + 10, 6))[1:]
            legs += list(np.linspace(p + 10, p + 4, 4))[1:]
            p += 4
        df = ohlc(legs, freq="240min", spread=0.004)
        piv = structure.pivots(df, k=2)
        labels = [x["label"] for x in piv if x["label"]]
        self.assertIn("HH", labels)
        self.assertIn("HL", labels)
        self.assertNotIn("LL", labels[-4:])
        events, trend = structure.structure_breaks(df, piv)
        self.assertEqual(trend, 1)
        self.assertTrue(all(e["dir"] == "up" for e in events[-2:]))
        a = structure.analyse("NIFTY", df, k=2)
        self.assertEqual(a["trend"]["direction"], "up")

    def test_demand_zone_from_base_and_rally(self):
        closes = [100 + 0.2 * np.sin(i) for i in range(30)] + [100.2, 100.1, 100.3] + [104, 107, 108, 109, 110] + [109.5] * 5
        df = ohlc(closes, freq="240min", spread=0.002)
        zones = structure.sd_zones(df, structure.indicators.atr(df))
        dem = [z for z in zones if z["type"] == "demand"]
        self.assertTrue(dem, "a base followed by a strong rally is a demand zone")
        self.assertLess(dem[0]["high"], 104)
        self.assertEqual(dem[0]["freshness"], "fresh")

    def test_no_look_ahead_in_breaks(self):
        df = ohlc([100, 101, 105, 103, 102, 101, 103, 106, 104, 103, 104, 108], freq="240min")
        piv = structure.pivots(df, k=2)
        events, _ = structure.structure_breaks(df, piv)
        for e in events:
            src = next(p for p in piv if p["t"] == e["swing_t"])
            self.assertGreaterEqual(e["i"], src["confirmed_i"])


class OrderFlow(unittest.TestCase):
    def test_classify_matrix(self):
        self.assertEqual(of.classify(+50, +2.0)["label"], "long buildup")
        self.assertEqual(of.classify(-50, +2.0)["label"], "short buildup")
        self.assertEqual(of.classify(+50, -2.0)["label"], "short covering")
        self.assertEqual(of.classify(-50, -2.0)["label"], "long unwinding")
        self.assertEqual(of.classify(+50, 0.1)["label"], "flat OI")

    def test_futures_flow_sums_all_expiries(self):
        live = [{"expiry": date(2026, 12, 29), "last": 26100.0, "change": 100.0, "pchange": 0.4, "oi": 100.0, "spot": 26090.0},
                {"expiry": date(2027, 1, 25), "last": 26250.0, "change": 95.0, "pchange": 0.4, "oi": 60.0, "spot": 26090.0}]
        prev = {"NIFTY": [{"oi": 150.0}, {"oi": 20.0}]}  # rollover: near OI fell, next rose
        f = of.futures_flow("NIFTY", live, prev)
        self.assertEqual(f["oi"], 160)
        self.assertEqual(f["oi_prev"], 170)
        self.assertEqual(f["label"], "short covering")


def model_market(key, hist, now, st=None):
    spot = float(hist["Close"].iloc[-1])
    return {"bars5": hist, "path": hist.tail(1), "spot": spot, "s4": (st or {}).get("4H"), "s1": (st or {}).get("1H"),
            "flow": 0.0, "chain_flow": None, "chain": lab.model_chain(key, spot, now)}


class Paper(unittest.TestCase):
    def test_charges_match_schedule(self):
        # ₹10,000 buy, ₹12,000 sell: brokerage 40, STT 18, txn 7.71, GST 18% …
        c = paper.charges(10000, 12000)
        self.assertAlmostEqual(c, 40 + 18 + 22000 * 0.0003503 + 22000 * 1e-6 + 0.18 * (40 + 22000 * 0.0003503 + 22000 * 1e-6) + 0.3, places=1)

    def test_settings_clamped(self):
        s = paper.settings_from({"capital": 50, "risk_per_trade_pct": 90, "instruments": ["XYZ"], "strategies": ["nope"]})
        self.assertEqual(s["capital"], 1000)
        self.assertEqual(s["risk_per_trade_pct"], 25)
        self.assertEqual(s["instruments"], ["NIFTY", "BANKNIFTY"])
        self.assertEqual(s["strategies"], strategies.ALL)

    def test_saved_strategy_choices(self):
        """Website-saved toggles and primary are honoured; strategies added after the save still run."""
        s = paper.settings_from({"strategies": ["orb15", "ema_cross"], "primary_strategy": "ema_cross",
                                 "strategies_known": ["orb15", "ema_cross", "trend_pullback"]})
        self.assertIn("orb15", s["strategies"])
        self.assertIn("ema_cross", s["strategies"])
        self.assertNotIn("trend_pullback", s["strategies"], "switched off on the website → stays off")
        self.assertIn("replan", s["strategies"], "not in the list the user saw → new, runs by default")
        self.assertEqual(s["primary_strategy"], "ema_cross")
        all_known = paper.settings_from({"strategies": ["orb15"], "strategies_known": strategies.ALL})
        self.assertEqual(all_known["strategies"], ["orb15"])
        self.assertEqual(all_known["primary_strategy"], "orb15", "the primary must be a strategy that runs")
        exact = paper.settings_from({"strategies": ["orb15", "pdhl"]})
        self.assertEqual(exact["strategies"], ["orb15", "pdhl"], "a list without strategies_known is exact")

    def test_small_account_takes_the_minimum_ticket_inside_the_loss_room(self):
        # ₹20,000 account, 5% target (₹1,000): a 60-pt NIFTY stop risks more than that on every strike,
        # so the desk takes 1 lot on the cheapest-risk strike while it fits today's loss room.
        now = datetime(2026, 11, 25, 10, 30, tzinfo=IST)
        chain = lab.model_chain("NIFTY", 26000, now, 14)
        s = paper.settings_from({})
        args = ("NIFTY", "bull", chain, 26000, 25940, 26150, now, s, 20000, 14)
        none, why, tried = paper.choose_option(*args)                  # no ceiling → old behaviour
        self.assertIsNone(none)
        self.assertIn("per-trade limit", why)
        pick, _, tried = paper.choose_option(*args, ceiling=2000)
        self.assertTrue(pick["min_lot"])
        over = [t for t in tried if t.get("over_risk")]
        self.assertEqual(pick["risk_rs"], min(t["risk_rs"] for t in over))
        self.assertGreater(pick["risk_rs"], 1000)
        self.assertLessEqual(pick["risk_rs"], 2000)
        none, why, _ = paper.choose_option(*args, ceiling=500)          # after a loss: no room left
        self.assertIsNone(none)
        self.assertIn("loss room", why)

    def test_target_needs_room(self):
        obs = [("4H supply zone", 105.0, True), ("day high", 112.0, False)]
        t, why, rr = paper.pick_target("bull", 100.0, 5.0, obs, 1.5)
        self.assertIsNone(t)
        self.assertIn("no room", why)
        t, why, rr = paper.pick_target("bull", 100.0, 2.0, obs, 1.5)
        self.assertGreaterEqual(rr, 1.5)

    def test_orb_signal_only_on_closed_candle_and_once(self):
        day = "2026-11-25"
        prev = [26000 + i for i in range(75)]
        today = [26070, 26080, 26060] + [26075] * 3 + [26110, 26140, 26150, 26160, 26170, 26180]
        df = session_bars(["2026-11-24", day], [prev, today])
        orb = strategies.REGISTRY["orb15"]
        # 09:45 bar (index 6) closes above the 9:15–9:30 high → evaluated at 09:50:30
        now = datetime(2026, 11, 25, 9, 50, 30, tzinfo=IST)
        ctx = paper.intraday_ctx(df[df.index <= pd.Timestamp("2026-11-25 09:45", tz="Asia/Kolkata")], now)
        mem = {}
        sigs = orb.signals("NIFTY", ctx, {}, now, mem)
        self.assertEqual([s["side"] for s in sigs], ["bull"])
        self.assertEqual(orb.signals("NIFTY", ctx, {}, now, mem), [], "fires once per side per day")
        # a forming (unclosed) candle is never used
        early = datetime(2026, 11, 25, 9, 48, tzinfo=IST)
        ctx2 = paper.intraday_ctx(df[df.index <= pd.Timestamp("2026-11-25 09:45", tz="Asia/Kolkata")], early)
        self.assertNotEqual(ctx2["last_t"], pd.Timestamp("2026-11-25 09:45", tz="Asia/Kolkata"))

    def test_book_trades_stops_and_tags_account_fit(self):
        days = ["2026-11-23", "2026-11-24", "2026-11-25"]
        rng = np.random.default_rng(3)
        sess = [list(26000 + np.cumsum(rng.normal(0, 8, 75))) for _ in days[:-1]]
        up = list(26000 + np.linspace(0, 160, 75) + rng.normal(0, 6, 75))
        df = session_bars(days, sess + [up])
        book = paper.Book({"instruments": ["NIFTY"], "strategies": ["orb15", "ema_cross", "straddle920"]})
        for t in df[df.index.date == date(2026, 11, 25)].index:
            now = (t + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()
            hist = df[df.index <= t]
            book.step(now, {"NIFTY": model_market("NIFTY", hist, now)})
        end = datetime(2026, 11, 25, 15, 31, tzinfo=IST)
        book.force_close(end, {"NIFTY": model_market("NIFTY", df, end)})
        trades = [t for d in book.desks.values() for t in d.st["trades"]]
        self.assertTrue(trades, "a steady up-day produces trades")
        for t in trades:
            self.assertEqual(t["status"], "closed")
            self.assertIn("account_fit", t)
            self.assertIsNotNone(t["pnl"])
            if t["strategy"] != "straddle920":
                self.assertLess(t["entry"]["t"], t["exit"]["t"])
                # a stop-out never loses much more than the planned risk
                if "stop" in t["exit"]["reason"]:
                    self.assertGreater(t["pnl"]["r"], -1.5)
        st = [t for t in trades if t["strategy"] == "straddle920"]
        self.assertEqual(len(st), 1)
        self.assertFalse(st[0]["account_fit"]["ok"], "a short straddle needs more margin than ₹20,000")
        rows = book.leaderboard()
        self.assertEqual({r["id"] for r in rows}, {"orb15", "ema_cross", "straddle920"})

    def test_telegram_alerts_are_short_and_show_no_capital(self):
        import re
        sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
        import live
        days = ["2026-11-23", "2026-11-24", "2026-11-25"]
        rng = np.random.default_rng(3)
        sess = [list(26000 + np.cumsum(rng.normal(0, 8, 75))) for _ in days[:-1]]
        up = list(26000 + np.linspace(0, 160, 75) + rng.normal(0, 6, 75))
        df = session_bars(days, sess + [up])
        book = paper.Book({"instruments": ["NIFTY"], "strategies": ["orb15", "ema_cross"],
                           "primary_strategy": "orb15", "capital": 1e6})
        notes = []
        for t in df[df.index.date == date(2026, 11, 25)].index:
            now = (t + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()
            notes += book.step(now, {"NIFTY": model_market("NIFTY", df[df.index <= t], now)})
        end = datetime(2026, 11, 25, 15, 31, tzinfo=IST)
        notes += book.force_close(end, {"NIFTY": model_market("NIFTY", df, end)})
        notes.append(live.day_summary(book, end))
        self.assertTrue(any("Paper BUY" in n for n in notes), notes)
        self.assertTrue(any("Paper EXIT" in n for n in notes), notes)
        for n in notes:
            plain = re.sub(r"<[^>]+>", "", n).lower()
            for word in ("equity", "capital", " of ₹", "risk ₹"):
                self.assertNotIn(word, plain, n)
            self.assertLessEqual(len(n), 700, n)
            self.assertEqual(n.count("<pre>"), n.count("</pre>"))

    def test_paper_desk_stays_off_telegram_by_default(self):
        from unittest import mock
        sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
        import live
        from modules import telegram
        env = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(telegram, "send_telegram") as sent:
            os.environ.pop("PAPER_TELEGRAM", None)
            os.environ.pop("DRY_RUN", None)
            live.send_tg("📝 Paper BUY · test")
            sent.assert_not_called()
            os.environ["PAPER_TELEGRAM"] = "1"
            live.send_tg("📝 Paper BUY · test")
            sent.assert_called_once()
            os.environ.pop("PAPER_TELEGRAM", None)

    def test_afternoon_leg_does_not_double_count_morning_trades(self):
        """Leg 2 (12:31) reloads the morning's closed trades from the website into `history` AND gets the
        same trades back in today's state. Stats / leaderboard must count each trade once."""
        days = ["2026-11-23", "2026-11-24", "2026-11-25"]
        rng = np.random.default_rng(3)
        sess = [list(26000 + np.cumsum(rng.normal(0, 8, 75))) for _ in days[:-1]]
        up = list(26000 + np.linspace(0, 160, 75) + rng.normal(0, 6, 75))
        df = session_bars(days, sess + [up])
        cfg = {"instruments": ["NIFTY"], "strategies": ["orb15", "ema_cross"]}
        leg1 = paper.Book(cfg)
        for t in df[df.index.date == date(2026, 11, 25)].index[:40]:
            now = (t + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()
            leg1.step(now, {"NIFTY": model_market("NIFTY", df[df.index <= t], now)})
        closed = leg1.closed_trades()
        self.assertTrue(closed, "the morning needs closed trades for this test")
        before = {r["id"]: r["all"]["trades"] for r in leg1.leaderboard()}
        # what live._load_book hands leg 2: website history (incl. today's closed) + today's states
        leg2 = paper.Book(cfg, history=closed, states=leg1.states())
        leg2.ensure_day(datetime(2026, 11, 25, 12, 31, tzinfo=IST))
        self.assertEqual({r["id"]: r["all"]["trades"] for r in leg2.leaderboard()}, before)
        self.assertEqual(len(leg2.closed_trades()), len(closed))
        # and the next morning, yesterday's trades are history exactly once
        nxt = paper.Book(cfg, history=closed, states=leg1.states())
        nxt.ensure_day(datetime(2026, 11, 26, 8, 47, tzinfo=IST))
        self.assertEqual(sum(r["all"]["trades"] for r in nxt.leaderboard()), len(closed))
        self.assertTrue(all(r["today_trades"] == 0 for r in nxt.leaderboard()))

    def test_trailed_stop_does_not_replay_old_candles(self):
        desk = paper.Desk({"instruments": ["NIFTY"]}, strategy=strategies.REGISTRY["trend_pullback"])
        now = datetime(2026, 11, 25, 10, 0, 30, tzinfo=IST)
        desk.ensure_day(now)
        tr = {"id": "x", "key": "NIFTY", "side": "bull", "status": "open", "trail": "initial", "thesis": None,
              "option": {"strike": 26000, "kind": "CE", "expiry": date(2026, 12, 1), "iv": 13, "qty": 65, "name": "n"},
              "entry": {"t": now, "spot": 26000.0, "premium": 100.0, "signal_t": now},
              "stop": {"spot": 25980.0, "premium": 90.0, "hard_premium": 1.0}, "target": {"spot": 26100.0, "premium": 150.0},
              "risk": {"spot_pts": 20.0, "rupees": 800.0}, "mfe_spot": 26000.0, "mae_spot": 26000.0,
              "mfe_pnl": 0.0, "mae_pnl": 0.0, "mark": {}, "events": []}
        desk.st["trades"].append(tr)
        bars1 = ohlc([25990, 26022, 26025], start="2026-11-25 10:01", freq="1min", spread=0.0)
        bars1.loc[bars1.index[0], "Low"] = 25985  # dipped (not to the stop) before the +1R push
        desk._manage(tr, datetime(2026, 11, 25, 10, 4, 5, tzinfo=IST), {"path": bars1, "spot": 26024.0})
        self.assertEqual(tr["trail"], "breakeven")
        self.assertEqual(tr["status"], "open")
        # next cycle: same candles again + one new one above breakeven → must stay open
        more = pd.concat([bars1, ohlc([26030], start="2026-11-25 10:04", freq="1min", spread=0.0)])
        desk._manage(tr, datetime(2026, 11, 25, 10, 5, 5, tzinfo=IST), {"path": more, "spot": 26030.0})
        self.assertEqual(tr["status"], "open", "the 10:01 dip below entry happened before the stop moved")


if __name__ == "__main__":
    unittest.main()
