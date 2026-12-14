"use client";
import { Box, fmt, KV, MiniLine, N, signTone, Table, timeIst, Unavailable } from "@/components/term/kit";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";

function classify(dp: number, doi: number) {
  if (!dp || !doi) return "—";
  return doi > 0 ? (dp > 0 ? "long build-up" : "short build-up") : dp > 0 ? "short covering" : "long unwinding";
}

export default function OrderFlow() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(false, 15_000, instrument);
  const fut = useView("futures", { instrument, limit: 400 }, 60_000);
  const s: Any = state?.instruments?.[instrument];
  const a: Any = s?.options;
  const series: Any[] = s?.futures?.series ?? fut.data?.rows ?? [];
  const first = series[0];
  const last = series[series.length - 1];
  return (
    <div className="space-y-2">
      <div className="text-[12px] text-t-dim">
        Order flow here means what the feed actually provides: futures price × open interest, option OI and volume by strike, bid/ask spreads and liquidity events. Without trade-side (aggressor) data, nothing is called &quot;buying&quot; or &quot;selling&quot; pressure.
      </div>
      <div className="grid gap-2 xl:grid-cols-3">
        <Box title="Futures price (live samples)">
          {series.length > 1 ? <MiniLine data={series.map((x) => [new Date(x.t).getTime(), x.price])} height={120} tone="info" yFmt={(v) => fmt(v)} /> : <Unavailable what="No live futures series" why="needs a broker feed (the engine samples futures OI every minute when live)" />}
        </Box>
        <Box title="Futures open interest">
          {series.length > 1 ? <MiniLine data={series.map((x) => [new Date(x.t).getTime(), x.oi])} height={120} tone="warn" yFmt={(v) => fmt(v)} /> : <Unavailable what="No OI series" />}
        </Box>
        <Box title="Session read (futures)">
          {first && last ? (
            <>
              <KV k="Price change" v={<N v={last.price - first.price} d={1} signed tone={signTone(last.price - first.price)} />} />
              <KV k="OI change" v={<N v={last.oi - first.oi} signed tone={signTone(last.oi - first.oi)} />} />
              <KV k="Classification" v={classify(last.price - first.price, last.oi - first.oi)} />
              <KV k="Samples" v={<span className="num">{series.length} · {timeIst(first.t)}–{timeIst(last.t)}</span>} />
            </>
          ) : <Unavailable what="No futures data" />}
        </Box>
      </div>
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="Option OI changes by strike" bodyClass="p-0">
          {a ? <Table head={["Strike", "Kind", "ΔOI", "Build-up"]} rows={(a.oi_moves ?? []).map((m: Any) => [<N key="s" v={m.strike} />, m.kind, <N key="c" v={m.chg_oi} signed tone={signTone(m.chg_oi)} />, m.buildup ?? "—"])} /> : <Unavailable what="No option chain" />}
        </Box>
        <Box title="Liquidity at the money (spreads, depth)" bodyClass="p-0">
          {a ? (
            <Table
              head={["Strike", "Kind", "Bid", "Ask", "Spread %", "Bid qty", "Ask qty"]}
              rows={(a.rows ?? []).filter((r: Any) => Math.abs(r.strike - a.atm_strike) <= 2 * (a.rows[1]?.strike - a.rows[0]?.strike || 50)).map((r: Any) => [<N key="s" v={r.strike} />, r.kind, <N key="b" v={r.bid} d={2} />, <N key="a" v={r.ask} d={2} />, <N key="sp" v={r.spread_pct} d={2} />, <N key="bq" v={r.bid_qty} />, <N key="aq" v={r.ask_qty} />])}
            />
          ) : <Unavailable what="No option chain" />}
        </Box>
      </div>
      <Box title="Liquidity events today" bodyClass="p-0">
        <Table head={["Time", "Event", "Level", "What happened"]} rows={(s?.liquidity?.events ?? []).slice().reverse().map((e: Any) => [<span key="t" className="num">{timeIst(e.t)}</span>, e.event, <N key="l" v={e.level} />, e.words])} />
      </Box>
    </div>
  );
}
