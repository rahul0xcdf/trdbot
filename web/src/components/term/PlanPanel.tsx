"use client";
/**
 * The engine's day plan (engine/plan.py) — bias from 4H/1H/30m swing structure, the S/R levels the chart
 * draws, and both scenarios with entry / stop / targets. Same object the PLAN_LEVEL strategy trades and
 * Telegram reports; nothing here is computed in the browser.
 */
import clsx from "clsx";
import { Box, fmt, Pill, Table, timeIst, type Tone, Unavailable } from "./kit";
import type { Any } from "@/lib/term-data";

const BIAS_TONE: Record<string, Tone> = { BULLISH: "up", BEARISH: "down", RANGE: "warn" };
const BIAS_WORD: Record<string, string> = { BULLISH: "BULLISH", BEARISH: "BEARISH", RANGE: "TWO-SIDED" };

export function BiasStrip({ plan }: { plan: Any }) {
  const b = plan?.bias;
  if (!b) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-[12px]">
      <Pill tone={BIAS_TONE[b.label] ?? "neutral"} className="!text-[12px] font-bold">
        {BIAS_WORD[b.label] ?? b.label}
      </Pill>
      {(b.rows ?? []).map((r: Any) => (
        <span key={r.tf} className="flex items-center gap-1" title={r.event ? `last ${r.event}` : undefined}>
          <span className="text-t-dim">{String(r.tf).toUpperCase()}</span>
          <b className={clsx(r.label === "BULLISH" ? "text-t-up" : r.label === "BEARISH" ? "text-t-down" : "text-t-warn")}>
            {r.label === "BULLISH" ? "▲" : r.label === "BEARISH" ? "▼" : "◆"} {String(r.label).toLowerCase()}
          </b>
          {r.event ? <span className="text-t-faint">({r.event})</span> : null}
        </span>
      ))}
      {b.daily ? <span className="text-t-faint">· daily {String(b.daily).toLowerCase()} (context)</span> : null}
    </div>
  );
}

export function PlanPanel({ inst, compact = false }: { inst: Any; compact?: boolean }) {
  const plan = inst?.plan;
  if (!plan || plan.error) {
    return (
      <Box title="Plan">
        <Unavailable what="No plan yet" why={plan?.error ?? "the engine publishes the plan with its next evaluation"} />
      </Box>
    );
  }
  const levels: Any[] = plan.levels ?? [];
  const R = levels.filter((l) => l.role === "R").sort((a, b) => b.price - a.price);
  const S = levels.filter((l) => l.role === "S").sort((a, b) => b.price - a.price);
  const sc: Any[] = plan.scenarios ?? [];
  return (
    <Box title={`Plan · ${inst.instrument}`} right={<span className="text-t-faint">as of {timeIst(plan.t)} IST · 1H ATR {fmt(plan.atr_1h)}</span>}>
      <div className="space-y-2">
        <BiasStrip plan={plan} />
        <p className="text-[13px] font-semibold text-t-ink">{plan.headline}</p>
        {plan.bias?.flip_words ? <p className="text-[11px] text-t-dim">Bias is wrong if: {plan.bias.flip_words}</p> : null}
        <div className={clsx("grid gap-2", compact ? "" : "lg:grid-cols-[minmax(0,0.8fr)_minmax(0,1.6fr)]")}>
          <div>
            <p className="mb-1 text-[10px] tracking-wider text-t-faint uppercase">Levels (4H · 1H · 30m swings)</p>
            <table className="w-full text-[12px]">
              <tbody>
                {R.map((l) => (
                  <tr key={l.name} className="border-b border-t-line">
                    <td className="w-8 py-0.5 font-bold text-t-down">{l.name}</td>
                    <td className="num py-0.5 text-right">{fmt(l.price)}</td>
                    <td className="py-0.5 pl-2 text-[10px] text-t-dim">{l.why}</td>
                  </tr>
                ))}
                <tr className="border-b border-t-line bg-t-line/40">
                  <td className="py-0.5 text-t-warn">now</td>
                  <td className="num py-0.5 text-right text-t-warn">{fmt(inst.price, 1)}</td>
                  <td className="py-0.5 pl-2 text-[10px] text-t-dim">{plan.no_trade ? `no-trade zone ${fmt(plan.no_trade.lo)}–${fmt(plan.no_trade.hi)}` : ""}</td>
                </tr>
                {S.map((l) => (
                  <tr key={l.name} className="border-b border-t-line">
                    <td className="py-0.5 font-bold text-t-up">{l.name}</td>
                    <td className="num py-0.5 text-right">{fmt(l.price)}</td>
                    <td className="py-0.5 pl-2 text-[10px] text-t-dim">{l.why}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="min-w-0">
            <p className="mb-1 text-[10px] tracking-wider text-t-faint uppercase">Scenarios — the engine enters only when a trigger fires and every gate passes</p>
            <Table
              head={["", "Setup", "Trigger", "Entry", "SL", "T1", "T2", "R:R"]}
              rows={sc.map((s) => [
                <Pill key="o" tone={s.side === "LONG" ? "up" : "down"}>
                  {s.option}
                </Pill>,
                <span key="w" className={clsx(!s.ok && "text-t-faint")}>
                  {s.with_bias ? <b className="text-t-warn">★ with trend </b> : <span className="text-t-faint">counter </span>}
                  {s.kind}
                  <span className="block text-[10px] text-t-dim">{s.words}</span>
                  {!s.ok && s.why_not ? <span className="block text-[10px] text-t-warn">{s.why_not}</span> : null}
                  {s.ok && s.auto === false ? <span className="block text-[10px] text-t-faint">watch only — the engine does not trade against the structure</span> : null}
                </span>,
                <span key="c" className="text-[11px] text-t-dim">{s.condition}</span>,
                <span key="e" className="num">{fmt(s.entry)}</span>,
                <span key="s" className="num text-t-down">{fmt(s.stop)}</span>,
                <span key="t1" className="num text-t-up">{fmt(s.t1)}</span>,
                <span key="t2" className="num text-t-up">{fmt(s.t2)}</span>,
                <span key="r" className={clsx("num", s.ok ? "text-t-ink" : "text-t-faint")}>1:{s.rr ?? "—"}</span>,
              ])}
            />
          </div>
        </div>
        <p className="text-[10px] text-t-faint">{plan.note}</p>
      </div>
    </Box>
  );
}
