"use client";
import { Box, fmt, N, Pill, Table, timeIst, Tip, Unavailable, dateTimeIst } from "@/components/term/kit";
import { TermChart } from "@/components/term/TermChart";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";

function ZoneRows(zs: Any[], side: "buyer" | "seller") {
  return zs.map((z) => [
    <Pill key="s" tone={side === "buyer" ? "up" : "down"}>{side}</Pill>,
    <span key="r" className="num">{fmt(z.lo)}–{fmt(z.hi)}</span>,
    <N key="m" v={z.mid} />,
    <span key="sc" className="num">{z.score} <span className="text-t-dim">{z.grade}</span></span>,
    <N key="rc" v={z.reaction_count} />,
    <N key="bc" v={z.break_count} />,
    z.status,
    <span key="d" className="num">{fmt(z.distance)} ({z.distance_atr}×ATR)</span>,
    <span key="so" className="block max-w-[14rem] truncate" title={(z.evidence ?? []).map((e: Any) => e.detail).join("\n")}>{(z.sources ?? []).join(", ")}</span>,
    <span key="i" className="text-t-dim">{z.invalidation}</span>,
  ]);
}

export default function Liquidity() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(true, 20_000, instrument);
  const ledger = useView("zones", { instrument, limit: 60 }, 60_000);
  const s: Any = state?.instruments?.[instrument];
  if (!s) return <Box title="Liquidity map"><Unavailable what="No engine state" /></Box>;
  const liq = s.liquidity ?? {};
  const head = ["Side", "Zone", "Mid", "Score", "Reactions", "Breaks", "Status", "Distance", "Evidence", "Invalidation"];
  return (
    <div className="space-y-2">
      <div className="grid gap-2 xl:grid-cols-[minmax(0,1fr)_380px]">
        <Box title={`${instrument} · 15m with zones and liquidity`} bodyClass="p-0">
          <TermChart inst={s} tf="15m" layers={{ zones: true, levels: true, liquidity: true, structure: true, profile: false, vwap: false, ema: false, setup: false, fills: false }} height={440} />
        </Box>
        <div className="space-y-2">
          <Box title="Stop-run candidates (untaken, within 0.5 ATR)" tip="Sweep">
            {(liq.stop_run_candidates ?? []).length ? (
              (liq.stop_run_candidates as Any[]).map((p, i) => (
                <div key={i} className="flex justify-between text-[12px]"><span>{p.kind}</span><span className="num">{fmt(p.price)} · {fmt(p.distance)} pts</span></div>
              ))
            ) : <div className="text-t-dim">none near price</div>}
          </Box>
          <Box title="Sweeps / failed breaks today" bodyClass="p-0 max-h-64 overflow-auto">
            <Table head={["Time", "Event", "Level", "Pool"]} rows={(liq.events ?? []).slice().reverse().map((e: Any) => [<span key="t" className="num">{timeIst(e.t)}</span>, <Tip key="e" term="Sweep" text={e.words}>{e.event.replace("_", " ")}</Tip>, <N key="l" v={e.level} />, e.pool])} />
          </Box>
        </div>
      </div>
      <Box title="Seller zones (resistance above price)" bodyClass="p-0" tip="Zone"><Table head={head} rows={ZoneRows(s.zones?.resistance ?? [], "seller")} /></Box>
      <Box title="Buyer zones (support below price)" bodyClass="p-0" tip="Zone"><Table head={head} rows={ZoneRows(s.zones?.support ?? [], "buyer")} /></Box>
      <div className="grid gap-2 md:grid-cols-2">
        {(["buy_side", "sell_side"] as const).map((side) => (
          <Box key={side} title={side === "buy_side" ? "Buy-side liquidity (above)" : "Sell-side liquidity (below)"} tip={side === "buy_side" ? "Buy-side liquidity" : "Sell-side liquidity"} bodyClass="p-0">
            <Table head={["Pool", "Price", "Status", "Distance", "TF"]} rows={(liq[side] ?? []).map((p: Any) => [p.kind + (p.members ? ` ×${p.members}` : ""), <N key="p" v={p.price} />, <Pill key="s" tone={p.status === "swept" ? "warn" : "neutral"}>{p.status}</Pill>, <span key="d" className="num">{fmt(p.distance)} ({p.distance_atr}×)</span>, p.tf])} />
          </Box>
        ))}
      </div>
      <Box title="Zone ledger (immutable records from the database)" bodyClass="p-0 max-h-96 overflow-auto">
        {ledger.data?.available === false ? <Unavailable what="Ledger" why={ledger.data.note} /> : (
          <Table head={["First seen", "Zone", "Side", "Score", "Sources", "Events"]} rows={(ledger.data?.rows ?? []).map((z: Any) => [<span key="f" className="num">{dateTimeIst(z.first_seen_at)}</span>, <span key="z" className="num">{fmt(z.lo)}–{fmt(z.hi)}</span>, z.side, z.score, (z.sources ?? []).join(", "), (z.events ?? []).map((e: Any) => e.event).join(" › ")])} />
        )}
      </Box>
      <div className="text-[11px] text-t-faint">{liq.note} Zones are decision points, not bounce levels (levels study: zones held no more often than random prices once touched).</div>
    </div>
  );
}
