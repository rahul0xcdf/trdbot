"use client";
/**
 * The engine's day plan (engine/plan.py) in the classic design: bias from 4H/1H/30m structure, the S/R
 * levels the chart draws, and both scenarios. Same object the terminal, Telegram and the PLAN_LEVEL strategy use.
 */
import { Chip, Empty, Panel, PanelHead, Tag, clsx } from "../ui";
import type { Any } from "@/lib/term-data";

const n0 = (x: number | null | undefined) => (x == null ? "—" : Math.round(x).toLocaleString("en-IN"));
const WORD: Record<string, string> = { BULLISH: "Bullish", BEARISH: "Bearish", RANGE: "Two-sided" };
const TONE: Record<string, "up" | "down" | "accent"> = { BULLISH: "up", BEARISH: "down", RANGE: "accent" };

export function BiasRow({ plan }: { plan: Any }) {
  const b = plan?.bias;
  if (!b) return null;
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Chip tone={TONE[b.label] ?? "neutral"} className="px-3 py-1 text-xs">
        {WORD[b.label] ?? b.label}
      </Chip>
      {(b.rows ?? []).map((r: Any) => (
        <Chip key={r.tf} tone={r.label === "BULLISH" ? "up" : r.label === "BEARISH" ? "down" : "neutral"} title={r.event ? `last ${r.event}` : undefined}>
          {String(r.tf).toUpperCase()} {r.label === "BULLISH" ? "▲" : r.label === "BEARISH" ? "▼" : "◆"}
        </Chip>
      ))}
      {b.daily ? <span className="text-2xs text-dim">daily {String(b.daily).toLowerCase()} · context only</span> : null}
    </div>
  );
}

export function PlanCard({ inst }: { inst: Any }) {
  const plan = inst?.plan;
  if (!plan || plan.error || !plan.bias) {
    return (
      <Panel>
        <PanelHead title="Plan" right={<Tag kind="engine" />} />
        <Empty title="No plan yet">{plan?.error ?? "The engine publishes the plan with its next evaluation."}</Empty>
      </Panel>
    );
  }
  const lv: Any[] = plan.levels ?? [];
  const R = lv.filter((l) => l.role === "R").sort((a, b) => b.price - a.price);
  const S = lv.filter((l) => l.role === "S").sort((a, b) => b.price - a.price);
  const sc: Any[] = plan.scenarios ?? [];
  return (
    <Panel>
      <PanelHead
        title={`${inst.instrument} plan`}
        sub={`4H · 1H · 30m structure · as of ${new Date(plan.t).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" })} IST`}
        right={<Tag kind="engine">same as terminal &amp; Telegram</Tag>}
      />
      <div className="space-y-4 px-4 pb-5 sm:px-5">
        <BiasRow plan={plan} />
        <div>
          <p className="text-[17px] leading-snug font-semibold tracking-[-0.01em] text-ink">{plan.headline}</p>
          <p className="mt-1 text-xs text-dim">
            {(plan.bias.rows ?? []).map((r: Any) => `${String(r.tf).toUpperCase()} ${String(r.label).toLowerCase()}${r.event ? ` (last ${r.event})` : ""}`).join(" · ")}
          </p>
          {plan.bias.flip_words ? <p className="mt-1 text-xs text-ink-2">Structure is wrong if: {plan.bias.flip_words}</p> : null}
        </div>
        <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.5fr)]">
          <div className="rounded-2xl border border-line bg-card-2 p-3">
            <p className="eyebrow mb-2">Levels</p>
            <ul className="space-y-1 text-sm">
              {R.map((l) => (
                <li key={l.name} className="flex items-baseline gap-3">
                  <span className="w-7 font-semibold text-down">{l.name}</span>
                  <span className="num w-16 text-right text-ink">{n0(l.price)}</span>
                  <span className="truncate text-2xs text-dim" title={l.why}>{l.why}</span>
                </li>
              ))}
              <li className="flex items-baseline gap-3 rounded-lg bg-accent-muted px-1 py-0.5">
                <span className="w-7 text-accent">now</span>
                <span className="num w-16 text-right text-accent">{n0(inst.price)}</span>
                <span className="text-2xs text-dim">{plan.no_trade ? `no trade ${n0(plan.no_trade.lo)}–${n0(plan.no_trade.hi)}` : ""}</span>
              </li>
              {S.map((l) => (
                <li key={l.name} className="flex items-baseline gap-3">
                  <span className="w-7 font-semibold text-up">{l.name}</span>
                  <span className="num w-16 text-right text-ink">{n0(l.price)}</span>
                  <span className="truncate text-2xs text-dim" title={l.why}>{l.why}</span>
                </li>
              ))}
            </ul>
          </div>
          <div className="space-y-2">
            {sc.map((s, i) => (
              <div key={i} className={clsx("rounded-2xl border p-3", s.auto ? (s.side === "LONG" ? "border-[#9cc29a40] bg-up-muted/40" : "border-[#e58c7a40] bg-down-muted/40") : "border-line bg-card-2 opacity-75")}>
                <div className="flex flex-wrap items-center gap-2">
                  <Chip tone={s.side === "LONG" ? "up" : "down"}>{s.option}</Chip>
                  <span className="text-sm font-medium text-ink">
                    {s.with_bias ? "★ With the trend" : s.auto ? "Range break" : "Counter-trend"} · {s.kind}
                  </span>
                  <span className="ml-auto text-2xs text-dim">{s.auto ? "engine trades it when it fires" : s.ok ? "watch only — the engine skips counter-trend" : "no room yet"}</span>
                </div>
                <p className="mt-1 text-xs text-ink-2">{s.words}</p>
                <dl className="mt-2 grid grid-cols-5 gap-2 text-xs">
                  {[
                    ["Entry", n0(s.entry), "text-ink"],
                    ["Stop", n0(s.stop), "text-down"],
                    ["T1", n0(s.t1), "text-up"],
                    ["T2", n0(s.t2), "text-up"],
                    ["R:R", s.rr != null ? `1:${s.rr}` : "—", s.ok ? "text-ink" : "text-dim"],
                  ].map(([k, v, c]) => (
                    <div key={k}>
                      <dt className="text-2xs text-dim">{k}</dt>
                      <dd className={clsx("num", c)}>{v}</dd>
                    </div>
                  ))}
                </dl>
                {!s.ok && s.why_not ? <p className="mt-1 text-2xs text-accent">{s.why_not}</p> : null}
              </div>
            ))}
          </div>
        </div>
        <p className="text-2xs text-dim">{plan.note}</p>
      </div>
    </Panel>
  );
}
