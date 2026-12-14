"use client";
/** Shared terminal panels: watchlist row, decision / signal explanation, gates, evidence, positions. */
import clsx from "clsx";
import type { Any } from "@/lib/term-data";
import { Box, dirTone, fmt, KV, N, Pill, signTone, Table, timeIst, Tip, Unavailable } from "./kit";

export function bestSignal(inst: Any): Any | null {
  const sigs: Any[] = inst?.decision?.signals ?? [];
  const id = inst?.decision?.best;
  return sigs.find((s) => s.id === id) ?? sigs.find((s) => ["BUY CE", "BUY PE", "CONFIRMED", "NO TRADE", "WAIT"].includes(s.state)) ?? sigs[0] ?? null;
}

export function WatchRow({ k, inst, on, onClick }: { k: string; inst: Any; on: boolean; onClick: () => void }) {
  if (!inst) return <Unavailable what={k} why="no engine state yet" />;
  const rg = inst.regime ?? {};
  const s15 = inst.structure?.["15m"]?.label;
  return (
    <button type="button" onClick={onClick} className={clsx("block w-full border-b border-t-line px-2 py-1.5 text-left hover:bg-t-hover", on && "bg-t-hover")}>
      <div className="flex items-baseline justify-between">
        <b className={clsx(on && "text-t-warn")}>{k}</b>
        <N v={inst.price} d={2} className="text-[13px]" />
      </div>
      <div className="flex items-baseline justify-between text-[11px]">
        <N v={inst.change_pct} d={2} signed suffix="%" tone={signTone(inst.change_pct)} />
        <span className={clsx("num", { "text-t-up": s15 === "BULLISH", "text-t-down": s15 === "BEARISH", "text-t-dim": s15 !== "BULLISH" && s15 !== "BEARISH" })}>15m {s15 ?? "—"}</span>
      </div>
      <div className="mt-0.5 grid grid-cols-2 gap-x-2 text-[11px] text-t-dim">
        <span>
          <Tip term="Regime">Rg</Tip> <span className="text-t-ink">{String(rg.detail ?? rg.regime ?? "—").replaceAll("_", " ").toLowerCase()}</span>
        </span>
        <span className="text-right">
          <Tip term="ATM IV">IV</Tip> <N v={inst.options?.atm_iv} d={1} suffix="%" />
        </span>
        <span>
          <Tip term="VWAP">VWAP</Tip> <N v={inst.levels?.vwap} />
        </span>
        <span className="text-right">
          <Pill tone={inst.status === "LIVE" ? "up" : "warn"}>{inst.status}</Pill>
        </span>
      </div>
    </button>
  );
}

export function Gates({ gates }: { gates: Any[] }) {
  if (!gates?.length) return <div className="text-t-dim">No gates evaluated (setup not confirmed on the last candle).</div>;
  return (
    <div className="space-y-px">
      {gates.map((g: Any, i: number) => (
        <div key={i} className="flex gap-2 text-[11.5px]">
          <span className={clsx("num w-4 shrink-0 text-center", g.ok === true ? "text-t-up" : g.ok === false ? (g.hard === false ? "text-t-warn" : "text-t-down") : "text-t-faint")}>
            {g.ok === true ? "✓" : g.ok === false ? "✗" : "·"}
          </span>
          <span className="w-36 shrink-0 text-t-dim">{g.gate}</span>
          <span className="min-w-0 truncate" title={g.detail}>
            {g.detail}
            {g.hard === false ? <span className="text-t-faint"> (evidence)</span> : null}
          </span>
        </div>
      ))}
    </div>
  );
}

export function Evidence({ ev }: { ev: Any }) {
  if (!ev) return null;
  return (
    <div className="grid grid-cols-1 gap-2 text-[11.5px] sm:grid-cols-2">
      <div>
        <div className="mb-0.5 text-t-up">Supporting ({ev.supporting?.length ?? 0})</div>
        {(ev.supporting ?? []).map((x: Any, i: number) => (
          <div key={i} title={x.detail}>
            + {x.item}
          </div>
        ))}
      </div>
      <div>
        <div className="mb-0.5 text-t-down">Opposing ({ev.opposing?.length ?? 0})</div>
        {(ev.opposing ?? []).map((x: Any, i: number) => (
          <div key={i} title={x.detail}>
            − {x.item}
          </div>
        ))}
      </div>
      {ev.unavailable?.length ? (
        <div className="text-t-faint sm:col-span-2">Unavailable: {ev.unavailable.map((x: Any) => `${x.item} (${x.detail})`).join("; ")}</div>
      ) : null}
      <div className="text-t-faint sm:col-span-2">{ev.note}</div>
    </div>
  );
}

export function DecisionPanel({ inst }: { inst: Any }) {
  if (!inst) return <Unavailable what="No engine state" why="start the engine (Engine Control)" />;
  const s = bestSignal(inst);
  const mtf = inst.mtf ?? {};
  const c = s?.contract?.preferred;
  const tg = s?.targets ?? [];
  return (
    <div className="space-y-2">
      <Box title="Market bias" tip="Regime">
        <KV k="Timeframes" v={<span className="text-right">{mtf.agreement ?? "—"}</span>} />
        <KV k="Regime" v={String(inst.regime?.detail ?? inst.regime?.regime ?? "—").replaceAll("_", " ")} tip="Regime" />
        <KV k="Volatility" v={inst.regime?.volatility ?? "—"} />
        <KV k="Decision" v={<b className={clsx(dirTone(inst.decision?.decision) === "up" ? "text-t-up" : "text-t-ink")}>{inst.decision?.headline ?? "—"}</b>} />
        <div className="mt-1 text-[11px] text-t-faint">{(inst.regime?.reasons ?? []).join("; ")}</div>
      </Box>
      <Box title="Active setup" right={s ? <Pill tone={dirTone(s.state)}>{s.state}</Pill> : null}>
        {!s ? (
          <div className="text-t-dim">No setup in progress.</div>
        ) : (
          <>
            <KV k="Strategy" v={s.strategy.replaceAll("_", " ").toLowerCase()} />
            <KV k="Direction" v={<span className={s.direction === "BULLISH" ? "text-t-up" : "text-t-down"}>{s.direction}</span>} />
            <KV k="Validation" tip="Validation" v={<Pill tone={dirTone(s.validation)}>{s.validation ?? "—"}</Pill>} />
            <KV k="Trigger" v={<span className="max-w-[60%] truncate text-right" title={s.trigger}>{s.trigger}</span>} />
            <KV k="Entry" v={<N v={s.entry} d={1} />} />
            <KV k="Stop" v={<N v={s.stop_loss?.price} d={1} tone="down" />} />
            <KV k="T1 / T2" v={<span><N v={tg[0]?.price} tone="up" /> / <N v={tg[1]?.price} tone="up" /></span>} />
            <KV k="R:R" tip="R:R" v={<N v={s.risk_reward} d={2} />} />
            <KV k="Invalidation" v={<span className="max-w-[60%] truncate text-right" title={s.invalidation?.[0]}>{s.invalidation?.[0] ?? "—"}</span>} />
          </>
        )}
      </Box>
      {c ? (
        <Box title="Option contract">
          <KV k="Contract" v={`${c.symbol ?? ""} ${fmt(c.strike)} ${s?.contract?.kind ?? ""}`} />
          <KV k="Bid / Ask" v={<span className="num">{c.bid} / {c.ask} <span className="text-t-dim">(sprd {c.spread})</span></span>} />
          <KV k="IV" tip="IV" v={<N v={c.iv} d={2} suffix="%" />} />
          <KV k="Delta" tip="Delta" v={<N v={c.delta} d={3} />} />
          <KV k="Gamma" tip="Gamma" v={<N v={c.gamma} d={5} />} />
          <KV k="Theta /day" tip="Theta" v={<N v={c.theta} d={2} tone="down" />} />
          <KV k="Vega" tip="Vega" v={<N v={c.vega} d={2} />} />
          <KV k="OI" v={<N v={c.oi} />} />
          {s?.risk?.ok ? <KV k="Risk" v={<span className="num">{s.risk.lots} lot(s) · ₹{fmt(s.risk.risk_per_lot)}/lot</span>} /> : null}
        </Box>
      ) : null}
      {s ? (
        <Box title="Why this state">
          <div className="mb-2 text-[11.5px]">{(s.reasons ?? []).slice(0, 3).join(" · ")}</div>
          <Gates gates={s.gates} />
          <div className="mt-2 border-t border-t-line pt-2">
            <Evidence ev={s.evidence} />
          </div>
        </Box>
      ) : null}
    </div>
  );
}

export function PositionsTable({ rows }: { rows: Any[] }) {
  if (!rows?.length) return <Unavailable what="No paper positions" />;
  return (
    <Table
      head={["Opened", "Inst", "Strategy", "Contract", "Qty", "Entry", "Mark", "Unreal.", "Stop", "Target", "Status", "Exit", "Net"]}
      rows={rows.map((p) => [
        <span key="t" className="num">{timeIst(p.opened_at)}</span>,
        p.instrument,
        p.strategy?.replaceAll("_", " ").toLowerCase(),
        <span key="c" className="num">{p.contract ?? p.symbol}</span>,
        <N key="q" v={p.open_qty ?? p.qty} />,
        <N key="e" v={p.entry_premium} d={2} />,
        <N key="m" v={p.mark_premium} d={2} />,
        <N key="u" v={p.unrealized} tone={signTone(p.unrealized)} signed d={0} />,
        <N key="s" v={p.stop_spot} />,
        <N key="tg" v={p.target_spot} />,
        <Pill key="st" tone={p.status === "open" ? "info" : signTone(p.net) === "up" ? "up" : "down"}>{p.status}</Pill>,
        p.exit_reason ?? "",
        <N key="n" v={p.net} tone={signTone(p.net)} signed d={0} />,
      ])}
    />
  );
}
