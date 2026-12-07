"use client";
import { useMemo, useState } from "react";
import { useDesk, useQuotes } from "@/lib/client";
import { INDEX_LABEL, activePlan, planLevels, replanCurrent, replanLevels } from "@/lib/derive";
import { INDIA, resolveInstrument } from "@/lib/instruments";
import { isoDateIST, num, timeIST } from "@/lib/format";
import { ReplanStrip } from "../market/replan";
import { useTerminalState } from "../shell/context";
import { indexValue } from "../market/indices";
import { LevelLadder } from "../market/levels";
import { PriceChart } from "../market/PriceChart";
import { GoChart } from "../market/GoChart";
import { FlowPanel, LAYER_COLOR, layerLines, useFlowAnalysis } from "../market/flowpanel";
import { TradeVerdict } from "../market/verdict";
import { AnalysisStamp } from "../market/engine";
import { Delta, Live, PageHeader, Panel, PanelHead, Segmented, clsx } from "../ui";

export function ChartsView() {
  const state = useTerminalState();
  const [key, setKey] = useState("NIFTY");
  const inst = resolveInstrument(key);
  const { map } = useQuotes({ keys: [key] });
  const v = indexValue(inst, map.get(key), state);
  const ap = activePlan(state, new Date(state.server_time));
  const plan = inst.chain ? ap?.snap.indices?.[inst.chain]?.plan : null;
  const levels = useMemo(() => planLevels(plan), [plan]);
  const { desk } = useDesk();
  const rpAny = inst.chain ? (desk?.indices?.[inst.chain]?.replan ?? null) : null;
  const rp = rpAny?.as_of && isoDateIST(rpAny.as_of) === isoDateIST(new Date(state.server_time)) && ap?.isToday ? rpAny : null;
  const cur = replanCurrent(rp);
  const ladder = useMemo(() => (cur ? replanLevels(cur) : levels), [cur, levels]);
  const [mode, setMode] = useState<"live" | "simple">("live");
  const [gcFail, setGcFail] = useState<string | null>(null);
  const live = mode === "live" && !gcFail;
  // chart layers: the engine's plan, the volume profile (POC / value area / HVN / LVN), liquidity (stops + OI walls)
  const [layers, setLayers] = useState({ plan: true, volume: true, liquidity: true });
  const flow = useFlowAnalysis(key, inst.chain, v.price);
  const extra = useMemo(() => layerLines(flow, layers.volume, layers.liquidity), [flow, layers.volume, layers.liquidity]);
  // with the volume / liquidity layers on, the plan keeps its setup lines and drops the generic engine levels
  const planLines = useMemo(
    () => (!layers.plan ? [] : layers.volume || layers.liquidity ? ladder.filter((l) => l.role !== "zone" || l.side) : ladder),
    [ladder, layers],
  );
  return (
    <>
      <PageHeader kicker="Charts" title={inst.name}>
        <div className="flex flex-wrap items-baseline gap-x-3">
          <Live value={v.price} className="num text-[24px] font-semibold text-ink">
            {num(v.price, inst.decimals ?? 2)}
          </Live>
          <Delta value={v.change} pctValue={v.change_pct} />
        </div>
      </PageHeader>
      <div className="rail -mx-4 mb-4 gap-2 px-4 sm:mx-0 sm:flex-wrap sm:px-0">
        {INDIA.map((i) => (
          <button
            key={i.key}
            onClick={() => setKey(i.key)}
            className={clsx(
              "press rounded-full border px-4 py-2 text-sm whitespace-nowrap",
              key === i.key ? "border-transparent bg-ink text-bg" : "border-line text-ink-2 hover:border-line-strong",
            )}
          >
            {i.name}
            {i.chain ? <span className={clsx("ml-1.5 text-2xs", key === i.key ? "text-bg/70" : "text-accent")}>plan</span> : null}
          </button>
        ))}
      </div>
      {inst.chain ? (
        <TradeVerdict indexKey={inst.chain} label={INDEX_LABEL[inst.chain]} replan={rp} current={cur} plan={plan} className="mb-4" />
      ) : null}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-5">
        <Panel>
          {inst.chain ? <ReplanStrip replan={rp} label={INDEX_LABEL[inst.chain]} /> : null}
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-3.5 py-2 sm:px-4">
            <Segmented
              size="xs"
              value={live ? "live" : "simple"}
              onChange={(m) => {
                setGcFail(null);
                setMode(m);
              }}
              options={[
                { value: "live", label: "Live chart" },
                { value: "simple", label: "Simple chart" },
              ]}
            />
            {live ? (
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    ["plan", "Plan", "#e0a95b"],
                    ["volume", "Volume · HVN", LAYER_COLOR.hvn],
                    ["liquidity", "Liquidity · OI", LAYER_COLOR.buy],
                  ] as const
                ).map(([k, name, color]) => (
                  <button
                    key={k}
                    onClick={() => setLayers((x) => ({ ...x, [k]: !x[k] }))}
                    className={clsx(
                      "press inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-2xs font-medium",
                      layers[k] ? "border-line-strong text-ink" : "border-line text-dim",
                    )}
                  >
                    <span className="size-2 rounded-full" style={{ background: layers[k] ? color : "transparent", border: `1px solid ${color}` }} />
                    {name}
                  </button>
                ))}
              </div>
            ) : null}
            {gcFail ? <span className="text-2xs text-dim">Live chart unavailable ({gcFail}) — showing the simple chart.</span> : null}
          </div>
          {live ? (
            <GoChart key={key} instrumentKey={key} levels={planLines} extra={extra} replan={rp} height={620} onFail={setGcFail} />
          ) : (
            <PriceChart key={key} instrumentKey={key} levels={levels} replan={rp} height={560} />
          )}
        </Panel>
        <Panel>
          <PanelHead
            title={cur ? "Live plan levels" : "Plan levels"}
            sub={cur ? `re-planned ${timeIST(cur.t_from)} (${cur.source === "break" ? "structure break" : cur.source})` : undefined}
            right={ap && levels.length && !cur ? <AnalysisStamp snap={ap.snap} /> : null}
          />
          {ladder.length ? (
            <LevelLadder levels={ladder} price={v.price} source={!cur && ap ? { id: ap.snap.id, session: ap.snap.session, time: ap.snap.generated_at } : null} />
          ) : (
            <p className="px-5 pb-5 text-sm text-dim">{inst.chain ? "No plan published yet." : `The engine plans NIFTY 50 and BANK NIFTY only — no levels for ${inst.name}.`}</p>
          )}
        </Panel>
      </div>
      <div className="mt-4">
        <FlowPanel a={flow} label={inst.name} hasChain={!!inst.chain} />
      </div>
      <p className="mt-3 text-xs text-dim">
        Live chart: GoCharting — pick any timeframe (1m to 1W), add indicators and draw your own lines from its toolbars; EMA 20 and VWAP load by default and bars refresh every 15 s while NSE
        is open. Candles are raw prices (Yahoo Finance, which can run behind the exchange); index volume is the tracking ETF&apos;s (NIFTYBEES / BANKBEES). Layers: <b className="font-medium text-ink-2">Plan</b>{" "}
        = your engine&apos;s levels (a side that fails the 1:2 check shows only as a faded &ldquo;no trade&rdquo; line); <b className="font-medium text-ink-2">Volume</b> = today&apos;s POC and value
        area plus 5-day high-volume nodes (price stalls there) and thin zones (price moves fast through them); <b className="font-medium text-ink-2">Liquidity</b> = untaken swing highs/lows,
        equal highs/lows and yesterday&apos;s high/low where stops rest, plus the option writers&apos; call and put walls. On NIFTY 50 / BANK NIFTY the plan re-draws on every 15-min break of
        structure (BOS) or change of character (CHoCH).
      </p>
    </>
  );
}
