"""
Liquidity map — where resting stops / breakout orders are likely to sit, and what price did there.

Pools (from data known at t only):
  buy-side   above: prior day high (PDH), prior week high (PWH), confirmed 4H / 1H / 15m swing
             highs, equal highs (≥ 2 confirmed highs within `eq_atr` × daily ATR), today's high
  sell-side  below: PDL, PWL, swing lows, equal lows, today's low

Status of a pool, judged on the 5-min closes after it formed:
  untaken    price has not traded through it
  swept      a bar traded through it but no 5-min close held beyond it within `hold_bars`
             (stops were run, the level was rejected / reclaimed)
  taken      a 5-min close beyond it held for `hold_bars` bars (the liquidity is gone; the level
             became a breakout)

Events today:
  sweep             wick through a pool and close back on the original side (same bar or the next)
  failed_breakout   a close above a buy-side pool, then a close back below it within `fail_bars`
  failed_breakdown  a close below a sell-side pool, then a close back above it within `fail_bars`

These are descriptions of what price did, not predictions; the strategies decide what (if anything)
to do with them.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

EQ_ATR = 0.06          # equal highs / lows tolerance (≈ 15 pts on NIFTY)
HOLD_BARS = 2
FAIL_BARS = 3


def _pools(ctx, eq_atr: float) -> tuple[list[dict], list[dict]]:
    atr_d = ctx.atr_d or 1.0
    highs, lows = [], []
    prev = ctx.prev or {}
    if prev.get("high") is not None:
        highs.append({"price": float(prev["high"]), "kind": "PDH", "tf": "1d", "formed_t": None})
        lows.append({"price": float(prev["low"]), "kind": "PDL", "tf": "1d", "formed_t": None})
    from engine.structure.zones import prior_week
    pw = prior_week(ctx.frames.df("1d"), ctx.t)
    if pw:
        highs.append({"price": pw[0], "kind": "PWH", "tf": "1w", "formed_t": None})
        lows.append({"price": pw[1], "kind": "PWL", "tf": "1w", "formed_t": None})
    for tf, n in (("4h", 10), ("1h", 12), ("15m", 12)):
        s = ctx.struct.get(tf)
        if not s:
            continue
        for p in [p for p in s.pivots if not p.get("seed")][-n:]:
            row = {"price": float(p["price"]), "kind": f"swing_{tf}", "tf": tf, "formed_t": p["t"]}
            (highs if p["kind"] == "H" else lows).append(row)
    today = ctx.today5
    if len(today) and ctx.minutes >= 10 * 60:
        highs.append({"price": float(today["High"].max()), "kind": "day_high", "tf": "5m", "formed_t": today["High"].idxmax()})
        lows.append({"price": float(today["Low"].min()), "kind": "day_low", "tf": "5m", "formed_t": today["Low"].idxmin()})
    tol = eq_atr * atr_d
    for side, xs, pick in (("H", highs, max), ("L", lows, min)):
        swings = sorted([x for x in xs if x["kind"].startswith("swing")], key=lambda x: x["price"])
        groups: list[list[dict]] = []
        for x in swings:
            if groups and x["price"] - groups[-1][-1]["price"] <= tol:
                groups[-1].append(x)
            else:
                groups.append([x])
        for g in groups:
            if len(g) >= 2:
                xs.append({"price": pick(y["price"] for y in g), "kind": "equal_highs" if side == "H" else "equal_lows",
                           "tf": "/".join(sorted({y["tf"] for y in g})), "members": len(g),
                           "formed_t": max(y["formed_t"] for y in g if y["formed_t"] is not None)})
    return highs, lows


def _status(b5: pd.DataFrame, level: float, formed_t, side: str, buf: float, hold: int) -> tuple[str, str | None]:
    """untaken | swept | taken, judged on closed 5-min bars after formation (side 'buy' = pool above)."""
    seg = b5 if formed_t is None else b5[b5.index > pd.Timestamp(formed_t)]
    if not len(seg):
        return "untaken", None
    hi, lo, c = seg["High"].to_numpy(float), seg["Low"].to_numpy(float), seg["Close"].to_numpy(float)
    swept_at = None
    for i in range(len(seg)):
        through = hi[i] > level if side == "buy" else lo[i] < level
        if not through:
            continue
        beyond = (c[i] > level + buf) if side == "buy" else (c[i] < level - buf)
        if beyond:
            held = all(((c[j] > level) if side == "buy" else (c[j] < level)) for j in range(i, min(i + hold, len(seg))))
            if held and i + hold <= len(seg):
                return "taken", seg.index[i].isoformat()
        if swept_at is None:
            swept_at = seg.index[i].isoformat()
    return ("swept", swept_at) if swept_at else ("untaken", None)


def events_today(today: pd.DataFrame, pools: list[dict], side: str, buf: float, fail_bars: int = FAIL_BARS) -> list[dict]:
    out = []
    if not len(today):
        return out
    hi, lo, c = today["High"].to_numpy(float), today["Low"].to_numpy(float), today["Close"].to_numpy(float)
    idx = today.index
    for p in pools:
        lvl = p["price"]
        if p["kind"] in ("day_high", "day_low"):
            continue
        formed = pd.Timestamp(p["formed_t"]) if p.get("formed_t") is not None else None
        for i in range(len(today)):
            if formed is not None and idx[i] <= formed:
                continue
            if side == "buy" and hi[i] > lvl:
                if c[i] < lvl or (i + 1 < len(today) and c[i] <= lvl + buf and c[i + 1] < lvl):
                    out.append({"t": idx[i].isoformat(), "event": "sweep", "side": "buy_side", "level": round(lvl, 2),
                                "pool": p["kind"], "extreme": round(float(hi[i]), 2),
                                "words": f"swept buy-side liquidity above {p['kind']} {lvl:,.0f} and closed back below"})
                    break
                if c[i] > lvl + buf:
                    back = next((j for j in range(i + 1, min(i + 1 + fail_bars, len(today))) if c[j] < lvl), None)
                    if back is not None:
                        out.append({"t": idx[back].isoformat(), "event": "failed_breakout", "side": "buy_side",
                                    "level": round(lvl, 2), "pool": p["kind"], "breakout_t": idx[i].isoformat(),
                                    "words": f"broke above {p['kind']} {lvl:,.0f} then closed back below — failed breakout"})
                    break
            if side == "sell" and lo[i] < lvl:
                if c[i] > lvl or (i + 1 < len(today) and c[i] >= lvl - buf and c[i + 1] > lvl):
                    out.append({"t": idx[i].isoformat(), "event": "sweep", "side": "sell_side", "level": round(lvl, 2),
                                "pool": p["kind"], "extreme": round(float(lo[i]), 2),
                                "words": f"swept sell-side liquidity below {p['kind']} {lvl:,.0f} and closed back above"})
                    break
                if c[i] < lvl - buf:
                    back = next((j for j in range(i + 1, min(i + 1 + fail_bars, len(today))) if c[j] > lvl), None)
                    if back is not None:
                        out.append({"t": idx[back].isoformat(), "event": "failed_breakdown", "side": "sell_side",
                                    "level": round(lvl, 2), "pool": p["kind"], "breakdown_t": idx[i].isoformat(),
                                    "words": f"broke below {p['kind']} {lvl:,.0f} then closed back above — failed breakdown"})
                    break
    return _merge(sorted(out, key=lambda e: e["t"]))


PRIORITY = {"PWH": 0, "PWL": 0, "PDH": 1, "PDL": 1, "equal_highs": 2, "equal_lows": 2, "swing_4h": 3, "swing_1h": 4,
            "swing_15m": 5}


def _merge(events: list[dict]) -> list[dict]:
    """One candle that runs several pools at once is ONE event (the most significant pool), listing the rest."""
    by: dict[tuple, list[dict]] = {}
    for e in events:
        by.setdefault((e["t"], e["side"], e["event"]), []).append(e)
    out = []
    for group in by.values():
        group.sort(key=lambda e: (PRIORITY.get(e["pool"], 9), -abs(e["level"])))
        top = dict(group[0])
        if len(group) > 1:
            top["also"] = [f"{g['pool']} {g['level']:,.0f}" for g in group[1:]]
            top["words"] += f" (also {', '.join(top['also'][:3])})"
        out.append(top)
    return sorted(out, key=lambda e: e["t"])


def build(ctx, eq_atr: float = EQ_ATR, hold_bars: int = HOLD_BARS, max_each: int = 8) -> dict:
    atr_d = ctx.atr_d or 1.0
    buf = 0.03 * atr_d
    b5 = ctx.frames.df("5m")
    highs, lows = _pools(ctx, eq_atr)
    price = ctx.price
    out_b, out_s = [], []
    for side, xs, dst in (("buy", highs, out_b), ("sell", lows, out_s)):
        seen = set()
        for p in sorted(xs, key=lambda x: abs(x["price"] - price)):
            key = round(p["price"] / max(buf, 1))
            if (key, p["kind"]) in seen:
                continue
            seen.add((key, p["kind"]))
            if (side == "buy" and p["price"] < price - buf) or (side == "sell" and p["price"] > price + buf):
                status, at = "taken", None     # already on the other side of price
            else:
                status, at = _status(b5, p["price"], p.get("formed_t"), side, buf, hold_bars)
            d = abs(p["price"] - price)
            dst.append({**{k: v for k, v in p.items() if k != "formed_t"},
                        "formed_t": pd.Timestamp(p["formed_t"]).isoformat() if p.get("formed_t") is not None else None,
                        "price": round(p["price"], 2), "status": status, "status_at": at,
                        "distance": round(d, 1), "distance_atr": round(d / atr_d, 2)})
    out_b = [p for p in out_b if p["status"] != "taken"][:max_each]
    out_s = [p for p in out_s if p["status"] != "taken"][:max_each]
    ev = events_today(ctx.today5, [p for p in highs], "buy", buf) + events_today(ctx.today5, [p for p in lows], "sell", buf)
    ev = sorted(ev, key=lambda e: e["t"])
    near = [p for p in out_b + out_s if p["status"] == "untaken" and p["distance_atr"] <= 0.5]
    return {"buy_side": out_b, "sell_side": out_s, "events": ev[-20:],
            "sweeps": [e for e in ev if e["event"] == "sweep"][-10:],
            "failed_breakouts": [e for e in ev if e["event"] == "failed_breakout"][-5:],
            "failed_breakdowns": [e for e in ev if e["event"] == "failed_breakdown"][-5:],
            "stop_run_candidates": sorted(near, key=lambda p: p["distance"])[:4],
            "tolerance": round(eq_atr * atr_d, 1),
            "note": "Pools are where stops are likely to rest; a sweep is a description of what price did, not a signal."}
