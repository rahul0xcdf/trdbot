"use client";
import clsx from "clsx";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { LIVENESS_TONE } from "@/lib/engine-types";
import { useLive } from "@/lib/live";
import { control, useEngine, useTermPrefs } from "@/lib/term-data";
import { Dot, Pill, Seg, type Tone } from "./kit";

export const TERM_NAV = [
  { href: "/terminal/overview", label: "Overview", key: "F1" },
  { href: "/terminal", label: "Live Terminal", key: "F2" },
  { href: "/terminal/structure", label: "Market Structure", key: "F3" },
  { href: "/terminal/liquidity", label: "Liquidity Map", key: "F4" },
  { href: "/terminal/profile", label: "Volume Profile", key: "F5" },
  { href: "/terminal/chain", label: "Options Chain", key: "F6" },
  { href: "/terminal/options", label: "Options Analytics", key: "F7" },
  { href: "/terminal/flow", label: "Order Flow", key: "F8" },
  { href: "/terminal/signals", label: "Signals", key: "F9" },
  { href: "/terminal/strategies", label: "Strategies", key: "" },
  { href: "/terminal/paper", label: "Paper Trading", key: "" },
  { href: "/terminal/backtest", label: "Backtesting", key: "" },
  { href: "/terminal/reports", label: "Reports", key: "" },
  { href: "/terminal/news", label: "News & Events", key: "" },
  { href: "/terminal/performance", label: "Performance", key: "" },
  { href: "/terminal/settings", label: "Settings", key: "" },
  { href: "/control", label: "Engine Control", key: "" },
] as const;

const toneMap: Record<string, Tone> = { up: "up", down: "down", accent: "warn", neutral: "neutral" };

function Clock() {
  const [t, setT] = useState<string>("");
  useEffect(() => {
    const tick = () =>
      setT(new Date().toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);
  return <span className="num text-t-ink">{t} IST</span>;
}

function FeedMode() {
  const mode = useLive((s) => s.mode);
  const lag = useLive((s) => s.lagMs);
  if (mode === "off") return null;
  return (
    <span className="text-t-dim" title={mode === "stream" ? "every tick streamed from the engine on this laptop" : "latest tick polled every 1.5 s (hosted site / engine stream unavailable)"}>
      PRICES <b className={mode === "stream" ? "text-t-up" : "text-t-warn"}>{mode === "stream" ? `STREAM${lag != null ? ` ${lag}ms` : ""}` : "POLL 1.5s"}</b>
    </span>
  );
}

export function TermShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { status } = useEngine(false, 10_000);
  const hb = status?.heartbeat;
  const { instrument, setInstrument } = useTermPrefs();
  const [msg, setMsg] = useState<string | null>(null);
  const live = status?.status ?? "NOT CONNECTED";
  const feeds = Object.values(hb?.instruments ?? {}).map((i) => i.data_status);
  const feed = hb ? (hb.mode === "research" ? "RESEARCH" : feeds.length && feeds.every((d) => d === "LIVE") ? "LIVE" : feeds[0] ?? "—") : "—";
  const paper = (hb as unknown as { paper?: { open: number; circuit_breaker: boolean; trades_today: number } })?.paper;
  const togglePause = async () => {
    const r = await control(hb?.paused ? "resume" : "pause");
    setMsg(r.ok ? (hb?.paused ? "resumed" : "paused") : r.data?.error ?? "failed");
    setTimeout(() => setMsg(null), 4000);
  };
  return (
    <div className="term min-h-dvh">
      <header className="sticky top-0 z-40 flex h-9 items-center gap-3 overflow-x-auto border-b border-t-line bg-[#070707] px-3 text-[12px] whitespace-nowrap">
        <Link href="/terminal" className="font-bold tracking-tight text-t-warn">
          TRDBOT<span className="text-t-dim">·TERMINAL</span>
        </Link>
        <span className="flex items-center gap-1.5" title={status?.detail}>
          <Dot tone={toneMap[LIVENESS_TONE[live]]} /> <span className="text-t-dim">ENGINE</span> <b className="num">{live}</b>
        </span>
        <span className="flex items-center gap-1.5" title="Data status of the instruments' decision timeframes">
          <span className="text-t-dim">FEED</span>
          <Pill tone={feed === "LIVE" ? "up" : feed === "RESEARCH" || feed === "DELAYED" ? "warn" : "down"}>{feed}</Pill>
        </span>
        <span className="flex items-center gap-1.5">
          <span className="text-t-dim">MKT</span> <b className="num uppercase">{hb?.market_phase ?? "—"}</b>
        </span>
        <Clock />
        <Seg value={instrument} options={[{ value: "NIFTY", label: "NIFTY" }, { value: "SENSEX", label: "SENSEX" }]} onChange={setInstrument} />
        <span className="flex items-center gap-1.5" title="Paper trading only — no broker orders exist in this system">
          <span className="text-t-dim">PAPER</span>
          {paper ? (
            <span className="num">
              {paper.open} open · {paper.trades_today} today{paper.circuit_breaker ? <b className="text-t-down"> · BREAKER</b> : null}
            </span>
          ) : (
            <span className="text-t-dim">—</span>
          )}
          {hb?.paused ? <Pill tone="warn">paused</Pill> : null}
        </span>
        <button type="button" onClick={togglePause} disabled={!hb} className="ml-auto border border-t-line-2 px-2 py-0.5 text-[11px] hover:bg-t-hover disabled:opacity-40" title="Pause / resume new paper entries and setup alerts (local engine control)">
          {hb?.paused ? "RESUME ENTRIES" : "PAUSE ENTRIES"}
        </button>
        {msg ? <span className="text-t-warn">{msg}</span> : null}
        <FeedMode />
        <Link href="/" className="text-t-dim hover:text-t-ink">
          classic ↗
        </Link>
      </header>
      <div className="flex">
        <nav className="sticky top-9 hidden h-[calc(100dvh-36px)] w-44 shrink-0 overflow-y-auto border-r border-t-line bg-[#070707] py-1 lg:block">
          {TERM_NAV.map((n) => {
            const on = n.href === "/terminal" ? path === "/terminal" : path?.startsWith(n.href);
            return (
              <Link key={n.href} href={n.href} className={clsx("flex items-center justify-between px-3 py-1 text-[12px]", on ? "bg-t-line-2 text-t-warn" : "text-t-dim hover:bg-t-hover hover:text-t-ink")}>
                <span>{n.label}</span>
                <span className="num text-[10px] text-t-faint">{n.key}</span>
              </Link>
            );
          })}
        </nav>
        <div className="min-w-0 flex-1">
          <nav className="flex gap-1 overflow-x-auto border-b border-t-line bg-[#070707] px-2 py-1 lg:hidden">
            {TERM_NAV.map((n) => {
              const on = n.href === "/terminal" ? path === "/terminal" : path?.startsWith(n.href);
              return (
                <Link key={n.href} href={n.href} className={clsx("px-2 py-0.5 text-[11px] whitespace-nowrap", on ? "bg-t-line-2 text-t-warn" : "text-t-dim")}>
                  {n.label}
                </Link>
              );
            })}
          </nav>
          <main className="p-2">{children}</main>
        </div>
      </div>
    </div>
  );
}
