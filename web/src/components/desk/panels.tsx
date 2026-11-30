"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import type { DeskIndex, DeskPayload, TfRead } from "@/lib/desk-types";
import { num, pct, timeIST } from "@/lib/format";
import type { IndexKey } from "@/lib/types";
import { Chip, Empty, Explain, Fresh, Panel, PanelHead, Segmented, Tag, ToneBar, clsx, toneOf } from "../ui";

export const INDEX_TABS: { value: IndexKey; label: string }[] = [
  { value: "NIFTY", label: "NIFTY 50" },
  { value: "BANKNIFTY", label: "BANK NIFTY" },
];

const f0 = (x: number | null | undefined) => num(x, 0);

/* ── Status line + empty state ───────────────────────────────────────────── */

export function DeskStamp({ desk }: { desk: DeskPayload }) {
  const mode = desk.mode === "live" ? "Live" : desk.mode === "pre" ? "Pre-open read" : "After the close";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Chip tone={desk.mode === "live" ? "up" : "neutral"}>{mode}</Chip>
      <Fresh at={desk.generated_at} label="Desk updated" staleAfterMin={desk.mode === "live" ? 6 : 24 * 60} />
      {desk.run?.errors?.length ? (
        <span className="text-2xs text-dim" title={desk.run.errors.join("\n")}>
          {desk.run.errors.length} data warning{desk.run.errors.length > 1 ? "s" : ""}
        </span>
      ) : null}
      {desk.run?.url ? (
        <a href={desk.run.url} target="_blank" rel="noreferrer" className="text-2xs text-dim underline decoration-line-strong hover:text-ink-2">
          run log
        </a>
      ) : null}
    </div>
  );
}

export function NoDesk({ loaded, error }: { loaded: boolean; error: string | null }) {
  return (
    <Panel>
      <PanelHead title={loaded ? "The live desk hasn't published yet" : "Loading the desk…"} />
      {loaded ? (
        <Empty title="Nothing to show until live.py runs once.">
          It starts by itself on trading days (the 8:45 AM report starts the &quot;Live Desk&quot; workflow) and runs until 3:35 PM. To fill this page now, open GitHub →
          Actions → <b>Live Desk</b> → Run workflow (leg = once).
          {error ? <span className="mt-1 block text-down">Storage: {error}</span> : null}
        </Empty>
      ) : null}
    </Panel>
  );
}

export function IndexSwitch({ value, onChange }: { value: IndexKey; onChange: (k: IndexKey) => void }) {
  return <Segmented value={value} onChange={onChange} options={INDEX_TABS} />;
}

/* ── Header: price + bias ────────────────────────────────────────────────── */

export function BiasHeader({ ix }: { ix: DeskIndex }) {
  const n = ix.note;
  const t = toneOf(n?.score, 0.12);
  return (
    <div className="panel p-4 sm:p-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="text-xs text-dim">{ix.label}</div>
          <div className="num text-[36px] leading-none font-semibold tracking-[-0.03em] sm:text-[44px]">{num(ix.price)}</div>
          <div className={clsx("num mt-1 text-sm", (ix.change ?? 0) >= 0 ? "text-up" : "text-down")}>
            {ix.change != null ? `${ix.change >= 0 ? "+" : ""}${num(ix.change)} (${pct(ix.change_pct)})` : "—"}
            <span className="ml-2 text-dim">
              H {f0(ix.high)} · L {f0(ix.low)}
            </span>
          </div>
        </div>
        {n?.ok ? (
          <div className="flex flex-col items-start gap-1.5 sm:items-end">
            <Chip tone={t === "neutral" ? "neutral" : t} className="px-3 py-1 text-xs">
              {n.bias}
            </Chip>
            <span className="text-2xs text-dim">
              {n.agree_up} of {n.factors.length} factors bullish · {n.agree_down} bearish
            </span>
          </div>
        ) : null}
      </div>
      {n?.ok ? <p className="mt-3 max-w-3xl text-sm leading-relaxed text-ink-2">{n.summary}</p> : null}
    </div>
  );
}

/* ── Trend by timeframe ──────────────────────────────────────────────────── */

export function TrendTable({ ix }: { ix: DeskIndex }) {
  const rows: [string, TfRead | null | undefined, string][] = [
    ["Daily", ix.structure["1D"], "the big picture (weeks)"],
    ["4 hour", ix.structure["4H"], "the swing trend (days)"],
    ["1 hour", ix.structure["1H"], "the timing (hours)"],
  ];
  return (
    <Panel>
      <PanelHead title="Trend on each timeframe" right={<Tag kind="engine">structure.py</Tag>} />
      <div className="divide-y divide-line border-y border-line">
        {rows.map(([name, r, sub]) => {
          const tr = r?.trend;
          const t = tr ? (tr.direction === "up" ? "up" : tr.direction === "down" ? "down" : "neutral") : "neutral";
          return (
            <div key={name} className="grid grid-cols-[88px_minmax(0,1fr)] gap-3 px-4 py-3 sm:px-5">
              <div>
                <div className="text-sm font-medium">{name}</div>
                <div className="text-2xs text-dim">{sub}</div>
              </div>
              {tr ? (
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <Chip tone={t}>{tr.label}</Chip>
                    <span className="text-xs text-dim">{tr.strength}</span>
                    {tr.last_break ? (
                      <span className="text-2xs text-dim">
                        last {tr.last_break.kind} {tr.last_break.dir} @ {f0(tr.last_break.level)}
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-1 text-xs text-ink-2">{tr.phase}</div>
                  <div className="mt-0.5 text-2xs text-dim">
                    Swings {tr.swing_words} · {tr.ema_words}
                    {tr.adx != null ? ` · ADX ${tr.adx}` : ""}
                  </div>
                </div>
              ) : (
                <span className="text-xs text-dim">not available</span>
              )}
            </div>
          );
        })}
      </div>
      <Explain>
        <p>
          <b>Trend</b> is read from swing points: an uptrend makes <b>higher highs (HH)</b> and <b>higher lows (HL)</b>; a downtrend makes lower highs (LH) and lower
          lows (LL). Pros trade in the direction of the bigger timeframe and use the smaller one only to time the entry.
        </p>
        <p>
          <b>BOS</b> (break of structure) = price closed beyond the last swing in the trend&apos;s direction — the trend continues. <b>CHoCH</b> (change of character) =
          the first close against it — an early warning that the trend may be turning.
        </p>
        <p>
          <b>ADX</b> measures how strongly price is trending (above ~22 = trending, below = choppy).
        </p>
      </Explain>
    </Panel>
  );
}

/* ── Scorecard ───────────────────────────────────────────────────────────── */

export function Scorecard({ ix }: { ix: DeskIndex }) {
  const n = ix.note;
  if (!n?.ok) return null;
  return (
    <Panel>
      <PanelHead title="Analyst scorecard" sub="Every factor that decides the bias, and which way it leans" right={<Tag kind="engine">desk.py</Tag>} />
      <ul className="divide-y divide-line border-y border-line">
        {n.factors.map((f) => (
          <li key={f.factor} className="px-4 py-3 sm:px-5">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-sm font-medium">{f.factor}</span>
              <span className={clsx("text-xs", f.tone >= 0.25 ? "text-up" : f.tone <= -0.25 ? "text-down" : "text-dim")}>
                {f.tone >= 0.25 ? "bullish" : f.tone <= -0.25 ? "bearish" : "neutral"}
              </span>
            </div>
            <ToneBar value={f.tone} className="my-1.5" />
            <div className="text-xs text-ink-2">{f.value}</div>
            <div className="text-2xs text-dim">{f.why}</div>
          </li>
        ))}
      </ul>
      <Explain>
        <p>
          A desk analyst doesn&apos;t rely on one signal. Each row is scored from −1 (bearish) to +1 (bullish) and weighted by how much it usually matters (the 4H trend
          and futures positioning count most). The bias at the top is the weighted average. When most rows agree, the read is strong; when they disagree, expect
          choppy, two-way trade.
        </p>
      </Explain>
    </Panel>
  );
}

/* ── Scenarios + what to watch ───────────────────────────────────────────── */

export function Scenarios({ ix }: { ix: DeskIndex }) {
  const n = ix.note;
  if (!n?.ok) return null;
  return (
    <Panel>
      <PanelHead title="How the next session can play out" sub="If / then — the level decides, not a prediction" />
      <div className="grid gap-3 px-4 pb-4 sm:px-5">
        {n.scenarios.map((s) => (
          <div
            key={s.name}
            className={clsx(
              "rounded-2xl border p-3.5",
              s.tone === "up" ? "border-[#9cc29a40] bg-up-muted/40" : s.tone === "down" ? "border-[#e58c7a40] bg-down-muted/40" : "border-line bg-card-2",
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold">{s.name}</span>
              <Chip tone={s.tone === "up" ? "up" : s.tone === "down" ? "down" : "neutral"}>{s.tone === "up" ? "bullish" : s.tone === "down" ? "bearish" : "range"}</Chip>
            </div>
            <p className="mt-1.5 text-sm text-ink-2">{s.text}</p>
            <div className="mt-2 grid gap-1 text-2xs text-dim sm:grid-cols-2">
              <span>
                <b className="text-ink-2">Trigger:</b> {s.trigger}
              </span>
              <span>
                <b className="text-ink-2">Wrong if:</b> {s.invalidation}
              </span>
            </div>
          </div>
        ))}
      </div>
      <Explain>
        <p>
          Professionals plan both directions before the open. The <b>base case</b> follows the current bias; the <b>bull</b> and <b>bear</b> cases say exactly which
          level has to break for the other side to take over. Wait for the trigger — a 1-hour candle <i>closing</i> beyond the level — instead of guessing.
        </p>
      </Explain>
    </Panel>
  );
}

export function WatchList({ ix }: { ix: DeskIndex }) {
  const n = ix.note;
  if (!n?.ok || !n.watch.length) return null;
  return (
    <Panel>
      <PanelHead title="What to look for" sub="The checklist a desk would pin above the screen" />
      <ol className="space-y-2.5 px-4 pb-5 sm:px-5">
        {n.watch.map((w, i) => (
          <li key={i} className="flex gap-3 text-sm text-ink-2">
            <span className="num mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border border-line-strong text-2xs text-dim">{i + 1}</span>
            <span>{w}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

/* ── Key levels ladder ───────────────────────────────────────────────────── */

interface Rung {
  price: number;
  hi?: number;
  label: string;
  sub?: string;
  kind: "demand" | "supply" | "support" | "resistance" | "line" | "oi" | "trend";
}

export function KeyLevels({ ix }: { ix: DeskIndex }) {
  const a = ix.structure["4H"];
  const price = ix.price ?? a?.price ?? 0;
  if (!a) return null;
  const rungs: Rung[] = [];
  a.zones.forEach((z) =>
    rungs.push({ price: z.low, hi: z.high, kind: z.type, label: `4H ${z.type} ${f0(z.low)}–${f0(z.high)}`, sub: `${z.pattern} · ${z.freshness} · ${z.strength}` }),
  );
  a.levels.forEach((l) =>
    rungs.push({ price: l.price, kind: l.role, label: `${l.role === "support" ? "Support" : "Resistance"} ${f0(l.price)}`, sub: l.note ?? (l.touches > 1 ? `${l.touches} touches` : "swing") }),
  );
  const tl = a.trendlines;
  if (tl.support) rungs.push({ price: tl.support.now, kind: "line", label: `Rising trendline ${f0(tl.support.now)}`, sub: `${tl.support.touches} touches` });
  if (tl.resistance) rungs.push({ price: tl.resistance.now, kind: "line", label: `Falling trendline ${f0(tl.resistance.now)}`, sub: `${tl.resistance.touches} touches` });
  const ch = ix.flow.chain;
  if (ch?.call_wall) rungs.push({ price: ch.call_wall.strike, kind: "oi", label: `Call-OI wall ${f0(ch.call_wall.strike)}`, sub: "option writers' ceiling" });
  if (ch?.put_wall) rungs.push({ price: ch.put_wall.strike, kind: "oi", label: `Put-OI wall ${f0(ch.put_wall.strike)}`, sub: "option writers' floor" });
  if (a.trend.protected) rungs.push({ price: a.trend.protected, kind: "trend", label: `Trend flips ${f0(a.trend.protected)}`, sub: "4H close beyond = CHoCH" });
  const above = rungs.filter((r) => r.price > price).sort((x, y) => y.price - x.price);
  const below = rungs.filter((r) => r.price <= price).sort((x, y) => y.price - x.price);
  const color = (k: Rung["kind"]) =>
    k === "demand" || k === "support" ? "bg-up" : k === "supply" || k === "resistance" ? "bg-down" : k === "trend" ? "bg-accent" : "bg-info";
  const row = (r: Rung, i: number) => (
    <li key={`${r.label}${i}`} className="flex items-center gap-3 px-4 py-2 sm:px-5">
      <span className={clsx("h-6 w-1 shrink-0 rounded-full", color(r.kind))} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm">{r.label}</div>
        {r.sub ? <div className="truncate text-2xs text-dim">{r.sub}</div> : null}
      </div>
      <span className="num text-2xs text-dim">{r.price > price ? "+" : ""}{f0(r.price - price)}</span>
    </li>
  );
  return (
    <Panel>
      <PanelHead title="Key levels" sub="Sorted by price — distance from here on the right" />
      <ul className="border-y border-line">
        {above.map(row)}
        <li className="flex items-center gap-3 bg-accent-muted px-4 py-2 sm:px-5">
          <span className="h-1 w-1 rounded-full bg-accent" />
          <span className="text-sm font-medium text-accent">Price now {num(price)}</span>
        </li>
        {below.map(row)}
      </ul>
      <Explain>
        <p>
          <b>Demand zone</b>: a price area where buyers previously overwhelmed sellers — a quiet &quot;base&quot; followed by a strong rally. Unfilled buy orders often
          sit there, so price tends to bounce the <i>first</i> time it returns (a &quot;fresh&quot; zone). <b>Supply zone</b> is the mirror image for sellers.
        </p>
        <p>
          <b>RBR / DBR / DBD / RBD</b> describe the move into and out of the base: Rally-Base-Rally, Drop-Base-Rally (a reversal — usually stronger), and so on.
        </p>
        <p>
          <b>Support / resistance</b> are prices where swings turned more than once. A broken resistance often becomes support (&quot;role reversal&quot;). <b>OI walls</b>{" "}
          are the strikes with the most open option contracts — sellers defend them.
        </p>
      </Explain>
    </Panel>
  );
}

/* ── Ranges + event risk ─────────────────────────────────────────────────── */

export function Ranges({ ix }: { ix: DeskIndex }) {
  const n = ix.note;
  if (!n?.ok) return null;
  const r = n.ranges;
  return (
    <Panel>
      <PanelHead title="Expected ranges" sub="How far price normally travels" />
      <div className="grid grid-cols-2 gap-3 px-4 pb-4 sm:px-5">
        <Stat k="Typical day (ATR)" v={`±${f0((r.atr_day ?? 0) * 0.6)} pts`} sub={`${f0(r.next_day_low)} – ${f0(r.next_day_high)}`} />
        <Stat
          k={`Options price by ${r.expiry ? new Date(r.expiry + "T12:00:00+05:30").toLocaleDateString("en-IN", { day: "2-digit", month: "short" }) : "expiry"}`}
          v={r.expiry_low && r.expiry_high ? `${f0(r.expiry_low)} – ${f0(r.expiry_high)}` : "—"}
          sub="ATM straddle range"
        />
      </div>
      {n.event_risk.length ? (
        <div className="border-t border-line px-4 py-3 sm:px-5">
          <div className="mb-1.5 text-2xs tracking-wider text-dim uppercase">Event risk ahead</div>
          <ul className="space-y-1 text-xs text-ink-2">
            {n.event_risk.map((e) => (
              <li key={e.event + e.date}>
                <span className="num text-dim">{e.date.slice(5)}</span> · {e.event}
                {e.time ? <span className="text-dim"> · {e.time}</span> : null}
              </li>
            ))}
          </ul>
          <Link href="/calendar" className="mt-2 inline-block text-2xs text-accent hover:text-accent-hi">
            What each event can move →
          </Link>
        </div>
      ) : null}
      <Explain>
        <p>
          <b>ATR</b> (average true range) is the average daily travel; about 60% of it either side of the close is a normal next-day range. The <b>straddle range</b>{" "}
          is what option prices imply: buying the at-the-money call + put costs about that many points, so the market &quot;expects&quot; a move of roughly that size by
          expiry. A break outside it is a real surprise.
        </p>
      </Explain>
    </Panel>
  );
}

export function Stat({ k, v, sub, tone }: { k: ReactNode; v: ReactNode; sub?: ReactNode; tone?: "up" | "down" }) {
  return (
    <div className="rounded-2xl border border-line bg-card-2 p-3">
      <div className="text-2xs text-dim">{k}</div>
      <div className={clsx("num mt-0.5 text-base font-semibold", tone === "up" ? "text-up" : tone === "down" ? "text-down" : "text-ink")}>{v}</div>
      {sub ? <div className="num text-2xs text-dim">{sub}</div> : null}
    </div>
  );
}

export function asOf(desk: DeskPayload) {
  return timeIST(desk.generated_at);
}
