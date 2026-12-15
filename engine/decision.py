"""
Decision engine — the strict hierarchy every trade idea passes through.

Every CONFIRMED (fresh) setup is checked in this order; each check is recorded on the signal as a
gate {gate, ok, hard, detail} so the terminal and Telegram show exactly WHY it reached its state
(ok = None means "not applicable / input unavailable", never a silent pass):

  1  DATA QUALITY          LIVE feed, no blocking quality issue                         hard
  2  MARKET STRUCTURE      4H, 1H and 15m structure computable                          hard
  3  HIGHER TIMEFRAME      4H and 1H not BOTH against the direction                     hard for trend strategies,
                                                                                         evidence for the others
  4  MARKET REGIME         strategy allowed in the regime (strategy eligibility)        hard (upstream)
  5  ZONE                  entry at a buyer (bullish) / seller (bearish) zone, or a
                           sweep of the opposite side's liquidity                       evidence (hard for REVERSAL_CONFIRMATION)
  6  PRICE CONFIRMATION    trigger fired on the last closed 5-min candle                 hard
  7  VOLUME                with REAL volume only: confirming bar ≥ min_rvol × usual      hard when measurable
  7b ORDER FLOW            (index-futures volume) not buying INSIDE a live seller volume zone (or selling
                           inside a buyer zone); the trigger candle not hit hard by the other side
                           (estimated delta ≤ −max_against_delta of its volume)             hard when measurable
  8  LIQUIDITY             no sweep / failed break AGAINST the trade in the last 15 min  hard
  9  OPTIONS CHAIN         no dominant OI wall between entry and T1                       evidence
 10  IV & GREEKS           contract IV solvable; theta over the hold ≤ max_theta_share
                           of the expected premium gain                                 hard
 11  CONTRACT LIQUIDITY    liquid ATM / 1-ITM, two-sided quote, spread, OI, not expiring
                           today, LIVE chain (engine/options/selection.py)               hard
 12  RISK / REWARD         R:R to the FIRST obstacle (structure zone, opposite volume zone or high-volume
                           area) ≥ the setup's floor: min_rr, +0.5 against the session flow, −0.3 with it
                           (engine/analytics/orderflow.required_rr; entries are never moved)              hard
 13  RISK GATE             engine/risk.check (capital, limits, exposure, breaker)        hard
 plus TIME (no new entries after 14:45), BACKTEST (a verdict in `block_validation` — REJECTED by
 default — never trades) and CROSS-CHECK (NIFTY vs SENSEX 15m structure not opposite).

States: WATCH → DEVELOPING → CONFIRMED → BUY CE / BUY PE (paper) — or WAIT / NO TRADE with the gate
that stopped it, INVALIDATED, and CLOSED (set by the service when its paper position closes).
Supporting and opposing evidence are listed separately and counted — no win probability or
confidence score is shown, because none has been calibrated. The AI narrator
(engine/service/narrate.py) receives the finished object and cannot change it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import pandas as pd

from engine import instruments as ins
from engine import risk as riskmod
from engine import signals as sigmod
from engine.analytics import orderflow as of
from engine.options import selection


@dataclass
class DecisionConfig:
    require_live: bool = True
    cross_check: bool = True              # NIFTY vs SENSEX 15m structure must not be opposite
    no_new_after: int = 14 * 60 + 45
    square_off: int = 15 * 60 + 15
    contract: selection.ContractConfig = field(default_factory=selection.ContractConfig)
    block_validation: tuple = ("REJECTED",)     # backtest verdicts that can never become a paper trade
    block_losing_min_trades: int = 0             # >0: also block when expectancy ≤ 0 over at least this many trades
    min_rvol: float = 0.6                        # with real volume only
    max_against_delta: float = 0.3               # trigger candle's est. delta against the trade, share of its volume
    max_theta_share: float = 0.5                 # theta over the expected hold ÷ expected premium gain
    # entries vs the plan's 4H/1H/30m bias (engine/plan.py). "with": only with the bias, and on two-sided days only
    # PLAN_LEVEL's range break; "not_against": block only entries against it; "off". Backtest 33 sessions × 17
    # strategies (15 Dec): with +0.23R/trade (121), against 0.00R (61), two-sided −0.23R (49).
    plan_bias: str = "with"


def _tf_context(ctx) -> dict:
    out = {}
    for tf in ("4h", "1h", "15m", "5m"):
        s = ctx.struct.get(tf)
        out[tf] = s.label if s else "UNKNOWN"
    return out


def _sid(setup) -> str:
    return "S" + hashlib.sha1(setup.key.encode()).hexdigest()[:12]


def _minus(iso: str, minutes: int) -> str:
    return (pd.Timestamp(iso) - pd.Timedelta(minutes=minutes)).isoformat()


def validation_for(lab: dict | None, strategy: str, instrument: str, cfg: DecisionConfig) -> dict:
    """The strategy's measured standing on this instrument. Missing → UNVALIDATED (never assumed good)."""
    st = ((lab or {}).get(strategy) or {}).get(instrument) or {}
    v = st.get("verdict")
    status = "PROMOTED" if v and str(v).startswith("PROMOTED") else v if v in sigmod.VALIDATION else "UNVALIDATED"
    blocked = status in cfg.block_validation
    er = st.get("expectancy_r")
    avg = f"{er:+.2f}R avg" if isinstance(er, (int, float)) else "avg R not measured"
    why = f"backtest verdict {status}" + (f" ({st.get('trades', 0)} trades, {avg})" if st else " (no backtest result)")
    if not blocked and cfg.block_losing_min_trades and (st.get("trades") or 0) >= cfg.block_losing_min_trades \
            and (st.get("expectancy_r") or 0) <= 0:
        blocked = True
        why += f" — losing over ≥ {cfg.block_losing_min_trades} trades"
    return {"status": status, "blocked": blocked, "detail": why, "stats": st or None}


def evidence(ctx, s) -> dict:
    """Supporting vs opposing evidence for one setup, from the same context the strategy used."""
    sup, opp, na = [], [], []
    g = 1 if s.direction == "BULLISH" else -1
    for tf in ("1w", "1d", "4h", "1h"):
        st = ctx.struct.get(tf)
        if not st or st.label not in ("BULLISH", "BEARISH"):
            continue
        (sup if (st.label == "BULLISH") == (g > 0) else opp).append(
            {"item": f"{tf.upper()} structure {st.label.lower()}", "detail": st.words or "", "source": "structure"})
    rg = ctx.regime or {}
    if rg.get("direction"):
        (sup if (rg["direction"] == "BULLISH") == (g > 0) else opp).append(
            {"item": f"regime {str(rg.get('detail', '')).replace('_', ' ').lower()}",
             "detail": "; ".join(rg.get("reasons", [])), "source": "regime"})
    vw = ctx.vwap_now
    if vw is not None and s.entry is not None:
        above = s.entry > vw
        (sup if above == (g > 0) else opp).append({"item": f"entry {'above' if above else 'below'} VWAP {vw:,.0f}",
                                                    "detail": "", "source": "vwap"})
    atr = ctx.atr_d or 1.0
    if s.entry is not None:
        valid = [z for z in ctx.zones.get("zones", []) if z.score >= 35]
        at = [z for z in valid if z.lo - 0.15 * atr <= s.entry <= z.hi + 0.15 * atr]
        if at:
            z = max(at, key=lambda z: z.score)
            sup.append({"item": f"entry at a {'buyer' if g > 0 else 'seller'}-side zone {z.lo:,.0f}–{z.hi:,.0f}",
                        "detail": f"score {z.score} ({z.why})", "source": "zone"})
    ind = getattr(ctx, "indicators", None) or {}
    rv = ind.get("rvol_5m")
    if rv is None:
        na.append({"item": "volume confirmation", "detail": "no real traded volume for the index (needs a futures feed)",
                   "source": "volume"})
    elif rv >= 1.3:
        sup.append({"item": f"volume expansion {rv:.1f}× the usual for this time", "detail": "", "source": "volume"})
    elif rv < 0.8:
        opp.append({"item": f"thin volume {rv:.1f}× the usual", "detail": "", "source": "volume"})
    fl = getattr(ctx, "flow", None) or {}
    if fl.get("available"):
        fav, opp_side = ("BUYERS", "SELLERS") if g > 0 else ("SELLERS", "BUYERS")
        if fl["pressure"] in (fav, opp_side):
            (sup if fl["pressure"] == fav else opp).append(
                {"item": f"session order flow: {fl['pressure'].lower()} in control", "detail": fl.get("words", ""),
                 "source": "flow"})
        if fl.get("recent_pressure") in (fav, opp_side):
            (sup if fl["recent_pressure"] == fav else opp).append(
                {"item": f"last 30 min: {fl['recent_pressure'].lower()} stronger",
                 "detail": f"est. delta {fl['recent_delta'] / 1000:+,.0f}k", "source": "flow"})
        ab = fl.get("absorption")
        if ab:
            (sup if ab["side"] == fav else opp).append({"item": ab["why"], "detail": ab["t"][11:16], "source": "flow"})
        if s.entry is not None:
            for z in fl.get("zones") or []:
                if z["lo"] - 0.1 * atr <= s.entry <= z["hi"] + 0.1 * atr:
                    (sup if z["side"] == fav else opp).append(
                        {"item": f"entry at a {z['side'].lower()[:-1]} volume zone {z['lo']:,.0f}–{z['hi']:,.0f}",
                         "detail": z["why"], "source": "flow"})
    else:
        na.append({"item": "order flow", "detail": fl.get("why") or "no futures volume", "source": "flow"})
    liq = getattr(ctx, "liquidity", None) or {}
    for e in liq.get("events", [])[-6:]:
        if e["event"] not in ("sweep", "failed_breakdown", "failed_breakout"):
            continue
        side_ok = (e["side"] == "sell_side") if g > 0 else (e["side"] == "buy_side")
        (sup if side_ok else opp).append({"item": e["words"], "detail": e["t"][11:16], "source": "liquidity"})
    oa = getattr(ctx, "options", None) or {}
    if oa:
        t1 = s.targets[0]["price"] if s.targets else None
        if t1 is not None and s.entry is not None:
            wall = oa.get("call_wall") if g > 0 else oa.get("put_wall")
            if wall and min(s.entry, t1) < wall < max(s.entry, t1):
                opp.append({"item": f"{'call' if g > 0 else 'put'} OI wall at {wall:,.0f} before T1",
                            "detail": "positioning, not a level by itself", "source": "options"})
        pct = (oa.get("iv_rank") or {}).get("percentile")
        if pct is not None and pct >= 85:
            opp.append({"item": f"IV {pct:.0f}th percentile — option buyers pay a rich premium",
                        "detail": "IV crush risk", "source": "options"})
        if oa.get("status") != "LIVE":
            na.append({"item": "options chain", "detail": f"chain {oa.get('status')} — shown, not traded", "source": "options"})
    else:
        na.append({"item": "options chain", "detail": "no option chain", "source": "options"})
    i15 = ind.get("15m") or {}
    c, e20, e50 = i15.get("close"), i15.get("ema20"), i15.get("ema50")
    if c and e20 and e50 and ((c > e20 > e50) or (c < e20 < e50)):
        (sup if (c > e20) == (g > 0) else opp).append(
            {"item": f"15m price / EMA 20 / EMA 50 stacked {'up' if c > e20 else 'down'}", "detail": "", "source": "indicators"})
    return {"supporting": sup, "opposing": opp, "unavailable": na,
            "count": {"supporting": len(sup), "opposing": len(opp)},
            "note": "evidence is listed, not scored: no calibrated probability exists for these setups"}


def _signal(ctx, setup, status: str, stage: str, state: str, gates: list[dict], reasons: list[str], dq: dict,
            contract=None, risk=None, lab: dict | None = None, val: dict | None = None, ev: dict | None = None) -> dict:
    st = (lab or {}).get(setup.strategy) or {}
    sig = {
        "id": _sid(setup), "instrument": ctx.instrument, "strategy": setup.strategy, "direction": setup.direction,
        "market_regime": ctx.regime.get("regime"), "regime_detail": ctx.regime.get("detail"),
        "volatility": ctx.regime.get("volatility"),
        "timeframe_context": _tf_context(ctx), "mtf_agreement": ctx.mtf.get("agreement"),
        "setup_stage": setup.stage, "trigger": setup.trigger,
        "entry_zone": setup.entry_zone, "entry": setup.entry, "confirm_t": setup.confirm_t,
        "confirmation": setup.confirmation, "stop_loss": setup.stop or {}, "targets": setup.targets,
        "invalidation": setup.invalidation, "risk_reward": setup.rr, "risk_pts": setup.risk_pts,
        "confidence": {"backtest": st or None, "evidence": setup.reasons,
                       "note": ("measured on history — see Strategy Lab" if st else "no backtest result for this strategy yet")},
        "validation": (val or {}).get("status"), "validation_detail": (val or {}).get("detail"),
        "evidence": ev or {"supporting": [], "opposing": [], "unavailable": []},
        "status": status, "stage": stage, "state": state, "reasons": reasons + setup.notes, "gates": gates,
        "contract": contract, "risk": risk, "data_quality": dq, "generated_at": ctx.t.isoformat(), "key": setup.key,
    }
    return sigmod.validate(sig)


def decide(ctx, results: list[dict], *, chain=None, fwd: float | None = None, risk_cfg: riskmod.RiskConfig,
           day: riskmod.DayState, cfg: DecisionConfig | None = None, lab: dict | None = None,
           data_quality: dict | None = None, cross: dict | None = None, open_exposure: float = 0.0) -> dict:
    cfg = cfg or DecisionConfig()
    inst = ins.get(ctx.instrument)
    dq = data_quality or {"status": ctx.status.value if hasattr(ctx.status, "value") else str(ctx.status)}
    live = dq.get("status") == "LIVE" and not dq.get("blocking")
    gates: list[dict] = []

    def gate(name, ok, detail):
        gates.append({"gate": name, "ok": bool(ok), "detail": detail})
        return ok

    # 09:00–09:30 on a weekday: today's first 5-min (09:20) and 15-min (09:30) candles have not closed, so the
    # newest closed candle is the previous session's: HISTORICAL by definition, even on a live feed
    opening = (dq.get("status") == "HISTORICAL" and ctx.t.weekday() < 5 and 9 * 60 <= ctx.minutes < 9 * 60 + 30)
    g_data = gate("DATA QUALITY", live or not cfg.require_live,
                  "live feed" if live else
                  "waiting for today's first closed candles (5-min at 09:20, 15-min at 09:30): no trade decisions "
                  "before 09:30" if opening else
                  f"data {dq.get('status')} — research mode, no trade decisions")
    s4, s1, s15 = ctx.struct.get("4h"), ctx.struct.get("1h"), ctx.struct.get("15m")
    g_struct = gate("MARKET STRUCTURE", bool(s4 and s1 and s15 and s4.pivots and s1.pivots), ctx.mtf.get("agreement", "—"))
    gate("MARKET REGIME", True, f"{ctx.regime.get('detail') or ctx.regime.get('regime')} / volatility "
                                f"{ctx.regime.get('volatility')}: " + "; ".join(ctx.regime.get("reasons", [])))
    elig = [r for r in results if r["eligible"]]
    gate("STRATEGY ELIGIBILITY", bool(elig), f"{len(elig)} of {len(results)} strategies eligible")
    setups = [s for r in results for s in r["setups"]]
    family = {r["strategy"]: r.get("family") for r in results}
    gate("SETUP DETECTION", bool(setups), f"{len(setups)} setups" if setups else "no pattern in progress")
    late = ctx.minutes > cfg.no_new_after
    signals: list[dict] = []
    approved: list[dict] = []
    liq_events = ((getattr(ctx, "liquidity", None) or {}).get("events") or [])
    oa = getattr(ctx, "options", None) or {}
    for s in setups:
        reasons: list[str] = []
        sg: list[dict] = []

        def chk(name, ok, detail, hard=True):
            ok = None if ok is None else bool(ok)       # numpy bools are not `False` — never let one pass a gate
            sg.append({"gate": name, "ok": ok, "hard": hard, "detail": detail})
            return ok is not False or not hard

        val = validation_for(lab, s.strategy, ctx.instrument, cfg)
        ev = evidence(ctx, s)
        common = dict(lab=lab, val=val, ev=ev)

        def out(status, stage, state, why, **kw):
            signals.append(_signal(ctx, s, status, stage, state, sg, why, dq, **common, **kw))

        if s.stage == "INVALIDATED":
            out("INVALIDATED", "INVALIDATED", "INVALIDATED", ["pattern failed"])
            continue
        if s.stage != "CONFIRMED" or not s.fresh:
            if s.stage == "CONFIRMED":
                out("WAIT", "CONFIRMED", "WAIT", ["confirmed on an earlier candle — not chased"])
            else:
                out("WAIT", s.stage if s.stage in sigmod.STAGES else "OPPORTUNITY",
                    "WATCH" if s.stage == "OPPORTUNITY" else "DEVELOPING", ["waiting for confirmation"])
            continue
        g = 1 if s.direction == "BULLISH" else -1
        chk("PRICE CONFIRMATION", True, s.trigger)
        if late:
            chk("TIME", False, "after 14:45 — no new trades")
            out("NO TRADE", "CONFIRMED", "NO TRADE", ["too late in the session"])
            continue
        if not chk("BACKTEST", not val["blocked"], val["detail"]):
            out("NO TRADE", "CONFIRMED", "NO TRADE", [f"strategy blocked: {val['detail']}"])
            continue
        against = [tf for tf, st in (("4h", s4), ("1h", s1))
                   if st and st.label in ("BULLISH", "BEARISH") and (st.label == "BULLISH") != (g > 0)]
        if not chk("HIGHER TIMEFRAME", len(against) < 2,
                   "4H and 1H both against" if len(against) == 2 else
                   f"against on {', '.join(against)}" if against else "not against",
                   hard=family.get(s.strategy) == "trend"):
            out("NO TRADE", "CONFIRMED", "NO TRADE", ["trend strategy against both 4H and 1H structure"])
            continue
        pbias = ((getattr(ctx, "plan", None) or {}).get("bias") or {}).get("label")
        if cfg.plan_bias != "off" and pbias:
            with_b = pbias in ("BULLISH", "BEARISH") and (pbias == "BULLISH") == (g > 0)
            against_b = pbias in ("BULLISH", "BEARISH") and not with_b
            range_ok = pbias == "RANGE" and (cfg.plan_bias == "not_against" or s.strategy == "PLAN_LEVEL")
            ok_b = with_b or range_ok or (cfg.plan_bias == "not_against" and not against_b)
            words = {"BULLISH": "bullish", "BEARISH": "bearish", "RANGE": "two-sided"}[pbias]
            if not chk("PLAN BIAS", ok_b,
                       f"4H/1H/30m structure {words}" + ("" if ok_b else
                       " — against it" if against_b else " — only the plan's range break trades a two-sided day")):
                out("NO TRADE", "CONFIRMED", "NO TRADE",
                    [f"against the 4H/1H/30m structure ({words})" if against_b else
                     "two-sided structure: only a PLAN_LEVEL range break is traded"])
                continue
        at_zone = [x for x in ev["supporting"] if x["source"] in ("zone", "liquidity")]
        if not chk("ZONE", True if at_zone else None if s.strategy != "REVERSAL_CONFIRMATION" else False,
                   at_zone[0]["item"] if at_zone else "not at a zone or sweep",
                   hard=s.strategy == "REVERSAL_CONFIRMATION"):
            out("NO TRADE", "CONFIRMED", "NO TRADE", ["reversal not at a buyer/seller zone or liquidity sweep"])
            continue
        rv = (getattr(ctx, "indicators", None) or {}).get("rvol_5m")
        what = "confirming bar"
        if rv is not None and getattr(s, "volume_x", None) is not None:
            rv, what = s.volume_x, "climax candles"
        if not chk("VOLUME", None if rv is None else rv >= cfg.min_rvol,
                   "no real volume for the index — not checked" if rv is None else f"{what} {rv:.2f}× usual volume"):
            out("NO TRADE", "CONFIRMED", "NO TRADE", [f"no participation: {what} only {rv:.2f}× usual volume"])
            continue
        recent = [e for e in liq_events if s.confirm_t and e["t"] >= _minus(s.confirm_t, 15)]
        trap = [e for e in recent if (g > 0 and e["side"] == "buy_side" and e["event"] in ("sweep", "failed_breakout"))
                or (g < 0 and e["side"] == "sell_side" and e["event"] in ("sweep", "failed_breakdown"))]
        if not chk("LIQUIDITY", not trap, trap[0]["words"] if trap else "no recent sweep against the trade"):
            out("WAIT", "CONFIRMED", "WAIT", [f"liquidity just ran against the idea: {trap[0]['words']}"])
            continue
        if cfg.cross_check and cross:
            other = cross.get("label")
            opp_ = (s.direction == "BULLISH" and other == "BEARISH") or (s.direction == "BEARISH" and other == "BULLISH")
            if not chk("CROSS-CHECK", not opp_, f"{cross.get('instrument')} 15m {str(other).lower()}"):
                out("WAIT", "CONFIRMED", "WAIT",
                    [f"{cross.get('instrument')} 15m structure is {str(other).lower()} — the indices disagree"])
                continue
        fl = getattr(ctx, "flow", None) or {}
        if fl.get("available"):
            inside = of.inside_opposite(fl, s.direction, s.entry)
            lr = (fl.get("last") or {}).get("ratio")
            hit = lr is not None and s.confirm_t == (fl.get("last") or {}).get("t") and lr * g <= -cfg.max_against_delta
            why_f = (f"{'buying' if g > 0 else 'selling'} inside the {inside['side'].lower()[:-1]} volume zone "
                     f"{inside['lo']:,.0f}–{inside['hi']:,.0f} ({inside['why']})" if inside else
                     f"trigger candle {'sold' if g > 0 else 'bought'} hard: est. delta {lr:+.0%} of its volume" if hit else
                     fl.get("words", ""))
            if not chk("ORDER FLOW", not (inside or hit), why_f):
                out("NO TRADE", "CONFIRMED", "NO TRADE", [why_f])
                continue
        else:
            chk("ORDER FLOW", None, fl.get("why") or "no futures volume", hard=False)
        need = s.min_rr if s.min_rr is not None else risk_cfg.min_rr
        _, why_rr = of.required_rr(fl, s.direction, risk_cfg.min_rr)
        if not chk("RISK/REWARD", s.rr is not None and s.rr >= need,
                   f"1:{s.rr} to the first obstacle ({s.targets[0]['basis'] if s.targets else '—'}); floor 1:{need:g} — {why_rr}"):
            out("NO TRADE", "CONFIRMED", "NO TRADE", [f"R:R 1:{s.rr} below 1:{need:g} ({why_rr})"])
            continue
        if not g_data:
            chk("DATA QUALITY", False, f"data {dq.get('status')}")
            out("WAIT", "CONFIRMED", "CONFIRMED",
                [f"underlying confirmed, but data is {dq.get('status')} — check your broker chart; no paper entry"])
            continue
        if not g_struct:
            out("NO TRADE", "CONFIRMED", "NO TRADE", ["structure incomplete"])
            continue
        wall_opp = [x for x in ev["opposing"] if x["source"] == "options" and "wall" in x["item"]]
        chk("OPTIONS CHAIN", (not wall_opp) if oa else None,
            wall_opp[0]["item"] if wall_opp else (f"PCR {oa.get('pcr_oi')}" if oa else "no chain analytics"), hard=False)
        t1 = s.targets[0]["price"] if s.targets else s.entry
        lot = getattr(chain, "lot", None) or inst.lot     # the contract's own lot (exchanges revise it by expiry)
        ce = selection.evaluate(chain, s.direction, ctx.price, s.entry, s.stop["price"], t1, inst.strike_step, lot,
                                ctx.t.to_pydatetime(), cfg.contract, fwd)
        pref = ce.get("preferred")
        contract = {"kind": ce["kind"], "preferred": pref, "candidates": ce["candidates"], "status": ce["status"],
                    "reasons": ce["reasons"], "expiry": getattr(chain, "expiry", None), "lot": lot,
                    "chain_status": getattr(getattr(chain, "status", None), "value", None)}
        if not chk("CONTRACT LIQUIDITY", ce["status"] == "OK",
                   (f"{pref['label']} {pref['strike']:,.0f} {ce['kind']}" if pref else "—")
                   + ("" if ce["status"] == "OK" else " — " + "; ".join(ce["reasons"]))):
            out("NO TRADE", "CONFIRMED", "NO TRADE", ce["reasons"] or ["no valid contract"], contract=contract)
            continue
        share = pref.get("theta_share")
        ivp = (oa.get("iv_rank") or {}).get("percentile") if oa else None
        iv_ok = pref.get("iv") is not None and (share is None or share <= cfg.max_theta_share)
        if not chk("IV & GREEKS", iv_ok,
                   (f"IV {pref.get('iv')}%, Δ {pref.get('delta')}, θ share of the move {share}" if pref.get("iv") is not None
                    else "IV not solvable") + (f", IV {ivp:.0f}th percentile" if ivp is not None else "")):
            out("NO TRADE", "CONTRACT_OK", "NO TRADE",
                [f"theta over the hold eats {share:.0%} of the expected premium gain" if share else
                 "option IV could not be solved"], contract=contract)
            continue
        rk = riskmod.check(risk_cfg, day, ctx.instrument, pref, lot, s.rr, open_exposure=open_exposure, min_rr=need)
        if not chk("RISK GATE", rk["ok"], "; ".join(rk["reasons"]) or
                   f"{rk['lots']} lot(s), ₹{rk['risk_per_lot']:,.0f} risk per lot"):
            out("NO TRADE", "CONTRACT_OK", "NO TRADE", rk["reasons"], contract=contract, risk=rk)
            continue
        status = "BUY CE" if s.direction == "BULLISH" else "BUY PE"
        out(status, "RISK_APPROVED", status, ["all gates passed — paper trade"], contract=contract, risk=rk)
        approved.append(signals[-1])
    order = {"BUY CE": 0, "BUY PE": 0, "NO TRADE": 1, "CONFIRMED": 2, "WAIT": 2, "DEVELOPING": 3, "WATCH": 4,
             "INVALIDATED": 5}
    signals.sort(key=lambda x: (order.get(x["state"], 6), -(x["risk_reward"] or 0)))
    if approved:
        best = max(approved, key=lambda x: (x["risk_reward"] or 0))
        decision, headline = best["status"], f"{best['status']} — {best['strategy']} (paper)"
    elif any(x["stage"] in ("CONFIRMED", "CONTRACT_OK") and x["status"] == "NO TRADE" for x in signals):
        best = next(x for x in signals if x["status"] == "NO TRADE")
        decision, headline = "NO TRADE", f"NO TRADE — {best['reasons'][0] if best['reasons'] else 'gate failed'}"
    elif any(x["status"] == "WAIT" for x in signals):
        best = next(x for x in signals if x["status"] == "WAIT")
        decision, headline = "WAIT", f"WAIT — {best['strategy']} {best['state'].lower()}"
    else:
        best = None
        decision = "NO TRADE"
        headline = ("NO TRADE — after 14:45" if late else
                    "NO TRADE — no setup" if g_data else
                    "NO TRADE — waiting for the first candles (09:30)" if opening else f"NO TRADE — data {dq.get('status')}")
    return {"instrument": ctx.instrument, "t": ctx.t.isoformat(), "decision": decision, "headline": headline,
            "gates": gates, "signals": signals, "best": best["id"] if best else None,
            "eligible": [{"strategy": r["strategy"], "eligible": r["eligible"], "why": r["why"]} for r in results]}
