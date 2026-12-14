"""
Chart annotation engine — PNG images for Telegram, drawn from the SAME instrument state object the
website receives (engine/state.instrument_state). Nothing is recalculated here: every line, zone and
marker is a field of that state, so Telegram and the website can never disagree.

  render(state, mode)            mode: "premarket" (4H map) | "live" (5-min session) | "signal"
  render(state, "signal", sig)   adds the setup: entry zone, entry, stop, T1, T2, the confirming candle

Drawn: candles (+ volume ONLY when the instrument has real traded volume), session VWAP, buyer zones
(green bands), seller zones (red bands), previous day / week high-low, POC / VAH / VAL, opening range,
the nearest buy-side and sell-side liquidity pools, 4H trendlines, BOS / CHoCH markers, liquidity
sweeps, a volume-profile histogram on the right, and a footer with the data status, source and time.
Labels are placed with collision avoidance so the image stays readable on a phone.
"""

from __future__ import annotations

import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

BG, PANEL, GRID, INK, DIM = "#0a0a0a", "#111111", "#222222", "#e8e8e4", "#8b8b88"
UP, DOWN, AMBER, BLUE, VIOLET = "#5fbf86", "#e0675a", "#e0a95b", "#7fa7d9", "#b48ee0"


def _bars(state: dict, tf: str, n: int) -> list[list]:
    return ((state.get("candles") or {}).get(tf) or [])[-n:]


def _place(items: list[tuple[float, str, str]], gap: float) -> list[tuple[float, float, str, str]]:
    """(y, text, colour) → (y_label, y_line, text, colour) with labels at least `gap` apart (pushed upwards)."""
    out: list[tuple[float, float, str, str]] = []
    last = None
    for y, t, c in sorted(items, key=lambda x: x[0]):
        ly = y if last is None or y - last >= gap else last + gap
        out.append((ly, y, t, c))
        last = ly
    return out


def render(state: dict, mode: str = "live", sig: dict | None = None, width: float = 12.8, height: float = 7.2,
           dpi: int = 100) -> bytes:
    tf, n = ("4h", 45) if mode == "premarket" else ("5m", 90)
    bars = _bars(state, tf, n)
    if len(bars) < 5:
        bars, tf = _bars(state, "15m", 80), "15m"
    has_vol = state.get("volume_source") == "real" and any((b[5] or 0) for b in bars)
    fig = plt.figure(figsize=(width, height), dpi=dpi, facecolor=BG)
    if has_vol:
        gs = fig.add_gridspec(2, 2, width_ratios=[5.2, 1], height_ratios=[4, 1], wspace=0.02, hspace=0.04,
                              left=0.05, right=0.93, top=0.90, bottom=0.08)
        ax = fig.add_subplot(gs[0, 0], facecolor=PANEL)
        axv = fig.add_subplot(gs[1, 0], facecolor=PANEL, sharex=ax)
    else:
        gs = fig.add_gridspec(1, 2, width_ratios=[5.2, 1], wspace=0.02, left=0.05, right=0.93, top=0.90, bottom=0.09)
        ax = fig.add_subplot(gs[0, 0], facecolor=PANEL)
        axv = None
    axp = fig.add_subplot(gs[0, 1], facecolor=PANEL, sharey=ax)
    for a in [x for x in (ax, axv, axp) if x is not None]:
        a.tick_params(colors=DIM, labelsize=8)
        for sp in a.spines.values():
            sp.set_color(GRID)
        a.grid(color=GRID, linewidth=0.5, alpha=0.6)
    if not bars:
        ax.text(0.5, 0.5, "no candles available", color=DIM, ha="center", transform=ax.transAxes)
        return _png(fig)
    ts = [datetime.fromtimestamp(b[0]) for b in bars]
    lo_all, hi_all = min(b[3] for b in bars), max(b[2] for b in bars)
    zones = state.get("zones") or {}
    # view: the candles plus the nearest zone on each side and the setup levels (never the whole history)
    ys = [lo_all, hi_all]
    for z in (zones.get("support") or [])[:1] + (zones.get("resistance") or [])[:1]:
        ys += [z["lo"], z["hi"]]
    if sig:
        ys += [p for p in [sig.get("entry"), (sig.get("stop_loss") or {}).get("price")] +
               [t.get("price") for t in (sig.get("targets") or [])[:2]] if p is not None]
    span0 = hi_all - lo_all or 1.0
    y0 = max(min(ys), lo_all - 1.5 * span0)
    y1 = min(max(ys), hi_all + 1.5 * span0)
    span = y1 - y0 or 1.0
    y0, y1 = y0 - span * 0.05, y1 + span * 0.05

    def vis(p):
        return p is not None and y0 <= p <= y1

    for i, (_, o, h, l, c, v) in enumerate(bars):
        col = UP if c >= o else DOWN
        ax.vlines(i, l, h, color=col, linewidth=0.8)
        ax.add_patch(Rectangle((i - 0.33, min(o, c)), 0.66, max(abs(c - o), span * 0.001), facecolor=col, edgecolor=col,
                               linewidth=0.6))
    if axv is not None:
        axv.bar(range(len(bars)), [b[5] or 0 for b in bars], color=[UP if b[4] >= b[1] else DOWN for b in bars],
                width=0.7, alpha=0.7)
        axv.set_ylabel("volume", color=DIM, fontsize=8)
    if tf == "5m" and state.get("vwap"):
        vmap = {v[0]: v[1] for v in state["vwap"]}
        xs = [i for i, b in enumerate(bars) if vmap.get(b[0]) is not None]
        if xs:
            ax.plot(xs, [vmap[bars[i][0]] for i in xs], color=AMBER, linewidth=1.1)
    x_end = len(bars) + 2
    right, left, mid = [], [], []
    for z in (zones.get("support") or [])[:3]:
        if vis(z["mid"]):
            ax.add_patch(Rectangle((0, z["lo"]), x_end, z["hi"] - z["lo"], color=UP, alpha=0.13, linewidth=0))
            right.append((z["hi"], f"buyer zone {z['lo']:,.0f}–{z['hi']:,.0f} · {z['grade']}", UP))
    for z in (zones.get("resistance") or [])[:3]:
        if vis(z["mid"]):
            ax.add_patch(Rectangle((0, z["lo"]), x_end, z["hi"] - z["lo"], color=DOWN, alpha=0.13, linewidth=0))
            right.append((z["lo"], f"seller zone {z['lo']:,.0f}–{z['hi']:,.0f} · {z['grade']}", DOWN))
    lv = state.get("levels") or {}
    for key, name, col, ls in (("pdh", "PDH", INK, ":"), ("pdl", "PDL", INK, ":"), ("pwh", "PWH", BLUE, ":"),
                               ("pwl", "PWL", BLUE, ":"), ("poc", "POC", VIOLET, "-"), ("vah", "VAH", VIOLET, "--"),
                               ("val", "VAL", VIOLET, "--"), ("or_high", "OR high", DIM, "-."), ("or_low", "OR low", DIM, "-.")):
        p = lv.get(key)
        if (key.startswith("or_") and tf == "4h") or not vis(p):
            continue
        ax.axhline(p, color=col, linestyle=ls, linewidth=0.8, alpha=0.8)
        left.append((p, f"{name} {p:,.0f}", col))
    liq = state.get("liquidity") or {}
    for side, col, word in (("buy_side", DOWN, "buy-side liquidity"), ("sell_side", UP, "sell-side liquidity")):
        for p in [p for p in (liq.get(side) or []) if vis(p["price"])][:2]:
            ax.axhline(p["price"], color=col, linestyle=(0, (1, 3)), linewidth=0.8, alpha=0.7)
            mid.append((p["price"], f"{word} · {p['kind'].replace('_', ' ')} {p['price']:,.0f}", col))
    idx = {b[0]: i for i, b in enumerate(bars)}
    if tf == "4h":
        for side, tl in (state.get("trendlines") or {}).items():
            t1, t2 = int(datetime.fromisoformat(tl["p1"]["t"]).timestamp()), int(datetime.fromisoformat(tl["p2"]["t"]).timestamp())
            if t1 in idx and t2 in idx and idx[t2] != idx[t1]:
                slope = (tl["p2"]["price"] - tl["p1"]["price"]) / (idx[t2] - idx[t1])
                xs = [idx[t1], len(bars) + 1]
                ax.plot(xs, [tl["p1"]["price"], tl["p1"]["price"] + slope * (xs[1] - idx[t1])],
                        color=UP if side == "support" else DOWN, linewidth=1.2, linestyle="--" if tl.get("broken") else "-")
    st = (state.get("structure") or {}).get(tf) or {}
    for e in (st.get("events") or [])[-5:]:
        try:
            i = idx.get(int(datetime.fromisoformat(e["t"]).timestamp()))
        except Exception:
            i = None
        if i is None or not vis(e["level"]):
            continue
        col = UP if e["dir"] == "up" else DOWN
        ax.plot([max(i - 8, 0), i], [e["level"], e["level"]], color=col, linewidth=1.0)
        ax.text(i, e["level"], f" {e['kind']}", color=col, fontsize=7, va="bottom" if e["dir"] == "up" else "top")
    if tf in ("5m", "15m"):
        for e in (liq.get("events") or [])[-4:]:
            k = int(datetime.fromisoformat(e["t"]).timestamp()) if e.get("t") else None
            y = e.get("extreme", e["level"])
            if k in idx and vis(y):
                ax.scatter([idx[k]], [y], marker="v" if e["side"] == "buy_side" else "^", color=AMBER, s=34, zorder=5)
    prof = ((state.get("profile") or {}).get("session") if mode != "premarket" else (state.get("profile") or {}).get("composite")) \
        or (state.get("profile") or {}).get("previous") or {}
    if prof and prof.get("bins"):
        step = prof.get("step") or 5
        axp.barh([b[0] + step / 2 for b in prof["bins"]], [b[1] for b in prof["bins"]], height=step * 0.9, color=DIM, alpha=0.55)
        for h in prof.get("hvn") or []:
            axp.axhline(h["price"], color=AMBER, linewidth=0.8)
        if prof.get("poc"):
            axp.axhline(prof["poc"], color=VIOLET, linewidth=1.2)
        axp.set_title(f"profile ({prof.get('volume_source')})", color=DIM, fontsize=7)
    axp.set_xticks([])
    plt.setp(axp.get_yticklabels(), visible=False)
    title_extra = ""
    if sig:
        g = 1 if sig.get("direction") == "BULLISH" else -1
        ez = sig.get("entry_zone") or {}
        if ez.get("lo") is not None and vis(ez["lo"]):
            ax.add_patch(Rectangle((0, ez["lo"]), x_end, max(ez["hi"] - ez["lo"], span * 0.002), facecolor=AMBER,
                                   alpha=0.16, edgecolor=AMBER, linewidth=0.8))
        for name, p, col, ls in (("ENTRY", sig.get("entry"), INK, "-"), ("STOP", (sig.get("stop_loss") or {}).get("price"), DOWN, "-"),
                                 ("T1", (sig.get("targets") or [{}])[0].get("price") if sig.get("targets") else None, UP, "--"),
                                 ("T2", sig["targets"][1]["price"] if len(sig.get("targets") or []) > 1 else None, UP, ":")):
            if p is not None and vis(p):
                ax.axhline(p, color=col, linestyle=ls, linewidth=1.4)
                right.append((p, f"{name} {p:,.0f}", col))
        if sig.get("confirm_t"):
            k = int(datetime.fromisoformat(sig["confirm_t"]).timestamp())
            if k in idx and sig.get("entry") is not None:
                ax.annotate("confirmed", (idx[k], sig["entry"]), xytext=(max(idx[k] - 10, 0), sig["entry"] + g * span * 0.07),
                            color=AMBER, fontsize=8, arrowprops={"arrowstyle": "->", "color": AMBER})
        title_extra = f" — {sig.get('state') or sig.get('status')}"
    gap = span * 0.032
    for ly, y, t, c in _place(right, gap):
        ax.text(x_end - 0.5, ly, t + " ", color=c, fontsize=7.5, ha="right", va="bottom", fontweight="bold" if t[:2] in ("EN", "ST", "T1", "T2") else None)
    for ly, y, t, c in _place(left, gap):
        ax.text(0.5, ly, " " + t, color=c, fontsize=7, va="bottom")
    for ly, y, t, c in _place(mid, gap):
        ax.text(len(bars) * 0.42, ly, t, color=c, fontsize=6.8, va="bottom", alpha=0.95)
    ax.set_xlim(-1, x_end)
    ax.set_ylim(y0, y1)
    step_x = max(len(bars) // 8, 1)
    lab_ax = axv if axv is not None else ax
    lab_ax.set_xticks(range(0, len(bars), step_x))
    lab_ax.set_xticklabels([ts[i].strftime("%d %b %H:%M" if tf in ("4h", "1h") else "%H:%M") for i in range(0, len(bars), step_x)],
                           color=DIM, fontsize=7)
    if axv is not None:
        plt.setp(ax.get_xticklabels(), visible=False)
    inst = state.get("instrument", "")
    head = {"premarket": "PRE-MARKET MAP (4H)", "live": "LIVE (5-MIN)", "signal": "SETUP"}[mode]
    title = f"{inst} — {head}" + (f": {sig['strategy'].replace('_', ' ').title()} · {sig['direction'].lower()}" if sig else "") + title_extra
    fig.text(0.05, 0.955, title, color=INK, fontsize=13, fontweight="bold")
    rg = state.get("regime") or {}
    sub = (f"price {state.get('price'):,.0f} ({(state.get('change_pct') or 0):+.2f}%) · regime "
           f"{str(rg.get('detail') or rg.get('regime') or '—').replace('_', ' ').lower()} · VWAP basis {state.get('vwap_basis', '—')}")
    fig.text(0.05, 0.92, sub, color=DIM, fontsize=9)
    t_lbl = state.get("t", "")[:16].replace("T", " ")
    vol_note = "" if has_vol else " · volume: none for the index (not drawn)"
    fig.text(0.05, 0.02, f"data {state.get('status', '—')} · source {((state.get('frames') or {}).get(tf) or {}).get('source', '—')}"
             f" · as of {t_lbl} IST{vol_note} · paper trading only — check your own chart", color=DIM, fontsize=7.5)
    return _png(fig)


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()
