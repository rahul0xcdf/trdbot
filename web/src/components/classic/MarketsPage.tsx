"use client";
/**
 * Markets — everything outside the two traded indices, on one page:
 *   Stocks     the F&O stock radar (modules/stocks.py), rebuilt by the engine at 08:30 and 18:00
 *   Global     US / Asia / commodities / currencies (Yahoo, delayed)
 *   Sectors    NSE sector indices today, as a heatmap (Yahoo, ~15 min delayed)
 *   Watchlist  your symbols (saved in this browser); NIFTY / SENSEX rows show the engine's plan levels
 */
import { ArrowDown, ArrowUp, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useQuotes, useWatchlist } from "@/lib/client";
import { num, pct } from "@/lib/format";
import { GLOBAL, GROUP_LABEL, SECTORS, resolveInstrument } from "@/lib/instruments";
import { useLive, useLiveTicks } from "@/lib/live";
import { useEngine, type Any } from "@/lib/term-data";
import { livePrice } from "../term/LiveQuote";
import type { Quote } from "@/lib/types";
import { Delta, Empty, Fresh, Live, PageHeader, Panel, PanelHead, Segmented, Sparkline, Tag, clsx } from "../ui";
import { StocksView } from "../views/StocksView";

type Tab = "stocks" | "global" | "sectors" | "watchlist";
const TABS: { value: Tab; label: string }[] = [
  { value: "stocks", label: "Stocks" },
  { value: "global", label: "Global" },
  { value: "sectors", label: "Sectors" },
  { value: "watchlist", label: "Watchlist" },
];

export function MarketsPage() {
  const [tab, setTab] = useState<Tab>("stocks");
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get("tab") as Tab | null;
    if (t && TABS.some((x) => x.value === t)) setTab(t);
  }, []);
  const pick = (t: Tab) => {
    setTab(t);
    const u = new URL(window.location.href);
    if (t === "stocks") u.searchParams.delete("tab");
    else u.searchParams.set("tab", t);
    window.history.replaceState(null, "", u.toString());
  };
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 sm:mb-6">
        <p className="eyebrow">Markets</p>
        <Segmented value={tab} onChange={pick} options={TABS} />
      </div>
      {tab === "stocks" ? <StocksView /> : tab === "global" ? <GlobalSection /> : tab === "sectors" ? <SectorsSection /> : <WatchlistSection />}
    </>
  );
}

/* ── Global ───────────────────────────────────────────────────────────────── */

function QuoteLine({ name, q, decimals = 2, right }: { name: string; q: Quote | undefined; decimals?: number; right?: React.ReactNode }) {
  return (
    <li className="flex items-center gap-3 px-4 py-2.5 sm:px-5">
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm text-ink">{name}</span>
        {q?.error ? <span className="text-2xs text-dim">unavailable</span> : null}
      </span>
      <Sparkline data={q?.spark ?? []} base={q?.prev_close} width={64} height={24} className="hidden sm:block" />
      <span className="w-[104px] text-right">
        <Live value={q?.price} className="num block text-sm text-ink">
          {num(q?.price, decimals)}
        </Live>
        <Delta pctValue={q?.change_pct ?? null} showAbs={false} className="text-xs" />
      </span>
      {right}
    </li>
  );
}

function GlobalSection() {
  const { map, fetchedAt } = useQuotes({ group: "global" });
  const groups = ["us", "asia", "commodities", "currencies"] as const;
  return (
    <>
      <PageHeader kicker="Global" title="Global markets" right={<Fresh at={fetchedAt} label="Prices" />}>
        What NIFTY and SENSEX open into — US and Asian indices, crude, gold and the rupee. Yahoo Finance, delayed.
      </PageHeader>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:gap-5">
        {groups.map((g) => (
          <Panel key={g}>
            <PanelHead title={GROUP_LABEL[g]} right={<Tag kind="raw" />} />
            <ul className="divide-y divide-line pb-2">
              {GLOBAL.filter((i) => i.group === g).map((i) => (
                <QuoteLine key={i.key} name={i.name} q={map.get(i.key)} decimals={i.decimals ?? 2} />
              ))}
            </ul>
          </Panel>
        ))}
      </div>
    </>
  );
}

/* ── Sectors ──────────────────────────────────────────────────────────────── */

function heat(p: number | null | undefined): string {
  if (p == null) return "bg-card-2 text-dim";
  const a = Math.min(Math.abs(p) / 2, 1);
  const shade = a > 0.66 ? "strong" : a > 0.33 ? "mid" : "soft";
  return p >= 0
    ? { strong: "bg-[#9cc29a55] text-ink", mid: "bg-[#9cc29a33] text-ink", soft: "bg-[#9cc29a18] text-ink-2" }[shade]
    : { strong: "bg-[#e58c7a55] text-ink", mid: "bg-[#e58c7a33] text-ink", soft: "bg-[#e58c7a18] text-ink-2" }[shade];
}

function SectorsSection() {
  const { quotes, fetchedAt } = useQuotes({ group: "sectors" });
  const rows = [...quotes].filter((q) => !q.error).sort((a, b) => (b.change_pct ?? -99) - (a.change_pct ?? -99));
  const up = rows.filter((q) => (q.change_pct ?? 0) > 0).length;
  return (
    <>
      <PageHeader kicker="Sectors" title="Sector strength today" right={<Fresh at={fetchedAt} label="Prices" />}>
        NSE sector indices, strongest first. {rows.length ? `${up} of ${rows.length} sectors are up.` : ""} Yahoo Finance, ~15 min delayed.
      </PageHeader>
      <Panel>
        <PanelHead title="Heatmap" right={<Tag kind="raw" />} />
        {rows.length ? (
          <div className="grid grid-cols-2 gap-2 px-4 pb-5 sm:grid-cols-3 sm:px-5 lg:grid-cols-5">
            {rows.map((q) => (
              <div key={q.symbol} className={clsx("rounded-2xl p-3", heat(q.change_pct))}>
                <p className="truncate text-sm font-medium">{SECTORS.find((s) => s.key === q.symbol)?.name ?? q.name}</p>
                <p className="num mt-1 text-[20px] font-semibold">{pct(q.change_pct)}</p>
                <p className="num text-2xs text-dim">{num(q.price, 0)}</p>
              </div>
            ))}
          </div>
        ) : (
          <Empty title="Loading sector prices…" />
        )}
      </Panel>
    </>
  );
}

/* ── Watchlist ────────────────────────────────────────────────────────────── */

const ENGINE_KEY: Record<string, string> = { NIFTY: "NIFTY", SENSEX: "SENSEX" };

function WatchlistSection() {
  const { keys, add, remove, move } = useWatchlist();
  const [input, setInput] = useState("");
  const { map, fetchedAt } = useQuotes({ keys });
  const eng = useEngine(false, 30_000);
  useLiveTicks();
  const ticks = useLive((x) => x.ticks);
  /** NIFTY / SENSEX: the engine's own price (Groww stream), so this page matches Today, Chart and the terminal. */
  const quoteFor = (key: string): Quote | undefined => {
    const inst: Any = eng.state?.instruments?.[ENGINE_KEY[key]];
    if (!inst) return map.get(key);
    const { price } = livePrice(inst, ticks[ENGINE_KEY[key]]);
    const prev = inst.prev_close ?? null;
    const y = map.get(key);
    return { symbol: key, name: key, price, prev_close: prev, change: price != null && prev ? price - prev : null,
      change_pct: price != null && prev ? ((price - prev) / prev) * 100 : null, time: null, spark: y?.spark ?? [], source: "engine (Groww)" };
  };
  const submit = () => {
    const k = input.trim().toUpperCase().replace(/[^A-Z0-9&_^=.-]/g, "");
    if (k) add(resolveInstrument(k).key);
    setInput("");
  };
  const planNote = (k: string) => {
    const plan: Any = eng.state?.instruments?.[ENGINE_KEY[k]]?.plan;
    if (!plan?.levels) return null;
    const R = plan.levels.filter((l: Any) => l.role === "R").sort((a: Any, b: Any) => a.price - b.price)[0];
    const S = plan.levels.filter((l: Any) => l.role === "S").sort((a: Any, b: Any) => b.price - a.price)[0];
    const word = { BULLISH: "bullish", BEARISH: "bearish", RANGE: "two-sided" }[plan.bias?.label as string] ?? "";
    return (
      <span>
        engine: {word} · {S ? <span className="text-up">S1 {num(S.price, 0)}</span> : null}
        {S && R ? " · " : ""}
        {R ? <span className="text-down">R1 {num(R.price, 0)}</span> : null}
      </span>
    );
  };
  return (
    <>
      <PageHeader kicker="Watchlist" title="Your watchlist" right={<Fresh at={fetchedAt} label="Prices" />}>
        Saved in this browser. NIFTY and SENSEX show the engine&apos;s plan levels.
      </PageHeader>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
        className="mb-4 flex gap-2"
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Add a symbol — RELIANCE, SENSEX, GOLD…"
          className="h-11 flex-1 rounded-full border border-line bg-card px-4 text-[15px] outline-none placeholder:text-faint focus:border-line-strong"
        />
        <button className="press h-11 rounded-full bg-ink px-5 text-sm font-medium text-bg">Add</button>
      </form>
      <Panel>
        {keys.length ? (
          <ul className="divide-y divide-line">
            {keys.map((k, i) => {
              const inst = resolveInstrument(k);
              const q = quoteFor(inst.key);
              return (
                <li key={k} className="flex items-center gap-3 px-4 py-3 sm:px-5">
                  <div className="hidden flex-col sm:flex">
                    <button onClick={() => move(k, -1)} disabled={!i} className="text-dim hover:text-ink disabled:opacity-20" aria-label="Move up">
                      <ArrowUp className="size-3.5" />
                    </button>
                    <button onClick={() => move(k, 1)} disabled={i === keys.length - 1} className="text-dim hover:text-ink disabled:opacity-20" aria-label="Move down">
                      <ArrowDown className="size-3.5" />
                    </button>
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="text-[15px] font-medium">{inst.name}</p>
                    <p className="mt-0.5 truncate text-2xs text-dim">{planNote(inst.key) ?? (q?.error ? "price unavailable" : GROUP_LABEL[inst.group])}</p>
                  </div>
                  <Sparkline data={q?.spark ?? []} base={q?.prev_close} width={72} height={28} className="hidden sm:block" />
                  <div className="w-[104px] text-right">
                    <Live value={q?.price} className="num block text-[15px] font-medium">
                      {num(q?.price, inst.decimals ?? 2)}
                    </Live>
                    <Delta pctValue={q?.change_pct ?? null} showAbs={false} className="text-xs" />
                  </div>
                  <button onClick={() => remove(k)} className="press rounded-full p-1.5 text-dim hover:bg-hover hover:text-ink" aria-label={`Remove ${inst.name}`}>
                    <X className="size-4" />
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <Empty title="Your watchlist is empty" className="pt-5">
            Add symbols above.
          </Empty>
        )}
      </Panel>
    </>
  );
}
