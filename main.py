"""
trdbot engine — one command line for the local quantitative engine.

  python main.py run                    start the engine service (runs until Ctrl-C; idles when the market is closed)
  python main.py once [--at "2026-12-10 13:15"]
                                        one evaluation (now, or a historical moment from stored data) → print + publish
  python main.py replay 2026-12-10      replay a whole session bar by bar: every decision and the Telegram text it would send
  python main.py backtest [NIFTY SENSEX] [--min-rr 1.5]
                                        strategy backtest on stored history (refreshes from the provider first)
  python main.py levels-study           zone validation vs random prices and the old planner
  python main.py opening-study          does the opening predict the session? (hit rates with 95% intervals)
  python main.py backfill --provider groww --days 1500
                                        load years of history from a broker provider into data/engine/engine.db
  python main.py health [--provider groww]
                                        check credentials, data status and the configuration

Config: config/engine.toml (+ env). Secrets only in the environment / a local .env file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path


def _dotenv():
    """Load KEY=VALUE lines from .env (never committed) into the environment."""
    p = Path(".env")
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def cmd_run(a):
    from engine import config
    from engine.service.runner import EngineService
    cfg = config.load()
    EngineService(cfg).run()


def _ctx_at(key: str, t, refresh: bool):
    from engine import context as cx
    from engine.backtest.data import ReplayHub, load
    from engine.storage import BarCache as Store
    h = load(key, store=Store(), refresh=refresh)
    return cx.build(ReplayHub(h).frames(t), t), h


def cmd_once(a):
    import pandas as pd
    from engine import config, decision, state, strategies
    from engine.clock import IST, now
    from engine.paper import PaperBook
    cfg = config.load()
    strategies.configure(min_rr=cfg.risk.min_rr)
    t = pd.Timestamp(a.at, tz=IST) if a.at else pd.Timestamp(now())
    states = {}
    for k in cfg.instruments:
        ctx, _ = _ctx_at(k, t, refresh=not a.at)
        res = strategies.evaluate_all(ctx, cfg.enabled)
        d = decision.decide(ctx, res, risk_cfg=cfg.risk, day=PaperBook().day, cfg=cfg.decision,
                            data_quality={"status": ctx.status.value})
        states[k] = state.instrument_state(ctx, d)
        print(f"\n== {k} {t:%d %b %H:%M} price {ctx.price:,.2f} · {ctx.mtf['agreement']} · regime {ctx.regime['regime']}")
        for side in ("resistance", "support"):
            for z in ctx.zones[side]:
                print(f"   {side[:3]} {z.lo:,.0f}–{z.hi:,.0f}  [{z.grade} {z.score}] {z.why}")
        for k2, v in ctx.zones["far"].items():
            print(f"   note: {v}")
        print(f"   decision: {d['headline']}")
        for g in d["gates"]:
            print(f"     {'✓' if g['ok'] else '✗'} {g['gate']}: {g['detail']}")
        for s in d["signals"][:6]:
            print(f"     · {s['strategy']} {s['direction']} {s['stage']} → {s['status']} "
                  f"{('entry ' + format(s['entry'], ',.0f')) if s.get('entry') else ''} {'; '.join(s['reasons'][:2])}")
    if a.publish:
        from engine.service.publisher import Publisher
        doc = state.document("replay" if a.at else "once", cfg.provider, "replay", {}, cfg.public(), states,
                             {}, {}, [], t.to_pydatetime())
        print(Publisher(cfg.local_url, cfg.hosted_url, cfg.token).publish(doc, wait=True))


def cmd_replay(a):
    import pandas as pd
    from engine import config, context as cx, decision, strategies
    from engine.backtest.data import ReplayHub, load
    from engine.clock import IST
    from engine.paper import PaperBook
    from engine.service import alerts
    from engine.storage import BarCache as Store
    from engine.types import DataStatus
    cfg = config.load()
    strategies.configure(min_rr=cfg.risk.min_rr)
    d0 = pd.Timestamp(a.date).date()
    from pathlib import Path as _P
    lp = _P("data/engine/backtest/lab_summary.json")
    lab = json.loads(lp.read_text()) if lp.exists() else {}
    for k in a.instruments or cfg.instruments:
        h = load(k, store=Store(), refresh=False)
        # LIVE is simulated here on purpose so every gate is exercised; the chain is absent historically,
        # so confirmed setups stop at the OPTIONS CONTRACT gate (shown as such).
        rh = ReplayHub(h, status_today=DataStatus.LIVE if a.as_live else DataStatus.HISTORICAL)
        day = h.b5[h.b5.index.date == d0]
        print(f"\n######## {k} {d0} — {len(day)} candles")
        seen = set()
        book = PaperBook()
        for bt in day.index:
            t = bt + pd.Timedelta(minutes=5)
            ctx = cx.build(rh.frames(t), t)
            res = strategies.evaluate_all(ctx, cfg.enabled)
            dd = decision.decide(ctx, res, risk_cfg=cfg.risk, day=book.day, cfg=cfg.decision, lab=lab,
                                 data_quality={"status": ctx.status.value})
            for s in dd["signals"]:
                if s["stage"] in ("CONFIRMED", "CONTRACT_OK", "RISK_APPROVED") and s.get("confirm_t") and \
                        pd.Timestamp(s["confirm_t"]) == bt and s["key"] not in seen:
                    seen.add(s["key"])
                    print(f"\n{t:%H:%M} [{ctx.regime['regime']}] {s['strategy']} {s['direction']} → {s['status']}")
                    if a.telegram:
                        print(alerts.signal_message(s, f"{t:%H:%M} IST"))
                    else:
                        print(f"   entry {s['entry']} stop {s['stop_loss'].get('price')} T1 "
                              f"{s['targets'][0]['price'] if s['targets'] else '—'} R:R {s['risk_reward']} · "
                              f"{'; '.join(s['reasons'][:2])}")
            if t.strftime("%H:%M") in ("09:45", "10:00", "11:30", "13:15", "15:00"):
                print(f"--- {t:%H:%M} regime {ctx.regime['regime']} · opening "
                      f"{[b['name'] for b in ctx.opening['behaviours']]} · {dd['headline']}")


def cmd_backtest(a):
    from engine.backtest import runner
    from engine.backtest.data import load
    from engine.storage import BarCache as Store
    st = Store()
    reps = []
    for k in a.instruments or ["NIFTY", "SENSEX"]:
        h = load(k, store=st, refresh=not a.no_refresh)
        rep = runner.run(h, strategy_ids=a.strategies, min_rr=a.min_rr)
        path = runner.save(rep)
        reps.append(rep)
        print(f"\n{k}: {rep['sessions']} sessions {rep['from']}..{rep['to']} → {path}")
        for sid, v in rep["strategies"].items():
            s = v["all"]
            print(f"  {sid:28s} n={s.get('trades', 0):3d} expR {s.get('expectancy_r')} netR {s.get('net_r')} "
                  f"OOS {v['out_of_sample'].get('expectancy_r')} → {v['verdict']['status']}")
    Path("data/engine/backtest/lab_summary.json").write_text(json.dumps(runner.lab_summary(reps), indent=1, default=str))
    if a.publish:
        _publish_lab(reps)


def _publish_lab(reps):
    from engine import config
    from engine.service.publisher import Publisher
    from engine.clock import now
    cfg = config.load()
    doc = {"kind": "engine_lab", "generated_at": now().isoformat(),
           "reports": [{k: v for k, v in r.items()} for r in reps]}
    print(Publisher(cfg.local_url, cfg.hosted_url, cfg.token).publish(doc, wait=True))


def cmd_levels(a):
    from engine.backtest import levels_study as ls
    from engine.backtest.data import load
    from engine.storage import BarCache as Store
    out = {}
    for k, rs in (("NIFTY", 100), ("SENSEX", 500)):
        h = load(k, store=Store(), refresh=not a.no_refresh)
        for hz in ("1h", "5m"):
            r = ls.run(h, horizon=hz, round_step=rs, legacy_planner=hz == "5m")
            r.pop("_rows", None)
            out[f"{k}_{hz}"] = r
            e, rn = r["engine_all_within_1atr"], r["random_matched"]
            print(f"{k} {hz}: {r['sessions']} sessions · zones held {e['hold_rate']} (n={e['touched']}) vs random "
                  f"{rn['hold_rate']} (n={rn['touched']}) · nearest zone {r['engine_nearest']['median_dist_pts']} pts from the open"
                  + (f" · old planner trigger {r['old_planner_triggers']['median_dist_pts']} pts" if r.get("old_planner_triggers") else ""))
    Path("data/engine/levels_study.json").write_text(json.dumps(out, indent=1, default=str))


def cmd_opening(a):
    from engine.backtest import opening_study
    from engine.backtest.data import load
    from engine.storage import BarCache as Store
    out = {}
    for k in ("NIFTY", "SENSEX"):
        h = load(k, store=Store(), refresh=not a.no_refresh)
        r = opening_study.run(h)
        out[k] = r
        print(f"\n{k} ({r['first_hour_sessions']} sessions of hourly data)")
        for name, c in list(r["first_hour"].items()) + list(r["orb_10am"].items()):
            print(f"  {name:62s} n={c['n']:4d} hit {c['hit']} ci {c['ci95']}")
    Path("data/engine/opening_study.json").write_text(json.dumps(out, indent=1, default=str))


def cmd_backfill(a):
    from engine.clock import now
    from engine.market_data.providers import make
    from engine.storage import BarCache as Store
    p = make(a.provider)
    st = Store()
    end = now()
    for k in a.instruments or ["NIFTY", "SENSEX"]:
        for tf, days in (("5m", a.days), ("1h", max(a.days, 730)), ("1d", max(a.days, 1800))):
            bs = p.candles(k, tf, end - timedelta(days=days), end)
            n = st.put_bars(k, tf, bs.bars, bs.source) if not bs.empty else 0
            print(f"{k} {tf}: {n} bars from {p.id} ({bs.status.value}) {'; '.join(bs.notes)}")


def cmd_health(a):
    from engine import config
    from engine.clock import load_calendar, now
    from engine.market_data.providers import make
    ok = True
    try:
        cfg = config.load()
        print(f"config OK · provider {cfg.provider} · instruments {cfg.instruments} · risk {cfg.risk.risk_pct}% · "
              f"min R:R {cfg.risk.min_rr} · strategies {len(cfg.enabled)}")
    except Exception as e:
        print(f"config ERROR: {e}")
        return 1
    cal = load_calendar(refresh=True)
    print(f"calendar: {cal.source} ({len(cal.holidays)} holidays) · phase now: {cal.phase(now())}")
    name = a.provider or cfg.provider
    if name not in ("none", "yahoo"):
        try:
            p = make(name)
            q = p.quote("NIFTY")
            print(f"{name}: NIFTY {q.price} ({q.status.value}, exchange ts {q.exchange_ts})")
            ch = p.option_chain("NIFTY")
            print(f"{name}: chain {ch.expiry if ch else None} · {len(ch.legs) if ch else 0} legs")
        except Exception as e:
            ok = False
            print(f"{name}: ERROR {e}")
    print(f"publish → local {cfg.local_url} · hosted {'set' if cfg.hosted_url else 'not set'} · token {'set' if cfg.token else 'MISSING'}")
    print(f"telegram → {'configured' if cfg.telegram.get('token') and cfg.telegram.get('chat_id') else 'not configured (dry run)'}")
    return 0 if ok else 1


def main(argv=None):
    _dotenv()
    ap = argparse.ArgumentParser(prog="main.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    p = sub.add_parser("once")
    p.add_argument("--at")
    p.add_argument("--publish", action="store_true")
    p.set_defaults(fn=cmd_once)
    p = sub.add_parser("replay")
    p.add_argument("date")
    p.add_argument("instruments", nargs="*")
    p.add_argument("--telegram", action="store_true", help="print the Telegram text for each confirmed setup")
    p.add_argument("--as-live", action="store_true", help="treat the replayed day as LIVE so every gate runs")
    p.set_defaults(fn=cmd_replay)
    p = sub.add_parser("backtest")
    p.add_argument("instruments", nargs="*")
    p.add_argument("--strategies", nargs="*")
    p.add_argument("--min-rr", type=float, default=1.5)
    p.add_argument("--no-refresh", action="store_true")
    p.add_argument("--publish", action="store_true")
    p.set_defaults(fn=cmd_backtest)
    p = sub.add_parser("levels-study")
    p.add_argument("--no-refresh", action="store_true")
    p.set_defaults(fn=cmd_levels)
    p = sub.add_parser("opening-study")
    p.add_argument("--no-refresh", action="store_true")
    p.set_defaults(fn=cmd_opening)
    p = sub.add_parser("backfill")
    p.add_argument("--provider", required=True)
    p.add_argument("--days", type=int, default=1500)
    p.add_argument("instruments", nargs="*")
    p.set_defaults(fn=cmd_backfill)
    p = sub.add_parser("health")
    p.add_argument("--provider")
    p.set_defaults(fn=cmd_health)
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
