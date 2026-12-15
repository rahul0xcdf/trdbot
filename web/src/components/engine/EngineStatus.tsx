"use client";
import clsx from "clsx";
import Link from "next/link";
import { useEngineStatus } from "@/lib/engine-client";
import { fmtAge, type Liveness } from "@/lib/engine-types";

const DOT: Record<Liveness, string> = {
  RUNNING: "bg-up live-dot",
  STARTING: "bg-accent live-dot",
  STALE: "bg-accent",
  ERROR: "bg-down",
  OFFLINE: "bg-down",
  STOPPED: "bg-faint",
  "NOT CONNECTED": "bg-faint",
};

export function LivenessDot({ status, className }: { status: Liveness | undefined; className?: string }) {
  return <span className={clsx("size-1.5 shrink-0 rounded-full", status ? DOT[status] : "bg-faint", className)} />;
}

/** Header pill on every page: is the local engine alive? Links to /engine. */
export function EngineStatusPill({ compact = false }: { compact?: boolean }) {
  const { status } = useEngineStatus();
  const s = status?.status;
  const hb = status?.heartbeat;
  const label =
    !status ? "Engine …"
    : s === "RUNNING" ? `Engine ${hb?.paused ? "paused" : hb?.mode === "live" ? "live" : "research"}`
    : s === "STALE" ? `Engine silent ${fmtAge(status.age_s ?? 0)}`
    : s === "NOT CONNECTED" ? "Engine not connected"
    : `Engine ${s?.toLowerCase()}`;
  return (
    <Link
      href="/control"
      title={status?.detail ?? "Local engine status"}
      className={clsx(
        "press inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs whitespace-nowrap",
        s === "OFFLINE" || s === "ERROR" ? "border-[#e58c7a40] text-down" : s === "STALE" || s === "STARTING" ? "border-accent-line text-accent" : "border-line text-ink-2 hover:text-ink",
        compact && "px-2 py-0.5 text-2xs",
      )}
    >
      <LivenessDot status={s} />
      <span suppressHydrationWarning>{label}</span>
    </Link>
  );
}
