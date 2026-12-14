"use client";
import { useState } from "react";
import { Box, dirTone, N, Pill, Table, timeIst, Unavailable, dateTimeIst } from "@/components/term/kit";
import { Evidence, Gates } from "@/components/term/panels";
import { useEngine, useView, type Any } from "@/lib/term-data";

export default function Signals() {
  const { state } = useEngine(false, 10_000);
  const hist = useView("signals", { limit: 300 }, 30_000);
  const [open, setOpen] = useState<string | null>(null);
  const all: Any[] = Object.values(state?.instruments ?? {}).flatMap((s: Any) => s.decision?.signals ?? []);
  return (
    <div className="space-y-2">
      <Box title="Live signals (current evaluation)" bodyClass="p-0">
        {!all.length ? <Unavailable what="No setups in progress" why="strategies report WATCH / DEVELOPING / CONFIRMED setups here as they form" /> : (
          <div>
            {all.map((s) => (
              <div key={s.id} className="border-b border-t-line">
                <button type="button" onClick={() => setOpen(open === s.id ? null : s.id)} className="grid w-full grid-cols-[70px_minmax(0,1.4fr)_80px_110px_repeat(4,70px)_minmax(0,2fr)] items-center gap-2 px-2 py-1 text-left text-[12px] hover:bg-t-hover">
                  <b>{s.instrument}</b>
                  <span className="truncate">{s.strategy.replaceAll("_", " ").toLowerCase()}</span>
                  <span className={s.direction === "BULLISH" ? "text-t-up" : "text-t-down"}>{s.direction}</span>
                  <Pill tone={dirTone(s.state)}>{s.state}</Pill>
                  <N v={s.entry} /> <N v={s.stop_loss?.price} tone="down" /> <N v={s.targets?.[0]?.price} tone="up" /> <N v={s.risk_reward} d={2} />
                  <span className="truncate text-t-dim">{s.reasons?.[0]}</span>
                </button>
                {open === s.id ? (
                  <div className="grid gap-3 bg-t-panel-2 p-2 md:grid-cols-2">
                    <div>
                      <div className="mb-1 text-[11px] text-t-dim">TRIGGER: {s.trigger}</div>
                      <div className="mb-1 text-[11px] text-t-dim">VALIDATION: {s.validation_detail}</div>
                      <div className="mb-1 text-[11px]">CONFIRMATION: {(s.confirmation ?? []).map((c: Any) => `${c.done ? "✓" : "·"} ${c.item}`).join("  ")}</div>
                      <Gates gates={s.gates} />
                    </div>
                    <Evidence ev={s.evidence} />
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        )}
      </Box>
      <Box title="Signal history (state changes stored in the database)" bodyClass="p-0 max-h-[520px] overflow-auto">
        {hist.data?.available === false ? <Unavailable what="History" why={hist.data.note} /> : (
          <Table
            head={["Time", "Inst", "Strategy", "Dir", "State", "Entry", "Stop", "T1", "R:R", "Data", "Validation", "Reason"]}
            rows={(hist.data?.rows ?? []).map((r: Any) => [<span key="t" className="num">{dateTimeIst(r.t)}</span>, r.instrument, r.strategy.replaceAll("_", " ").toLowerCase(), r.direction, <Pill key="s" tone={dirTone(r.state)}>{r.state}</Pill>, <N key="e" v={r.entry} />, <N key="st" v={r.stop} />, <N key="t1" v={r.t1} />, <N key="rr" v={r.rr} d={2} />, r.data_status, r.validation ?? "", <span key="w" className="block max-w-xs truncate">{(r.reasons ?? [])[0]}</span>])}
          />
        )}
      </Box>
      <div className="text-[11px] text-t-faint">States: WATCH → DEVELOPING → CONFIRMED → BUY CE / BUY PE (paper) or WAIT / NO TRADE with the gate that stopped it; INVALIDATED; CLOSED. No win probability is shown because none is calibrated. Updated {timeIst(Date.now() / 1000)}.</div>
    </div>
  );
}
