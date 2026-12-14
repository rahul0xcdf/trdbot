"use client";
import Link from "next/link";
import { Box, dirTone, fmt, KV, N, Pill, signTone, Table, timeIst, Tip, Unavailable } from "@/components/term/kit";
import { bestSignal } from "@/components/term/panels";
import { useEngine, useView, type Any } from "@/lib/term-data";

export default function Overview() {
  const { state, status } = useEngine(false, 15_000);
  const news = useView("news", { limit: 12 }, 120_000);
  const notes = useView("notifications", { limit: 10 }, 30_000);
  const hb: Any = status?.heartbeat;
  const insts = Object.entries(state?.instruments ?? {}) as [string, Any][];
  return (
    <div className="grid gap-2 xl:grid-cols-3">
      <div className="space-y-2 xl:col-span-2">
        {!insts.length ? <Box title="Markets"><Unavailable what="No engine state yet" why={status?.detail} /></Box> : null}
        <div className="grid gap-2 md:grid-cols-2">
          {insts.map(([k, s]) => {
            const sig = bestSignal(s);
            const sup = s.zones?.support?.[0];
            const res = s.zones?.resistance?.[0];
            return (
              <Box key={k} title={k} right={<Pill tone={s.status === "LIVE" ? "up" : "warn"}>{s.status}</Pill>}>
                <div className="flex items-baseline justify-between">
                  <N v={s.price} d={2} className="text-xl" />
                  <N v={s.change_pct} d={2} signed suffix="%" tone={signTone(s.change_pct)} />
                </div>
                <KV k="Regime" tip="Regime" v={String(s.regime?.detail ?? "—").replaceAll("_", " ").toLowerCase()} />
                <KV k="Timeframes" v={<span className="text-right">{s.mtf?.agreement ?? "—"}</span>} />
                <KV k="Nearest seller zone" tip="Zone" v={res ? <span className="num text-t-down">{fmt(res.lo)}–{fmt(res.hi)}</span> : "none valid"} />
                <KV k="Nearest buyer zone" tip="Zone" v={sup ? <span className="num text-t-up">{fmt(sup.lo)}–{fmt(sup.hi)}</span> : "none valid"} />
                <KV k="ATM IV / IV pct" tip="ATM IV" v={<span className="num">{fmt(s.options?.atm_iv, 1)}% / {s.options?.iv_rank?.percentile ?? "—"}</span>} />
                <KV k="PCR (OI)" tip="PCR" v={<N v={s.options?.pcr_oi} d={2} />} />
                <KV k="Decision" v={<b className={dirTone(s.decision?.decision) === "up" ? "text-t-up" : ""}>{s.decision?.headline ?? "—"}</b>} />
                {sig ? <KV k="Active setup" v={<span><Pill tone={dirTone(sig.state)}>{sig.state}</Pill> {sig.strategy.replaceAll("_", " ").toLowerCase()}</span>} /> : null}
              </Box>
            );
          })}
        </div>
        <Box title="Open signals (both instruments)" bodyClass="p-0">
          <Table
            head={["Inst", "Strategy", "Dir", "State", "Entry", "Stop", "T1", "R:R", "Why"]}
            rows={insts.flatMap(([k, s]) =>
              (s.decision?.signals ?? [])
                .filter((x: Any) => x.state !== "WATCH")
                .slice(0, 6)
                .map((x: Any) => [k, x.strategy.replaceAll("_", " ").toLowerCase(), <span key="d" className={x.direction === "BULLISH" ? "text-t-up" : "text-t-down"}>{x.direction}</span>, <Pill key="s" tone={dirTone(x.state)}>{x.state}</Pill>, <N key="e" v={x.entry} />, <N key="st" v={x.stop_loss?.price} />, <N key="t" v={x.targets?.[0]?.price} />, <N key="r" v={x.risk_reward} d={2} />, <span key="w" className="block max-w-xs truncate" title={(x.reasons ?? []).join("; ")}>{x.reasons?.[0]}</span>]),
            )}
          />
        </Box>
      </div>
      <div className="space-y-2">
        <Box title="Engine" right={<Link href="/control" className="text-t-warn">control ›</Link>}>
          <KV k="Status" v={<Pill tone={dirTone(status?.status)}>{status?.status ?? "—"}</Pill>} />
          <KV k="Mode / provider" v={`${hb?.mode ?? "—"} · ${hb?.provider ?? "—"}`} />
          <KV k="Feed" v={hb?.feed?.state ?? "—"} />
          <KV k="Database" v={hb?.database ? (hb.database.available ? `${hb.database.kind} ✓` : `${hb.database.kind} unavailable`) : "—"} />
          <KV k="Last analysis" v={<span className="num">{timeIst(hb?.last_analysis_ok_at)}</span>} />
          <KV k="Phase" v={hb?.market_phase ?? "—"} />
        </Box>
        <Box title="Paper desk">
          <KV k="Open positions" v={<N v={state?.paper?.open?.length ?? null} />} />
          <KV k="Trades today" v={<N v={state?.paper?.day?.trades ?? null} />} />
          <KV k="Realised today" v={<N v={state?.paper?.day?.realized ?? null} signed tone={signTone(state?.paper?.day?.realized)} />} />
          <KV k="Unrealised" v={<N v={state?.paper?.unrealized ?? null} signed tone={signTone(state?.paper?.unrealized)} />} />
          <KV k="Circuit breaker" v={state?.paper?.day?.circuit_breaker ? <Pill tone="down">on</Pill> : "off"} />
        </Box>
        <Box title="Recent alerts" bodyClass="p-0 max-h-64 overflow-auto">
          {notes.data?.available === false ? <Unavailable what="Alerts" why={notes.data.note} /> : (notes.data?.rows ?? []).map((n: Any) => (
            <div key={n.key} className="border-b border-t-line px-2 py-1 text-[11px]"><span className="num text-t-dim">{timeIst(n.created_at)}</span> <Pill>{n.kind}</Pill> {n.text?.replace(/<[^>]+>/g, "").slice(0, 120)}</div>
          ))}
        </Box>
        <Box title="News (facts as reported)" bodyClass="p-0 max-h-72 overflow-auto">
          {news.data?.news?.available === false ? <Unavailable what="News" why={news.data.news.note} /> : (news.data?.news?.rows ?? []).map((n: Any) => (
            <div key={n.id} className="border-b border-t-line px-2 py-1 text-[11px]"><span className="text-t-dim">{n.source} · {timeIst(n.published_at)}</span> <Tip term={n.category ?? "news"} text={`Category: ${n.category}. Classification: ${n.classification} (no interpretation is invented).`}><span>{n.headline}</span></Tip></div>
          ))}
        </Box>
      </div>
    </div>
  );
}
