"""
The strategy library: the setups Indian retail traders most commonly run on
NIFTY / BANK NIFTY options, each coded to its textbook rules, plus this
desk's own trend-pullback strategy. The paper desk (paper.py) runs every
one of them side by side on the same live data, each with its own paper
account, so their results can be compared honestly.

Every strategy decides only on CLOSED candles. Buy strategies return signals
{side, setup, entry_spot, stop_spot, target_spot|None, why}; the desk then
applies the SAME money management to all of them (one lot, risk-per-trade
cap, capital check, daily loss limit, max trades) so the comparison is
about the signals, not the sizing.

  id               style  rules (5-min candles unless stated)
  trend_pullback   buy    4H trend + VWAP pullback / ORB retest / 4H zone, order-flow filter (paper.py)
  orb15            buy    close beyond the 9:15–9:30 range → SL breakout-candle extreme, target 2R
  vwap_supertrend  buy    Supertrend(10,3) flips in the direction of VWAP → trail SL on the Supertrend
  ema_cross        buy    EMA 9 crosses EMA 21 → SL last 5-bar swing, exit on the opposite cross / 2R
  cpr              buy    narrow-CPR day, 15-min close beyond TC / BC → SL other side, target R1 / S1
  rsi_6040         buy    15-min RSI(14) crosses 60 / 40 → SL signal-candle extreme, exit if RSI back past 50 / 2R
  pdhl             buy    15-min close beyond the previous day's high / low → SL breakout-candle extreme, 2R
  bb_squeeze       buy    Bollinger(20,2) squeeze then a close outside the band → trail SL on the middle band
  straddle920      sell   sell ATM CE + PE at 9:20, 25% SL per leg, exit 15:15 (needs ~₹1.5–2 lakh margin)
  replan           buy    live re-plan on 15-min structure (BOS / CHoCH) → buy the retest of the broken level,
                          exit when the structure turns (modules/replan.py — the plan the website chart draws)
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from modules import indicators, levels as lv


def _r(x, nd=2):
    return lv._r(x, nd)


# ── Indicators the retail strategies need (added to the intraday context) ────

def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> tuple[pd.Series, pd.Series]:
    """(direction +1/−1, line) — the standard Supertrend."""
    h, l, c = (df[x].to_numpy(float) for x in ("High", "Low", "Close"))
    atr = indicators.atr(df, n).to_numpy(float)
    hl2 = (h + l) / 2
    ub, lb = hl2 + mult * atr, hl2 - mult * atr
    fu, fl = ub.copy(), lb.copy()
    d = np.ones(len(df))
    for i in range(1, len(df)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == -1 and c[i] > fu[i - 1]:
            d[i] = 1
        elif d[i - 1] == 1 and c[i] < fl[i - 1]:
            d[i] = -1
        else:
            d[i] = d[i - 1]
    line = np.where(d == 1, fl, fu)
    return pd.Series(d, index=df.index), pd.Series(line, index=df.index)


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0).astype(float)


def bars15(hist: pd.DataFrame, now) -> pd.DataFrame:
    """CLOSED 15-min candles across the sessions in `hist` (each anchored at 09:15)."""
    out = []
    for _, day in lv.sessions(hist).items():
        out.append(lv.resample(day, 15))
    if not out:
        return hist.iloc[0:0]
    b = pd.concat(out)
    return b[b.index + pd.Timedelta(minutes=15) <= now]


def enrich(ctx: dict, hist: pd.DataFrame, now) -> dict:
    """Add the retail strategies' indicators to paper.intraday_ctx()'s context."""
    day = ctx["day"]
    d, line = supertrend(hist)
    ctx["st_dir"], ctx["st_line"] = d.reindex(day.index), line.reindex(day.index)
    ctx["ema9"] = indicators.ema(hist["Close"], 9).reindex(day.index)
    ctx["ema21"] = indicators.ema(hist["Close"], 21).reindex(day.index)
    mid = hist["Close"].rolling(20).mean()
    sd = hist["Close"].rolling(20).std()
    ctx["bb_mid"], ctx["bb_up"], ctx["bb_lo"] = (mid.reindex(day.index), (mid + 2 * sd).reindex(day.index),
                                                 (mid - 2 * sd).reindex(day.index))
    ctx["bb_w"] = ((4 * sd) / mid).reindex(day.index)
    ctx["bb_w_hist"] = ((4 * sd) / mid)
    b15 = bars15(hist, now)
    ctx["b15all"] = b15
    ctx["rsi15"] = _rsi(b15["Close"]) if len(b15) > 15 else pd.Series(dtype=float)
    ctx["or15"] = lv.opening_range(day, 15)
    p = ctx.get("prev")
    if p:
        P = (p["high"] + p["low"] + p["close"]) / 3
        bc = (p["high"] + p["low"]) / 2
        tc = 2 * P - bc
        tc, bc = max(tc, bc), min(tc, bc)
        ctx["cpr"] = {"p": _r(P), "tc": _r(tc), "bc": _r(bc), "width_pct": _r((tc - bc) / P * 100, 3),
                      "r1": _r(2 * P - p["low"]), "s1": _r(2 * P - p["high"])}
    else:
        ctx["cpr"] = None
    return ctx


# ── Base ──────────────────────────────────────────────────────────────────────

class Strategy:
    id = "base"
    name = "Base"
    style = "buy"            # buy (long options) | sell (short premium)
    summary = ""
    rules: list[str] = []
    best_in = ""             # market conditions it is designed for
    uses_desk_filters = False
    trail_be = False         # +1R → breakeven, +1.5R → lock 0.5R (the desk's own rule)
    target_rr = 2.0
    from_time = (9, 30)      # earliest candle CLOSE that may signal

    def meta(self) -> dict:
        return {"id": self.id, "name": self.name, "style": self.style, "summary": self.summary,
                "rules": self.rules, "best_in": self.best_in, "target_rr": self.target_rr}

    def signals(self, key: str, ctx: dict, m: dict, now, mem: dict) -> list[dict]:
        return []

    def manage(self, tr: dict, ctx: dict | None, now) -> dict | None:
        """Strategy-specific exit / trailing on each new closed candle: {"stop": x} or {"exit": reason}."""
        return None

    # helpers
    @staticmethod
    def _closed_at(ctx) -> tuple[int, pd.Timestamp]:
        t = ctx["day"].index[-1]
        return t.hour * 60 + t.minute + 5, t

    def _early(self, ctx) -> bool:
        mins, _ = self._closed_at(ctx)
        return mins < self.from_time[0] * 60 + self.from_time[1]

    @staticmethod
    def sig(side, setup, ctx, stop, why, target=None, extra=None) -> dict:
        day = ctx["day"]
        s = {"side": side, "setup": setup, "bar_t": day.index[-1], "entry_spot": _r(float(day["Close"].iloc[-1])),
             "stop_spot": _r(stop), "target_spot": _r(target) if target else None, "why": why}
        s.update(extra or {})
        return s


def _buf(ctx) -> float:
    return max(0.1 * ctx["atr"], ctx["close"] * 0.0002)


# ── 1. The desk's own strategy (paper.find_signals) ──────────────────────────

class TrendPullback(Strategy):
    id = "trend_pullback"
    name = "Desk: 4H trend pullback"
    summary = ("Top-down: trade only in the 4H trend's direction, enter on a VWAP pullback, an opening-range retest "
               "or a 4H zone rejection, and only when order flow agrees and there is room to the next level.")
    rules = ["Direction from the 4H trend (calls in an uptrend, puts in a downtrend)",
             "Entry: VWAP/20-EMA pullback, ORB retest, or a 4H supply/demand zone rejection",
             "Skip if order flow leans the other way, VWAP was crossed > 4 times, or < 1.5R room",
             "Target = next level ≥ 1.5R (capped 3R); +1R → breakeven stop, +1.5R → lock +0.5R"]
    best_in = "trending markets with orderly pullbacks"
    uses_desk_filters = True
    trail_be = True

    def signals(self, key, ctx, m, now, mem):
        from modules import paper
        return paper.find_signals(ctx, m.get("s4"), m.get("s1"), now, {})

    def manage(self, tr, ctx, now):
        if ctx and tr.get("thesis") == "vwap" and ctx["last_t"] >= pd.Timestamp(tr["entry"]["signal_t"]):
            up = tr["side"] == "bull"
            v = float(ctx["vwap"].iloc[-1])
            if (ctx["close"] - v) * (1 if up else -1) < 0:
                return {"exit": f"5-min close back {'below' if up else 'above'} VWAP {v:,.0f} — the reason for the trade is gone"}
        return None


# ── 2. Opening range breakout (15 min) ───────────────────────────────────────

class ORB15(Strategy):
    id = "orb15"
    name = "ORB 15-min breakout"
    summary = "Mark the high / low of the first 15 minutes; buy calls on a 5-min close above it, puts below it."
    rules = ["Opening range = 9:15–9:30 high and low", "Entry: first 5-min close beyond the range (once per side per day)",
             "Stop: the breakout candle's opposite extreme", "Target: 2R · exit by 15:15"]
    best_in = "gap-and-go and trending days"

    def signals(self, key, ctx, m, now, mem):
        orr = ctx["or15"]
        if self._early(ctx) or not orr.get("complete") or not orr["high"]:
            return []
        day = ctx["day"]
        b = day.iloc[-1]
        prev_c = float(day["Close"].iloc[-2]) if len(day) > 1 else float(b["Open"])
        out = []
        if b["Close"] > orr["high"] and prev_c <= orr["high"] and not mem.get("up"):
            mem["up"] = True
            out.append(self.sig("bull", "ORB breakout", ctx, float(b["Low"]) - _buf(ctx),
                                [f"5-min close {b['Close']:,.0f} above the 15-min opening-range high {orr['high']:,.0f}"]))
        if b["Close"] < orr["low"] and prev_c >= orr["low"] and not mem.get("down"):
            mem["down"] = True
            out.append(self.sig("bear", "ORB breakdown", ctx, float(b["High"]) + _buf(ctx),
                                [f"5-min close {b['Close']:,.0f} below the 15-min opening-range low {orr['low']:,.0f}"]))
        return out


# ── 3. VWAP + Supertrend ─────────────────────────────────────────────────────

class VwapSupertrend(Strategy):
    id = "vwap_supertrend"
    name = "VWAP + Supertrend"
    summary = "Supertrend (10, 3) flips green while price is above VWAP → calls; flips red below VWAP → puts. Ride it until it flips back."
    rules = ["Supertrend(10,3) on 5-min candles", "Entry: Supertrend flips in the direction of the VWAP side",
             "Stop: the Supertrend line, trailed every candle", "No fixed target (4R cap) · exit by 15:15"]
    best_in = "smooth trending sessions"
    target_rr = 4.0

    def signals(self, key, ctx, m, now, mem):
        if self._early(ctx) or len(ctx["day"]) < 3:
            return []
        d, ln = ctx["st_dir"], ctx["st_line"]
        if pd.isna(d.iloc[-1]) or pd.isna(d.iloc[-2]) or d.iloc[-1] == d.iloc[-2]:
            return []
        c, v = ctx["close"], float(ctx["vwap"].iloc[-1])
        if d.iloc[-1] == 1 and c > v:
            return [self.sig("bull", "Supertrend flip up", ctx, float(ln.iloc[-1]),
                             [f"Supertrend turned up (line {ln.iloc[-1]:,.0f})", f"price above VWAP {v:,.0f}"])]
        if d.iloc[-1] == -1 and c < v:
            return [self.sig("bear", "Supertrend flip down", ctx, float(ln.iloc[-1]),
                             [f"Supertrend turned down (line {ln.iloc[-1]:,.0f})", f"price below VWAP {v:,.0f}"])]
        return []

    def manage(self, tr, ctx, now):
        if not ctx or pd.isna(ctx["st_line"].iloc[-1]):
            return None
        up = tr["side"] == "bull"
        if (ctx["st_dir"].iloc[-1] == 1) != up:
            return {"exit": "Supertrend flipped against the trade"}
        ln = float(ctx["st_line"].iloc[-1])
        if (up and ln > tr["stop"]["spot"]) or (not up and ln < tr["stop"]["spot"]):
            return {"stop": ln}
        return None


# ── 4. EMA 9 / 21 crossover ──────────────────────────────────────────────────

class EmaCross(Strategy):
    id = "ema_cross"
    name = "EMA 9/21 crossover"
    summary = "The classic moving-average cross on 5-min candles: 9 EMA crosses above 21 → calls, below → puts."
    rules = ["EMA 9 and EMA 21 on 5-min closes", "Entry: the candle on which EMA 9 crosses EMA 21",
             "Stop: the lowest low (highest high) of the last 5 candles", "Exit: opposite cross, or 2R target · by 15:15"]
    best_in = "trending days; whipsaws in ranges"

    def signals(self, key, ctx, m, now, mem):
        if self._early(ctx) or len(ctx["day"]) < 6:
            return []
        f, s = ctx["ema9"], ctx["ema21"]
        if any(pd.isna(x) for x in (f.iloc[-1], f.iloc[-2], s.iloc[-1], s.iloc[-2])):
            return []
        day = ctx["day"].iloc[-5:]
        if f.iloc[-2] <= s.iloc[-2] and f.iloc[-1] > s.iloc[-1]:
            return [self.sig("bull", "EMA 9 crossed above 21", ctx, float(day["Low"].min()) - _buf(ctx),
                             [f"EMA9 {f.iloc[-1]:,.0f} crossed above EMA21 {s.iloc[-1]:,.0f}"])]
        if f.iloc[-2] >= s.iloc[-2] and f.iloc[-1] < s.iloc[-1]:
            return [self.sig("bear", "EMA 9 crossed below 21", ctx, float(day["High"].max()) + _buf(ctx),
                             [f"EMA9 {f.iloc[-1]:,.0f} crossed below EMA21 {s.iloc[-1]:,.0f}"])]
        return []

    def manage(self, tr, ctx, now):
        if not ctx:
            return None
        f, s = ctx["ema9"].iloc[-1], ctx["ema21"].iloc[-1]
        if (tr["side"] == "bull" and f < s) or (tr["side"] == "bear" and f > s):
            return {"exit": "EMA 9/21 crossed back against the trade"}
        return None


# ── 5. CPR breakout ──────────────────────────────────────────────────────────

class CprBreakout(Strategy):
    id = "cpr"
    name = "CPR breakout (narrow days)"
    summary = ("Central Pivot Range from yesterday's high/low/close. A NARROW CPR often precedes a trending day: "
               "trade the 15-min close beyond the top (TC) or bottom (BC).")
    rules = ["CPR: P = (H+L+C)/3, BC = (H+L)/2, TC = 2P − BC (from the previous session)",
             "Only on narrow-CPR days (width ≤ 0.35% of price)",
             "Entry: first 15-min close above TC (calls) or below BC (puts)",
             "Stop: the other side of the CPR · Target: R1 / S1 if ≥ 1.5R, else 2R"]
    best_in = "narrow-CPR trending days"
    NARROW = 0.35

    def signals(self, key, ctx, m, now, mem):
        cpr = ctx.get("cpr")
        if self._early(ctx) or not cpr or cpr["width_pct"] > self.NARROW:
            return []
        b15 = ctx["b15"]
        if not len(b15) or b15.index[-1] + pd.Timedelta(minutes=15) != ctx["last_t"] + pd.Timedelta(minutes=5):
            return []  # act only when a 15-min candle has just closed
        c = float(b15["Close"].iloc[-1])
        out = []
        if c > cpr["tc"] and not mem.get("up"):
            mem["up"] = True
            stop = min(cpr["bc"], float(b15["Low"].iloc[-1])) - _buf(ctx)
            tgt = cpr["r1"] if cpr["r1"] - c >= 1.5 * (c - stop) else None
            out.append(self.sig("bull", "CPR breakout", ctx, stop,
                                [f"narrow CPR ({cpr['width_pct']:.2f}%) → trending-day setup",
                                 f"15-min close {c:,.0f} above TC {cpr['tc']:,.0f}"], target=tgt))
        if c < cpr["bc"] and not mem.get("down"):
            mem["down"] = True
            stop = max(cpr["tc"], float(b15["High"].iloc[-1])) + _buf(ctx)
            tgt = cpr["s1"] if c - cpr["s1"] >= 1.5 * (stop - c) else None
            out.append(self.sig("bear", "CPR breakdown", ctx, stop,
                                [f"narrow CPR ({cpr['width_pct']:.2f}%) → trending-day setup",
                                 f"15-min close {c:,.0f} below BC {cpr['bc']:,.0f}"], target=tgt))
        return out


# ── 6. RSI 60 / 40 momentum ──────────────────────────────────────────────────

class Rsi6040(Strategy):
    id = "rsi_6040"
    name = "RSI 60/40 momentum"
    summary = "Momentum rule popular in India: 15-min RSI(14) crossing above 60 = buyers in control (calls); below 40 = sellers (puts)."
    rules = ["RSI(14) on 15-min candles", "Entry: RSI crosses above 60 (calls) / below 40 (puts)",
             "Stop: the signal candle's opposite extreme", "Exit: RSI back through 50, or 2R target · by 15:15"]
    best_in = "momentum bursts and trend days"

    def signals(self, key, ctx, m, now, mem):
        r = ctx["rsi15"]
        b15 = ctx["b15all"]
        if self._early(ctx) or len(r) < 3 or b15.index[-1] + pd.Timedelta(minutes=15) != ctx["last_t"] + pd.Timedelta(minutes=5):
            return []
        if b15.index[-1].date() != ctx["last_t"].date():
            return []
        a, b = r.iloc[-2], r.iloc[-1]
        bar = b15.iloc[-1]
        if a <= 60 < b:
            return [self.sig("bull", "RSI crossed 60", ctx, float(bar["Low"]) - _buf(ctx), [f"15-min RSI {a:.0f} → {b:.0f} (above 60)"])]
        if a >= 40 > b:
            return [self.sig("bear", "RSI crossed 40", ctx, float(bar["High"]) + _buf(ctx), [f"15-min RSI {a:.0f} → {b:.0f} (below 40)"])]
        return []

    def manage(self, tr, ctx, now):
        if not ctx or not len(ctx["rsi15"]):
            return None
        r = ctx["rsi15"].iloc[-1]
        if (tr["side"] == "bull" and r < 50) or (tr["side"] == "bear" and r > 50):
            return {"exit": f"15-min RSI back through 50 ({r:.0f}) — momentum faded"}
        return None


# ── 7. Previous-day high / low breakout ──────────────────────────────────────

class PdhPdl(Strategy):
    id = "pdhl"
    name = "Previous-day high/low breakout"
    summary = "Yesterday's high and low are the levels everyone watches: buy calls on a 15-min close above PDH, puts below PDL."
    rules = ["Levels: the previous session's high (PDH) and low (PDL)",
             "Entry: first 15-min close beyond PDH / PDL (once per side per day)",
             "Stop: the breakout candle's opposite extreme", "Target: 2R · exit by 15:15"]
    best_in = "breakout / trend days"

    def signals(self, key, ctx, m, now, mem):
        p = ctx.get("prev")
        b15 = ctx["b15"]
        if self._early(ctx) or not p or not len(b15):
            return []
        if b15.index[-1] + pd.Timedelta(minutes=15) != ctx["last_t"] + pd.Timedelta(minutes=5):
            return []
        bar = b15.iloc[-1]
        c = float(bar["Close"])
        out = []
        if c > p["high"] and not mem.get("up"):
            mem["up"] = True
            out.append(self.sig("bull", "PDH breakout", ctx, float(bar["Low"]) - _buf(ctx),
                                [f"15-min close {c:,.0f} above yesterday's high {p['high']:,.0f}"]))
        if c < p["low"] and not mem.get("down"):
            mem["down"] = True
            out.append(self.sig("bear", "PDL breakdown", ctx, float(bar["High"]) + _buf(ctx),
                                [f"15-min close {c:,.0f} below yesterday's low {p['low']:,.0f}"]))
        return out


# ── 8. Bollinger squeeze breakout ────────────────────────────────────────────

class BbSqueeze(Strategy):
    id = "bb_squeeze"
    name = "Bollinger squeeze breakout"
    summary = "When the Bollinger Bands pinch (volatility at a low), the next close outside a band often starts a move."
    rules = ["Bollinger Bands (20, 2) on 5-min candles",
             "Squeeze: band width at its lowest of the last 30 candles within the last 5 candles",
             "Entry: a close outside the upper (calls) / lower (puts) band",
             "Stop: the middle band (20 SMA), trailed · Target: 2R · exit by 15:15"]
    best_in = "quiet mornings that break into a trend"

    def signals(self, key, ctx, m, now, mem):
        if self._early(ctx):
            return []
        w = ctx["bb_w_hist"].dropna()
        if len(w) < 40:
            return []
        recent_min = w.iloc[-6:-1].min()
        squeezed = recent_min <= w.iloc[-36:-1].min() * 1.02
        c = ctx["close"]
        up, lo, mid = ctx["bb_up"].iloc[-1], ctx["bb_lo"].iloc[-1], ctx["bb_mid"].iloc[-1]
        if not squeezed or any(pd.isna(x) for x in (up, lo, mid)) or mem.get("t") == str(ctx["last_t"]):
            return []
        if c > up:
            mem["t"] = str(ctx["last_t"])
            return [self.sig("bull", "Squeeze break up", ctx, float(mid), [f"bands squeezed, then a close {c:,.0f} above the upper band {up:,.0f}"])]
        if c < lo:
            mem["t"] = str(ctx["last_t"])
            return [self.sig("bear", "Squeeze break down", ctx, float(mid), [f"bands squeezed, then a close {c:,.0f} below the lower band {lo:,.0f}"])]
        return []

    def manage(self, tr, ctx, now):
        if not ctx or pd.isna(ctx["bb_mid"].iloc[-1]):
            return None
        mid = float(ctx["bb_mid"].iloc[-1])
        up = tr["side"] == "bull"
        if (up and mid > tr["stop"]["spot"]) or (not up and mid < tr["stop"]["spot"]):
            return {"stop": mid}
        return None


# ── 9. 9:20 short straddle (option selling benchmark) ─────────────────────────

class Straddle920(Strategy):
    id = "straddle920"
    name = "9:20 short straddle"
    style = "sell"
    summary = ("The most popular retail ALGO: sell the at-the-money call and put at 9:20, keep a 25% stop-loss on each "
               "leg, close whatever is left at 15:15. Earns time decay on quiet days; loses on big one-way moves.")
    rules = ["9:20: sell 1 lot ATM CE + 1 lot ATM PE (nearest expiry with ≥ 1 day left)",
             "Each leg has its own stop-loss at +25% of its sale price",
             "No re-entry; exit remaining legs at 15:15",
             "Needs roughly ₹1.5–2 lakh margin per lot — tracked as a BENCHMARK, not affordable at ₹20,000"]
    best_in = "range-bound, low-volatility days"
    from_time = (9, 20)
    SL_PCT = 0.25


# ── 10. Live re-plan on 15-min market structure ──────────────────────────────

class StructureReplan(Strategy):
    id = "replan"
    name = "Live re-plan (15-min structure)"
    summary = ("The plan follows the day's 15-min market structure instead of the 8:45 levels: after a break of "
               "structure (BOS) or change of character (CHoCH), buy the retest of the broken level; get out when the "
               "structure turns. The same plan the website chart draws.")
    rules = ["Swings on 15-min candles (±1 candle); a 15-min CLOSE beyond the last swing = BOS (with the trend) "
             "or CHoCH (against it)",
             "Entry: the first 5-min candle that retests the broken level and closes back beyond it, on the VWAP side",
             "Stop: the planner's buffer beyond the level · T1 = next level ≥ 1.5R (else no trade) → stop to cost · "
             "exit at T2",
             "Exit on a CHoCH against the trade; a BOS with it trails the stop · stand aside after 2 CHoCHs · by 15:15"]
    best_in = "days that trend after the open, or turn once and trend the other way"

    def _engine(self, key, ctx):
        from modules import replan
        return replan.for_ctx(key, ctx)

    def signals(self, key, ctx, m, now, mem):
        r = self._engine(key, ctx)
        if not r:
            return []
        te = ctx["last_t"] + pd.Timedelta(minutes=5)
        trades = r["trades"] + ([r["open_trade"]] if r.get("open_trade") else [])
        t = next((x for x in trades if x["fill_t"] == te), None)
        if not t:
            return []
        up = t["side"] == "bull"
        return [self.sig(t["side"], f"{t['source']} retest", ctx, t["stop"],
                         [f"{t['source']} {'up' if up else 'down'}: 15-min close {'above' if up else 'below'} "
                          f"{t['trigger']:,.0f}",
                          f"retest of {t['trigger']:,.0f} held — 5-min close back {'above' if up else 'below'} it, "
                          f"{'above' if up else 'below'} VWAP",
                          f"T1 {t['t1']:,.0f} (stop to cost there), T2 {(t['t2'] or t['t1']):,.0f}"],
                         target=t["t2"] or t["t1"])]

    def manage(self, tr, ctx, now):
        r = self._engine(tr["key"], ctx)
        if not r:
            return None
        sig_t = pd.Timestamp(tr["entry"]["signal_t"])
        te = ctx["last_t"] + pd.Timedelta(minutes=5)
        t = next((x for x in r["trades"] if x["fill_t"] == sig_t), None)
        if t and t.get("exit_t") == te and str(t.get("why", "")).startswith(("CHoCH", "BOS", "break")):
            return {"exit": f"15-min structure turned against the trade ({t['why']}) — the reason for the trade is gone"}
        live = r.get("open_trade") if (r.get("open_trade") or {}).get("fill_t") == sig_t else None
        if live and live["stop"] is not None:
            return {"stop": live["stop"]}   # cost after T1, or trailed behind a new swing on a BOS
        return None


REGISTRY: dict[str, Strategy] = {s.id: s for s in (TrendPullback(), ORB15(), VwapSupertrend(), EmaCross(), CprBreakout(),
                                                     Rsi6040(), PdhPdl(), BbSqueeze(), Straddle920(), StructureReplan())}
ALL = list(REGISTRY)
