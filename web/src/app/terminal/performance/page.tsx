"use client";
import { Box, KV, MiniLine, N, signTone, Table, Unavailable } from "@/components/term/kit";
import { useView, type Any } from "@/lib/term-data";

function stats(rows: Any[]) {
  const nets = rows.map((r) => Number(r.net ?? 0));
  const wins = nets.filter((x) => x > 0);
  const losses = nets.filter((x) => x <= 0);
  let eq = 0;
  let peak = 0;
  let dd = 0;
  const curve: [number, number][] = [];
  rows.forEach((r, i) => {
    eq += Number(r.net ?? 0);
    peak = Math.max(peak, eq);
    dd = Math.min(dd, eq - peak);
    curve.push([i, eq]);
  });
  const gw = wins.reduce((a, b) => a + b, 0);
  const gl = Math.abs(losses.reduce((a, b) => a + b, 0));
  return {
    n: rows.length, winRate: rows.length ? (wins.length / rows.length) * 100 : null, avgWin: wins.length ? gw / wins.length : null,
    avgLoss: losses.length ? -gl / losses.length : null, expectancy: rows.length ? nets.reduce((a, b) => a + b, 0) / rows.length : null,
    pf: gl ? gw / gl : null, net: eq, maxDd: dd, curve,
  };
}

export default function Performance() {
  const v = useView("paper", { limit: 2000 }, 60_000);
  const pos: Any[] = (v.data?.positions?.rows ?? []).filter((p: Any) => p.status === "closed").sort((a: Any, b: Any) => String(a.closed_at).localeCompare(String(b.closed_at)));
  const fwd: Any[] = (v.data?.forward?.rows ?? []).filter((f: Any) => f.status === "closed" && f.r != null);
  if (v.data?.positions?.available === false) return <Box title="Performance"><Unavailable what="No database" why={v.data.positions.note} /></Box>;
  const s = stats(pos);
  const byStrat: Record<string, Any[]> = {};
  pos.forEach((p) => (byStrat[p.strategy] ??= []).push(p));
  const fs: Record<string, number[]> = {};
  fwd.forEach((f) => (fs[f.strategy] ??= []).push(Number(f.r)));
  return (
    <div className="space-y-2">
      <div className="grid gap-2 md:grid-cols-[320px_minmax(0,1fr)]">
        <Box title="Paper desk (closed trades, ₹ after charges)">
          <KV k="Trades" v={<N v={s.n} />} />
          <KV k="Win rate" v={<N v={s.winRate} d={0} suffix="%" />} />
          <KV k="Average win / loss" v={<span className="num">{s.avgWin?.toFixed(0) ?? "—"} / {s.avgLoss?.toFixed(0) ?? "—"}</span>} />
          <KV k="Expectancy per trade" v={<N v={s.expectancy} d={0} signed tone={signTone(s.expectancy)} />} />
          <KV k="Profit factor" v={<N v={s.pf} d={2} />} />
          <KV k="Net" v={<N v={s.net} d={0} signed tone={signTone(s.net)} />} />
          <KV k="Max drawdown" v={<N v={s.maxDd} d={0} tone="down" />} />
          {s.n < 30 ? <div className="mt-1 text-[11px] text-t-warn">Small sample ({s.n} trades): these numbers say little yet.</div> : null}
        </Box>
        <Box title="Equity curve (cumulative net)">{s.curve.length > 1 ? <MiniLine data={s.curve} height={180} tone={s.net >= 0 ? "up" : "down"} yFmt={(x) => x.toFixed(0)} /> : <Unavailable what="Not enough closed trades" />}</Box>
      </div>
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="By strategy (paper desk)" bodyClass="p-0">
          <Table head={["Strategy", "Trades", "Win %", "Expectancy ₹", "PF", "Net ₹"]} rows={Object.entries(byStrat).map(([k, rows]) => { const x = stats(rows); return [k.replaceAll("_", " ").toLowerCase(), x.n, <N key="w" v={x.winRate} d={0} />, <N key="e" v={x.expectancy} d={0} signed />, <N key="p" v={x.pf} d={2} />, <N key="n" v={x.net} d={0} signed tone={signTone(x.net)} />]; })} />
        </Box>
        <Box title="Forward tests by strategy (underlying, R)" bodyClass="p-0">
          <Table head={["Strategy", "Trades", "Win %", "Avg R", "Net R"]} rows={Object.entries(fs).map(([k, rs]) => [k.replaceAll("_", " ").toLowerCase(), rs.length, <N key="w" v={(rs.filter((r) => r > 0).length / rs.length) * 100} d={0} />, <N key="a" v={rs.reduce((a, b) => a + b, 0) / rs.length} d={2} signed />, <N key="n" v={rs.reduce((a, b) => a + b, 0)} d={1} signed tone={signTone(rs.reduce((a, b) => a + b, 0))} />])} />
        </Box>
      </div>
    </div>
  );
}
