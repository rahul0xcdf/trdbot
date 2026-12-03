"""The 10:00–11:30 opening check (modules/opening_check.py + live.Runner.opening)."""
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytz

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from test_replan import LEVELS, path_day  # noqa: E402
from modules import opening_check, replan  # noqa: E402

IST = pytz.timezone("Asia/Kolkata")
# 3 Dec 2026 in miniature: a gap-up that sells off from 9:15 through the opening range and yesterday's close
SELL_OFF = [("09:15", 26000), ("09:30", 25985), ("09:45", 25950), ("10:30", 25800), ("11:30", 25720),
            ("15:10", 25700)]
MORNING = {"NIFTY": {"bull": {"entry": 26200.0, "stop": 26150.0, "t1": 26300.0, "t2": 26350.0}}}
PREV = {"high": 26020.0, "low": 25750.0, "close": 25960.0}


def inputs_at(points, now, morning=MORNING):
    day = path_day(points, date="2026-12-03", noise=2)
    day = day[day.index + __import__("pandas").Timedelta(minutes=5) <= now]
    rp = replan.run(day, sl_buf=30, levels=LEVELS, morning=(morning or {}).get("NIFTY"))
    return {"NIFTY": {"day": day, "replan": rp, "morning": (morning or {}).get("NIFTY"), "prev": PREV}}


def phone_safe(tc, msg):
    tc.assertLessEqual(len(msg), 2600)
    for block in re.findall(r"<pre>(.*?)</pre>", msg, re.S):
        for line in block.split("\n"):
            tc.assertLessEqual(len(line), 34, line)
    plain = re.sub(r"<[^>]+>", "", msg).lower()
    for word in ("capital", "equity", "website", "http", "www.", "dashboard", "buy "):
        tc.assertNotIn(word, plain)
    for tag in ("b", "i", "pre"):
        tc.assertEqual(msg.count(f"<{tag}>"), msg.count(f"</{tag}>"))


class OpeningCheckTests(unittest.TestCase):
    def test_nothing_before_a_break(self):
        now = IST.localize(datetime(2026, 12, 3, 9, 50))
        self.assertIsNone(opening_check.build(now, inputs_at(SELL_OFF, now)))

    def test_sell_off_through_the_opening_range(self):
        now = IST.localize(datetime(2026, 12, 3, 10, 6))
        msg = opening_check.build(now, inputs_at(SELL_OFF, now))
        self.assertIsNotNone(msg)
        self.assertIn("Opening check · 10:06 AM", msg)
        self.assertIn("broke down 10:00", msg)
        self.assertIn("below the opening-range low", msg)
        self.assertIn("The 8:45 up idea (above 26,200) is off.", msg)
        self.assertIn("Gap-up filled: now below yesterday's close 25,960.", msg)
        self.assertRegex(msg, r"Now: PE setup only on a retest of [\d,]+ that holds")
        self.assertIn("No retest → no trade", msg)
        phone_safe(self, msg)

    def test_index_without_a_break_says_so(self):
        now = IST.localize(datetime(2026, 12, 3, 10, 6))
        x = inputs_at(SELL_OFF, now)
        flat = inputs_at([("09:15", 64000), ("15:10", 64010)], now, morning=None)["NIFTY"]
        x["BANKNIFTY"] = flat
        msg = opening_check.build(now, x)
        self.assertIn("BANKNIFTY: no break yet — still inside", msg)
        phone_safe(self, msg)

    def test_window(self):
        self.assertFalse(opening_check.due(IST.localize(datetime(2026, 12, 3, 9, 59))))
        self.assertTrue(opening_check.due(IST.localize(datetime(2026, 12, 3, 10, 0))))
        self.assertTrue(opening_check.due(IST.localize(datetime(2026, 12, 3, 11, 30))))
        self.assertFalse(opening_check.due(IST.localize(datetime(2026, 12, 3, 11, 31))))
        self.assertFalse(opening_check.due(IST.localize(datetime(2026, 12, 5, 10, 30))))  # Saturday

    def test_live_desk_sends_once_a_day(self):
        import live
        now = IST.localize(datetime(2026, 12, 3, 10, 6))
        x = inputs_at(SELL_OFF, now)["NIFTY"]
        m = {"NIFTY": {"ctx": {"day": x["day"], "prev": PREV}, "replan": x["replan"], "morning": x["morning"],
                       "prev_d": PREV}}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(live, "OPENING_SENT", Path(tmp) / "opening_check.json"), \
                mock.patch.object(opening_check, "send") as send:
            r = live.Runner()
            r.holidays = set()
            r.opening(now, m)
            r.opening(now.replace(minute=11), m)
            self.assertEqual(send.call_count, 1)
            r2 = live.Runner()          # a restart the same day reads the flag
            r2.holidays = set()
            r2.opening(now.replace(minute=15), m)
            self.assertEqual(send.call_count, 1)
        with mock.patch.dict(os.environ, {"OPENING_CHECK": "0"}), mock.patch.object(opening_check, "send") as send:
            r3 = live.Runner()
            r3.opening_sent = None
            r3.holidays = set()
            r3.opening(now, m)
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
