"use client";
import Link from "next/link";
import { useState } from "react";
import { useLive, useLiveTicks } from "@/lib/live";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";
import { bestSignal } from "../term/panels";
import { PlanChart } from "../term/PlanChart";
import { Chip, Empty, Kv, Panel, PanelHead, Segmented, Tag, clsx } from "../ui";
import { PlanCard } from "./Plan";
import { PriceCard, TradeList, money, n0, tIst } from "./common";

const TFS = ["4h", "1h", "30m", "15m", "5m"] as const;

/** Today: live prices, the engine's plan, the clean chart, what the engine is doing now, today's trades. */
export function TodayPage() {
  useLiveTicks();
  const { instrument, setInstrument } = useTermPrefs();
  const [tf, setTf] = useState<(typeof TFS)[number]>("30m");
  const light = useEngine(false, 10_000);
  const full = useEngine(true, 15_000, instrument);
  const notes = useView("notifications", { limit: 12 }, 30_000);
  const tick = useLive((s) => s.ticks[instrument]);
  const state = light.state;
  const inst = full.state?.instruments?.[instrument] ?? state?.instruments?.[instrument] ?? null;
  const today: Any[] = state?.paper?.desk_today ?? [];
  const day = state?.paper?.day ?? {};
  const sig = inst ? bestSignal(inst) : null;
  const now = new Date().toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", weekday: "long", day: "numeric", month: "long" });

  if (!state) {
    return (
      <Panel>
        <PanelHead title="Engine" />
        <Empty title={light.at || light.error ? "No engine state yet" : "Loading the engine…"}>
          {light.status?.detail ?? "Start the engine on your laptop with `./trdbot up`."}
        </Empty>
      </Panel>
    );
  }
  return (
    <div className="flex flex-col gap-4 lg:gap-5">
      <p className="eyebrow">Today · {now}</p>
      <div className="flex flex-col gap-3 sm:flex-row lg:gap-5">
        {(["NIFTY", "SENSEX"] as const).map((k) => (
          <PriceCard key={k} k={k} inst={state.instruments?.[k]} on={instrument === k} onClick={() => setInstrument(k)} />
        ))}
      </div>

      <PlanCard inst={inst} />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_320px] lg:gap-5">
        <Panel>
          <PanelHead
            title={`${instrument} chart`}
            sub="Support / resistance · trend lines · HH/HL/LH/LL · the engine's entries and exits"
            right={<Segmented size="xs" value={tf} onChange={setTf} options={TFS.map((x) => ({ value: x, label: x.toUpperCase() }))} />}
          />
          <div className="overflow-hidden border-t border-line">
            {inst?.candles?.[tf]?.length ? (
              <PlanChart inst={inst} tf={tf} trades={today.filter((p) => p.instrument === instrument)} live={tick} height={440} variant="classic" />
            ) : (
              <Empty title="Loading candles…" className="pt-4" />
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-2xs text-dim sm:px-5">
            <span>Red = resistance · green = support (thick = strong) · ▲▼ engine entries · ● exits</span>
            <Link href="/charts" className="text-ink-2 hover:text-accent">Full chart ›</Link>
          </div>
        </Panel>

        <div className="flex flex-col gap-4 lg:gap-5">
          <Panel>
            <PanelHead title="Engine now" right={<Tag kind="engine" />} />
            <dl className="px-4 pb-4 sm:px-5">
              <Kv k="Decision" v={<span className="text-right">{inst?.decision?.headline ?? "—"}</span>} />
              <Kv k="Regime" v={String(inst?.regime?.detail ?? inst?.regime?.regime ?? "—").replaceAll("_", " ").toLowerCase()} />
              <Kv k="Data" v={inst?.status ?? "—"} />
              {sig ? (
                <>
                  <div className="my-2 border-t border-line" />
                  <Kv k="Setup" v={String(sig.strategy).replaceAll("_", " ").toLowerCase()} />
                  <Kv k="State" v={<Chip tone={/BUY/.test(sig.state) ? "up" : "neutral"}>{sig.state}</Chip>} />
                  <Kv k="Entry / SL" v={`${n0(sig.entry)} / ${n0(sig.stop_loss?.price)}`} />
                  <Kv k="T1 / T2" v={`${n0(sig.targets?.[0]?.price)} / ${n0(sig.targets?.[1]?.price)}`} />
                  {sig.reasons?.[0] ? <p className="mt-1 text-2xs text-dim">{sig.reasons[0]}</p> : null}
                </>
              ) : (
                <p className="mt-2 text-xs text-dim">No setup in progress — waiting for a trigger.</p>
              )}
            </dl>
          </Panel>
          <Panel>
            <PanelHead title="Paper P&amp;L today" right={<Tag kind="engine" />} />
            <dl className="px-4 pb-4 sm:px-5">
              <Kv k="Realised" v={<span className={clsx((day.realized ?? 0) >= 0 ? "text-up" : "text-down")}>{money(day.realized ?? 0)}</span>} />
              <Kv k="Trades" v={`${day.trades ?? 0} · ${(state.paper?.open ?? []).length} open`} />
              {day.circuit_breaker ? <Kv k="Circuit breaker" v={<span className="text-down">on — no new entries</span>} /> : null}
            </dl>
          </Panel>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
        <Panel>
          <PanelHead title="Today's trades" href="/paper" right={<Tag kind="engine">paper</Tag>} />
          <TradeList rows={today} />
        </Panel>
        <Panel>
          <PanelHead title="Alerts sent to Telegram" right={<Tag kind="engine" />} />
          <ul className="divide-y divide-line">
            {((notes.data?.rows ?? []) as Any[]).slice(0, 8).map((n) => (
              <li key={n.key} className="flex gap-3 px-4 py-2.5 text-xs sm:px-5">
                <span className="num w-10 shrink-0 text-dim">{tIst(n.created_at)}</span>
                <span className="line-clamp-2 text-ink-2">{String(n.text ?? "").replace(/<[^>]+>/g, "")}</span>
              </li>
            ))}
          </ul>
          {!(notes.data?.rows ?? []).length ? <p className="px-4 pb-5 text-sm text-dim sm:px-5">Nothing sent yet.</p> : null}
        </Panel>
      </div>
    </div>
  );
}
