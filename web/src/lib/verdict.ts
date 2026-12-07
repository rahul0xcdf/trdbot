/**
 * "Trade or wait" — one plain answer for NIFTY / BANK NIFTY right now, read off
 * the live desk's re-plan (modules/replan.py) and the session clock. Nothing
 * here forecasts direction: the only setup the engine trades is the 15-min
 * structure break + retest after 9:45, and everything else is "wait".
 *
 * Context added on top (not a gate): how wide the first trading hour was
 * against the daily ATR. Over 2 years of NIFTY / BANK NIFTY hourly data
 * (Dec 2023 – Dec 2026, ~1,170 first-hour range breaks), breaks on days whose
 * first hour was wide (≥ 0.55 × ATR, the top third) did better in both halves
 * of the sample on both indices (≈ +0.1R a trade); narrow first hours (< 0.4 ×
 * ATR) did worse on BANK NIFTY. Trend (20/50 EMA), gap direction and VIX
 * showed no edge in the same test, so they are not used.
 */
import type { Candle } from "./types";
import type { Replan, ReplanVersion } from "./desk-types";
import type { Phase } from "./market-hours";

export type VerdictKind = "closed" | "wait" | "setup" | "in-trade" | "no-trade";

export interface VerdictRow {
  k: string;
  v: string;
  tone?: "up" | "down" | "accent";
}

export interface Verdict {
  kind: VerdictKind;
  title: string;
  detail: string;
  rows: VerdictRow[];
  side?: "bull" | "bear";
}

export interface DayCharacter {
  /** first trading hour (9:15–10:15) high − low, in points */
  range: number;
  atr: number;
  ratio: number;
  label: "wide" | "normal" | "narrow";
  note: string;
}

const ENTRY_FROM = 9 * 60 + 45;
const ENTRY_UNTIL = 14 * 60 + 45;
const f0 = (x: number | null | undefined) => (x == null ? "—" : Math.round(x).toLocaleString("en-IN"));

/** Minutes since midnight, IST. */
export function minsIST(d: Date): number {
  const ist = new Date(d.getTime() + 330 * 60_000);
  return ist.getUTCHours() * 60 + ist.getUTCMinutes();
}

/** Wilder ATR(14) of daily candles — same as modules/indicators.atr. */
export function atr14(daily: Candle[]): number | null {
  if (daily.length < 15) return null;
  let a: number | null = null;
  for (let i = 1; i < daily.length; i++) {
    const c = daily[i];
    const pc = daily[i - 1].close;
    const tr = Math.max(c.high - c.low, Math.abs(c.high - pc), Math.abs(c.low - pc));
    a = a == null ? tr : a + (tr - a) / 14;
  }
  return a;
}

/**
 * Today's first-hour range vs the daily ATR (ATR from sessions BEFORE today).
 * Null until the first hour has closed.
 */
export function dayCharacter(intraday: Candle[], daily: Candle[], now: Date): DayCharacter | null {
  if (!intraday.length || minsIST(now) < 10 * 60 + 15) return null;
  const t0 = intraday[0].time;
  const dayKey = (t: number) => new Date((t + 19800) * 1000).toISOString().slice(0, 10);
  const today = dayKey(intraday.at(-1)!.time);
  if (dayKey(t0) !== today) return null;
  const first = intraday.filter((c) => c.time < t0 + 3600);
  if (first.length < 6) return null;
  const prior = daily.filter((c) => dayKey(c.time) < today);
  const atr = atr14(prior);
  if (!atr) return null;
  const range = Math.max(...first.map((c) => c.high)) - Math.min(...first.map((c) => c.low));
  const ratio = range / atr;
  const label = ratio >= 0.55 ? "wide" : ratio < 0.4 ? "narrow" : "normal";
  const note =
    label === "wide"
      ? "Wide first hour — breaks on days like this followed through a little more often (2-year test)."
      : label === "narrow"
        ? "Narrow first hour — more false breaks on days like this. Insist on the retest close; don't anticipate."
        : "Normal first hour — no adjustment.";
  return { range, atr, ratio, label, note };
}

function setupRows(v: Partial<ReplanVersion>): VerdictRow[] {
  const up = v.side === "bull";
  const risk = v.trigger != null && v.stop != null ? Math.abs(v.trigger - v.stop) : null;
  const rr = risk && v.t1 != null && v.trigger != null ? Math.abs(v.t1 - v.trigger) / risk : null;
  const rows: VerdictRow[] = [
    { k: "Retest entry", v: `${f0(v.trigger)} — a candle must come back to it and close ${up ? "above" : "below"}`, tone: "accent" },
    { k: "Stop", v: `${f0(v.stop)}${risk ? ` (${f0(risk)} pts risk)` : ""}`, tone: "down" },
    { k: "Target 1", v: `${f0(v.t1)}${rr ? ` (1:${rr.toFixed(1)})` : ""}`, tone: "up" },
  ];
  if (v.t2 != null) rows.push({ k: "Target 2", v: f0(v.t2), tone: "up" });
  if (v.flip != null) rows.push({ k: "Cancelled if", v: `a 15-min close ${up ? "below" : "above"} ${f0(v.flip)}` });
  return rows;
}

export function tradeVerdict(args: {
  replan: Replan | null;
  current: ReplanVersion | null;
  phase: Phase;
  now: Date;
  /**
   * the scheduled plan's triggers — only sides that passed the 1:2 check;
   * `rejected` names the sides the engine turned down (e.g. "bull 1:1.6")
   */
  morning?: { bull?: number | null; bear?: number | null; rejected?: string[] } | null;
  /** what stands between the current setup's entry and T1 (HVNs, OI walls) */
  obstacles?: string[];
}): Verdict {
  const { replan: rp, current: cur, phase, now, morning, obstacles = [] } = args;
  const m = minsIST(now);
  const rejected = morning?.rejected ?? [];
  const both: VerdictRow[] = [
    ...(morning?.bull != null ? [{ k: "Bull side starts", v: `15-min close above ${f0(morning.bull)} after 9:45, then a retest` }] : []),
    ...(morning?.bear != null ? [{ k: "Bear side starts", v: `15-min close below ${f0(morning.bear)} after 9:45, then a retest` }] : []),
    ...(rejected.length
      ? [{ k: "Not a setup", v: `${rejected.join(", ")} — first target closer than 2× the risk, so the engine won't trade it`, tone: "down" as const }]
      : []),
  ];
  const way: VerdictRow[] = obstacles.length
    ? [{ k: "In the way", v: `${obstacles.join(", ")} before T1 — expect a stall there; book part early if it stalls`, tone: "accent" }]
    : [];

  if (phase === "closed" || phase === "weekend" || phase === "holiday") {
    return {
      kind: "closed",
      title: "Market closed — no trade now",
      detail:
        "Next session: nothing before 9:45. A setup exists only after a 15-min candle closes beyond the opening range or a 15-min swing, and price then comes back to that level and holds.",
      rows: both,
    };
  }
  if (phase === "pre-open" || m < ENTRY_FROM) {
    return {
      kind: "wait",
      title: "WAIT — no trades before 9:45",
      detail:
        "The first 30 minutes build the opening range. Calling the day's direction before the open has been a coin flip (45–58% over ~1,200 sessions), so the engine waits for a break.",
      rows: both,
    };
  }
  if (!rp) {
    return {
      kind: "wait",
      title: "WAIT — live structure not in yet",
      detail: "The live desk hasn't published today's 15-min structure. Until it does, trade only what you can see on the chart with the checklist below.",
      rows: both,
    };
  }
  if (rp.state === "in trade" && rp.open_trade) {
    const t = rp.open_trade;
    const up = t.side === "bull";
    return {
      kind: "in-trade",
      side: t.side,
      title: `IN TRADE — ${up ? "bull side (CE)" : "bear side (PE)"}, engine paper`,
      detail: `Already in? Keep the stop at ${f0(t.stop)}. Not in? Don't chase — the entry was ${f0(t.entry)}; a fresh setup needs a new break and retest.`,
      rows: [
        { k: "Entry", v: f0(t.entry) },
        { k: "Stop", v: f0(t.stop), tone: "down" },
        { k: "Target 1", v: `${f0(t.t1)}${t.t1_hit ? " · hit" : ""}`, tone: "up" },
        ...(t.t2 != null ? [{ k: "Target 2", v: f0(t.t2), tone: "up" as const }] : []),
        ...(t.pts_now != null ? [{ k: "Open", v: `${t.pts_now >= 0 ? "+" : ""}${f0(t.pts_now)} pts`, tone: t.pts_now >= 0 ? ("up" as const) : ("down" as const) }] : []),
        ...way,
      ],
    };
  }
  if (rp.state === "chop") {
    return {
      kind: "no-trade",
      title: "SIT OUT — choppy day",
      detail: `${rp.flips} changes of direction on 15-min closes today. On days like this the engine takes no new trades — breaks keep failing.`,
      rows: [],
    };
  }
  if (rp.state === "done" || m > ENTRY_UNTIL) {
    const done = rp.trades.length;
    return {
      kind: "no-trade",
      title: "NO NEW TRADE today",
      detail:
        m > ENTRY_UNTIL
          ? "After 2:45 PM there isn't enough session left for a 1:2 trade."
          : `Today's limit is reached (${done} trade${done === 1 ? "" : "s"}${rp.trades.filter((t) => (t.pts ?? 0) < 0).length >= 2 ? ", 2 losses" : ""}).`,
      rows: [],
    };
  }
  if (rp.state === "waiting" && cur && (cur.side === "bull" || cur.side === "bear")) {
    const up = cur.side === "bull";
    if (cur.status === "no room") {
      return {
        kind: "no-trade",
        side: cur.side,
        title: "NO TRADE — not enough room",
        detail: `${up ? "Bullish" : "Bearish"} structure, but the next level is closer than 2× the risk.${cur.note ? ` ${cur.note.charAt(0).toUpperCase()}${cur.note.slice(1)}.` : ""}`,
        rows: [],
      };
    }
    if (cur.status === "too late") {
      return { kind: "no-trade", side: cur.side, title: "NO NEW TRADE — after 2:45 PM", detail: "Too little session left for the targets.", rows: [] };
    }
    return {
      kind: "setup",
      side: cur.side,
      title: `SETUP — ${up ? "bull side (CE)" : "bear side (PE)"}: wait for the retest`,
      detail: `Structure broke ${up ? "up" : "down"}. Enter only if price comes back to ${f0(cur.trigger)} and a candle closes back ${up ? "above" : "below"} it — with price ${up ? "above" : "below"} VWAP. No retest = no trade; if it runs to T1 without one, let it go.`,
      rows: [...setupRows(cur), ...way],
    };
  }
  const r = rp.range;
  return {
    kind: "wait",
    title: "WAIT — no clean break yet",
    detail:
      r?.high != null && r?.low != null
        ? `A setup appears only on a 15-min close above ${f0(r.high)} or below ${f0(r.low)}, then a retest. Inside that range there is nothing to do.`
        : "A setup appears only on a 15-min close beyond the latest swing high or low, then a retest.",
    rows: [],
  };
}
