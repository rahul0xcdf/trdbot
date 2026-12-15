"use client";
import { useEffect, useRef, useState } from "react";
import { useLive } from "@/lib/live";
import type { Any } from "@/lib/term-data";
import { livePrice } from "../term/LiveQuote";
import { Chip, clsx } from "../ui";

export const n0 = (x: number | null | undefined) => (x == null ? "—" : Math.round(x).toLocaleString("en-IN"));
export const n2 = (x: number | null | undefined) =>
  x == null ? "—" : x.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const tIst = (v: string | null | undefined) =>
  v ? new Date(v).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }) : "—";
export const dIst = (v: string | null | undefined) =>
  v ? new Date(v).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" }) : "—";
export const money = (x: number | null | undefined) =>
  x == null ? "—" : `${x >= 0 ? "+" : "−"}₹${Math.abs(Math.round(x)).toLocaleString("en-IN")}`;

/** Big index price card fed by the live tick stream (falls back to the engine's published price). */
export function PriceCard({ k, inst, on, onClick }: { k: string; inst: Any; on: boolean; onClick: () => void }) {
  const tick = useLive((s) => s.ticks[k]);
  const { price, live } = livePrice(inst, tick);
  const prev = inst?.prev_close as number | undefined;
  const chg = price != null && prev ? price - prev : null;
  const pct = chg != null && prev ? (chg / prev) * 100 : null;
  const last = useRef<number | null>(null);
  const [flash, setFlash] = useState("");
  useEffect(() => {
    if (price == null) return;
    if (last.current != null && price !== last.current) {
      setFlash(price > last.current ? "flash-up" : "flash-down");
      const id = setTimeout(() => setFlash(""), 600);
      last.current = price;
      return () => clearTimeout(id);
    }
    last.current = price;
  }, [price]);
  const b = inst?.plan?.bias?.label;
  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx("panel press flex min-w-0 flex-1 flex-col gap-1 p-4 text-left sm:p-5", on ? "shadow-[inset_0_0_0_1px_var(--color-accent-line)]" : "opacity-80 hover:opacity-100")}
    >
      <span className="flex items-center gap-2 text-xs text-ink-2">
        {k === "NIFTY" ? "NIFTY 50" : k}
        {live ? (
          <span className="inline-flex items-center gap-1 text-up">
            <span className="live-dot size-1.5 rounded-full bg-up" /> live
          </span>
        ) : (
          <span className="text-dim">{String(inst?.status ?? "—").toLowerCase()}</span>
        )}
        {b ? <Chip tone={b === "BULLISH" ? "up" : b === "BEARISH" ? "down" : "accent"} className="ml-auto">{b === "RANGE" ? "two-sided" : b.toLowerCase()}</Chip> : null}
      </span>
      <span className={clsx("num text-[34px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[42px]", flash)}>{n2(price)}</span>
      <span className={clsx("num text-sm", (chg ?? 0) >= 0 ? "text-up" : "text-down")}>
        {chg == null ? "—" : `${chg >= 0 ? "+" : ""}${n2(chg)} (${pct! >= 0 ? "+" : ""}${pct!.toFixed(2)}%)`}
      </span>
      <span className="truncate text-xs text-dim" title={inst?.decision?.headline}>{inst?.decision?.headline ?? ""}</span>
    </button>
  );
}

/** Paper trades as rows: entry → exit with P&L (the same rows the chart marks). */
export function TradeList({ rows, empty = "No trades yet today." }: { rows: Any[]; empty?: string }) {
  if (!rows.length) return <p className="px-4 pb-5 text-sm text-dim sm:px-5">{empty}</p>;
  return (
    <ul className="divide-y divide-line">
      {rows.map((p) => {
        const long = p.direction === "BULLISH";
        const net = p.status === "open" ? p.unrealized : p.net;
        return (
          <li key={p.id} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 px-4 py-3 sm:px-5">
            <Chip tone={long ? "up" : "down"}>{long ? "CE" : "PE"}</Chip>
            <span className="min-w-0">
              <span className="block truncate text-sm text-ink">
                {p.instrument} · {String(p.strategy ?? "").replaceAll("_", " ").toLowerCase()}
              </span>
              <span className="num block text-xs text-dim">
                {dIst(p.opened_at)} {tIst(p.opened_at)} entry {n0(p.entry_spot)} · SL {n0(p.stop_spot)} · T1 {n0(p.target_spot)}
                {p.closed_at ? ` → ${tIst(p.closed_at)} ${p.exit_reason ?? ""} ${n0(p.exit_spot)}` : " · open"}
              </span>
            </span>
            <span className={clsx("num text-right text-sm", (net ?? 0) >= 0 ? "text-up" : "text-down")}>
              {money(net)}
              <span className="block text-2xs text-dim">{p.status === "open" ? "unrealised" : "net"}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}
