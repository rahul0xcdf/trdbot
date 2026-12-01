"""
Walk-forward track record for the stock radar (modules/stocks.py), written to
data/stock_track.json and shown on the website's Stocks page.

For each weekly test date over the last ~year it rebuilds what the radar
would have known THAT day (prices up to the date, the F&O bhavcopy of the
date and of 5 sessions before) and measures what happened next:

  month model   top 10 vs bottom 10 liquid F&O stocks → next 21 sessions
  week movers   the week's 10 biggest gainers / losers → next 5 sessions
                (the honest check on "chasing" last week's movers)

  python tools/stock_backtest.py [dates=50] [--cache DIR]

News and delivery are not replayed (no history) — the month model does not use them.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import stocks  # noqa: E402


def _cached_get(cache: str):
    orig = stocks._get

    def get(url, timeout=20):
        if "BhavCopy_NSE_FO" not in url:
            return orig(url, timeout)
        fn = os.path.join(cache, url.rsplit("/", 1)[-1])
        if os.path.exists(fn):
            class R:
                status_code = 200
                content = open(fn, "rb").read()
            return R()
        r = orig(url, timeout)
        if r is not None:
            open(fn, "wb").write(r.content)
        return r
    return get


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _share(xs):
    return round(sum(1 for x in xs if x) / len(xs) * 100) if xs else None


def run(n_dates: int = 50, step: int = 5) -> dict:
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    d_last = None
    for i in range(8):
        d = today.fromordinal(today.toordinal() - i)
        if d.weekday() < 5 and stocks.fo_day(d):
            d_last = d
            break
    if not d_last:
        return {"ok": False, "reason": "no F&O bhavcopy"}
    symbols = sorted(stocks.fo_day(d_last))
    px = stocks.prices(symbols, period="2y")
    nifty = px["NIFTY"]
    sessions = [d.date() for d in nifty.index if d.date() <= d_last]
    info = stocks.company_info()
    tests = sorted(sessions[-1 - step::-step][:n_dates])

    month, week, dates_done = [], [], []
    for d in tests:
        i = sessions.index(d)
        if i < 260:
            continue
        fo_now, fo_old = stocks.fo_day(d), stocks.fo_day(sessions[i - 5])
        if not fo_now:
            continue
        expired = ({f["expiry"] for s in (fo_old or {}).values() for f in s["fut"]} -
                   {f["expiry"] for s in fo_now.values() for f in s["fut"]})
        ncut = nifty[nifty.index.date <= d]
        n1w = stocks._ret(ncut["Close"], 5)
        rows = []
        for sym in symbols:
            df = px.get(sym)
            if df is None:
                continue
            cut = df[df.index.date <= d]
            if len(cut) < 60 or cut.index[-1].date() != d:
                continue
            t = stocks.tech(cut, False, ncut)
            if not t:
                continue
            fut = stocks.fut_flow(fo_now.get(sym), (fo_old or {}).get(sym), bool(expired), None, None)
            opt = stocks.opt_flow(fo_now.get(sym), d)
            if not (opt and opt["liquidity"] in ("A", "B")):
                continue
            fwd = df[df.index.date > d]["Close"]
            rows.append({"symbol": sym, "tech": t, "fut": fut, "opt": opt,
                         "layers": stocks.layers(t, fut, opt, None, None),
                         "f5": (float(fwd.iloc[4]) / t["price"] - 1) * 100 if len(fwd) >= 5 else None,
                         "f21": (float(fwd.iloc[20]) / t["price"] - 1) * 100 if len(fwd) >= 21 else None})
        if len(rows) < 60:
            continue
        dates_done.append(d)
        mm = stocks.month_model(rows)
        f21 = [r for r in rows if r["f21"] is not None]
        if f21:
            f21.sort(key=lambda r: -mm[r["symbol"]]["score"])
            avg = sum(r["f21"] for r in f21) / len(f21)
            top, bot = f21[:stocks.LIST_N], f21[-stocks.LIST_N:]
            month.append({"date": d.isoformat(), "avg": avg,
                          "up": [r["f21"] for r in top], "down": [r["f21"] for r in bot]})
        f5 = [r for r in rows if r["f5"] is not None and r["tech"]["ret_1w"] is not None]
        if f5:
            f5.sort(key=lambda r: -r["tech"]["ret_1w"])
            avg = sum(r["f5"] for r in f5) / len(f5)
            week.append({"date": d.isoformat(), "avg": avg,
                         "up": [r["f5"] for r in f5[:stocks.LIST_N]], "down": [r["f5"] for r in f5[-stocks.LIST_N:]],
                         "n1w": n1w})
        print(f"[OK] backtest {d}: {len(rows)} liquid stocks", flush=True)

    def summary(per: list[dict]) -> dict | None:
        if not per:
            return None
        spreads = [sum(p["up"]) / len(p["up"]) - sum(p["down"]) / len(p["down"]) for p in per]
        thirds = [per[: len(per) // 3], per[len(per) // 3: 2 * len(per) // 3], per[2 * len(per) // 3:]]
        return {
            "periods": len(per), "from": per[0]["date"], "to": per[-1]["date"],
            "spread_avg": _avg(spreads), "spread_pos_pct": _share([s > 0 for s in spreads]),
            "up_excess": _avg([x - p["avg"] for p in per for x in p["up"]]),
            "down_excess": _avg([x - p["avg"] for p in per for x in p["down"]]),
            "up_rose_pct": _share([x > 0 for p in per for x in p["up"]]),
            "down_fell_pct": _share([x < 0 for p in per for x in p["down"]]),
            "up_beat_pct": _share([x > p["avg"] for p in per for x in p["up"]]),
            "down_lagged_pct": _share([x < p["avg"] for p in per for x in p["down"]]),
            "by_third": [{"from": t[0]["date"], "to": t[-1]["date"],
                          "spread_avg": _avg([sum(p["up"]) / len(p["up"]) - sum(p["down"]) / len(p["down"]) for p in t]),
                          "spread_pos_pct": _share([sum(p["up"]) / len(p["up"]) > sum(p["down"]) / len(p["down"]) for p in t])}
                         for t in thirds if t],
        }

    return {"ok": True, "generated_at": datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds"),
            "test_dates": len(dates_done), "step_sessions": step,
            "month_model": summary(month), "week_movers": summary(week),
            "note": ("Weekly test dates; the 21-session windows overlap, so the month figures rest on roughly "
                     f"{max(len(month) // 4, 1)} independent months. Returns are price moves of the stock, not option "
                     "P&L — an option buyer also pays time decay and the bid/ask spread.")}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--cache" in sys.argv:
        cache = sys.argv[sys.argv.index("--cache") + 1]
        args = [a for a in args if a != cache]
        os.makedirs(cache, exist_ok=True)
        stocks._get = _cached_get(cache)
    rep = run(int(args[0]) if args else 50)
    if not rep.get("ok"):
        print(f"[ERROR] stock backtest: {rep.get('reason')}")
        return
    Path(stocks.TRACK_PATH).parent.mkdir(exist_ok=True)
    Path(stocks.TRACK_PATH).write_text(json.dumps(rep, indent=1))
    m, w = rep["month_model"] or {}, rep["week_movers"] or {}
    print(f"\nmonth model: top10 − bottom10 {m.get('spread_avg')}%/month, positive {m.get('spread_pos_pct')}% "
          f"of {m.get('periods')} periods; up picks beat the pack {m.get('up_beat_pct')}%, "
          f"down picks lagged {m.get('down_lagged_pct')}%")
    print(f"week movers: last week's gainers next week {w.get('up_excess')}% vs the pack; "
          f"losers {w.get('down_excess')}%")
    print(f"[OK] wrote {stocks.TRACK_PATH}")


if __name__ == "__main__":
    main()
