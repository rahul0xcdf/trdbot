"""
Performance metrics for a list of closed trades. Every trade dict has at least
{date, strategy, direction, entry_t, exit_t, r_net, pts_net, pts_gross, r_gross,
regime, minutes, dte}. R = result ÷ initial risk (index points); "net" is after
the index-equivalent cost of trading the option (spread + slippage + charges ÷ delta).
"""

from __future__ import annotations

import math
import random
from collections import defaultdict

import numpy as np


def _dd(xs: list[float]) -> float:
    peak = cur = dd = 0.0
    for x in xs:
        cur += x
        peak = max(peak, cur)
        dd = max(dd, peak - cur)
    return dd


def _streak(xs: list[float]) -> int:
    best = cur = 0
    for x in xs:
        cur = cur + 1 if x <= 0 else 0
        best = max(best, cur)
    return best


def summary(trades: list[dict]) -> dict:
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    r = [t["r_net"] for t in trades]
    rg = [t["r_gross"] for t in trades]
    p = [t["pts_net"] for t in trades]
    wins = [x for x in r if x > 0]
    losses = [x for x in r if x <= 0]
    gw, gl = sum(wins), -sum(losses)
    return {
        "trades": n, "wins": len(wins), "losses": len(losses), "win_rate": round(len(wins) / n, 3),
        "gross_r": round(sum(rg), 2), "net_r": round(sum(r), 2), "net_pts": round(sum(p), 1),
        "gross_pts": round(sum(t["pts_gross"] for t in trades), 1),
        "expectancy_r": round(sum(r) / n, 3), "expectancy_pts": round(sum(p) / n, 1),
        "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "avg_win_r": round(float(np.mean(wins)), 2) if wins else None,
        "avg_loss_r": round(float(np.mean(losses)), 2) if losses else None,
        "max_drawdown_r": round(_dd(r), 2), "max_drawdown_pts": round(_dd(p), 1),
        "max_consecutive_losses": _streak(r),
        "avg_minutes": round(float(np.mean([t["minutes"] for t in trades])), 1),
    }


def by(trades: list[dict], key) -> dict:
    g = defaultdict(list)
    for t in trades:
        g[key(t)].append(t)
    return {k: {"trades": len(v), "net_r": round(sum(x["r_net"] for x in v), 2),
                "expectancy_r": round(sum(x["r_net"] for x in v) / len(v), 3),
                "win_rate": round(sum(x["r_net"] > 0 for x in v) / len(v), 3)} for k, v in sorted(g.items())}


def tod(t: dict) -> str:
    h, m = map(int, t["entry_t"][11:16].split(":"))
    mm = h * 60 + m
    return "09:45-11:00" if mm < 11 * 60 else "11:00-13:00" if mm < 13 * 60 else "13:00-14:45"


def folds(trades: list[dict], sessions: list, k: int = 4) -> list[dict]:
    if not sessions:
        return []
    size = max(len(sessions) // k, 1)
    out = []
    for i in range(k):
        ds = set(sessions[i * size:(i + 1) * size] if i < k - 1 else sessions[i * size:])
        tt = [t for t in trades if t["date"] in ds]
        out.append({"fold": i + 1, "from": str(min(ds)) if ds else None, "to": str(max(ds)) if ds else None,
                    "trades": len(tt), "net_r": round(sum(t["r_net"] for t in tt), 2),
                    "expectancy_r": round(sum(t["r_net"] for t in tt) / len(tt), 3) if tt else None})
    return out


def baseline(trades: list[dict], sim, runs: int = 200, seed: int = 11) -> dict:
    """
    Random-direction baseline: the same entry candles, the same stop distance and
    target multiple, but a coin-flip direction. `sim(trade, direction)` replays one
    trade in the given direction and returns its r_net. Reports where the
    strategy's total net R sits in the random distribution.
    """
    if not trades:
        return {}
    rng = random.Random(seed)
    cache: dict = {}
    totals = []
    for _ in range(runs):
        tot = 0.0
        for i, t in enumerate(trades):
            d = "BULLISH" if rng.random() < 0.5 else "BEARISH"
            if (i, d) not in cache:
                cache[(i, d)] = sim(t, d)
            tot += cache[(i, d)]
        totals.append(tot)
    actual = sum(t["r_net"] for t in trades)
    pct = sum(x < actual for x in totals) / len(totals)
    return {"runs": runs, "random_mean_r": round(float(np.mean(totals)), 2),
            "random_p90_r": round(float(np.percentile(totals, 90)), 2), "strategy_net_r": round(actual, 2),
            "percentile": round(pct, 3)}


def verdict(s: dict, oos: dict, fl: list[dict], base: dict, min_trades: int = 30) -> dict:
    """Promotion rule — a strategy is only PROMOTED with enough trades AND out-of-sample evidence."""
    why = []
    n = s.get("trades", 0)
    if n < min_trades:
        return {"status": "INSUFFICIENT EVIDENCE", "why": [f"{n} trades < {min_trades} required"]}
    if (oos.get("expectancy_r") or -1) <= 0:
        why.append("out-of-sample expectancy ≤ 0")
    pos = [f for f in fl if f["trades"] and f["net_r"] > 0]
    if len(pos) < math.ceil(0.6 * len([f for f in fl if f["trades"]])):
        why.append(f"positive in only {len(pos)} of {len([f for f in fl if f['trades']])} walk-forward folds")
    if base and base.get("percentile", 0) < 0.9:
        why.append(f"beats only {base['percentile']:.0%} of random-direction runs (needs 90%)")
    if (s.get("expectancy_r") or 0) <= 0:
        why.append("net expectancy ≤ 0 after costs")
    return {"status": "PROMOTED (paper)" if not why else "REJECTED", "why": why or ["all promotion checks passed"]}
