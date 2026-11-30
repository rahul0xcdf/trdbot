"use client";
import { useState } from "react";
import { useDesk } from "@/lib/client";
import type { IndexKey } from "@/lib/types";
import { BiasHeader, DeskStamp, IndexSwitch, KeyLevels, NoDesk, Ranges, Scenarios, Scorecard, TrendTable, WatchList } from "../desk/panels";
import { StructureChart } from "../desk/StructureChart";
import { Explain, PageHeader, Panel, PanelHead, Tag } from "../ui";

export function DeskView() {
  const { desk, loaded, error } = useDesk();
  const [key, setKey] = useState<IndexKey>("NIFTY");
  const ix = desk?.indices?.[key];
  return (
    <>
      <PageHeader kicker="Desk · price action" title="Market structure" right={desk ? <DeskStamp desk={desk} /> : null}>
        The 4-hour map a price-action trader draws — trend, supply &amp; demand, support &amp; resistance, trendlines — plus the analyst&apos;s read of where the market
        goes next and what decides it.
      </PageHeader>
      <div className="mb-4">
        <IndexSwitch value={key} onChange={setKey} />
      </div>
      {!desk || !ix ? (
        <NoDesk loaded={loaded} error={error} />
      ) : (
        <div className="flex flex-col gap-4 lg:gap-5">
          <BiasHeader ix={ix} />
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_360px] lg:gap-5">
            <Panel className="overflow-hidden">
              <PanelHead title={`${ix.label} · structure`} right={<Tag kind="engine">drawn by structure.py</Tag>} />
              <StructureChart key={key} reads={{ "4H": ix.structure["4H"], "1D": ix.structure["1D"] }} />
              <Explain title="How to read this chart">
                <p>
                  Each candle is <b>4 hours</b> of trading (two per day: 9:15–1:15 and 1:15–3:30). Green boxes are <b>demand</b> zones (where buyers stepped in hard),
                  red boxes are <b>supply</b> zones (where sellers did). Solid box edges = fresh (never retested), dashed = already tested.
                </p>
                <p>
                  Labels <b>HH / HL</b> (green) mark an uptrend&apos;s swings, <b>LH / LL</b> (red) a downtrend&apos;s. Arrows mark <b>BOS</b> (trend continues) and{" "}
                  <b>CHoCH</b> (first break against the trend, amber). The amber dashed line is the level where the 4H trend would flip.
                </p>
                <p>Zoom with pinch / scroll, drag to pan. Toggle layers above the chart if it gets busy.</p>
              </Explain>
            </Panel>
            <div className="flex flex-col gap-4 lg:gap-5">
              <TrendTable ix={ix} />
              <Ranges ix={ix} />
            </div>
          </div>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
            <Scenarios ix={ix} />
            <WatchList ix={ix} />
          </div>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
            <Scorecard ix={ix} />
            <KeyLevels ix={ix} />
          </div>
          <p className="text-xs text-dim">
            Rules-based analysis of market structure and positioning for learning and paper trading — not investment advice. Levels are recomputed every 15 minutes
            during market hours.
          </p>
        </div>
      )}
    </>
  );
}
