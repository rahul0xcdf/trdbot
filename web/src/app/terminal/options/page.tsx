"use client";
import { Box, fmt, HBars, KV, MiniLine, N, Pill, signTone, Table, timeIst, Unavailable } from "@/components/term/kit";
import { useEngine, useTermPrefs, useView, type Any } from "@/lib/term-data";

export default function OptionsAnalytics() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(false, 15_000, instrument);
  const hist = useView("options", { instrument, limit: 600 }, 60_000);
  const a: Any = state?.instruments?.[instrument]?.options;
  if (!a) return <Box title="Options analytics"><Unavailable what="No option analytics" why="needs an option chain from the provider" /></Box>;
  const rk = a.iv_rank ?? {};
  const em = a.expected_move ?? {};
  const g = a.gex ?? {};
  const series: Any[] = hist.data?.metrics?.rows ?? [];
  const surf: [string, number, number][] = a.surface ?? [];
  const exps = Array.from(new Set(surf.map((x) => x[0]))).sort();
  const ks = Array.from(new Set(surf.map((x) => x[1]))).sort((x, y) => x - y);
  const ivs = surf.map((x) => x[2]);
  const [lo, hi] = [Math.min(...ivs), Math.max(...ivs)];
  const heat = (v: number) => `rgba(224,169,91,${0.1 + (0.8 * (v - lo)) / (hi - lo || 1)})`;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-t-dim">
        <Pill tone={a.status === "LIVE" ? "up" : "warn"}>{a.status}</Pill> {a.source} · expiry {a.expiry} ({a.dte} d) · {timeIst(a.t)} IST · labels: <b>quoted</b> = source; <b>model</b> = engine Black-76; <b>estimate</b> = dealer-positioning assumption
      </div>
      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        <Box title="Implied volatility" tip="IV">
          <KV k="ATM IV" tip="ATM IV" v={<N v={a.atm_iv} d={2} suffix="%" />} />
          <KV k="Call / put IV (ATM)" v={<span className="num">{fmt(a.call_iv, 2)} / {fmt(a.put_iv, 2)}</span>} />
          <KV k="IV change (prev / day)" v={<span className="num">{a.iv_change ?? "—"} / {a.iv_change_day ?? "—"}</span>} />
          <KV k="IV rank" tip="IV rank" v={rk.rank == null ? <span className="text-t-dim" title={rk.note}>— ({rk.days ?? 0} d)</span> : <N v={rk.rank} d={0} />} />
          <KV k="IV percentile" tip="IV percentile" v={rk.percentile == null ? "—" : <N v={rk.percentile} d={0} />} />
        </Box>
        <Box title="Volatility vs realised" tip="HV20">
          <KV k="HV20 (daily closes)" tip="HV20" v={<N v={a.hv20} d={2} suffix="%" />} />
          <KV k="Realised today (5m)" v={<N v={a.rv_intraday} d={2} suffix="%" />} />
          <KV k="IV − HV20" v={<N v={a.iv_minus_hv} d={2} signed tone={signTone(a.iv_minus_hv)} />} />
          <KV k="25Δ skew (put − call)" tip="Skew" v={<N v={a.skew} d={2} />} />
          <KV k="Put / call skew vs ATM" v={<span className="num">{fmt(a.put_skew, 2)} / {fmt(a.call_skew, 2)}</span>} />
        </Box>
        <Box title="Positioning (OI)" tip="PCR">
          <KV k="PCR OI / volume" tip="PCR" v={<span className="num">{fmt(a.pcr_oi, 2)} / {fmt(a.pcr_volume, 2)}</span>} />
          <KV k="PCR change" v={<N v={a.pcr_change} d={3} signed />} />
          <KV k="Max pain" tip="Max pain" v={<N v={a.max_pain} />} />
          <KV k="Call walls" v={<span className="num">{(a.call_walls ?? []).map((w: Any) => fmt(w.strike)).join(", ")}</span>} />
          <KV k="Put walls" v={<span className="num">{(a.put_walls ?? []).map((w: Any) => fmt(w.strike)).join(", ")}</span>} />
        </Box>
        <Box title="Expected move" tip="Straddle">
          <KV k="ATM straddle" tip="Straddle" v={<N v={em.straddle} d={2} />} />
          <KV k="1σ to expiry (IV)" v={<N v={em.iv_to_expiry} d={0} />} />
          <KV k="1σ one day (IV)" v={<N v={em.iv_1day} d={0} />} />
          <div className="mt-1 text-[11px] text-t-faint">{em.note}</div>
        </Box>
      </div>
      <div className="grid gap-2 xl:grid-cols-3">
        <Box title="Volatility smile (OTM IV by strike)" tip="Skew">
          <MiniLine data={(a.smile ?? []).map((p: number[]) => [p[0], p[1]])} height={140} tone="warn" yFmt={(v) => `${v.toFixed(1)}%`} />
          <div className="flex justify-between text-[10px] text-t-faint"><span>{fmt(a.smile?.[0]?.[0])}</span><span>strike</span><span>{fmt(a.smile?.[a.smile.length - 1]?.[0])}</span></div>
        </Box>
        <Box title="ATM IV over time (stored snapshots)" tip="ATM IV">
          {hist.data?.metrics?.available === false ? <Unavailable what="History" why={hist.data.metrics.note} /> : <MiniLine data={series.map((m) => [new Date(m.t).getTime(), m.atm_iv])} height={140} tone="info" yFmt={(v) => `${v.toFixed(1)}%`} />}
        </Box>
        <Box title="Term structure (ATM IV by expiry)" bodyClass="p-0">
          {(a.term_structure ?? []).length > 1 ? (
            <Table head={["Expiry", "DTE", "ATM IV"]} rows={a.term_structure.map((t: Any) => [t.expiry, <N key="d" v={t.dte} d={1} />, <N key="i" v={t.atm_iv} d={2} suffix="%" />])} />
          ) : <Unavailable what="One expiry only" why="the provider returned a single expiry; term structure needs several" />}
        </Box>
      </div>
      <Box title="IV surface (strike × expiry, OTM IV %)" bodyClass="p-0">
        {surf.length ? (
          <div className="overflow-auto">
            <table className="border-collapse text-[11px]">
              <thead><tr><th className="px-2 text-left text-t-dim">Expiry</th>{ks.map((k) => <th key={k} className="num px-1.5 text-t-dim">{fmt(k)}</th>)}</tr></thead>
              <tbody>
                {exps.map((e) => (
                  <tr key={e}><td className="num px-2 text-t-dim">{e}</td>
                    {ks.map((k) => { const v = surf.find((x) => x[0] === e && x[1] === k)?.[2]; return <td key={k} className="num px-1.5 text-center" style={{ background: v != null ? heat(v) : undefined }}>{v != null ? v.toFixed(1) : ""}</td>; })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Unavailable what="No surface" />}
      </Box>
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="Gamma exposure by strike — ESTIMATE" tip="GEX" right={<span className="num text-t-dim">total {fmt(g.total, 3)} {g.unit} · flip {fmt(g.flip)}</span>}>
          <HBars rows={(g.by_strike ?? []).map((x: Any) => ({ y: x.strike, v: x.gex_cr, tone: x.gex_cr >= 0 ? "up" : "down" }))} height={220} mark={g.flip ? [{ y: g.flip, label: `flip ${fmt(g.flip)}`, tone: "warn" }] : []} />
          <div className="text-[11px] text-t-warn">{g.assumption}</div>
          <div className="text-[11px] text-t-dim">Vanna exposure {fmt(g.vanna_exposure, 3)} · charm exposure {fmt(g.charm_exposure, 1)} (model estimates)</div>
        </Box>
        <Box title="OI moves (change in OI) and build-up" bodyClass="p-0">
          <Table head={["Strike", "Kind", "ΔOI", "Build-up (vs last snapshot)"]} rows={(a.oi_moves ?? []).map((m: Any) => [<N key="s" v={m.strike} />, m.kind, <N key="c" v={m.chg_oi} signed tone={signTone(m.chg_oi)} />, m.buildup ?? "—"])} />
          <div className="px-2 py-1 text-[11px] text-t-faint">Volume concentration: {(a.volume_concentration ?? []).map((v: Any) => `${fmt(v.strike)} ${v.kind} ${v.share}%`).join(" · ")}</div>
        </Box>
      </div>
      <div className="text-[11px] text-t-dim">{(a.words ?? []).join(" · ")}</div>
    </div>
  );
}
