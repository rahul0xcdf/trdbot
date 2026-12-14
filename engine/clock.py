"""
Indian market clock — everything in Asia/Kolkata.

  regular session 09:15–15:30 IST (pre-open 09:00–09:08, auction ends 09:15)
  holidays        NSE's published list, cached in data/engine/holidays.json
                  (refreshed from NSE when reachable; the engine never guesses a
                  holiday — an unknown list is reported, not assumed)
  special sessions (Muhurat trading etc.) can be added in config/engine.toml

Phases: closed | preopen | open | post (after 15:30 the session is over; data is
"last session", never "live").
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OPEN = time(9, 15)
CLOSE = time(15, 30)
PREOPEN = time(9, 0)
HOLIDAY_FILE = Path("data/engine/holidays.json")


def now() -> datetime:
    return datetime.now(IST)


def to_ist(ts) -> datetime:
    """Any datetime / pandas Timestamp / epoch seconds → tz-aware IST datetime."""
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts, IST)
    if getattr(ts, "tzinfo", None) is None:
        return ts.replace(tzinfo=IST)
    return ts.astimezone(IST)


@dataclass
class Calendar:
    holidays: dict[date, str]
    special: dict[date, tuple[time, time]]
    source: str            # "nse" | "cache" | "none"

    def is_holiday(self, d: date) -> str | None:
        return self.holidays.get(d)

    def is_trading_day(self, d: date) -> bool:
        if d in self.special:
            return True
        return d.weekday() < 5 and d not in self.holidays

    def session_bounds(self, d: date) -> tuple[datetime, datetime] | None:
        if not self.is_trading_day(d):
            return None
        o, c = self.special.get(d, (OPEN, CLOSE))
        return datetime.combine(d, o, IST), datetime.combine(d, c, IST)

    def phase(self, t: datetime | None = None) -> str:
        t = to_ist(t or now())
        b = self.session_bounds(t.date())
        if b is None:
            return "closed"
        o, c = b
        if t < o - timedelta(minutes=15):
            return "closed"
        if t < o:
            return "preopen"
        if t < c:
            return "open"
        return "post"

    def previous_trading_day(self, d: date) -> date:
        x = d - timedelta(days=1)
        for _ in range(15):
            if self.is_trading_day(x):
                return x
            x -= timedelta(days=1)
        return x

    def next_trading_day(self, d: date) -> date:
        x = d + timedelta(days=1)
        for _ in range(15):
            if self.is_trading_day(x):
                return x
            x += timedelta(days=1)
        return x

    def minutes_to_close(self, t: datetime) -> float | None:
        b = self.session_bounds(to_ist(t).date())
        if b is None:
            return None
        return max((b[1] - to_ist(t)).total_seconds() / 60.0, 0.0)


def _parse(d: str) -> date | None:
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(d.strip(), fmt).date()
        except (ValueError, AttributeError):
            continue
    return None


def load_calendar(refresh: bool = False, special: dict[date, tuple[time, time]] | None = None) -> Calendar:
    """
    Holiday list: NSE (when `refresh` or no cache) → cache file. If neither is
    available the calendar knows only weekends and says so (`source="none"`) —
    the service then also treats "no bars by 09:30 on a weekday" as a probable
    holiday instead of a feed failure.
    """
    hol: dict[date, str] = {}
    src = "none"
    if refresh or not HOLIDAY_FILE.exists():
        try:
            from modules import nse_data
            rows = nse_data.get_trading_holidays() or []
            for r in rows:
                d = _parse(r.get("date") or "")
                if d:
                    hol[d] = r.get("name") or "holiday"
            if hol:
                HOLIDAY_FILE.parent.mkdir(parents=True, exist_ok=True)
                HOLIDAY_FILE.write_text(json.dumps({d.isoformat(): n for d, n in sorted(hol.items())}, indent=1))
                src = "nse"
        except Exception as e:  # network / NSE blocking — fall back to cache
            print(f"[WARN] clock: NSE holiday list unavailable ({e})")
    if not hol and HOLIDAY_FILE.exists():
        try:
            hol = {date.fromisoformat(k): v for k, v in json.loads(HOLIDAY_FILE.read_text()).items()}
            src = "cache"
        except Exception as e:
            print(f"[WARN] clock: holiday cache unreadable ({e})")
    return Calendar(holidays=hol, special=special or {}, source=src)
