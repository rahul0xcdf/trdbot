"use client";
import { useMemo, useState } from "react";
import { useLive, useLiveTicks } from "@/lib/live";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";
import { DEFAULT_LAYERS, PlanChart, type ChartLayers } from "../term/PlanChart";
import { Empty, PageHeader, Panel, PanelHead, Segmented, Tag, clsx } from "../ui";
import { BiasRow } from "./Plan";
import { TradeList, n0 } from "./common";

const TFS = ["4h", "1h", "30m", "15m", "5m"] as const;
const LAYERS: [keyof ChartLayers, string][] = [
  ["levels", "Support / resistance"],
  ["trend", "Trend lines"],
  ["swings", "HH · HL · LH · LL"],
  ["trades", "Entries & exits"],
  ["plan", "★ Plan triggers"],
];

/** One clean chart: 4H / 1H / 30m (15m / 5m for timing) with levels, trend lines, swings and the engine's trades. */
export function ChartPage() {
  useLiveTicks();
  const { instrument, setInstrument } = useTermPrefs();
  const [tf, setTf] = useState<(typeof TFS)[number]>("1h");
  const [layers, setLayers] = useState<ChartLayers>(DEFAULT_LAYERS);
  const full = useEngine(true, 15_000, instrument);
  const paper = useView("paper", { limit: 300 }, 30_000);
  const tick = useLive((s) => s.ticks[instrument]);
  const inst = full.state?.instruments?.[instrument] ?? null;
  const today: Any[] = full.state?.paper?.desk_today ?? [];
  const trades = useMemo(() => {
    const byId = new Map<string, Any>();
    for (const p of (paper.data?.positions?.rows ?? []) as Any[]) if (p.instrument === instrument) byId.set(p.id, p);
    for (const p of today) if (p.instrument === instrument) byId.set(p.id, { ...byId.get(p.id), ...p });
    return [...byId.values()].sort((a, b) => String(b.opened_at).localeCompare(String(a.opened_at)));
  }, [paper.data, today, instrument]);
  const sc: Any[] = inst?.plan?.scenarios ?? [];
  return (
    <>
      <PageHeader
        kicker="Chart"
        title={instrument === "NIFTY" ? "NIFTY 50" : instrument}
        right={<Segmented value={instrument} onChange={setInstrument} options={[{ value: "NIFTY", label: "NIFTY 50" }, { value: "SENSEX", label: "SENSEX" }]} />}
      >
        Price action only: support / resistance from 4H, 1H and 30m swings, trend lines, swing labels and the engine&apos;s own trades.
      </PageHeader>
      <div className="flex flex-col gap-4 lg:gap-5">
        <Panel>
          <div className="flex flex-wrap items-center gap-2 px-4 pt-4 pb-3 sm:px-5">
            <Segmented value={tf} onChange={setTf} options={TFS.map((x) => ({ value: x, label: x.toUpperCase() }))} />
            <span className="mx-1 hidden h-5 w-px bg-line sm:block" />
            {LAYERS.map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setLayers((x) => ({ ...x, [k]: !x[k] }))}
                className={clsx("press rounded-full border px-2.5 py-1 text-xs", layers[k] ? "border-line-strong bg-card-2 text-ink" : "border-line text-dim")}
              >
                {label}
              </button>
            ))}
            <span className="ml-auto">{inst?.plan ? <BiasRow plan={inst.plan} /> : null}</span>
          </div>
          <div className="overflow-hidden border-t border-line">
            {inst?.candles?.[tf]?.length ? (
              <PlanChart inst={inst} tf={tf} layers={layers} trades={trades} live={tick} height={600} variant="classic" />
            ) : (
              <Empty title="Loading candles…" className="pt-4" />
            )}
          </div>
        </Panel>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
          <Panel>
            <PanelHead title="Plan triggers" sub={inst?.plan?.headline} right={<Tag kind="engine" />} />
            <ul className="divide-y divide-line">
              {sc.map((s, i) => (
                <li key={i} className={clsx("px-4 py-3 text-sm sm:px-5", !s.auto && "opacity-60")}>
                  <span className={s.side === "LONG" ? "text-up" : "text-down"}>{s.option}</span> {s.with_bias ? "★ " : ""}
                  <span className="text-ink">{s.words}</span>
                  <span className="num mt-0.5 block text-xs text-dim">
                    entry {n0(s.entry)} · SL {n0(s.stop)} · T1 {n0(s.t1)} · T2 {n0(s.t2)} · 1:{s.rr}
                    {s.auto ? "" : s.ok ? " · watch only" : " · no room"}
                  </span>
                </li>
              ))}
            </ul>
          </Panel>
          <Panel>
            <PanelHead title="Trades on this chart" right={<Tag kind="engine">paper</Tag>} />
            <TradeList rows={trades.slice(0, 10)} empty="The engine has not traded this index yet." />
          </Panel>
        </div>
      </div>
    </>
  );
}
