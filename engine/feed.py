"""
Live index prices in your terminal — `./trdbot ticks` (or `python -m engine.feed`).

Where the live prices come from
-------------------------------
The engine itself fetches them: engine/market_data/providers/groww.py opens Groww's live feed (GrowwFeed, a
NATS stream) for NIFTY and SENSEX at start-up. Every tick goes to DataHub.on_tick, which
  * keeps it (stops / targets are checked against every tick since the entry),
  * wakes the engine at once when the price crosses an open position's stop / target or a plan trigger,
  * re-plans against it between candle closes (support / resistance roles, nearest triggers, no-trade band),
  * pushes it to the website (control API /ticks → /api/live/stream), where the chart's last candle moves.
New candles are fetched 5 s after every 5-min close and the full analysis (structure, plan, 17 strategies,
decision gates, paper entries / exits) runs on them.

This script shows that same stream:
  default    attach to the running engine's tick stream (127.0.0.1, SSE) — no second Groww connection
  --direct   connect to Groww yourself (when the engine is not running); needs the Groww keys in .env
Each line: time, index, price, change on the day, distance to the plan's nearest support / resistance, and the
latency (exchange time → engine, engine → this screen).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from datetime import datetime

from engine.clock import IST

COL = {"up": "\033[32m", "down": "\033[31m", "dim": "\033[2m", "warn": "\033[33m", "end": "\033[0m"}


def _c(s: str, k: str) -> str:
    return f"{COL[k]}{s}{COL['end']}" if sys.stdout.isatty() else s


def _port() -> int:
    return int(os.environ.get("ENGINE_INTERNAL_PORT") or int(os.environ.get("ENGINE_CONTROL_PORT") or 8765) + 1)


class Context:
    """Previous close and the plan's nearest levels, refreshed from the engine's state every 30 s."""

    def __init__(self):
        self.prev: dict[str, float] = {}
        self.plan: dict[str, dict] = {}
        self.at = 0.0

    def refresh(self):
        if time.time() - self.at < 30:
            return
        self.at = time.time()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{_port()}/state", timeout=3) as r:
                d = json.load(r)
            for k, v in (d.get("instruments") or {}).items():
                if v.get("prev_close"):
                    self.prev[k] = float(v["prev_close"])
                self.plan[k] = v.get("plan") or {}
        except Exception:
            pass

    def where(self, k: str, px: float) -> str:
        p = self.plan.get(k) or {}
        lv = p.get("levels") or []
        above = sorted([x for x in lv if x["price"] > px], key=lambda x: x["price"])
        below = sorted([x for x in lv if x["price"] < px], key=lambda x: -x["price"])
        b = (p.get("bias") or {}).get("label")
        bias = {"BULLISH": _c("bullish", "up"), "BEARISH": _c("bearish", "down"), "RANGE": _c("two-sided", "warn")}.get(b, "")
        s = f"{below[0]['price']:,.0f} (−{px - below[0]['price']:,.0f})" if below else "—"
        r = f"{above[0]['price']:,.0f} (+{above[0]['price'] - px:,.0f})" if above else "—"
        return f"S {s}  R {r}  {bias}"


def show(k: str, px: float, t_ms: int, rx_ms: int | None, ctx: Context, last: dict):
    ctx.refresh()
    prev = ctx.prev.get(k)
    chg = f"{px - prev:+,.2f} ({(px - prev) / prev * 100:+.2f}%)" if prev else ""
    d = px - last.get(k, px)
    arrow = _c("▲", "up") if d > 0 else _c("▼", "down") if d < 0 else " "
    last[k] = px
    now_ms = int(time.time() * 1000)
    age = max(now_ms - t_ms, 0)
    feed = f"feed {max(rx_ms - t_ms, 0)}ms" if rx_ms else ""
    ui = (f"→ you {max(now_ms - rx_ms, 0)}ms" if rx_ms else
          f"last tick {age / 1000:.0f}s ago" if age < 120_000 else f"last tick {age / 60000:.0f} min ago (market closed?)")
    ts = datetime.fromtimestamp(t_ms / 1000, IST).strftime("%H:%M:%S.%f")[:-3]
    print(f"{ts}  {k:<6} {arrow} {px:>11,.2f}  {chg:<20} {ctx.where(k, px):<44} {_c(feed + ' ' + ui, 'dim')}", flush=True)


def attach(only: set[str] | None):
    """Read the running engine's tick stream (Server-Sent Events on the local control port)."""
    url = f"http://127.0.0.1:{_port()}/ticks"
    ctx, last = Context(), {}
    print(_c(f"attached to the engine's live feed ({url}) — Ctrl-C to stop", "dim"))
    while True:
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                for raw in r:
                    line = raw.decode().strip()
                    if not line.startswith("data:"):
                        continue
                    m = json.loads(line[5:])
                    if only and m["i"] not in only:
                        continue
                    show(m["i"], float(m["p"]), int(m["t"]), None if m.get("snapshot") else m.get("rx"), ctx, last)
        except KeyboardInterrupt:
            return 0
        except Exception as e:
            print(_c(f"engine stream unavailable ({type(e).__name__}) — is it running? `./trdbot up` · retrying in 5 s", "warn"))
            time.sleep(5)


def direct(only: set[str] | None):
    """Connect to Groww's live feed from this process (the engine's provider code, nothing duplicated)."""
    from engine.market_data.providers.groww import GrowwProvider
    p = GrowwProvider()
    p.probe()
    ctx, last = Context(), {}
    lock = threading.Lock()

    def on_tick(k, ts, price, volume=0.0, oi=None):
        if only and k not in only:
            return
        with lock:
            show(k, float(price), int(ts.timestamp() * 1000), int(time.time() * 1000), ctx, last)

    if not p.start_stream(sorted(only or {"NIFTY", "SENSEX"}), on_tick):
        print("growwapi is not installed in this Python (.venv) — cannot open the live feed")
        return 1
    print(_c("connected to Groww's live feed directly — Ctrl-C to stop", "dim"))
    try:
        while p.stream_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        p.stop_stream()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trdbot ticks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instrument", nargs="*", help="NIFTY / SENSEX (default both)")
    ap.add_argument("--direct", action="store_true", help="connect to Groww yourself instead of the running engine")
    a = ap.parse_args(argv)
    only = {x.upper() for x in a.instrument} or None
    return direct(only) if a.direct else attach(only)


if __name__ == "__main__":
    from engine.cli import load_env
    load_env()
    sys.exit(main())
