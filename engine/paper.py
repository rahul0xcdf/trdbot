"""
Engine paper trading — no order is ever sent to a broker.

Two books, both persisted in Neon through the store:

  desk      RISK-APPROVED trades only — what the engine would actually have traded.
            Entry: BUY the option at the ASK + slippage; exits SELL at the BID − slippage (or the
            option-model price minus half the spread when no quote; labelled). Every fill is an
            order + execution; the position, the order, the fill and the day counters are written
            in ONE database transaction. If that transaction cannot commit, the entry does not
            happen (nothing is pretended). An exit is always applied in memory (risk first); if it
            cannot be persisted it stays in `pending` and is retried every cycle, and the status
            page says so.
  forward   every strategy's own record on the UNDERLYING (entry = the confirming close, stop / T1
            from the setup), taken even when the risk gate says no or in research mode, labelled
            with the data status it was taken on.

Exit rules (desk):
  stop        underlying stop (moved by the trailing rules below)
  target      T1: full exit with 1 lot; with ≥ 2 lots and `partial_at_t1` half is sold at T1 and the
              rest targets T2 with the stop trailed
  trailing    at +`breakeven_at_r` R the stop moves to the entry; after a partial at T1 it moves to
              max(entry, T1 − 0.5 R)
  invalidated the setup's invalidation fired
  time 15:15  square-off

Restart recovery: open positions, today's closed positions, the day counters and open forward
tests are reloaded from the store, so a restarted engine keeps managing them.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from engine import instruments as ins
from engine.options import pricing
from engine.risk import DayState, charges
from engine.storage import PersistenceError

SQUARE_OFF = 15 * 60 + 15


@dataclass
class PaperConfig:
    slippage_per_unit: float = 0.5      # premium points per fill, on top of the bid/ask
    partial_at_t1: bool = True          # with ≥ 2 lots, book half at T1 and trail the rest to T2
    breakeven_at_r: float = 1.0         # move the stop to the entry once price is this many R in favour
    flow_extend: bool = True            # at T1, if futures volume still presses in the trade's favour, roll the
                                        # target to T2 and lock half of the move instead of exiting
    flow_extend_delta: float = 0.2      # last closed bar's est. delta ≥ 20 % of its volume in the trade's direction


def _g(direction: str) -> int:
    return 1 if direction == "BULLISH" else -1


def _range_since_entry(p: dict, spot: float, high: float, low: float, bar_close: datetime | None) -> tuple[float, float]:
    """High / low that may be checked against this position's stop and target.

    The bar's range counts only if that bar closed AFTER the position opened. Right after an entry the
    newest closed bar is the confirmation bar, which traded before the entry existed: using its range
    stopped positions out seconds after entry (13 Dec live replay). Then only the live price counts."""
    if bar_close is None:
        return high, low
    try:
        opened = datetime.fromisoformat(str(p.get("opened_at")))
    except (TypeError, ValueError):
        return high, low
    if bar_close <= opened:
        return spot, spot
    return high, low


class PaperBook:
    def __init__(self, store=None, cfg: PaperConfig | None = None, log=print, now: datetime | None = None):
        self.store = store
        self.cfg = cfg or PaperConfig()
        self.log = log
        self.desk: list[dict] = []
        self.forward: list[dict] = []
        self.pending: list[tuple] = []          # exits applied in memory, not yet persisted
        self.last_refusal: str | None = None
        self.day = DayState()
        if now is not None:
            self.recover(now)

    # ── recovery ─────────────────────────────────────────────────────────
    def recover(self, now: datetime):
        d = now.date().isoformat()
        st = self.store
        if st is None:
            self.day = DayState(date=d)
            return
        try:
            opened = st.open_positions()
            today = st.positions_since(d)
            ids = {p["id"] for p in opened}
            for p in opened:            # a trailed / locked stop survives a restart
                if p.get("trail_spot") is not None:
                    p["stop_spot"] = p["trail_spot"]
            self.desk = opened + [p for p in today if p["id"] not in ids]
            self.forward = st.forwards(since_day=d) + [f for f in st.forwards(status="open") if f["opened_at"][:10] < d]
            row = st.get_day(d)
            self.day = DayState(date=d, trades=row["trades"], realized=row["realized"],
                                consecutive_losses=row["consecutive_losses"],
                                open_positions={p["instrument"]: p["id"] for p in opened},
                                circuit_breaker=bool(row.get("circuit_breaker"))) if row else \
                DayState(date=d, open_positions={p["instrument"]: p["id"] for p in opened})
            if opened:
                self.log(f"paper: restored {len(opened)} open position(s) from the database: "
                         + ", ".join(f"{p['instrument']} {p['symbol']}" for p in opened))
        except Exception as e:
            self.log(f"[WARN] paper recovery failed ({type(e).__name__}: {e}) — starting with an empty book")
            self.day = DayState(date=d)

    def ensure_day(self, now: datetime):
        d = now.date().isoformat()
        if self.day.date != d:
            carry = {k: v for k, v in self.day.open_positions.items()}
            self.day = DayState(date=d, open_positions=carry)

    # ── helpers ──────────────────────────────────────────────────────────
    def _day_dict(self) -> dict:
        return {"date": self.day.date, "trades": self.day.trades, "realized": round(self.day.realized, 2),
                "consecutive_losses": self.day.consecutive_losses, "circuit_breaker": self.day.circuit_breaker}

    def _exit_premium(self, pos: dict, spot: float, chain, now: datetime) -> tuple[float, str, float | None]:
        """(price per unit, source, spread) for SELLING the option now."""
        if chain is not None:
            lg = chain.leg(pos["strike"], pos["kind"])
            if lg is not None and lg.bid:
                spread = (lg.ask - lg.bid) if lg.ask else None
                return max(float(lg.bid) - self.cfg.slippage_per_unit, 0.05), "bid", spread
        if pos.get("iv") and pos.get("expiry"):
            t = pricing.years_to_expiry(pos["expiry"], now)
            mid = max(pricing.reprice(spot, pos["strike"], pos["kind"], t, pos["iv"] / 100), 0.05)
            half = (pos.get("entry_spread") or 0) / 2
            return max(mid - half - self.cfg.slippage_per_unit, 0.05), "model", pos.get("entry_spread")
        return pos["entry_premium"], "entry (no quote)", None

    # ── entries ──────────────────────────────────────────────────────────
    def open_desk(self, sig: dict, now: datetime) -> dict | None:
        """Simulate the entry. Returns the position, or None (with `last_refusal` saying why)."""
        self.last_refusal = None
        c = (sig.get("contract") or {}).get("preferred")
        rk = sig.get("risk") or {}
        if not c or not rk.get("ok") or rk.get("lots", 0) < 1:
            self.last_refusal = "no risk-approved contract"
            return None
        key = sig["key"]
        if any(p.get("setup_key", p.get("key")) == key for p in self.desk):
            self.last_refusal = "this setup already has a paper position"
            return None
        if self.day.circuit_breaker:
            self.last_refusal = "daily circuit breaker is on"
            return None
        inst = ins.get(sig["instrument"])
        lot = int((sig.get("contract") or {}).get("lot") or inst.lot)   # the contract's lot, from the chain
        qty = rk["lots"] * lot
        ask = float(c["ask"])
        fill = round(ask + self.cfg.slippage_per_unit, 2)
        spread = round(float(c["ask"]) - float(c["bid"]), 2) if c.get("bid") else None
        tg = sig.get("targets") or []
        pid = f"P{now:%Y%m%d%H%M%S}-{sig['instrument'][:3]}"
        pos = {"id": pid, "setup_key": key, "key": key, "signal_id": sig["id"], "instrument": sig["instrument"],
               "strategy": sig["strategy"], "direction": sig["direction"],
               "symbol": c.get("symbol") or f"{inst.label} {c['strike']:,.0f} {c['kind']}",
               "contract": f"{inst.label} {c['strike']:,.0f} {c['kind']}", "strike": float(c["strike"]), "kind": c["kind"],
               "expiry": (sig.get("contract") or {}).get("expiry"), "lot_size": lot, "lots": rk["lots"], "qty": qty,
               "open_qty": qty, "status": "open", "entry_premium": fill, "entry_ask": ask, "entry_spread": spread,
               "entry_spot": sig["entry"], "stop_spot": sig["stop_loss"]["price"], "initial_stop": sig["stop_loss"]["price"],
               "target_spot": tg[0]["price"], "target2_spot": tg[1]["price"] if len(tg) > 1 else None,
               "trail_spot": None, "iv": c.get("iv"), "delta": c.get("delta"), "theta": c.get("theta"), "vega": c.get("vega"),
               "gamma": c.get("gamma"), "opened_at": now.isoformat(), "realized": 0.0,
               "data_status": (sig.get("data_quality") or {}).get("status", "LIVE"), "exits": [],
               "risk_per_lot": rk.get("risk_per_lot"), "planned_risk": round((rk.get("risk_per_lot") or 0) * rk["lots"], 2)}
        order = {"id": f"{pid}-E", "idempotency_key": f"entry:{key}", "position_id": pid, "signal_id": sig["id"],
                 "instrument": sig["instrument"], "symbol": pos["symbol"], "side": "BUY", "qty": qty, "purpose": "entry",
                 "reason": sig.get("strategy")}
        exe = {"t": now.isoformat(), "side": "BUY", "qty": qty, "price": fill, "price_source": "ask",
               "spread": spread, "slippage": self.cfg.slippage_per_unit, "charges": None}
        day = self._day_dict()
        day["trades"] += 1
        try:
            ok = self.store.open_position(pos, order, exe, day) if self.store is not None else True
        except PersistenceError as e:
            self.last_refusal = str(e)
            return None
        if not ok:
            self.last_refusal = "duplicate entry prevented by the database (setup or instrument already has a position)"
            return None
        self.desk.append(pos)
        self.day.trades += 1
        self.day.open_positions[sig["instrument"]] = pid
        return pos

    def record_forward(self, setup, data_status: str, now: datetime) -> dict | None:
        if setup.entry is None or not setup.targets or not setup.stop:
            return None
        if any(f["key"] == setup.key for f in self.forward):
            return None
        # the id must be unique per setup: two setups of one strategy can confirm in the same second
        uid = hashlib.sha1(setup.key.encode()).hexdigest()[:8]
        f = {"id": f"F{now:%Y%m%d%H%M%S}-{setup.strategy[:10]}-{setup.instrument[:3]}-{uid}", "key": setup.key,
             "instrument": setup.instrument, "strategy": setup.strategy, "direction": setup.direction,
             "entry": setup.entry, "stop": setup.stop["price"], "target": setup.targets[0]["price"],
             "risk_pts": setup.risk_pts, "rr": setup.rr, "opened_at": now.isoformat(), "status": "open",
             "data_status": data_status}
        self.forward.append(f)
        if self.store is not None:
            self.store.put_forward(f)
        return f

    # ── exits ────────────────────────────────────────────────────────────
    def _fill_exit(self, p: dict, qty: int, reason: str, spot_px: float, chain, now: datetime) -> dict:
        prem, src, spread = self._exit_premium(p, spot_px, chain, now)
        n = len(p.get("exits") or []) + 1
        gross = (prem - p["entry_premium"]) * qty
        cost = charges(p["entry_premium"] * qty, prem * qty)
        net = gross - cost
        x = {"t": now.isoformat(), "qty": qty, "premium": round(prem, 2), "source": src, "reason": reason,
             "spot": round(spot_px, 2), "gross": round(gross, 2), "charges": round(cost, 2), "net": round(net, 2)}
        order = {"id": f"{p['id']}-X{n}", "idempotency_key": f"exit:{p['id']}:{n}", "position_id": p["id"],
                 "signal_id": p.get("signal_id"), "instrument": p["instrument"], "symbol": p["symbol"], "side": "SELL",
                 "qty": qty, "purpose": {"time 15:15": "time"}.get(reason, reason if reason in
                                         ("stop", "target", "partial", "trail", "invalidation", "manual", "risk")
                                         else "invalidation" if reason == "invalidated" else "manual"),
                 "reason": reason}
        exe = {"t": now.isoformat(), "side": "SELL", "qty": qty, "price": round(prem, 2), "price_source": src,
               "spread": spread, "slippage": self.cfg.slippage_per_unit if src == "bid" else None, "charges": round(cost, 2)}
        return {"exit": x, "order": order, "exe": exe}

    def _persist_exit(self, p: dict, fx: dict, partial: bool):
        try:
            if self.store is not None:
                self.store.close_position(p, fx["order"], fx["exe"], self._day_dict(), partial=partial)
            p.pop("persist_error", None)
        except PersistenceError as e:
            p["persist_error"] = str(e)
            self.pending.append((p["id"], fx, partial))
            self.log(f"[WARN] {e}")

    def retry_pending(self):
        if not self.pending or self.store is None:
            return
        left = []
        for pid, fx, partial in self.pending:
            p = next((x for x in self.desk if x["id"] == pid), None)
            if p is None:
                continue
            try:
                self.store.close_position(p, fx["order"], fx["exe"], self._day_dict(), partial=partial)
                p.pop("persist_error", None)
            except PersistenceError:
                left.append((pid, fx, partial))
        self.pending = left

    def _flow_presses(self, p: dict, flow: dict | None, g: int) -> str | None:
        """Why the move may run past T1 (futures volume still pressing in its favour), or None."""
        if not self.cfg.flow_extend or p.get("rolled") or not flow or not flow.get("available"):
            return None
        t2 = p.get("target2_spot")
        if t2 is None or (t2 - p["target_spot"]) * g <= 0:
            return None
        last = flow.get("last") or {}
        r = last.get("ratio")
        opp = "SELLERS" if g > 0 else "BUYERS"
        if r is None or r * g < self.cfg.flow_extend_delta or flow.get("recent_pressure") == opp:
            return None
        return f"{'buyers' if g > 0 else 'sellers'} still pressing at T1 (est. delta {r:+.0%} on the last candle)"

    def manage(self, instrument: str, spot: float, high: float, low: float, now: datetime, chain=None,
               invalidated_keys: set[str] | None = None, bar_close: datetime | None = None,
               flow: dict | None = None, tick_range=None) -> list[dict]:
        """`high` / `low` are the newest closed bar's range (with `spot` folded in); `bar_close` is when that bar
        closed. Positions opened after it see only `spot` (see _range_since_entry). `flow` (ctx.flow) lets a
        single-lot position run to T2 while futures volume still presses in its favour."""
        self.retry_pending()
        events = []
        bar_high, bar_low = high, low
        m = now.hour * 60 + now.minute
        marks = []
        for p in self.desk:
            if p["status"] != "open" or p["instrument"] != instrument:
                continue
            g = _g(p["direction"])
            high, low = _range_since_entry(p, spot, bar_high, bar_low, bar_close)
            if tick_range is not None:     # every tick since the entry (or the last 20 min), not just cycle samples
                try:
                    since = max(datetime.fromisoformat(p["opened_at"]), now - timedelta(minutes=20))
                    tr = tick_range(since)
                except (KeyError, TypeError, ValueError):
                    tr = None
                if tr:
                    high, low = max(high, tr[0]), min(low, tr[1])
            risk = abs(p["entry_spot"] - p.get("initial_stop", p["stop_spot"])) or 1e-9
            # trailing: breakeven once price is far enough in favour
            fav = (high - p["entry_spot"]) if g > 0 else (p["entry_spot"] - low)
            if self.cfg.breakeven_at_r and fav >= self.cfg.breakeven_at_r * risk and \
                    ((g > 0 and p["stop_spot"] < p["entry_spot"]) or (g < 0 and p["stop_spot"] > p["entry_spot"])):
                p["stop_spot"] = p["trail_spot"] = p["entry_spot"]
                p.setdefault("trail_log", []).append({"t": now.isoformat(), "stop": p["entry_spot"], "why": "breakeven"})
            why, px, qty = None, None, p["open_qty"]
            stop, tgt = p["stop_spot"], p["target_spot"]
            if (g > 0 and low <= stop) or (g < 0 and high >= stop):
                why, px = ("trail" if p.get("trail_spot") is not None else "stop"), stop
            elif (g > 0 and high >= tgt) or (g < 0 and low <= tgt):
                presses = self._flow_presses(p, flow, g)
                if self.cfg.partial_at_t1 and p["lots"] >= 2 and not p.get("partial_done") and p.get("target2_spot"):
                    why, px, qty = "partial", tgt, (p["lots"] // 2) * p["lot_size"]
                elif presses:
                    lock = p["entry_spot"] + 0.5 * (tgt - p["entry_spot"])
                    p["stop_spot"] = p["trail_spot"] = round(max(stop, lock) if g > 0 else min(stop, lock), 2)
                    p["target_spot"], p["rolled"] = p["target2_spot"], True
                    p.setdefault("trail_log", []).append(
                        {"t": now.isoformat(), "stop": p["stop_spot"], "target": p["target_spot"],
                         "why": f"{presses}: target → T2 {p['target_spot']:,.0f}, stop locks half the move"})
                else:
                    why, px = "target", tgt
            elif invalidated_keys and p.get("setup_key", p.get("key")) in invalidated_keys:
                why, px = "invalidated", spot
            elif m >= SQUARE_OFF:
                why, px = "time 15:15", spot
            if not why:
                prem, src, _ = self._exit_premium(p, spot, chain, now)
                unreal = (prem - p["entry_premium"]) * p["open_qty"]
                p.update(mark_premium=round(prem, 2), mark_source=src, unrealized=round(unreal, 2), marked_at=now.isoformat())
                marks.append({"id": p["id"], "mark_premium": p["mark_premium"], "unrealized": p["unrealized"],
                              "marked_at": p["marked_at"], "trail_spot": p.get("trail_spot"),
                              "target_spot": p["target_spot"]})
                continue
            fx = self._fill_exit(p, qty, why, px, chain, now)
            p.setdefault("exits", []).append(fx["exit"])
            p["open_qty"] -= qty
            p["realized"] = round((p.get("realized") or 0) + fx["exit"]["net"], 2)
            partial = p["open_qty"] > 0
            if partial:
                p["partial_done"] = True
                p["target_spot"] = p["target2_spot"]
                new_stop = max(p["entry_spot"], tgt - 0.5 * risk) if g > 0 else min(p["entry_spot"], tgt + 0.5 * risk)
                p["stop_spot"] = p["trail_spot"] = round(new_stop, 2)
                p.setdefault("trail_log", []).append({"t": now.isoformat(), "stop": p["stop_spot"], "why": "after T1 partial"})
            else:
                ex = p["exits"]
                tot_q = sum(x["qty"] for x in ex)
                avg = sum(x["premium"] * x["qty"] for x in ex) / tot_q
                p.update(status="closed", closed_at=now.isoformat(), exit_reason=why, exit_spot=round(px, 2),
                         exit_premium=round(avg, 2), exit_price_source=ex[-1]["source"],
                         gross=round(sum(x["gross"] for x in ex), 2), charges=round(sum(x["charges"] for x in ex), 2),
                         net=round(sum(x["net"] for x in ex), 2), unrealized=0.0,
                         pts=round((px - p["entry_spot"]) * g, 2))
                self.day.realized += p["net"]
                self.day.consecutive_losses = self.day.consecutive_losses + 1 if p["net"] <= 0 else 0
                self.day.open_positions.pop(instrument, None)
            self._persist_exit(p, fx, partial)
            events.append({"book": "desk", **p, "fill": fx["exit"], "partial": partial,
                           "pts": round((px - p["entry_spot"]) * g, 2)})
        if marks and self.store is not None:
            self.store.mark_positions(marks)
        for f in self.forward:
            if f["status"] != "open" or f["instrument"] != instrument:
                continue
            g = _g(f["direction"])
            high, low = _range_since_entry(f, spot, bar_high, bar_low, bar_close)
            why = None
            if (g > 0 and low <= f["stop"]) or (g < 0 and high >= f["stop"]):
                why, px = "stop", f["stop"]
            elif (g > 0 and high >= f["target"]) or (g < 0 and low <= f["target"]):
                why, px = "target", f["target"]
            elif invalidated_keys and f["key"] in invalidated_keys:
                why, px = "invalidated", spot
            elif m >= SQUARE_OFF or f["opened_at"][:10] < now.date().isoformat():
                why, px = "time 15:15", spot
            if not why:
                continue
            f.update(status="closed", closed_at=now.isoformat(), exit_reason=why, exit_spot=round(px, 2),
                     pts=round((px - f["entry"]) * g, 2))
            f["r"] = round(f["pts"] / f["risk_pts"], 2) if f.get("risk_pts") else None
            if self.store is not None:
                self.store.put_forward(f)
            events.append({"book": "forward", **f})
        return events

    # ── views ────────────────────────────────────────────────────────────
    def open_positions(self) -> list[dict]:
        return [p for p in self.desk if p["status"] == "open"]

    def today(self, d: str) -> dict:
        return {"desk": [p for p in self.desk if p["opened_at"][:10] == d],
                "forward": [f for f in self.forward if f["opened_at"][:10] == d]}

    def unrealized(self) -> float:
        return round(sum(p.get("unrealized") or 0 for p in self.open_positions()), 2)

    def greeks(self) -> dict:
        """Position Greeks (per unit Greeks × open quantity; delta in index points per ₹, theta ₹/day)."""
        out = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
        for p in self.open_positions():
            for k in out:
                v = p.get(k)
                if v is not None and not (isinstance(v, float) and math.isnan(v)):
                    out[k] += float(v) * p["open_qty"]
        return {k: round(v, 2) for k, v in out.items()}

    def forward_stats(self) -> dict:
        out: dict = {}
        for f in self.forward:
            if f["status"] != "closed" or f.get("r") is None:
                continue
            s = out.setdefault(f["strategy"], {"trades": 0, "wins": 0, "net_r": 0.0})
            s["trades"] += 1
            s["wins"] += 1 if f["r"] > 0 else 0
            s["net_r"] = round(s["net_r"] + f["r"], 2)
        for s in out.values():
            s["win_rate"] = round(s["wins"] / s["trades"], 2) if s["trades"] else None
            s["expectancy_r"] = round(s["net_r"] / s["trades"], 2) if s["trades"] else None
        return out
