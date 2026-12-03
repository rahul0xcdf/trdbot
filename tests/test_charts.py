"""Chart images for Telegram (modules/chart_image.py)."""
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from modules import chart_image as ci  # noqa: E402

TZ = "Asia/Kolkata"
PNG = b"\x89PNG\r\n\x1a\n"


def bars30(path, days=("2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01",
                       "2026-12-02"), seed=4):
    """30-min candles through `path` (one price per session close), with a little noise."""
    rng = np.random.default_rng(seed)
    idx = pd.DatetimeIndex([pd.Timestamp(f"{d} {h}", tz=TZ) for d in days
                            for h in ("09:15", "09:45", "10:15", "10:45", "11:15", "11:45", "12:15", "12:45",
                                      "13:15", "13:45", "14:15", "14:45", "15:15")])
    c = np.interp(np.arange(len(idx)), np.linspace(0, len(idx) - 1, len(path)), path) + rng.normal(0, 6, len(idx))
    o = np.concatenate([[path[0]], c[:-1]])
    h = np.maximum(o, c) + np.abs(rng.normal(0, 8, len(idx)))
    lo = np.minimum(o, c) - np.abs(rng.normal(0, 8, len(idx)))
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1.0}, index=idx)


# A rally to 26,080, a lower high, then a sharp fall (3 Dec 2026's set-up in miniature)
PATH = [25350, 25700, 25550, 25900, 25700, 26080, 25950, 26000, 25850, 25600, 25560, 25620]


class ChartTests(unittest.TestCase):
    def test_fib_levels(self):
        leg = {"hi": 26000.0, "lo": 25000.0, "up": True, "i0": 0, "i1": 5}
        fl = dict(ci.fib_levels(leg))
        self.assertAlmostEqual(fl[0.5], 25500.0)
        self.assertAlmostEqual(fl[0.618], 25382.0)
        down = dict(ci.fib_levels({**leg, "up": False}))
        self.assertAlmostEqual(down[0.618], 25618.0)

    def test_structure_lines_and_targets(self):
        b = bars30(PATH)
        sl = ci.structure_lines(b)
        last = float(b["Close"].iloc[-1])
        self.assertGreater(sl["bull_above"], last)
        self.assertLess(sl["bear_below"], last)
        if sl.get("down_target"):
            self.assertLess(sl["down_target"], sl["bear_below"])
        if sl.get("up_target"):
            self.assertGreater(sl["up_target"], sl["bull_above"])

    def test_index_chart_png_and_caption(self):
        b = bars30(PATH)
        sc = {"bull": {"entry": 25996.0, "stop": 25942.0, "t1": 26105.0, "rr1": 2.0, "rr_ok": True},
              "bear": {"entry": 25665.0, "stop": 25719.0, "t1": 25598.0, "rr1": 1.2, "rr_ok": False}}
        png, cap = ci.index_chart("NIFTY 50", b, {"high": 25814.0, "low": 25537.0, "close": 25670.0}, sc,
                                  when="plan for Thu 03 Dec", expected_open=25839.0)
        self.assertTrue(png.startswith(PNG))
        self.assertGreater(len(png), 20_000)
        self.assertLessEqual(len(cap), 1024)
        self.assertIn("Fib 50–61.8% zone", cap)
        self.assertIn("Up above 25,996 → T1 26,105", cap)
        self.assertIn("Down below 25,665 (no trade", cap)
        self.assertIn("Map, not a signal", cap)
        self.assertNotIn("BUY", cap)

    def test_live_setup_shape(self):
        b = bars30(PATH)
        png, cap = ci.index_chart("NIFTY 50", b, None, {"bear": {"trigger": 25677.0, "stop": 25720.0, "t1": 25535.0,
                                                                 "rr1": 3.3, "status": "waiting"}},
                                  when="now 10:05", today={"or_high": 25820.0, "or_low": 25677.0, "vwap": 25700.0})
        self.assertTrue(png.startswith(PNG))
        self.assertIn("Down below 25,677 → T1 25,535", cap)

    def test_stock_chart_and_symbols(self):
        idx = pd.bdate_range("2025-06-02", periods=300, tz=TZ)
        c = pd.Series(np.linspace(1800, 2370, 300), index=idx)
        d = pd.DataFrame({"Open": c - 5, "High": c + 20, "Low": c - 20, "Close": c, "Volume": 1e6})
        png, cap = ci.stock_chart("BEML", d, [2753.0, 3005.0])
        self.assertTrue(png.startswith(PNG))
        self.assertIn("uptrend", cap)
        self.assertIn("Levels you sent: 2,753", cap)
        self.assertEqual(ci.parse_symbols("BEML:2753/3005/3807, oberoirlty:2347 ,AVANTIFEED.NS"),
                         [("BEML", [2753.0, 3005.0, 3807.0]), ("OBEROIRLTY", [2347.0]), ("AVANTIFEED", [])])

    def test_labels_never_overlap(self):
        ys = [100.0, 100.5, 101.0, 130.0]
        pos = ci._spread(ys, 2.0)
        s = sorted(pos)
        self.assertTrue(all(b - a >= 2.0 - 1e-9 for a, b in zip(s, s[1:])))


if __name__ == "__main__":
    unittest.main()
