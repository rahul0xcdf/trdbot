"use client";
import Link from "next/link";
import { useMemo } from "react";
import { useEngine, useView, type Any } from "@/lib/term-data";
import { Empty, Kv, PageHeader, Panel, PanelHead, Tag, clsx } from "../ui";
import { TradeList, dIst, money } from "./common";

/** Trades: the engine's paper book — open positions, today, and the full history with P&L. */
export function TradesPage() {
  const light = useEngine(false, 10_000);
  const paper = useView("paper", { limit: 300 }, 30_000);
  const p = light.state?.paper ?? {};
  const rows: Any[] = (paper.data?.positions?.rows ?? []) as Any[];
  const days: Any[] = (paper.data?.days?.rows ?? []) as Any[];
  const closed = rows.filter((r) => r.status !== "open");
  const stats = useMemo(() => {
    const nets = closed.map((r) => Number(r.net ?? 0));
    const wins = nets.filter((x) => x > 0);
    return { n: nets.length, wins: wins.length, total: nets.reduce((a, b) => a + b, 0) };
  }, [closed]);
  return (
    <>
      <PageHeader kicker="Trades" title="Paper trades" right={<Tag kind="engine">no broker orders</Tag>}>
        Every entry and exit the engine took, with the option premium it paid and received. Signals, strategies, backtests and
        performance in detail: <Link href="/terminal/signals" className="text-accent">terminal</Link>.
      </PageHeader>
      <div className="flex flex-col gap-4 lg:gap-5">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3 lg:gap-5">
          <Panel className="p-4 sm:p-5">
            <p className="text-xs text-dim">Today</p>
            <p className={clsx("num mt-1 text-[28px] font-semibold", (p.day?.realized ?? 0) >= 0 ? "text-up" : "text-down")}>{money(p.day?.realized ?? 0)}</p>
            <p className="text-xs text-dim">{p.day?.trades ?? 0} trade(s){p.day?.circuit_breaker ? " · circuit breaker on" : ""}</p>
          </Panel>
          <Panel className="p-4 sm:p-5">
            <p className="text-xs text-dim">All closed trades</p>
            <p className={clsx("num mt-1 text-[28px] font-semibold", stats.total >= 0 ? "text-up" : "text-down")}>{money(stats.total)}</p>
            <p className="text-xs text-dim">{stats.n} trades · {stats.n ? Math.round((100 * stats.wins) / stats.n) : 0}% winners</p>
          </Panel>
          <Panel className="p-4 sm:p-5">
            <p className="text-xs text-dim">Open now</p>
            <p className="num mt-1 text-[28px] font-semibold text-ink">{(p.open ?? []).length}</p>
            <p className="text-xs text-dim">unrealised {money(p.unrealized ?? 0)}</p>
          </Panel>
        </div>
        <Panel>
          <PanelHead title="Open positions" />
          <TradeList rows={(p.open ?? []) as Any[]} empty="No open position." />
        </Panel>
        <Panel>
          <PanelHead title="History" sub="Newest first · from 15 Dec stops and targets are checked on every live tick" />
          {paper.data?.positions?.available === false ? (
            <Empty title="Trade history unavailable">{paper.data?.positions?.note}</Empty>
          ) : (
            <TradeList rows={rows} empty="No paper trades yet." />
          )}
        </Panel>
        {days.length ? (
          <Panel>
            <PanelHead title="By day" />
            <dl className="px-4 pb-4 sm:px-5">
              {days.slice(0, 15).map((d) => (
                <Kv key={d.day} k={dIst(d.day)} v={<span className={(d.realized ?? 0) >= 0 ? "text-up" : "text-down"}>{money(d.realized)} · {d.trades} trade(s)</span>} />
              ))}
            </dl>
          </Panel>
        ) : null}
      </div>
    </>
  );
}
