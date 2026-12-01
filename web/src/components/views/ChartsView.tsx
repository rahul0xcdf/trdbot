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
import { AnalysisStamp } from "../market/engine";
import { Delta, Live, PageHeader, Panel, PanelHead, clsx } from "../ui";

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
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-5">
        <Panel>
          {inst.chain ? <ReplanStrip replan={rp} label={INDEX_LABEL[inst.chain]} /> : null}
          <PriceChart key={key} instrumentKey={key} levels={levels} replan={rp} height={560} />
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
      <p className="mt-3 text-xs text-dim">
        Pinch or scroll to zoom, drag to pan. Candles are raw prices (Yahoo Finance, NSE quotes ~15 min delayed); lines are your engine&apos;s plan levels. On NIFTY 50 / BANK NIFTY the live desk re-plans on every 15-min
        break of structure (BOS) or change of character (CHoCH): earlier plans fade, the current one is bright. The website draws no levels of its own.
      </p>
    </>
  );
}
