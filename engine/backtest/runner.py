"""
Historical backtest of the strategy library on the UNDERLYING index.

Mechanics (no look-ahead):
  * each 5-min candle closes at t; the MarketContext is built from data known
    at t (ReplayHub → closed candles only) and every strategy is evaluated;
  * a CONFIRMED setup on that candle (fresh) with R:R ≥ min_rr to its first
    obstacle is filled at the NEXT candle's open; if that open is already
    beyond the stop, the trade is skipped ("gapped past stop");
  * exits on later candles: stop (worst case: if a candle touches both stop
    and target, the stop is assumed first; a gap through the stop fills at the
    open), T1 (limit), or the 15:15 candle's open;
  * one open trade per strategy per instrument; at most 2 entries per strategy
    per session; each strategy is its own account (results are independent).
Costs: each trade is charged the index-point equivalent of trading the ATM
option — (bid/ask spread + 2 × slippage + round-trip charges per unit) ÷ 0.5
delta (≈ 6 NIFTY pts, ≈ 17 SENSEX pts per trade with the defaults).

LIMITATION, stated in every report: this measures the underlying move only.
Option premiums, theta and IV are not simulated because there is no
historical option-chain data in this repo (Yahoo has none). A positive
underlying result does NOT prove an options-buying strategy is profitable;
run `python main.py backfill --provider groww` to load historical option
candles and close that gap.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from engine import context as cx
from engine import instruments as ins
from engine import strategies as strat
from engine.backtest import metrics
from engine.backtest.data import History, ReplayHub
from engine.clock import IST
from engine.risk import charges

COST = {"NIFTY": {"spread": 1.0, "slip": 0.5, "premium": 150.0},
        "SENSEX": {"spread": 3.0, "slip": 1.0, "premium": 450.0}}
DELTA = 0.5
LIMITATION = ("Underlying-index backtest. Option premiums, theta and IV are not simulated (no historical option "
              "data in this repo); a positive result here does not prove an options-buying strategy is profitable.")


def cost_points(instrument: str) -> float:
    c = COST[instrument]
    lot = ins.get(instrument).lot
    ch = charges(c["premium"] * lot, c["premium"] * lot) / lot
    return round((c["spread"] + 2 * c["slip"] + ch) / DELTA, 2)


def _dte(d: date, weekday: int | None) -> int:
    if weekday is None:
        return 7
    return (weekday - d.weekday()) % 7


def _simulate(day: pd.DataFrame, i_fill: int, direction: str, entry: float, stop: float, target: float) -> dict:
    """Walk candles from the fill candle; returns exit price, time, reason."""
    g = 1 if direction == "BULLISH" else -1
    idx = day.index
    for j in range(i_fill, len(day)):
        bar = day.iloc[j]
        if idx[j].hour * 60 + idx[j].minute >= 15 * 60 + 15:
            return {"exit": float(bar["Open"]), "exit_t": idx[j], "why": "time 15:15"}
        o, h, l = float(bar["Open"]), float(bar["High"]), float(bar["Low"])
        if j > i_fill and ((g > 0 and o <= stop) or (g < 0 and o >= stop)):
            return {"exit": o, "exit_t": idx[j], "why": "gap through stop"}
        hit_stop = (l <= stop) if g > 0 else (h >= stop)
        hit_tgt = (h >= target) if g > 0 else (l <= target)
        if hit_stop:
            return {"exit": stop, "exit_t": idx[j], "why": "stop"}
        if hit_tgt:
            return {"exit": target, "exit_t": idx[j], "why": "target"}
    last = day.iloc[-1]
    return {"exit": float(last["Close"]), "exit_t": idx[-1], "why": "session end"}


def run(hist: History, strategy_ids: list[str] | None = None, warmup: int = 6, min_rr: float = 1.5,
        max_per_day: int = 2, progress: bool = True) -> dict:
    t_start = time.time()
    inst = ins.get(hist.instrument)
    cpts = cost_points(hist.instrument)
    strat.configure(min_rr=min_rr)
    chosen = [s for s in strat.ALL if strategy_ids is None or s.id in strategy_ids]
    rh = ReplayHub(hist)
    sessions = hist.sessions()[warmup:]
    trades: list[dict] = []
    skipped: list[dict] = []
    for di, d in enumerate(sessions):
        day = hist.b5[hist.b5.index.date == d]
        if len(day) < 50:
            continue
        open_tr: dict[str, dict] = {}
        pending: dict[str, dict] = {}
        count: dict[str, int] = {}
        for i, bt in enumerate(day.index):
            # 1. fills scheduled on the previous candle
            for sid, p in list(pending.items()):
                o = float(day["Open"].iloc[i])
                g = 1 if p["direction"] == "BULLISH" else -1
                if (g > 0 and o <= p["stop"]) or (g < 0 and o >= p["stop"]):
                    skipped.append({**p, "why": "gapped past stop at the fill"})
                else:
                    risk = abs(o - p["stop"])
                    sim = _simulate(day, i, p["direction"], o, p["stop"], p["target"])
                    gross = (sim["exit"] - o) * g
                    tr = {**p, "entry": round(o, 2), "entry_t": bt.isoformat(), "exit": round(sim["exit"], 2),
                          "exit_t": sim["exit_t"].isoformat(), "exit_why": sim["why"], "risk_pts": round(risk, 2),
                          "pts_gross": round(gross, 2), "pts_net": round(gross - cpts, 2),
                          "r_gross": round(gross / risk, 3) if risk else 0.0,
                          "r_net": round((gross - cpts) / risk, 3) if risk else 0.0,
                          "minutes": int((sim["exit_t"] - bt).total_seconds() / 60), "date": d,
                          "dte": _dte(d, inst.expiry_weekday), "_i": i, "_day": day,
                          "_tr": abs(p["target"] - p["stop"]) / max(abs(p["planned_entry"] - p["stop"]), 1e-9) - 1}
                    trades.append(tr)
                    open_tr[sid] = tr
                del pending[sid]
            # free strategies whose trade has exited by this candle
            for sid, tr in list(open_tr.items()):
                if pd.Timestamp(tr["exit_t"]) <= bt:
                    del open_tr[sid]
            t = bt + pd.Timedelta(minutes=5)
            m = t.hour * 60 + t.minute
            if m < 9 * 60 + 45 or m > 14 * 60 + 45:
                continue
            ctx = cx.build(rh.frames(t), t)
            for s in chosen:
                if s.id in open_tr or s.id in pending or count.get(s.id, 0) >= max_per_day:
                    continue
                ok, _ = s.eligible(ctx)
                if not ok:
                    continue
                try:
                    found = s.evaluate(ctx)
                except Exception as e:
                    print(f"[WARN] {s.id} {t}: {e}")
                    continue
                for su in found:
                    if su.stage != "CONFIRMED" or not su.fresh or su.entry is None or not su.targets:
                        continue
                    if su.rr is None or su.rr < min_rr:
                        skipped.append({"strategy": s.id, "date": d, "t": t.isoformat(), "why": f"R:R 1:{su.rr}"})
                        continue
                    pending[s.id] = {"strategy": s.id, "instrument": hist.instrument, "direction": su.direction,
                                     "planned_entry": su.entry, "stop": su.stop["price"], "target": su.targets[0]["price"],
                                     "rr_planned": su.rr, "regime": ctx.regime.get("regime"),
                                     "volatility": ctx.regime.get("volatility"), "signal_t": t.isoformat(),
                                     "plan_bias": ((getattr(ctx, "plan", None) or {}).get("bias") or {}).get("label")}
                    count[s.id] = count.get(s.id, 0) + 1
                    break
        if progress and (di % 5 == 0 or di == len(sessions) - 1):
            print(f"  {hist.instrument} {d} ({di + 1}/{len(sessions)}) trades so far {len(trades)} "
                  f"[{time.time() - t_start:.0f}s]", flush=True)
    return report(hist, trades, skipped, sessions, chosen, cpts, min_rr, time.time() - t_start)


def _replay_dir(tr: dict, direction: str, cpts: float) -> float:
    """Baseline helper: the same entry candle, stop distance and target multiple, in `direction`."""
    day, i = tr["_day"], tr["_i"]
    o = float(day["Open"].iloc[i])
    risk = tr["risk_pts"]
    g = 1 if direction == "BULLISH" else -1
    stop = o - g * risk
    target = o + g * risk * max(tr["_tr"], 0.5)
    sim = _simulate(day, i, direction, o, stop, target)
    return ((sim["exit"] - o) * g - cpts) / risk if risk else 0.0


def report(hist, trades, skipped, sessions, chosen, cpts, min_rr, secs) -> dict:
    split = sessions[int(len(sessions) * 0.6)] if sessions else None
    out = {"instrument": hist.instrument, "source": hist.source, "sessions": len(sessions),
           "from": str(sessions[0]) if sessions else None, "to": str(sessions[-1]) if sessions else None,
           "in_sample_until": str(split), "cost_index_pts_per_trade": cpts, "min_rr": min_rr,
           "limitation": LIMITATION, "seconds": round(secs, 1), "generated_at": datetime.now(IST).isoformat(),
           "strategies": {}}
    for s in chosen:
        tt = [t for t in trades if t["strategy"] == s.id]
        ins_ = [t for t in tt if split and t["date"] < split]
        oos = [t for t in tt if split and t["date"] >= split]
        summ = metrics.summary(tt)
        fl = metrics.folds(tt, sessions, 4)
        base = metrics.baseline(tt, lambda t, d: _replay_dir(t, d, cpts)) if tt else {}
        out["strategies"][s.id] = {
            "meta": s.meta(), "all": summ, "in_sample": metrics.summary(ins_), "out_of_sample": metrics.summary(oos),
            "folds": fl, "baseline": base,
            "by_regime": metrics.by(tt, lambda t: t["regime"] or "?"),
            "by_weekday": metrics.by(tt, lambda t: pd.Timestamp(t["entry_t"]).strftime("%a")),
            "by_time": metrics.by(tt, metrics.tod),
            "by_expiry_days": metrics.by(tt, lambda t: f"{t['dte']}d" if t["dte"] < 3 else "3d+"),
            "by_direction": metrics.by(tt, lambda t: t["direction"]),
            "verdict": metrics.verdict(summ, metrics.summary(oos), fl, base),
            "skipped_rr": sum(1 for x in skipped if x.get("strategy") == s.id and str(x.get("why", "")).startswith("R:R")),
            "trades": [{k: (str(v) if isinstance(v, (date, datetime)) else v) for k, v in t.items() if not k.startswith("_")}
                       for t in tt][-200:],
        }
    return out


def save(rep: dict, path: Path | None = None) -> Path:
    path = path or Path(f"data/engine/backtest/{rep['instrument']}_{rep['to']}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rep, indent=1, default=str))
    (path.parent / f"{rep['instrument']}_latest.json").write_text(json.dumps(rep, indent=1, default=str))
    return path


def lab_summary(reports: list[dict]) -> dict:
    """{strategy: {instrument: compact stats}} — attached to signals as measured confidence."""
    out: dict = {}
    for r in reports:
        for sid, v in r["strategies"].items():
            a, o = v["all"], v["out_of_sample"]
            out.setdefault(sid, {})[r["instrument"]] = {
                "trades": a.get("trades", 0), "win_rate": a.get("win_rate"), "expectancy_r": a.get("expectancy_r"),
                "net_r": a.get("net_r"), "oos_trades": o.get("trades", 0), "oos_expectancy_r": o.get("expectancy_r"),
                "verdict": v["verdict"]["status"], "sessions": r["sessions"], "from": r["from"], "to": r["to"]}
    return out
