"use client";
import clsx from "clsx";
import { Box, fmt, Pill, timeIst, Tip, Unavailable } from "@/components/term/kit";
import { useEngine, useTermPrefs, type Any } from "@/lib/term-data";

const SIDE_COLS = [
  ["oi", "OI", 0], ["chg_oi", "ΔOI", 0], ["volume", "Vol", 0], ["iv", "IV", 1], ["delta", "Δ", 2], ["gamma", "Γ", 4],
  ["theta", "Θ", 1], ["vega", "Vega", 1], ["bid", "Bid", 2], ["ask", "Ask", 2], ["ltp", "LTP", 2],
] as const;
const TIP: Record<string, string> = { IV: "IV", "Δ": "Delta", "Γ": "Gamma", "Θ": "Theta", Vega: "Vega" };

export default function OptionsChain() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(false, 15_000, instrument);
  const a: Any = state?.instruments?.[instrument]?.options;
  if (!a) return <Box title="Options chain"><Unavailable what="No option chain" why="the engine has no chain for this instrument (needs a provider with an option chain; NSE fallback covers NIFTY only)" /></Box>;
  const strikes = Array.from(new Set((a.rows as Any[]).map((r) => r.strike))).sort((x, y) => (x as number) - (y as number)) as number[];
  const get = (k: number, kind: string) => (a.rows as Any[]).find((r) => r.strike === k && r.kind === kind) ?? {};
  const cols = SIDE_COLS;
  return (
    <Box
      title={`${instrument} chain · expiry ${a.expiry} (${a.dte} d)`}
      bodyClass="p-0"
      right={<><Pill tone={a.status === "LIVE" ? "up" : "warn"}>{a.status}</Pill><span className="text-t-dim">{a.source} · {timeIst(a.t)} · spot {fmt(a.spot, 2)}</span></>}
    >
      <div className="overflow-auto">
        <table className="w-full border-collapse text-[11.5px]">
          <thead className="sticky top-0 bg-t-panel-2 text-t-dim">
            <tr>
              <th colSpan={cols.length} className="border-b border-t-line py-1 text-center text-t-up">CALLS</th>
              <th className="border-b border-t-line px-2">Strike</th>
              <th colSpan={cols.length} className="border-b border-t-line py-1 text-center text-t-down">PUTS</th>
            </tr>
            <tr>
              {[...cols].reverse().map(([k, l]) => <th key={`c${k}`} className="border-b border-t-line px-1.5 text-right font-medium">{TIP[l] ? <Tip term={TIP[l]}>{l}</Tip> : l}</th>)}
              <th className="border-b border-t-line px-2" />
              {cols.map(([k, l]) => <th key={`p${k}`} className="border-b border-t-line px-1.5 text-right font-medium">{TIP[l] ? <Tip term={TIP[l]}>{l}</Tip> : l}</th>)}
            </tr>
          </thead>
          <tbody>
            {strikes.map((k) => {
              const c = get(k, "CE");
              const p = get(k, "PE");
              const atm = k === a.atm_strike;
              return (
                <tr key={k} className={clsx("hover:bg-t-hover", atm && "bg-t-warn/10")}>
                  {[...cols].reverse().map(([f, , d]) => (
                    <td key={`c${f}`} className={clsx("num border-b border-t-line/50 px-1.5 py-[2px] text-right", c.moneyness === "ITM" && "bg-t-up/5", f === "chg_oi" && (c[f] ?? 0) < 0 && "text-t-down")}>{c[f] == null ? "—" : fmt(c[f], d)}</td>
                  ))}
                  <td className={clsx("num border-x border-b border-t-line px-2 text-center font-bold", atm ? "text-t-warn" : "text-t-ink")}>{fmt(k)}</td>
                  {cols.map(([f, , d]) => (
                    <td key={`p${f}`} className={clsx("num border-b border-t-line/50 px-1.5 py-[2px] text-right", p.moneyness === "ITM" && "bg-t-down/5", f === "chg_oi" && (p[f] ?? 0) < 0 && "text-t-down")}>{p[f] == null ? "—" : fmt(p[f], d)}</td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="border-t border-t-line px-2 py-1 text-[11px] text-t-faint">
        Quotes as published by the source; IV and Greeks are the engine&apos;s own model (Black-76 with carry from the future when known); vendor IV kept for comparison. Theta per calendar day, vega per vol point. ITM shaded. ATM highlighted.
      </div>
    </Box>
  );
}
