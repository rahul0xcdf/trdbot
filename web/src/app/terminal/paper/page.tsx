"use client";
import { Box, KV, N, Pill, signTone, Table, timeIst, Tip, Unavailable, dateTimeIst } from "@/components/term/kit";
import { PositionsTable } from "@/components/term/panels";
import { useEngine, useView, type Any } from "@/lib/term-data";

export default function Paper() {
  const { state } = useEngine(false, 10_000);
  const db = useView("paper", { limit: 300 }, 30_000);
  const p: Any = state?.paper ?? {};
  const g = p.greeks ?? {};
  return (
    <div className="space-y-2">
      <div className="text-[12px] text-t-dim">Paper trading only. Entries BUY at the ask + slippage; exits SELL at the bid − slippage (model price when there is no quote, labelled). Every fill is an order + execution stored in one database transaction.</div>
      <div className="grid gap-2 md:grid-cols-3">
        <Box title="Today">
          <KV k="Trades" v={<N v={p.day?.trades} />} />
          <KV k="Realised (₹, after charges)" v={<N v={p.day?.realized} signed tone={signTone(p.day?.realized)} />} />
          <KV k="Unrealised (₹)" v={<N v={p.unrealized} signed tone={signTone(p.unrealized)} />} />
          <KV k="Losses in a row" v={<N v={p.day?.consecutive_losses} />} />
          <KV k="Circuit breaker" v={p.day?.circuit_breaker ? <Pill tone="down">ON</Pill> : "off"} />
          <KV k="Writes pending (DB down)" v={<N v={p.pending_writes} tone={p.pending_writes ? "warn" : undefined} />} />
        </Box>
        <Box title="Position Greeks (open)">
          <KV k="Delta" tip="Delta" v={<N v={g.delta} d={2} />} />
          <KV k="Gamma" tip="Gamma" v={<N v={g.gamma} d={4} />} />
          <KV k="Theta (₹/day)" tip="Theta" v={<N v={g.theta} d={0} tone="down" />} />
          <KV k="Vega (₹/vol pt)" tip="Vega" v={<N v={g.vega} d={0} />} />
        </Box>
        <Box title="Export">
          <a className="text-t-warn underline" href="/api/control/export">Download paper history (CSV)</a>
          <div className="mt-1 text-[11px] text-t-faint">Local website only (served by the engine supervisor from the database).</div>
        </Box>
      </div>
      <Box title="Open positions" bodyClass="p-0"><PositionsTable rows={p.open ?? []} /></Box>
      <Box title="Position history (database)" bodyClass="p-0 max-h-96 overflow-auto">
        {db.data?.positions?.available === false ? <Unavailable what="History" why={db.data.positions.note} /> : <PositionsTable rows={db.data?.positions?.rows ?? []} />}
      </Box>
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="Executions (fills)" bodyClass="p-0 max-h-80 overflow-auto">
          <Table head={["Time", "Position", "Purpose", "Side", "Qty", "Price", "Source", "Spread", "Charges"]} rows={(db.data?.executions?.rows ?? []).map((e: Any) => [<span key="t" className="num">{dateTimeIst(e.t)}</span>, e.position_id, e.purpose, e.side, <N key="q" v={e.qty} />, <N key="p" v={e.price} d={2} />, e.price_source, <N key="s" v={e.spread} d={2} />, <N key="c" v={e.charges} d={2} />])} />
        </Box>
        <Box title={<Tip term="Forward tests" text="Every strategy's own record on the underlying (entry, stop, T1 from the setup), taken even when the risk gate says no. Labelled with the data status it was taken on.">Strategy forward tests</Tip>} bodyClass="p-0 max-h-80 overflow-auto">
          <Table head={["Opened", "Inst", "Strategy", "Dir", "Status", "Exit", "Pts", "R", "Data"]} rows={(db.data?.forward?.rows ?? p.forward_today ?? []).map((f: Any) => [<span key="t" className="num">{timeIst(f.opened_at)}</span>, f.instrument, f.strategy.replaceAll("_", " ").toLowerCase(), f.direction, f.status, f.exit_reason ?? "", <N key="p" v={f.pts} signed d={0} />, <N key="r" v={f.r} signed d={2} tone={signTone(f.r)} />, f.data_status])} />
        </Box>
      </div>
    </div>
  );
}
