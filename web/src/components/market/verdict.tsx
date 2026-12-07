"use client";
import { useMemo, useState } from "react";
import { useCandles, useDesk, useNow } from "@/lib/client";
import { obstacles, profileStep, volumeProfile } from "@/lib/profile";
import { latestScheduled } from "@/lib/derive";
import { isoDateIST, parseNseDate } from "@/lib/format";
import { marketClock } from "@/lib/market-hours";
import type { Plan } from "@/lib/types";
import type { Replan, ReplanVersion } from "@/lib/desk-types";
import { dayCharacter, tradeVerdict, type VerdictKind } from "@/lib/verdict";
import { useTerminalState } from "../shell/context";
import { buildEvents } from "./feeds";
import { Chip, Panel, Tag, clsx } from "../ui";

const KIND: Record<VerdictKind, { chip: string; tone: "up" | "down" | "accent" | "neutral"; ring: string }> = {
  setup: { chip: "Setup", tone: "accent", ring: "border-accent-line" },
  "in-trade": { chip: "In trade", tone: "up", ring: "border-line" },
  wait: { chip: "Wait", tone: "neutral", ring: "border-line" },
  "no-trade": { chip: "No trade", tone: "down", ring: "border-line" },
  closed: { chip: "Closed", tone: "neutral", ring: "border-line" },
};

/** What has to be true before you click — the same rules the engine's paper trades follow. */
const CHECKLIST = [
  "A 15-min candle has CLOSED beyond the level — a wick through it doesn't count.",
  "Price came back to that level and a candle closed back on the breakout side (the retest).",
  "Price is on the trade's side of VWAP.",
  "Target 1 is at least 2× the distance to the stop.",
  "Stop order placed at the broker the moment you're filled — 1 lot.",
  "Not after 2:45 PM, not after 2 losses today, not on a day that has flipped direction twice.",
];

export function TradeVerdict({
  indexKey,
  label,
  replan,
  current,
  plan,
  className,
}: {
  indexKey: "NIFTY" | "BANKNIFTY";
  label: string;
  /** today's live re-plan (null when the desk hasn't published one today) */
  replan: Replan | null;
  current: ReplanVersion | null;
  /** the scheduled report's plan for today (its two triggers seed the "wait" state) */
  plan?: Plan | null;
  className?: string;
}) {
  const state = useTerminalState();
  const tick = useNow(30_000);
  const now = useMemo(() => new Date(Math.max(tick, Date.parse(state.server_time) || 0)), [tick, state.server_time]);
  const phase = marketClock(now, latestScheduled(state)?.data.holidays ?? []).phase;
  const intraday = useCandles(indexKey, "1D").data?.candles ?? [];
  const daily = useCandles(indexKey, "6M").data?.candles ?? [];
  const [showList, setShowList] = useState(false);

  // only sides that passed the engine's 1:2 check are setups
  const ok = (sc: Plan["bull"]) => (sc && sc.entry != null && sc.rr_ok !== false ? sc.entry : null);
  const morning = plan
    ? {
        bull: ok(plan.bull),
        bear: ok(plan.bear),
        rejected: (["bull", "bear"] as const)
          .filter((s) => plan[s]?.entry != null && plan[s]?.rr_ok === false)
          .map((s) => `${s === "bull" ? "Bull" : "Bear"} side (T1 only 1:${plan[s]?.rr1 ?? "?"})`),
      }
    : null;
  // HVNs / OI walls between the live setup's entry and its first target
  const comp = useCandles(indexKey, "5D").data?.candles ?? [];
  const { desk } = useDesk();
  const chain = desk?.indices?.[indexKey]?.flow?.chain ?? null;
  const live = replan?.open_trade ?? (current && (current.side === "bull" || current.side === "bear") ? current : null);
  const blocks = useMemo(() => {
    if (!live || live.t1 == null || live.side == null || (live.side !== "bull" && live.side !== "bear")) return [];
    const entry = "entry" in live && typeof live.entry === "number" ? live.entry : live.trigger;
    if (entry == null) return [];
    const last = comp.at(-1)?.close ?? entry;
    return obstacles(live.side, entry, live.t1, volumeProfile(comp, profileStep(indexKey, last)), chain);
  }, [live, comp, chain, indexKey]);
  const v = tradeVerdict({ replan, current, phase, now, morning, obstacles: blocks });
  const ch = useMemo(() => (phase === "open" ? dayCharacter(intraday, daily, now) : null), [phase, intraday, daily, now]);
  const today = isoDateIST(now);
  const events = buildEvents([state.latest.monthly, state.latest.evening, state.latest.premarket]).filter((e) => {
    const d = parseNseDate(e.date);
    return d && isoDateIST(d) === today && (e.impact === "HIGH" || e.kind === "expiry");
  });
  const k = KIND[v.kind];

  return (
    <Panel className={clsx(k.ring, className)}>
      <div className="p-4 sm:p-5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="eyebrow">Trade or wait · {label}</span>
          <Chip tone={k.tone}>{k.chip}</Chip>
          <span className="ml-auto">
            <Tag kind="engine">rules</Tag>
          </span>
        </div>
        <h3
          className={clsx(
            "mt-2 text-lg leading-snug font-semibold sm:text-xl",
            v.kind === "setup" ? "text-accent" : v.kind === "in-trade" ? "text-up" : v.kind === "no-trade" ? "text-down" : "text-ink",
          )}
        >
          {v.title}
        </h3>
        <p className="mt-1.5 text-sm text-ink-2">{v.detail}</p>

        {v.rows.length ? (
          <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
            {v.rows.map((r) => (
              <div key={r.k} className="contents">
                <dt className="text-dim">{r.k}</dt>
                <dd className={clsx("num", r.tone === "up" ? "text-up" : r.tone === "down" ? "text-down" : r.tone === "accent" ? "text-accent" : "text-ink")}>{r.v}</dd>
              </div>
            ))}
          </dl>
        ) : null}

        {ch || events.length ? (
          <div className="mt-3 space-y-1 border-t border-line pt-3 text-xs text-ink-2">
            {ch ? (
              <p>
                <span className="text-dim">First hour </span>
                <span className="num">{Math.round(ch.range)} pts = {ch.ratio.toFixed(2)}× daily ATR</span>
                <span className={clsx("ml-1.5", ch.label === "wide" ? "text-up" : ch.label === "narrow" ? "text-down" : "text-dim")}>({ch.label})</span>
                <span className="block text-dim">{ch.note}</span>
              </p>
            ) : null}
            {events.map((e) => (
              <p key={e.title}>
                <span className="text-accent">⚠ Today: </span>
                {e.title}
                {e.sub ? <span className="text-dim"> · {e.sub}</span> : null}
                {e.kind === "expiry" ? <span className="text-dim"> — premiums decay fast; take T1 instead of holding for T2</span> : <span className="text-dim"> — expect a whipsaw around it</span>}
              </p>
            ))}
          </div>
        ) : null}

        <button onClick={() => setShowList((s) => !s)} className="press mt-3 text-xs text-accent hover:underline">
          {showList ? "Hide" : "Show"} the checklist before any entry
        </button>
        {showList ? (
          <ol className="mt-2 list-decimal space-y-1 pl-5 text-xs text-ink-2">
            {CHECKLIST.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ol>
        ) : null}
        <p className="mt-3 text-2xs leading-relaxed text-dim">
          How much to trust this: on the last 59 sessions the engine&apos;s break-and-retest trades won 54% (NIFTY, +16.5R) and 60% (BANK NIFTY, +22.1R) at 1 lot. A simpler version tested on 2 years of hourly data was
          roughly break-even, so treat it as a small edge — size 1 lot and let the stop do its job. It does not predict direction.
        </p>
      </div>
    </Panel>
  );
}
