"use client";
import { useEffect, useState } from "react";
import { Box, Btn, dirTone, N, Pill, Table, Unavailable, timeIst } from "@/components/term/kit";
import { control, useEngine, type Any } from "@/lib/term-data";

export default function Backtest() {
  const { state } = useEngine(false, 30_000);
  const [jobs, setJobs] = useState<Any[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const loadJobs = async () => {
    try {
      const r = await fetch("/api/control/jobs", { cache: "no-store" });
      const j = await r.json();
      setJobs(j.jobs ?? []);
    } catch {
      /* local control unavailable */
    }
  };
  useEffect(() => {
    loadJobs();
    const id = setInterval(loadJobs, 5000);
    return () => clearInterval(id);
  }, []);
  const run = async () => {
    setBusy(true);
    const r = await control("backtest", { instruments: ["NIFTY", "SENSEX"] });
    setBusy(false);
    setMsg(r.ok ? `started ${r.data?.job?.id}` : r.data?.error ?? "failed");
    loadJobs();
  };
  const lab: Any = state?.lab ?? {};
  const rows = Object.entries(lab).flatMap(([sid, per]: [string, Any]) =>
    Object.entries(per).map(([inst, v]: [string, Any]) => [
      <b key="s">{sid.replaceAll("_", " ").toLowerCase()}</b>, inst, <N key="t" v={v.trades} />, <N key="w" v={v.win_rate != null ? v.win_rate * 100 : null} d={0} suffix="%" />,
      <N key="e" v={v.expectancy_r} d={2} />, <N key="n" v={v.net_r} d={1} />, <N key="ot" v={v.oos_trades} />, <N key="oe" v={v.oos_expectancy_r} d={2} />,
      <Pill key="v" tone={dirTone(v.verdict)}>{v.verdict}</Pill>, <span key="p" className="num text-t-dim">{v.sessions} sessions · {v.from} → {v.to}</span>,
    ]),
  );
  return (
    <div className="space-y-2">
      <Box title="Run" right={<Btn onClick={run} busy={busy} tone="warn">Run backtest (NIFTY + SENSEX)</Btn>}>
        <div className="text-[12px] text-t-dim">
          Underlying-index backtest with no look-ahead (closed candles only, fills at the next open, stop assumed first when both are touched), the index-equivalent cost of trading the option, in-sample / out-of-sample split, 4 walk-forward folds and a random-direction baseline. Parameters are not optimised. History depth depends on the provider (Yahoo ≈ 60 days of 5-min).
        </div>
        {msg ? <div className="mt-1 text-t-warn">{msg}</div> : null}
        {jobs.length ? <Table head={["Job", "Status", "Started", "Log"]} rows={jobs.map((j) => [j.id, <Pill key="s" tone={dirTone(j.status === "done" ? "LIVE" : j.status)}>{j.status}</Pill>, timeIst(j.started_at, true), j.log])} /> : null}
      </Box>
      <Box title="Latest results (data/engine/backtest/lab_summary.json)" bodyClass="p-0">
        {rows.length ? <Table head={["Strategy", "Inst", "Trades", "Win", "Avg R", "Net R", "OOS n", "OOS R", "Verdict", "Sample"]} rows={rows} /> : <Unavailable what="No backtest yet" why="run one above (local website)" />}
      </Box>
    </div>
  );
}
