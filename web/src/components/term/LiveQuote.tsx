"use client";
import clsx from "clsx";
import { useEffect, useRef, useState } from "react";
import { useLive } from "@/lib/live";
import type { Any } from "@/lib/term-data";
import { fmt } from "./kit";

/** Live price of an index: the newest stream tick if it is newer than the engine's published price. */
export function livePrice(inst: Any, tick?: { p: number; t: number } | null): { price: number | null; t: number | null; live: boolean } {
  const pubT = inst?.price_at ? new Date(inst.price_at).getTime() : inst?.t ? new Date(inst.t).getTime() : 0;
  if (tick && tick.t >= pubT - 1000) return { price: tick.p, t: tick.t, live: true };
  return { price: inst?.price ?? null, t: pubT || null, live: false };
}

export function LiveQuote({ k, inst, big = false, on, onClick }: { k: string; inst: Any; big?: boolean; on?: boolean; onClick?: () => void }) {
  const tick = useLive((s) => s.ticks[k]);
  const { price, live } = livePrice(inst, tick);
  const prev = inst?.prev_close as number | undefined;
  const chg = price != null && prev ? price - prev : null;
  const pct = chg != null && prev ? (chg / prev) * 100 : null;
  const last = useRef<number | null>(null);
  const [flash, setFlash] = useState<"up" | "down" | null>(null);
  useEffect(() => {
    if (price == null) return;
    if (last.current != null && price !== last.current) {
      setFlash(price > last.current ? "up" : "down");
      const id = setTimeout(() => setFlash(null), 250);
      last.current = price;
      return () => clearTimeout(id);
    }
    last.current = price;
  }, [price]);
  const plan = inst?.plan?.bias?.label;
  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx("flex min-w-0 flex-1 items-center justify-between gap-3 border px-3 py-2 text-left", on ? "border-t-warn bg-[#14110b]" : "border-t-line hover:bg-t-hover")}
    >
      <span className="min-w-0">
        <span className="block text-[11px] tracking-wider text-t-dim">
          {k} {live ? <span className="text-t-up">● LIVE</span> : <span className="text-t-faint">{inst?.status ?? "—"}</span>}
        </span>
        <span className={clsx("num block font-bold transition-colors", big ? "text-[28px] leading-8" : "text-[18px]", flash === "up" ? "text-t-up" : flash === "down" ? "text-t-down" : "text-t-ink")}>
          {fmt(price, 2)}
        </span>
        <span className={clsx("num text-[12px]", (chg ?? 0) >= 0 ? "text-t-up" : "text-t-down")}>
          {chg == null ? "—" : `${chg >= 0 ? "+" : ""}${fmt(chg, 2)} (${pct! >= 0 ? "+" : ""}${pct!.toFixed(2)}%)`}
        </span>
      </span>
      <span className="text-right text-[11px]">
        {plan ? (
          <span className={clsx("block font-bold", plan === "BULLISH" ? "text-t-up" : plan === "BEARISH" ? "text-t-down" : "text-t-warn")}>
            {plan === "RANGE" ? "TWO-SIDED" : plan}
          </span>
        ) : null}
        <span className="block max-w-[180px] truncate text-t-dim" title={inst?.decision?.headline}>
          {inst?.decision?.headline ?? ""}
        </span>
      </span>
    </button>
  );
}
