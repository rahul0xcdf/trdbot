"use client";
import { useEffect, useState } from "react";
import { Box, Btn, dirTone, KV, N, Pill, Table, timeIst, Unavailable } from "@/components/term/kit";
import { control, useControlStatus, type Any } from "@/lib/term-data";

function ago(iso?: string | null) {
  if (!iso) return "—";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  return s < 90 ? `${Math.round(s)}s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : `${(s / 3600).toFixed(1)} h ago`;
}

export default function EngineControl() {
  const st = useControlStatus(4000);
  const [busy, setBusy] = useState<string | null>(null);
  const [out, setOut] = useState<{ op: string; ok: boolean; data: Any } | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  useEffect(() => {
    const load = async () => {
      try {
        const r = await fetch("/api/control/logs?n=150", { cache: "no-store" });
        if (r.ok) setLogs((await r.json()).lines ?? []);
      } catch {
        /* supervisor down */
      }
    };
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, []);
  const run = async (op: string, body?: unknown) => {
    setBusy(op);
    const r = await control(op, body);
    setBusy(null);
    setOut({ op, ok: r.ok, data: r.data });
    st.reload();
  };
  const sup: Any = st.data?.supervisor;
  const eng: Any = st.data?.engine;
  const up = eng?.kind === "engine_heartbeat";
  if (st.error && !st.data)
    return (
      <Box title="Engine control">
        <Unavailable what="Supervisor not reachable" why={st.error} />
        <div className="px-3 pb-3 text-[12px] text-t-dim">
          This page controls the engine on THIS machine and only works on the local website (http://localhost:3000). Start everything with <code className="num text-t-warn">./trdbot up</code> in the project folder, then reload.
        </div>
      </Box>
    );
  const B = ({ op, label, tone, body }: { op: string; label: string; tone?: "up" | "down" | "warn" | "info"; body?: unknown }) => (
    <Btn tone={tone} busy={busy === op} onClick={() => run(op, body)}>{label}</Btn>
  );
  return (
    <div className="space-y-2">
      <div className="grid gap-2 xl:grid-cols-3">
        <Box title="Process" right={<Pill tone={up ? (eng.state === "running" ? "up" : "warn") : "down"}>{up ? eng.state : eng?.state ?? "stopped"}</Pill>}>
          <KV k="Engine pid" v={<span className="num">{sup?.engine_pid ?? "—"}</span>} />
          <KV k="Uptime" v={<span className="num">{up ? `${Math.floor(eng.uptime_s / 3600)}h ${Math.floor((eng.uptime_s % 3600) / 60)}m` : "—"}</span>} />
          <KV k="Last heartbeat" v={ago(eng?.generated_at)} />
          <KV k="Cycle" v={<span className="num">{eng?.cycle ?? "—"} · last {ago(eng?.last_cycle_at)}</span>} />
          <KV k="Last successful analysis" v={ago(eng?.last_analysis_ok_at)} />
          <KV k="Market session" v={eng?.market_phase ?? "—"} />
          <KV k="Mode / provider" v={up ? `${eng.mode} · ${eng.provider}` : "—"} />
          <KV k="CPU / peak memory" v={<span className="num">{eng?.process?.cpu_pct ?? "—"}% / {eng?.process?.rss_mb_peak ?? "—"} MB</span>} />
          <KV k="Supervisor" v={<span className="num">pid {sup?.pid} · :{sup?.port} · up {Math.round((sup?.uptime_s ?? 0) / 60)} min</span>} />
          <div className="mt-2 flex flex-wrap gap-1">
            <B op="engine.start" label="Start" tone="up" />
            <B op="engine.stop" label="Stop" tone="down" />
            <B op="engine.restart" label="Restart" tone="warn" />
            {eng?.paused ? <B op="resume" label="Resume entries" tone="up" /> : <B op="pause" label="Pause entries" tone="warn" />}
          </div>
        </Box>
        <Box title="Connections">
          <KV k="Data provider" v={up ? eng.provider : "—"} />
          <KV k="Feed" v={<Pill tone={dirTone(eng?.feed?.state === "streaming" ? "LIVE" : eng?.feed?.state)}>{eng?.feed?.state ?? "—"}</Pill>} />
          {Object.entries((eng?.instruments ?? {}) as Record<string, Any>).map(([k, i]) => (
            <div key={k} className="border-b border-t-line/60 py-1 text-[11.5px]">
              <b>{k}</b> <Pill tone={dirTone(i.data_status)}>{i.data_status ?? "—"}</Pill>
              <div className="num text-t-dim">tick {ago(i.last_tick_at)} · candle {timeIst(i.last_candle_at)} · chain {ago(i.last_chain_at)} ({i.chain_status ?? "—"})</div>
            </div>
          ))}
          <KV k="Database" v={eng?.database ? <Pill tone={eng.database.available ? "up" : "down"}>{eng.database.kind} {eng.database.available ? "ok" : "down"}</Pill> : "—"} />
          {eng?.database?.outbox ? <KV k="Queued DB writes" v={<N v={eng.database.outbox} tone="warn" />} /> : null}
          <KV k="Telegram" v={eng?.telegram ? `${eng.telegram.configured ? "configured" : "not configured"} · last ${ago(eng.telegram.last_sent_at)}` : "—"} />
          <KV k="Website publish" v={Object.entries((eng?.publisher ?? {}) as Record<string, Any>).map(([k, p]) => `${k}: ${p.error ? "error" : p.last_ok ? "ok" : "—"}`).join(" · ") || "—"} />
          <KV k="Control API" v={eng?.control?.ok ? `:${eng.control.port} ok` : "—"} />
        </Box>
        <Box title="Trading state">
          <KV k="Active strategies" v={<N v={eng?.strategies_enabled?.length} />} />
          <KV k="Open paper positions" v={<N v={eng?.paper?.open} />} />
          <KV k="Trades today" v={<N v={eng?.paper?.trades_today} />} />
          <KV k="Circuit breaker" v={eng?.paper?.circuit_breaker ? <Pill tone="down">ON</Pill> : "off"} />
          <KV k="Pending paper writes" v={<N v={eng?.paper?.pending_writes} />} />
          <KV k="Last entry refusal" v={<span className="max-w-[60%] truncate text-right">{eng?.paper?.last_refusal ?? "—"}</span>} />
          <KV k="Alerts sent today" v={<N v={eng?.telegram?.sent_today} />} />
        </Box>
      </div>
      <Box title="Actions" right={out ? <span className={out.ok ? "text-t-up" : "text-t-down"}>{out.op}: {out.ok ? "ok" : out.data?.error ?? "failed"}</span> : null}>
        <div className="flex flex-wrap gap-1">
          <B op="analyse" label="Run analysis now" tone="info" />
          <B op="publish" label="Publish state" />
          <B op="reload" label="Reload config" />
          <B op="provider.health" label="Provider health check" tone="info" />
          <B op="telegram.test" label="Test Telegram" />
          {["premarket", "opening", "midday", "eod"].map((k) => <B key={k} op="report" body={{ kind: k }} label={`Report: ${k}`} />)}
          <B op="backtest" body={{ instruments: ["NIFTY", "SENSEX"] }} label="Run backtest" tone="warn" />
          <a href="/api/control/export" className="border border-t-line-2 px-2.5 py-1 text-[12px] hover:bg-t-hover">Export paper history (CSV)</a>
        </div>
        {out ? <pre className="num mt-2 max-h-72 overflow-auto bg-t-panel-2 p-2 text-[11px]">{JSON.stringify(out.data, null, 1)}</pre> : null}
      </Box>
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="Errors & warnings" bodyClass="p-0 max-h-64 overflow-auto">
          {[...(eng?.errors ?? []), ...(eng?.warnings ?? [])].length ? (
            <Table head={["Message"]} rows={[...(eng?.errors ?? []).map((e: string) => [<span key="e" className="text-t-down">{e}</span>]), ...(eng?.warnings ?? []).map((w: string) => [<span key="w" className="text-t-warn">{w}</span>])]} />
          ) : <div className="p-2 text-t-dim">none</div>}
          {(eng?.notes ?? []).map((n: string, i: number) => <div key={i} className="border-t border-t-line px-2 py-1 text-[11px] text-t-dim">{n}</div>)}
        </Box>
        <Box title="Engine log (tail)" bodyClass="p-0">
          <pre className="num h-64 overflow-auto p-2 text-[11px] leading-snug text-t-dim">{logs.join("\n") || "no log yet"}</pre>
        </Box>
      </div>
      <div className="text-[11px] text-t-faint">
        Local only: the browser talks to this website&apos;s server, which forwards allowlisted operations to the supervisor on 127.0.0.1 with a token the browser never sees (same-origin + CSRF + rate limit). No operation runs an arbitrary command, and no broker order can be placed.
      </div>
    </div>
  );
}
