"use client";
import { useMemo } from "react";
import { useCandles, useDesk } from "@/lib/client";
import { num } from "@/lib/format";
import { flowRead, liquidityPools, profileStep, relativeVolume, splitSessions, volumeProfile, type ReadLine } from "@/lib/profile";
import type { ChartLine } from "./GoChart";
import { Fresh, Panel, PanelHead, Tag, clsx } from "../ui";

export const LAYER_COLOR = {
  poc: "rgba(190, 150, 230, 1)",
  va: "rgba(190, 150, 230, 0.6)",
  hvn: "rgba(106, 169, 255, 0.95)",
  lvn: "rgba(139, 139, 136, 0.7)",
  buy: "rgba(79, 209, 197, 0.9)",
  sell: "rgba(244, 114, 182, 0.9)",
  callWall: "rgba(229, 140, 122, 0.9)",
  putWall: "rgba(156, 194, 154, 0.9)",
} as const;

/**
 * Live volume / liquidity / order-flow analysis for one instrument: the
 * profiles and pools are rebuilt from the polled candles, the order flow is
 * the live desk's (NIFTY 50 / BANK NIFTY only).
 */
export function useFlowAnalysis(key: string, chain: "NIFTY" | "BANKNIFTY" | undefined, price: number | null) {
  const today = useCandles(key, "1D").data;
  const five = useCandles(key, "5D").data;
  const daily = useCandles(key, "6M").data?.candles ?? [];
  const { desk } = useDesk();
  const flow = chain ? (desk?.indices?.[chain]?.flow ?? null) : null;
  return useMemo(() => {
    const t = today?.candles ?? [];
    const f = five?.candles ?? [];
    const px = price ?? t.at(-1)?.close ?? f.at(-1)?.close ?? null;
    if (px == null) return null;
    const step = profileStep(key, px);
    const session = splitSessions(t).at(-1) ?? [];
    const tp = volumeProfile(session, step);
    const cp = volumeProfile(f, step);
    const pools = liquidityPools(f, daily, px, step);
    const rvol = relativeVolume(f);
    const read = flowRead({ price: px, today: tp, composite: cp, pools, rvol, flow });
    const hasVol = f.some((c) => c.volume > 0);
    return { step, today: tp, composite: cp, pools, rvol, read, flow, hasVol, volumeSource: five?.volume_source ?? today?.volume_source ?? null, deskAt: desk?.generated_at ?? null };
  }, [today, five, daily, desk, flow, key, price]);
}

export type FlowAnalysis = NonNullable<ReturnType<typeof useFlowAnalysis>>;

/** Chart lines for the "Volume" and "Liquidity" layers; near-duplicates (within ~half a bin) are dropped. */
export function layerLines(a: FlowAnalysis | null, volume: boolean, liquidity: boolean): ChartLine[] {
  if (!a) return [];
  const out: ChartLine[] = [];
  const f0 = (x: number) => num(x, 0);
  if (volume && a.today) {
    out.push({ price: a.today.poc, text: `POC ${f0(a.today.poc)} · today`, color: LAYER_COLOR.poc, width: 2 });
    out.push({ price: a.today.vah, text: `VAH ${f0(a.today.vah)} · today`, color: LAYER_COLOR.va, dash: "Dash" });
    out.push({ price: a.today.val, text: `VAL ${f0(a.today.val)} · today`, color: LAYER_COLOR.va, dash: "Dash" });
  }
  if (volume && a.composite) {
    a.composite.hvn.forEach((h) => out.push({ price: h.price, text: `HVN ${f0(h.price)} · 5-day`, color: LAYER_COLOR.hvn, width: 2 }));
    a.composite.lvn.forEach((l) => out.push({ price: l.price, text: `LVN ${f0(l.price)} · thin zone`, color: LAYER_COLOR.lvn, dash: "ShortDash" }));
  }
  if (liquidity) {
    a.pools.forEach((p) =>
      out.push({
        price: p.price,
        text: `${p.side === "buy" ? "Liquidity ↑" : "Liquidity ↓"} ${f0(p.price)} · ${p.label.split(" — ")[0].toLowerCase()}`,
        color: p.side === "buy" ? LAYER_COLOR.buy : LAYER_COLOR.sell,
        width: p.strong ? 2 : 1,
        dash: "ShortDash",
      }),
    );
    const ch = a.flow?.chain;
    const L = (x: number) => `${(x / 1e5).toFixed(0)} L OI`;
    if (ch?.call_wall) out.push({ price: ch.call_wall.strike, text: `Call wall ${f0(ch.call_wall.strike)} · ${L(ch.call_wall.oi)}`, color: LAYER_COLOR.callWall, dash: "Dash", width: 2 });
    if (ch?.put_wall) out.push({ price: ch.put_wall.strike, text: `Put wall ${f0(ch.put_wall.strike)} · ${L(ch.put_wall.oi)}`, color: LAYER_COLOR.putWall, dash: "Dash", width: 2 });
  }
  const tol = a.step * 0.6;
  return out.filter((x, i) => out.slice(0, i).every((y) => Math.abs(y.price - x.price) > tol));
}

function Lines({ lines, empty }: { lines: ReadLine[]; empty: string }) {
  if (!lines.length) return <p className="text-xs text-dim">{empty}</p>;
  return (
    <ul className="space-y-2">
      {lines.map((l) => (
        <li key={l.text} className="flex gap-2 text-xs leading-relaxed text-ink-2">
          <span
            className={clsx(
              "mt-1.5 size-1.5 shrink-0 rounded-full",
              l.tone === "up" ? "bg-up" : l.tone === "down" ? "bg-down" : l.tone === "accent" ? "bg-accent" : "bg-dim",
            )}
          />
          <span>{l.text}</span>
        </li>
      ))}
    </ul>
  );
}

export function FlowPanel({ a, label, hasChain }: { a: FlowAnalysis | null; label: string; hasChain: boolean }) {
  return (
    <Panel>
      <PanelHead
        title="Order flow, volume & liquidity"
        sub={`${label} · rebuilt from live data on every refresh`}
        right={
          <span className="flex items-center gap-1.5">
            {a?.deskAt && hasChain ? <Fresh at={a.deskAt} label="Desk" /> : null}
            <Tag kind="view">read</Tag>
          </span>
        }
      />
      {!a ? (
        <p className="px-5 pb-5 text-sm text-dim">Waiting for candles…</p>
      ) : (
        <div className="grid grid-cols-1 gap-5 px-4 pb-4 sm:px-5 sm:pb-5 md:grid-cols-3">
          <section>
            <p className="eyebrow mb-2">Order flow</p>
            <Lines
              lines={a.read.flow}
              empty={hasChain ? "The live desk hasn't published order flow yet (it runs 8:47 AM – 3:35 PM)." : "Futures OI and option-writer flow are tracked for NIFTY 50 and BANK NIFTY only."}
            />
          </section>
          <section>
            <p className="eyebrow mb-2">Volume</p>
            <Lines lines={a.read.volume} empty={a.hasVol ? "Not enough candles yet." : "No volume for this instrument."} />
            {a.volumeSource ? <p className="mt-2 text-2xs text-dim">Volume = {a.volumeSource}: the index itself has no traded volume.</p> : null}
          </section>
          <section>
            <p className="eyebrow mb-2">Liquidity</p>
            <Lines lines={a.read.liquidity} empty="No resting liquidity found near price." />
            <p className="mt-2 text-2xs text-dim">* = equal highs/lows or the previous day&apos;s high/low (most stops).</p>
          </section>
        </div>
      )}
      <p className="border-t border-line px-4 py-2.5 text-2xs leading-relaxed text-dim sm:px-5">
        True order flow (bid/ask delta, footprint) needs a tick feed with trade sides, which NSE doesn&apos;t publish free — this reads positions (futures OI, option
        writers) and where volume and stops sit. Context for reading the chart, not a tested signal.
      </p>
    </Panel>
  );
}
