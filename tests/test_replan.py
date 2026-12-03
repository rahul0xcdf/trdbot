"""The live re-plan (modules/replan.py): structure changes re-draw the plan, no look-ahead, trades follow the rules."""
import os
import sys
import unittest
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import synth  # noqa: E402
from modules import paper, replan, strategies  # noqa: E402

TZ = "Asia/Kolkata"


def path_day(points, date="2026-12-01", start=26000.0, noise=4.0, seed=7):
    """5-min candles that walk through `points` [(HH:MM, price)…] with a little noise."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(f"{date} 09:15", f"{date} 15:10", freq="5min", tz=TZ)
    mins = lambda t: int(t[:2]) * 60 + int(t[3:])  # noqa: E731
    xs = np.interp([i.hour * 60 + i.minute for i in idx], [mins(t) for t, _ in points], [p for _, p in points])
    c = xs + rng.normal(0, noise, len(idx))
    o = np.concatenate([[start], c[:-1]])
    h = np.maximum(o, c) + np.abs(rng.normal(0, noise, len(idx)))
    l = np.minimum(o, c) - np.abs(rng.normal(0, noise, len(idx)))
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 1.0}, index=idx)


# Up into 10:00, a clean break down to 11:30, a bounce that fails, then a rally that turns the day up.
TURN_DAY = [("09:15", 26000), ("10:00", 26120), ("10:30", 26040), ("11:30", 25880), ("12:00", 25930),
            ("12:30", 25860), ("13:15", 25960), ("14:00", 26060), ("15:10", 26150)]
LEVELS = [("PDH", 26200.0), ("PDL", 25750.0), ("PDC", 26000.0), ("S1", 25800.0), ("R1", 26260.0)]


class ReplanTests(unittest.TestCase):
    def test_plan_flips_with_structure(self):
        day = path_day(TURN_DAY)
        r = replan.run(day, sl_buf=30, levels=LEVELS)
        dirs = [e["dir"] for e in r["events"]]
        self.assertIn("down", dirs)
        self.assertIn("up", dirs)
        self.assertTrue(any(e["kind"] == "CHoCH" for e in r["events"]), "the turn is a change of character")
        sides = [v["side"] for v in r["versions"] if v["source"] in ("break", "BOS", "CHoCH")]
        self.assertIn("bear", sides)
        self.assertIn("bull", sides, "after the day turns up, the plan must turn bullish")
        for v in r["versions"]:
            if v.get("side") == "bull" and v.get("stop") is not None:
                self.assertLess(v["stop"], v["trigger"])
            if v.get("side") == "bear" and v.get("stop") is not None:
                self.assertGreater(v["stop"], v["trigger"])
        self.assertTrue(r["summary"])

    def test_no_look_ahead(self):
        """Replaying the first n candles gives exactly the same history as the full day up to that time."""
        day = path_day(TURN_DAY, seed=11)
        full = replan.run(day, sl_buf=30, levels=LEVELS)
        for n in range(10, len(day), 7):
            part = replan.run(day.iloc[:n], sl_buf=30, levels=LEVELS)
            cut = day.index[n - 1] + pd.Timedelta(minutes=5)
            want = [(e["t"], e["kind"], e["dir"], e["level"]) for e in full["events"] if e["t"] <= cut]
            got = [(e["t"], e["kind"], e["dir"], e["level"]) for e in part["events"]]
            self.assertEqual(got, want, f"events differ when cut at {cut}")
            vf = [(v["t_from"], v["source"], v.get("trigger"), v["status"]) for v in full["versions"] if v["t_from"] <= cut]
            vp = [(v["t_from"], v["source"], v.get("trigger"), v["status"]) for v in part["versions"]]
            # a version that was still "waiting" at the cut may have been filled later in the full run
            self.assertEqual([x[:3] for x in vp], [x[:3] for x in vf])

    def test_trades_follow_the_rules(self):
        for seed in range(6):
            day = path_day(TURN_DAY, seed=seed, noise=6)
            r = replan.run(day, sl_buf=30, levels=LEVELS)
            for t in r["trades"]:
                up = t["side"] == "bull"
                self.assertGreaterEqual(t["fill_t"].hour * 60 + t["fill_t"].minute, 9 * 60 + 45)
                self.assertLessEqual(t["fill_t"].hour * 60 + t["fill_t"].minute, 14 * 60 + 45)
                self.assertGreater(t["risk"], 0)
                self.assertEqual(round(t["r"], 2), round(t["pts"] / t["risk"], 2))
                if t["why"] == "stop":
                    self.assertAlmostEqual(t["pts"], -t["risk"], delta=0.02)
                self.assertTrue((t["exit"] - t["entry"]) * (1 if up else -1) == t["pts"] or abs(
                    (t["exit"] - t["entry"]) * (1 if up else -1) - t["pts"]) < 0.02)
            self.assertLessEqual(len(r["trades"]), replan.DEFAULTS["max_trades"])

    def test_chop_stands_aside(self):
        """Swings that keep breaking each other both ways: after max_flips turns the engine stands aside."""
        pts, hh, amp = [("09:15", 26000)], 9 * 60 + 15, 40
        for i in range(1, 9):
            hh += 45
            amp += 25
            pts.append((f"{hh // 60:02d}:{hh % 60:02d}", 26000 + (amp if i % 2 else -amp)))
        r = replan.run(path_day(pts, noise=3), sl_buf=20, levels=LEVELS)
        self.assertGreater(r["flips"], replan.DEFAULTS["max_flips"])
        self.assertEqual(r["state"], "chop")
        chop_t = next(v["t_from"] for v in r["versions"] if v["source"] == "chop")
        self.assertFalse([t for t in r["trades"] if t["fill_t"] > chop_t], "no entries after standing aside")

    def test_morning_plan_until_first_break(self):
        day = path_day(TURN_DAY)
        m = {"bull": {"entry": 26150.0, "stop": 26110.0, "t1": 26260.0, "t2": 26300.0}}
        r = replan.run(day, sl_buf=30, levels=LEVELS, morning=m)
        self.assertEqual(r["versions"][0]["source"], "8:45 plan")
        self.assertEqual(r["versions"][0]["plans"][0]["trigger"], 26150.0)

    def test_trend_from_the_open_breaks_the_opening_range(self):
        """3 Dec 2026: NIFTY sold off from 9:15 and never formed a 15-min swing low, so the engine kept the
        8:45 bullish plan at 10:10, 240 pts lower. The 9:15–9:45 range giving way is the first break."""
        day = path_day([("09:15", 26000), ("09:30", 25985), ("09:45", 25950), ("10:30", 25800),
                        ("11:30", 25720), ("15:10", 25700)], noise=2)
        m = {"bull": {"entry": 26200.0, "stop": 26150.0, "t1": 26300.0, "t2": 26350.0}}
        r = replan.run(day, sl_buf=30, levels=LEVELS, morning=m)
        first = r["events"][0]
        self.assertEqual((first["dir"], first["or"]), ("down", True))
        self.assertLessEqual(first["t"].hour * 60 + first["t"].minute, 10 * 60 + 15)
        v = next(v for v in r["versions"] if v["source"] != "8:45 plan")
        self.assertEqual(v["side"], "bear", "the bullish 8:45 plan must be replaced")
        self.assertIn("opening-range low", v["note"])
        old = replan.run(day, sl_buf=30, levels=LEVELS, morning=m, params={"or_seed": False})
        self.assertFalse([e for e in old["events"] if e["t"] <= first["t"]], "the old engine was blind here")

    def test_public_is_json_safe(self):
        import json
        from modules.publish import clean
        r = replan.run(path_day(TURN_DAY), sl_buf=30, levels=LEVELS)
        out = json.loads(json.dumps(clean(replan.public(r))))
        self.assertIn(out["state"], ("waiting", "watching", "in trade", "chop", "done"))
        self.assertTrue(out["versions"])

    def test_paper_strategy_matches_engine(self):
        """The paper strategy fires exactly on the candles where the engine's retest entries fill."""
        checked = 0
        for seed in range(12):
            bars = synth.intraday(["2026-11-27", "2026-11-30", "2026-12-01"], start=26000.0, seed=seed, upto="15:10")
            bars["W"] = 1.0
            day = bars[bars.index.date == pd.Timestamp("2026-12-01").date()]
            end = (day.index[-1] + pd.Timedelta(minutes=6)).to_pydatetime()
            ctx_full = paper.intraday_ctx(bars, end)
            ctx_full["atr_d"] = 250.0
            fills = {t["fill_t"] for t in replan.for_ctx("NIFTY", ctx_full)["trades"]}
            if not fills:
                continue
            strat = strategies.REGISTRY["replan"]
            fired = set()
            for i in range(3, len(day)):
                t_now = (day.index[i] + pd.Timedelta(minutes=5, seconds=30)).to_pydatetime()
                ctx = paper.intraday_ctx(bars, t_now)
                ctx["atr_d"] = 250.0
                for sg in strat.signals("NIFTY", ctx, {}, t_now, {}):
                    fired.add(sg["bar_t"] + pd.Timedelta(minutes=5))
            self.assertEqual(fired, fills, f"seed {seed}")
            checked += 1
        self.assertGreaterEqual(checked, 3, "need real entries to compare")

    def test_registry(self):
        self.assertIn("replan", strategies.REGISTRY)
        self.assertEqual(strategies.REGISTRY["replan"].style, "buy")


if __name__ == "__main__":
    unittest.main()
