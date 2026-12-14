"use client";
/**
 * Terminal component kit — dense, square, monospaced numbers, green / red / grey / amber.
 * Missing data is always shown as "—" with the reason (never as 0).
 */
import clsx from "clsx";
import { type ReactNode, useState } from "react";
import { GLOSSARY } from "@/lib/glossary";

export type Tone = "up" | "down" | "warn" | "info" | "neutral";

export const TONE_TEXT: Record<Tone, string> = {
  up: "text-t-up",
  down: "text-t-down",
  warn: "text-t-warn",
  info: "text-t-info",
  neutral: "text-t-dim",
};

export function dirTone(x: string | null | undefined): Tone {
  const s = (x ?? "").toUpperCase();
  if (/BUY CE|BULL|UP\b|LONG|PROMOTED|LIVE|RUNNING|SENT|OPEN\b/.test(s)) return "up";
  if (/BUY PE|BEAR|DOWN\b|SHORT|REJECTED|ERROR|OFFLINE|FAILED|LOST/.test(s)) return "down";
  if (/WAIT|DELAYED|STALE|WARN|DEVELOPING|CONFIRMED|WATCH|INSUFFICIENT|UNVALIDATED|PAUSED|STARTING/.test(s)) return "warn";
  return "neutral";
}

export function signTone(x: number | null | undefined): Tone {
  return x == null || x === 0 ? "neutral" : x > 0 ? "up" : "down";
}

export function fmt(x: number | null | undefined, d = 0): string {
  if (x == null || Number.isNaN(x)) return "—";
  return x.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function fmtSigned(x: number | null | undefined, d = 2, suffix = ""): string {
  if (x == null || Number.isNaN(x)) return "—";
  return `${x > 0 ? "+" : ""}${fmt(x, d)}${suffix}`;
}

export function timeIst(v: string | number | null | undefined, sec = false): string {
  if (v == null) return "—";
  const d = typeof v === "number" ? new Date(v * (v < 1e12 ? 1000 : 1)) : new Date(v);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: sec ? "2-digit" : undefined, hour12: false });
}

/** "10 Dec 11:00" in IST, whatever zone the timestamp was serialised in (Postgres sends UTC). */
export function dateTimeIst(v: string | number | null | undefined, sec = false): string {
  if (v == null || v === "") return "—";
  const d = typeof v === "number" ? new Date(v * (v < 1e12 ? 1000 : 1)) : new Date(v);
  if (Number.isNaN(d.getTime())) return "—";
  return `${d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" })} ${timeIst(v, sec)}`;
}

export function dateIst(v: string | null | undefined): string {
  if (!v) return "—";
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" });
}

export function N({ v, d = 0, tone, signed: s, suffix = "", className }: { v: number | null | undefined; d?: number; tone?: Tone; signed?: boolean; suffix?: string; className?: string }) {
  return (
    <span className={clsx("num", tone && TONE_TEXT[tone], className)}>{s ? fmtSigned(v, d, suffix) : v == null ? "—" : `${fmt(v, d)}${suffix}`}</span>
  );
}

export function Pill({ children, tone = "neutral", title, className }: { children: ReactNode; tone?: Tone; title?: string; className?: string }) {
  const cls: Record<Tone, string> = {
    up: "border-t-up/40 text-t-up bg-t-up/10",
    down: "border-t-down/40 text-t-down bg-t-down/10",
    warn: "border-t-warn/40 text-t-warn bg-t-warn/10",
    info: "border-t-info/40 text-t-info bg-t-info/10",
    neutral: "border-t-line-2 text-t-dim",
  };
  return (
    <span title={title} className={clsx("inline-flex items-center gap-1 border px-1.5 py-px text-[11px] leading-4 whitespace-nowrap uppercase tracking-wide", cls[tone], className)}>
      {children}
    </span>
  );
}

export function Dot({ tone = "neutral" }: { tone?: Tone }) {
  const c: Record<Tone, string> = { up: "bg-t-up", down: "bg-t-down", warn: "bg-t-warn", info: "bg-t-info", neutral: "bg-t-faint" };
  return <span className={clsx("inline-block size-1.5 rounded-full", c[tone])} />;
}

/** Glossary tooltip: hover / focus the dotted label to read what the metric means. */
export function Tip({ term, children, text }: { term: string; children?: ReactNode; text?: string }) {
  const [open, setOpen] = useState(false);
  const body = text ?? GLOSSARY[term];
  if (!body) return <>{children ?? term}</>;
  return (
    <span className="relative inline-flex" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      {/* a focusable span, not a <button>: Tips sit inside clickable rows that are buttons themselves */}
      <span tabIndex={0} className="cursor-help border-b border-dotted border-t-faint text-left" onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} aria-label={`${term}: ${body}`}>
        {children ?? term}
      </span>
      {open ? (
        <span role="tooltip" className="absolute top-full left-0 z-50 mt-1 w-64 border border-t-line-2 bg-[#141414] p-2 text-[11.5px] leading-snug font-normal normal-case tracking-normal text-t-ink shadow-xl">
          <b className="text-t-warn">{term}</b> — {body}
        </span>
      ) : null}
    </span>
  );
}

export function Box({ title, right, children, className, bodyClass, tip }: { title: ReactNode; right?: ReactNode; children: ReactNode; className?: string; bodyClass?: string; tip?: string }) {
  return (
    <section className={clsx("flex min-w-0 flex-col border border-t-line bg-t-panel", className)}>
      <header className="flex h-7 shrink-0 items-center gap-2 border-b border-t-line bg-t-panel-2 px-2 text-[11px] font-semibold tracking-[0.08em] text-t-dim uppercase">
        <span className="truncate">{tip ? <Tip term={tip}>{title}</Tip> : title}</span>
        <span className="ml-auto flex items-center gap-2 font-normal normal-case tracking-normal">{right}</span>
      </header>
      <div className={clsx("min-h-0 flex-1", bodyClass ?? "p-2")}>{children}</div>
    </section>
  );
}

export function KV({ k, v, tip }: { k: ReactNode; v: ReactNode; tip?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-t-line/60 py-[3px] last:border-0">
      <span className="text-t-dim">{tip ? <Tip term={tip}>{k}</Tip> : k}</span>
      <span className="text-right">{v}</span>
    </div>
  );
}

export function Unavailable({ what, why }: { what?: string; why?: string | null }) {
  return (
    <div className="p-3 text-[12px] text-t-dim">
      <span className="text-t-warn">{what ?? "Unavailable"}</span>
      {why ? <span> — {why}</span> : null}
    </div>
  );
}

export function Table({ head, rows, className, dense = true }: { head: ReactNode[]; rows: ReactNode[][]; className?: string; dense?: boolean }) {
  return (
    <div className={clsx("overflow-auto", className)}>
      <table className="w-full border-collapse text-[12px]">
        <thead className="sticky top-0 z-10 bg-t-panel-2">
          <tr>
            {head.map((h, i) => (
              <th key={i} className={clsx("border-b border-t-line px-2 text-left font-medium whitespace-nowrap text-t-dim", dense ? "py-1" : "py-1.5")}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="hover:bg-t-hover">
              {r.map((c, j) => (
                <td key={j} className={clsx("border-b border-t-line/50 px-2 whitespace-nowrap", dense ? "py-[3px]" : "py-1.5")}>
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Small inline SVG line chart (time series already computed by the engine). */
export function MiniLine({ data, height = 80, tone = "info", yFmt }: { data: [number, number | null][]; height?: number; tone?: Tone; yFmt?: (v: number) => string }) {
  const pts = data.filter((p): p is [number, number] => p[1] != null);
  if (pts.length < 2) return <Unavailable what="Not enough points" />;
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => p[1]);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const W = 400;
  const sx = (x: number) => ((x - x0) / (x1 - x0 || 1)) * W;
  const sy = (y: number) => height - 4 - ((y - y0) / (y1 - y0 || 1)) * (height - 8);
  const col = { up: "#4fbf7f", down: "#e5604f", warn: "#e0a95b", info: "#7fa7d9", neutral: "#8a8a85" }[tone];
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${height}`} className="h-auto w-full" preserveAspectRatio="none">
        <polyline fill="none" stroke={col} strokeWidth="1.5" points={pts.map((p) => `${sx(p[0])},${sy(p[1])}`).join(" ")} />
      </svg>
      <div className="num absolute top-0 right-1 text-[10px] text-t-dim">{yFmt ? yFmt(y1) : fmt(y1, 2)}</div>
      <div className="num absolute right-1 bottom-0 text-[10px] text-t-dim">{yFmt ? yFmt(y0) : fmt(y0, 2)}</div>
    </div>
  );
}

/** Horizontal bars (e.g. volume profile, GEX by strike). */
export function HBars({ rows, height = 220, mark }: { rows: { y: number; v: number; tone?: Tone; label?: string }[]; height?: number; mark?: { y: number; label: string; tone?: Tone }[] }) {
  if (!rows.length) return <Unavailable what="No data" />;
  const ys = rows.map((r) => r.y);
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const vmax = Math.max(...rows.map((r) => Math.abs(r.v))) || 1;
  const neg = rows.some((r) => r.v < 0);
  const W = 300;
  const bh = Math.max(height / Math.max(rows.length, 1) - 1, 1);
  const sy = (y: number) => height - ((y - y0) / (y1 - y0 || 1)) * (height - bh) - bh;
  const col = (t?: Tone) => ({ up: "#4fbf7f", down: "#e5604f", warn: "#e0a95b", info: "#7fa7d9", neutral: "#5a5a57" })[t ?? "neutral"];
  const zero = neg ? W / 2 : 0;
  return (
    <svg viewBox={`0 0 ${W} ${height}`} className="h-auto w-full">
      {rows.map((r, i) => {
        const w = (Math.abs(r.v) / vmax) * (neg ? W / 2 : W);
        return <rect key={i} x={r.v < 0 ? zero - w : zero} y={sy(r.y)} width={w} height={bh} fill={col(r.tone)} opacity={0.8} />;
      })}
      {(mark ?? []).map((m, i) => (
        <g key={i}>
          <line x1={0} x2={W} y1={sy(m.y) + bh / 2} y2={sy(m.y) + bh / 2} stroke={col(m.tone)} strokeDasharray="3 3" />
          <text x={W - 2} y={sy(m.y) - 2} textAnchor="end" fontSize="9" fill={col(m.tone)}>
            {m.label}
          </text>
        </g>
      ))}
    </svg>
  );
}

export function Seg<T extends string>({ value, options, onChange }: { value: T; options: { value: T; label: ReactNode }[]; onChange: (v: T) => void }) {
  return (
    <div className="inline-flex border border-t-line-2">
      {options.map((o) => (
        <button key={o.value} type="button" onClick={() => onChange(o.value)} className={clsx("px-2 py-0.5 text-[11px]", o.value === value ? "bg-t-line-2 text-t-ink" : "text-t-dim hover:text-t-ink")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Btn({ children, onClick, tone = "neutral", disabled, title, busy }: { children: ReactNode; onClick?: () => void; tone?: Tone; disabled?: boolean; title?: string; busy?: boolean }) {
  const cls: Record<Tone, string> = {
    up: "border-t-up/50 text-t-up hover:bg-t-up/10",
    down: "border-t-down/50 text-t-down hover:bg-t-down/10",
    warn: "border-t-warn/50 text-t-warn hover:bg-t-warn/10",
    info: "border-t-info/50 text-t-info hover:bg-t-info/10",
    neutral: "border-t-line-2 text-t-ink hover:bg-t-hover",
  };
  return (
    <button type="button" title={title} onClick={onClick} disabled={disabled || busy} className={clsx("border px-2.5 py-1 text-[12px] disabled:opacity-40", cls[tone])}>
      {busy ? "…" : children}
    </button>
  );
}
