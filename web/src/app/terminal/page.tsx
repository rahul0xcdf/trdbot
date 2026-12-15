"use client";
import clsx from "clsx";
import { useState } from "react";
import { Box, Dot, Pill, Seg, Table, timeIst, Unavailable, dirTone } from "@/components/term/kit";
import { DecisionPanel, PositionsTable, WatchRow } from "@/components/term/panels";
import { DEFAULT_LAYERS, PlanChart, type ChartLayers } from "@/components/term/PlanChart";
import { PlanPanel } from "@/components/term/PlanPanel";
import { useLive, useLiveTicks } from "@/lib/live";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";

// the chart shows price action only (15 Dec: zones / VWAP / EMA / profile / liquidity were too much noise)
const LAYERS: [keyof ChartLayers, string][] = [
  ["levels", "support / resistance"],
  ["trend", "trend lines"],
  ["swings", "HH·HL·LH·LL"],
  ["trades", "entries & exits"],
  ["plan", "★ plan triggers"],
];
const TFS = ["4h", "1h", "30m", "15m", "5m"] as const;

export default function LiveTerminal() {
  useLiveTicks();
  const { instrument, setInstrument, panels, toggle } = useTermPrefs();
  const [tf, setTf] = useState<(typeof TFS)[number]>("30m");
  const [layers, setLayers] = useState<ChartLayers>(DEFAULT_LAYERS);
  const tick = useLive((st) => st.ticks[instrument]);
  const light = useEngine(false, 10_000);
  const full = useEngine(true, 15_000, instrument);
  const notes = useView("notifications", { limit: 40 }, 30_000);
  const [tab, setTab] = useState<"tape" | "alerts" | "positions" | "trades" | "log">("tape");
  const state = light.state;
  const inst = full.state?.instruments?.[instrument] ?? null;
  const paper = state?.paper ?? {};
  const events: Any[] = (state?.events ?? []).slice().reverse();
  if (!light.state && !light.error && !light.at) return <div className="p-4 text-t-dim">Loading engine state…</div>;
  return (
    <div className="space-y-2">
      {!state ? (
        <Box title="Engine">
          <Unavailable what="No engine state on this site yet" why={light.status?.detail ?? "start the engine on your laptop (Engine Control or `./trdbot up`)"} />
        </Box>
      ) : null}
      <div className={clsx("grid gap-2", panels.left && panels.right ? "xl:grid-cols-[220px_minmax(0,1fr)_330px]" : panels.left ? "xl:grid-cols-[220px_minmax(0,1fr)]" : panels.right ? "xl:grid-cols-[minmax(0,1fr)_330px]" : "")}>
        {panels.left ? (
          <div className="space-y-2">
            <Box title="Watchlist" bodyClass="p-0">
              {(["NIFTY", "SENSEX"] as const).map((k) => (
                <WatchRow key={k} k={k} inst={state?.instruments?.[k]} on={instrument === k} onClick={() => setInstrument(k)} />
              ))}
            </Box>
            <Box title="Alerts" bodyClass="max-h-80 overflow-y-auto p-0">
              {notes.data?.available === false ? (
                <Unavailable what="Alerts" why={notes.data.note} />
              ) : (
                (notes.data?.rows ?? []).slice(0, 20).map((n: Any) => (
                  <div key={n.key} className="border-b border-t-line px-2 py-1 text-[11px]">
                    <div className="flex justify-between text-t-dim">
                      <span className="num">{timeIst(n.created_at)}</span>
                      <Pill tone={n.status === "sent" ? "up" : n.status === "failed" ? "down" : "neutral"}>{n.kind}</Pill>
                    </div>
                    <div className="line-clamp-2" title={n.text?.replace(/<[^>]+>/g, "")}>{n.text?.replace(/<[^>]+>/g, "")}</div>
                  </div>
                ))
              )}
            </Box>
          </div>
        ) : null}
        <div className="min-w-0 space-y-2">
          <Box
            title={`${instrument} · ${tf}`}
            bodyClass="p-0"
            right={
              <>
                <Seg value={tf} options={TFS.map((x) => ({ value: x, label: x }))} onChange={setTf} />
                {inst ? <Pill tone={inst.status === "LIVE" ? "up" : "warn"}>{inst.status}</Pill> : null}
              </>
            }
          >
            <div className="flex flex-wrap gap-x-3 gap-y-1 border-b border-t-line px-2 py-1 text-[11px]">
              {LAYERS.map(([l, label]) => (
                <label key={l} className="flex cursor-pointer items-center gap-1 text-t-dim">
                  <input type="checkbox" checked={layers[l]} onChange={() => setLayers((x) => ({ ...x, [l]: !x[l] }))} className="accent-[#e0a95b]" /> {label}
                </label>
              ))}
              <span className="ml-auto flex gap-2">
                {(["left", "right", "bottom"] as const).map((p) => (
                  <label key={p} className="flex cursor-pointer items-center gap-1 text-t-faint">
                    <input type="checkbox" checked={!!panels[p]} onChange={() => toggle("panels", p)} /> {p} panel
                  </label>
                ))}
              </span>
            </div>
            {inst?.candles?.[tf]?.length ? (
              <PlanChart inst={inst} tf={tf} layers={layers} trades={(paper.desk_today ?? []).filter((p: Any) => p.instrument === instrument)} live={tick} height={540} />
            ) : (
              <Unavailable what="No candles" why={full.error ?? "the engine has not published candles for this timeframe"} />
            )}
            {inst ? (
              <div className="flex flex-wrap gap-3 border-t border-t-line px-2 py-1 text-[11px] text-t-dim">
                <span>red = resistance, green = support (thick = strong) · lines = trend lines · ▲▼ entries · ● exits</span>
                <span>as of <span className="num">{timeIst(inst.t)}</span> IST</span>
                <span>source {inst.frames?.[tf]?.source ?? "—"}</span>
              </div>
            ) : null}
          </Box>
          <PlanPanel inst={inst} />
          {panels.bottom ? (
            <Box
              title="Activity"
              bodyClass="h-64 overflow-auto p-0"
              right={<Seg value={tab} options={[{ value: "tape", label: "Tape" }, { value: "alerts", label: "Alerts" }, { value: "positions", label: "Positions" }, { value: "trades", label: "Trades" }, { value: "log", label: "Events" }]} onChange={setTab} />}
            >
              {tab === "tape" ? (
                <Table
                  head={["Time", "Inst", "Kind", "Event"]}
                  rows={events.slice(0, 80).map((e) => [<span key="t" className="num">{timeIst(e.t, true)}</span>, e.instrument ?? "", <Pill key="k" tone={dirTone(e.kind)}>{e.kind}</Pill>, e.text])}
                />
              ) : tab === "alerts" ? (
                <Table
                  head={["Time", "Kind", "Inst", "Status", "Text"]}
                  rows={(notes.data?.rows ?? []).map((n: Any) => [<span key="t" className="num">{timeIst(n.created_at)}</span>, n.kind, n.instrument ?? "", n.status, <span key="x" className="block max-w-xl truncate">{n.text?.replace(/<[^>]+>/g, "")}</span>])}
                />
              ) : tab === "positions" ? (
                <PositionsTable rows={paper.open ?? []} />
              ) : tab === "trades" ? (
                <PositionsTable rows={paper.desk_today ?? []} />
              ) : (
                <Table
                  head={["Time", "Kind", "Text"]}
                  rows={events.map((e) => [<span key="t" className="num">{timeIst(e.t, true)}</span>, e.kind, e.text])}
                />
              )}
            </Box>
          ) : null}
        </div>
        {panels.right ? (
          <div className="min-w-0">
            <DecisionPanel inst={inst ?? state?.instruments?.[instrument]} />
          </div>
        ) : null}
      </div>
      <div className="flex items-center gap-2 text-[11px] text-t-faint">
        <Dot tone={light.error ? "down" : "up"} /> {light.error ? `update error: ${light.error}` : `updated ${timeIst(light.at, true)}`} · paper trading only — no broker
        orders exist in this system
      </div>
    </div>
  );
}
