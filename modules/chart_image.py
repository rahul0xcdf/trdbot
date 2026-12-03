"""
Chart images for Telegram — the day's map drawn on the price.

  index chart (8:45 report, and the manual "charts" run):
    30-min candles of the last sessions (Yahoo 30m, ~1 month for structure)
    · yesterday's high / low / close
    · 30-min structure lines: "bullish only above" = the latest swing high above
      price, "bearish only below" = the latest swing low below it; the swing
      extremes of the window beyond them are the targets ("magnets")
    · Fibonacci retracement of the last big leg (0.382 / 0.5 / 0.618 shaded)
    · the expected open (GIFT) and BOTH scenarios as entry / stop / target boxes
  stock chart (manual "charts" run): daily candles, 20 / 50 / 200 EMA, 52-week
    high / low, 5-year high, Fibonacci of the last leg, and any extra levels
    passed in (e.g. a tipster's targets) — with a short read as the caption.

These are maps, not signals: entries still need a 15-min close past the
trigger and a retest that holds. Fibonacci levels are reference lines traders
watch — they were not tested as an edge here. Rendering never raises into the
reports: callers wrap it, and a failed chart only costs the image.
"""

from __future__ import annotations

import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from modules import indicators, levels as lv, replan  # noqa: E402

BG, PANEL, GRID = "#0f1218", "#131722", "#232838"
TXT, DIM = "#d1d4dc", "#787b86"
UP, DOWN, GOLD, FIB, BLUE, WHITE = "#26a69a", "#ef5350", "#f0b90b", "#b07cf5", "#4f8cff", "#e8e8e8"
RATIOS = (0.236, 0.382, 0.5, 0.618, 0.786)
FOOTER = "Map, not a signal — enter only after a 15-min close past the trigger + a retest that holds."


# ── Pieces ────────────────────────────────────────────────────────────────────

def _f(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


def last_leg(df: pd.DataFrame) -> dict | None:
    """The window's highest high and lowest low; the leg runs from whichever came first."""
    if df is None or len(df) < 5:
        return None
    ih, il = int(np.argmax(df["High"].to_numpy())), int(np.argmin(df["Low"].to_numpy()))
    hi, lo = float(df["High"].iloc[ih]), float(df["Low"].iloc[il])
    if hi <= lo:
        return None
    up = ih > il  # low first, then high → an up leg (retracements measured down from the high)
    return {"hi": hi, "lo": lo, "up": up, "i0": min(ih, il), "i1": max(ih, il)}


def fib_levels(leg: dict) -> list[tuple[float, float]]:
    """[(ratio, price)] retracements of the leg."""
    rng = leg["hi"] - leg["lo"]
    return [(r, (leg["hi"] - r * rng) if leg["up"] else (leg["lo"] + r * rng)) for r in RATIOS]


def structure_lines(b30: pd.DataFrame, k: int = 2) -> dict:
    """
    traders' 30-min structure map: the latest swing high ABOVE the last close
    ("bullish only above"), the latest swing low BELOW it ("bearish only
    below"), and the window's extremes beyond them as targets.
    """
    if b30 is None or len(b30) < 2 * k + 3:
        return {}
    walk = replan.structure_walk(b30, k)
    last = float(b30["Close"].iloc[-1])
    highs = [s for w in walk for s in w["swings"] if s["kind"] == "H"]
    lows = [s for w in walk for s in w["swings"] if s["kind"] == "L"]
    above = next((s for s in reversed(highs) if s["price"] > last), None)
    below = next((s for s in reversed(lows) if s["price"] < last), None)
    out = {"trend": walk[-1]["trend"] if walk else 0}
    if above:
        out["bull_above"] = above["price"]
        beyond = [s["price"] for s in highs if s["price"] > above["price"] * 1.0005]
        if beyond:
            out["up_target"] = min(beyond)    # the next swing high above — where buyers aim first
    if below:
        out["bear_below"] = below["price"]
        beyond = [s["price"] for s in lows if s["price"] < below["price"] * 0.9995]
        if beyond:
            out["down_target"] = max(beyond)  # the next swing low below — the liquidity under the market
    return out


def _spread(ys: list[float], gap: float) -> list[float]:
    """Nudge label positions apart (keeps order) so labels never print on top of each other."""
    if not ys:
        return []
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    pos = [ys[i] for i in order]
    for i in range(1, len(pos)):
        pos[i] = max(pos[i], pos[i - 1] + gap)
    shift = (sum(pos) - sum(ys[i] for i in order)) / len(pos)  # re-centre the stack
    pos = [p - shift for p in pos]
    for i in range(1, len(pos)):
        pos[i] = max(pos[i], pos[i - 1] + gap)
    out = [0.0] * len(ys)
    for j, i in enumerate(order):
        out[i] = pos[j]
    return out


# ── Renderer ──────────────────────────────────────────────────────────────────

def render(bars: pd.DataFrame, *, title: str, subtitle: str = "", levels: list[dict] | None = None,
           zones: list[dict] | None = None, fib: dict | None = None, lines: dict | None = None,
           day_marks: bool = True, pad: int = 18, footer: str = FOOTER) -> bytes:
    """
    bars: OHLC candles to draw (oldest first). levels: [{price, label, color, ls}] horizontal lines.
    zones: [{side: bull|bear, entry, stop, t1, label, ok}] drawn right of the last candle.
    fib: last_leg() dict (drawn from the leg's start). lines: {name: (series aligned to bars, color)}.
    Returns PNG bytes (1080 × 1300).
    """
    levels, zones = list(levels or []), list(zones or [])
    n = len(bars)
    o, h, l_, c = (bars[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))
    fig = plt.figure(figsize=(10.8, 13.0), dpi=100, facecolor=BG)
    ax = fig.add_axes([0.085, 0.08, 0.69, 0.82], facecolor=PANEL)
    # y-range: the candles, the zones, and levels that are reasonably near
    lo_c, hi_c = float(l_.min()), float(h.max())
    span = hi_c - lo_c or hi_c * 0.01
    ys = [lo_c, hi_c] + [z[k] for z in zones for k in ("entry", "stop", "t1") if z.get(k) is not None]
    near = [lv_ for lv_ in levels if lo_c - 0.6 * span <= lv_["price"] <= hi_c + 0.6 * span]
    ys += [lv_["price"] for lv_ in near]
    y0, y1 = min(ys), max(ys)
    m = (y1 - y0) * 0.05
    y0, y1 = y0 - m, y1 + m
    ax.set_ylim(y0, y1)
    ax.set_xlim(-1, n + pad)
    # candles
    x = np.arange(n)
    col = np.where(c >= o, UP, DOWN)
    ax.vlines(x, l_, h, colors=col, linewidth=1.0, zorder=3)
    body = np.maximum(np.abs(c - o), (y1 - y0) * 0.0015)
    ax.bar(x, body, bottom=np.minimum(o, c), width=0.62, color=col, edgecolor=col, linewidth=0.5, zorder=4)
    for name, (series, color) in (lines or {}).items():
        ax.plot(x, np.asarray(series, float), color=color, linewidth=1.3, alpha=0.9, zorder=2, label=name)
    # day separators (intraday) or month separators (daily) + labels
    if n:
        keys = pd.Index(bars.index.date) if day_marks else pd.Index(bars.index.strftime("%Y-%m"))
        firsts = [i for i in range(n) if i == 0 or keys[i] != keys[i - 1]]
        for i in firsts:
            ax.axvline(i - 0.5, color=GRID, linewidth=1.0, zorder=1)
            ax.text(i + 0.3, y0 + (y1 - y0) * 0.01, f"{bars.index[i]:%a %d}" if day_marks else f"{bars.index[i]:%b}",
                    color=DIM, fontsize=9, va="bottom")
    # Fibonacci of the last leg
    if fib:
        fl = fib_levels(fib)
        p50, p618 = fl[2][1], fl[3][1]
        ax.add_patch(Rectangle((fib["i0"], min(p50, p618)), n - fib["i0"], abs(p50 - p618),
                               facecolor=FIB, alpha=0.08, zorder=1))
        for r, p in fl:
            if y0 < p < y1:
                ax.hlines(p, fib["i0"], n - 0.5, colors=FIB, linewidth=0.9, linestyles=(0, (2, 3)),
                          alpha=0.85 if r in (0.382, 0.5, 0.618) else 0.45, zorder=2)
                ax.text(n - 0.6, p, f"Fib {r * 100:.1f}%  {p:,.0f}", color=FIB, fontsize=8.5, va="bottom",
                        ha="right", zorder=6, bbox={"boxstyle": "round,pad=0.15", "fc": PANEL, "ec": "none", "alpha": 0.8})
    # scenario boxes
    zx0, zx1 = n + 3.0, n + pad - 1.0
    for z in zones:
        if z.get("entry") is None:
            continue
        up = z["side"] == "bull"
        e, s, t = z["entry"], z.get("stop"), z.get("t1")
        if z.get("ok") and s is not None and t is not None:
            ax.add_patch(Rectangle((zx0, min(e, t)), zx1 - zx0, abs(t - e), facecolor=UP if up else DOWN,
                                   alpha=0.22, zorder=2))
            ax.add_patch(Rectangle((zx0, min(e, s)), zx1 - zx0, abs(s - e), facecolor=DOWN if up else UP,
                                   alpha=0.22, zorder=2))
            ax.hlines(e, zx0, zx1, colors=WHITE, linewidth=1.4, zorder=5)
        else:
            ax.hlines(e, zx0, zx1, colors=DIM, linewidth=1.2, linestyles="--", zorder=5)
        txt = z.get("label") or ""
        ty = (max(e, t) if up else min(e, t)) if (z.get("ok") and t is not None) else e
        ax.text((zx0 + zx1) / 2, ty, txt, color=WHITE, fontsize=8.5, ha="center",
                va="bottom" if up else "top", zorder=7,
                bbox={"boxstyle": "round,pad=0.25", "fc": BG, "ec": UP if up else DOWN, "alpha": 0.85})
    # horizontal levels with de-overlapped labels on the right
    vis = [lv_ for lv_ in levels if y0 < lv_["price"] < y1]
    for lv_ in vis:
        ax.axhline(lv_["price"], color=lv_.get("color", DIM), linewidth=lv_.get("lw", 1.0),
                   linestyle=lv_.get("ls", "-"), alpha=lv_.get("alpha", 0.9), zorder=2)
    pos = _spread([lv_["price"] for lv_ in vis], (y1 - y0) * 0.026)
    for lv_, py in zip(vis, pos):
        ax.annotate(f"{lv_['label']}  {lv_['price']:,.0f}", xy=(1.0, lv_["price"]), xycoords=("axes fraction", "data"),
                    xytext=(1.012, py), textcoords=("axes fraction", "data"), color=BG, fontsize=9, va="center",
                    fontweight="bold", annotation_clip=False,
                    bbox={"boxstyle": "round,pad=0.25", "fc": lv_.get("color", DIM), "ec": "none"},
                    arrowprops={"arrowstyle": "-", "color": lv_.get("color", DIM), "lw": 0.8})
    # last price tag
    if n:
        ax.annotate(f"{c[-1]:,.0f}", xy=(n - 1, c[-1]), xytext=(n + 0.2, c[-1]), color=WHITE, fontsize=9, va="center",
                    bbox={"boxstyle": "round,pad=0.2", "fc": UP if c[-1] >= o[-1] else DOWN, "ec": "none"}, zorder=8)
    # cosmetics
    ax.grid(color=GRID, linewidth=0.6, zorder=0)
    ax.tick_params(colors=DIM, labelsize=9, length=0)
    ax.yaxis.tick_left()
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:,.0f}"))
    ax.set_xticks([])
    for sp in ax.spines.values():
        sp.set_visible(False)
    if lines:
        ax.legend(loc="upper left", fontsize=8.5, facecolor=PANEL, edgecolor=GRID, labelcolor=TXT, framealpha=0.9)
    fig.text(0.085, 0.955, title, color=TXT, fontsize=17, fontweight="bold", va="center")
    if subtitle:
        fig.text(0.085, 0.925, subtitle, color=DIM, fontsize=10.5, va="center")
    fig.text(0.085, 0.04, footer, color=DIM, fontsize=9.5, va="center", style="italic")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()


# ── Index chart (8:45 plan / now) ─────────────────────────────────────────────

def _zone(sc: dict | None, side: str) -> dict | None:
    sc = sc or {}
    e = sc.get("entry", sc.get("trigger"))
    if e is None:
        return None
    up = side == "bull"
    ok = bool(sc.get("rr_ok", sc.get("status") in ("waiting", "armed")))
    rr = sc.get("rr1")
    word = "UP above" if up else "DOWN below"
    if ok:
        label = f"{word} {_f(e)}\nstop {_f(sc.get('stop'))} · T1 {_f(sc.get('t1'))}" + (f" (1:{rr:.1f})" if rr else "")
    else:
        label = f"{word} {_f(e)}\nno trade" + (f" (1:{rr:.1f})" if rr else "")
    return {"side": side, "entry": e, "stop": sc.get("stop"), "t1": sc.get("t1"), "ok": ok, "label": label}


def index_levels(prev: dict | None, sl: dict, expected_open: float | None = None, today: dict | None = None) -> list[dict]:
    p = prev or {}
    out = []
    if p.get("high"):
        out.append({"price": p["high"], "label": "Prev high", "color": "#9aa0ad"})
    if p.get("low"):
        out.append({"price": p["low"], "label": "Prev low", "color": "#9aa0ad"})
    if p.get("close"):
        out.append({"price": p["close"], "label": "Prev close", "color": "#c7cbd4", "ls": "--"})
    if sl.get("bull_above"):
        out.append({"price": sl["bull_above"], "label": "Bullish only above", "color": UP, "lw": 1.6})
    if sl.get("bear_below"):
        out.append({"price": sl["bear_below"], "label": "Bearish only below", "color": DOWN, "lw": 1.6})
    if sl.get("up_target"):
        out.append({"price": sl["up_target"], "label": "Target above", "color": UP, "ls": ":"})
    if sl.get("down_target"):
        out.append({"price": sl["down_target"], "label": "Target below", "color": DOWN, "ls": ":"})
    if expected_open:
        out.append({"price": expected_open, "label": "Expected open", "color": GOLD, "ls": "--"})
    for k, lab in (("or_high", "OR high"), ("or_low", "OR low"), ("vwap", "VWAP")):
        if (today or {}).get(k):
            out.append({"price": today[k], "label": lab, "color": BLUE, "ls": "--" if k != "vwap" else "-"})
    return out


def index_chart(label: str, b30: pd.DataFrame, prev: dict | None, scenarios: dict | None, *,
                when: str, expected_open: float | None = None, show_sessions: int = 6,
                today: dict | None = None) -> tuple[bytes, str]:
    """
    One index's map. b30: ~1 month of 30-min bars up to now (structure needs the
    swings); the last `show_sessions` sessions are drawn. scenarios: {"bull": sc, "bear": sc}
    from the planner (or the live re-plan's current plan). Returns (png, caption).
    """
    b30 = lv.clean(b30)
    days = sorted(set(b30.index.date))
    view = b30[b30.index.date >= days[-show_sessions]] if len(days) > show_sessions else b30
    struct_win = b30[b30.index.date >= days[-12]] if len(days) > 12 else b30
    sl = structure_lines(struct_win)
    leg = last_leg(view)
    levels = index_levels(prev, sl, expected_open, today)
    zones = [z for s in ("bull", "bear") if (z := _zone((scenarios or {}).get(s), s))]
    png = render(view, title=f"{label} · 30-min · {when}",
                 subtitle=f"30-min structure lines · Fibonacci of the last leg "
                          f"{_f(leg['lo'] if leg and leg['up'] else leg['hi'] if leg else None)} → "
                          f"{_f(leg['hi'] if leg and leg['up'] else leg['lo'] if leg else None)}",
                 levels=levels, zones=zones, fib=leg)
    cap = [f"<b>{label}</b> · {when}"]
    if sl.get("bull_above") or sl.get("bear_below"):
        cap.append(f"30-min structure: bullish only above {_f(sl.get('bull_above'))}"
                   + (f" (target {_f(sl['up_target'])})" if sl.get("up_target") else "")
                   + f" · bearish only below {_f(sl.get('bear_below'))}"
                   + (f" (target {_f(sl['down_target'])})" if sl.get("down_target") else ""))
    if leg:
        fl = dict(fib_levels(leg))
        cap.append(f"Fib 50–61.8% zone: {_f(fl[0.5])}–{_f(fl[0.618])}")
    up, dn = (scenarios or {}).get("bull") or {}, (scenarios or {}).get("bear") or {}
    sides = []
    for word, s in (("Up", up), ("Down", dn)):
        e = s.get("entry", s.get("trigger"))
        if e is not None:
            ok = s.get("rr_ok", s.get("status") in ("waiting", "armed"))
            sides.append(f"{word} {'above' if word == 'Up' else 'below'} {_f(e)}"
                         + (f" → T1 {_f(s.get('t1'))}" if ok else " (no trade: target too close)"))
    if sides:
        cap.append(" · ".join(sides))
    cap.append("<i>Map, not a signal: 15-min close past the trigger + retest, stop in at entry.</i>")
    return png, "\n".join(cap)[:1000]


# ── Stock chart ───────────────────────────────────────────────────────────────

def stock_read(name: str, d: pd.DataFrame, extra: list[float] | None = None) -> str:
    c = d["Close"]
    px = float(c.iloc[-1])
    e20, e50, e200 = (float(indicators.ema(c, n).iloc[-1]) for n in (20, 50, 200))
    trend = ("uptrend (above 20 / 50 / 200 EMA)" if px > e20 > e50 > e200 else
             "downtrend (below 20 / 50 / 200 EMA)" if px < e20 < e50 < e200 else
             "mixed (EMAs tangled)")
    m1 = (px / float(c.iloc[-22]) - 1) * 100 if len(c) > 22 else None
    hi52, lo52 = float(d["High"].tail(250).max()), float(d["Low"].tail(250).min())
    top = float(d["High"].max())
    parts = [f"<b>{name}</b> {px:,.1f} · {trend}" + (f" · {m1:+.1f}% in a month" if m1 is not None else "")]
    parts.append(f"52-week {lo52:,.0f}–{hi52:,.0f} · {max(1, round(len(d) / 248))}-yr high {top:,.0f}")
    if m1 is not None and m1 > 12:
        parts.append(f"Stretched after a {m1:.0f}% month — a pullback toward the 20 EMA {e20:,.0f} is the lower-risk zone.")
    if extra:
        near = ", ".join(f"{x:,.0f} ({(x / px - 1) * 100:+.0f}%"
                         + (", ≈ the high" if abs(x / top - 1) < 0.01 else "") + ")" for x in extra)
        parts.append(f"Levels you sent: {near}")
    return "\n".join(parts)


def stock_chart(name: str, daily: pd.DataFrame, extra: list[float] | None = None,
                show: int = 130) -> tuple[bytes, str]:
    d = lv.clean(daily)
    view = d.tail(show)
    c = d["Close"]
    lines = {f"{n} EMA": (indicators.ema(c, n).reindex(view.index), col)
             for n, col in ((20, GOLD), (50, BLUE), (200, FIB))}
    levels = [{"price": float(d["High"].tail(250).max()), "label": "52-wk high", "color": UP, "ls": ":"},
              {"price": float(d["Low"].tail(250).min()), "label": "52-wk low", "color": DOWN, "ls": ":"},
              {"price": float(d["High"].max()), "label": f"{max(1, round(len(d) / 248))}-yr high", "color": "#9aa0ad",
               "ls": "--"}]
    levels += [{"price": float(x), "label": "Your level", "color": GOLD, "ls": "--", "lw": 1.4} for x in extra or []]
    leg = last_leg(view)
    png = render(view, title=f"{name} · daily", subtitle="20 / 50 / 200 EMA · Fibonacci of the last leg · key levels",
                 levels=levels, fib=leg, lines=lines, day_marks=False, pad=4,
                 footer="Levels and context, not a signal. Check volume and the daily close before acting.")
    return png, stock_read(name, d, extra)[:1000]


def parse_symbols(spec: str) -> list[tuple[str, list[float]]]:
    """'BEML:2753/3005/3807, OBEROIRLTY:2347, AVANTIFEED' → [("BEML", [2753, 3005, 3807]), …]"""
    out = []
    for part in (spec or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        sym, _, lv_s = part.partition(":")
        nums = []
        for x in lv_s.replace("|", "/").split("/"):
            try:
                nums.append(float(x.strip().replace("₹", "")))
            except ValueError:
                pass
        out.append((sym.strip().upper().removesuffix(".NS"), nums))
    return out[:8]
