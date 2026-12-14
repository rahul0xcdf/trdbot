"use client";
import clsx from "clsx";
import { useEngineState, useEngineStatus } from "@/lib/engine-client";
import { fmtAge, LIVENESS_TONE, type EngineHeartbeat, type EngineInstrumentBeat, type Liveness } from "@/lib/engine-types";
import { timeIST } from "@/lib/format";
import { Chip, Empty, Kv, PageHeader, Panel, PanelHead, Tag } from "../ui";
import { LivenessDot } from "../engine/EngineStatus";

/**
 * Engine page: is the local engine running, what is it receiving, when did each
 * stage last run, are the website and Telegram connected, and what went wrong.
 * Every timestamp comes from the engine's own heartbeat; nothing is inferred
 * from this page refreshing.
 */

const BIG: Record<Liveness, string> = {
  RUNNING: "text-up",
  STARTING: "text-accent",
  STALE: "text-accent",
  ERROR: "text-down",
  OFFLINE: "text-down",
  STOPPED: "text-ink-2",
  "NOT CONNECTED": "text-ink-2",
};

function since(iso: string | number | null | undefined, now: number): number | null {
  if (iso == null) return null;
  const t = typeof iso === "number" ? iso * 1000 : Date.parse(iso);
  return Number.isNaN(t) ? null : Math.max(0, (now - t) / 1000);
}

/** "2 min ago" with a dot: green within `okS`, amber within 3×, red beyond (only judged while the market is open). */
function Age({ at, okS, judge, now }: { at: string | number | null | undefined; okS: number; judge: boolean; now: number }) {
  const s = since(at, now);
  const dot = s == null ? "bg-faint" : !judge ? "bg-ink-2" : s <= okS ? "bg-up" : s <= okS * 3 ? "bg-accent" : "bg-down";
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap" suppressHydrationWarning title={typeof at === "string" ? at : undefined}>
      <span className={clsx("size-1.5 rounded-full", dot)} />
      <span className="num text-ink-2">{s == null ? "never" : `${fmtAge(s)} ago`}</span>
    </span>
  );
}

function dataTone(s: string | null | undefined) {
  return s === "LIVE" ? "up" : s === "UNAVAILABLE" ? "down" : s ? "accent" : "neutral";
}

export function EngineView() {
  const { status, transport } = useEngineStatus();
  const { state } = useEngineState<{ settings?: Record<string, unknown>; events?: { t: string; kind: string; text: string }[]; paused?: boolean }>();
  const now = Date.now();
  const hb = status?.heartbeat ?? null;
  const s = status?.status;
  const open = hb?.market_phase === "open";
  const alive = s === "RUNNING" || s === "STARTING";

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        kicker="Local engine"
        title="Engine status"
        right={<Chip tone="info">{transport === "sse" ? "streaming" : transport === "poll" ? "polling 15 s" : "connecting"}</Chip>}
      >
        The quantitative engine runs on your laptop and pushes its state here. This page shows whether it is alive and what each part did last.
      </PageHeader>

      <Panel>
        <div className="flex flex-col gap-4 p-4 sm:flex-row sm:items-start sm:justify-between sm:p-5">
          <div className="min-w-0">
            <div className="flex items-center gap-2.5">
              <LivenessDot status={s} className="size-2.5" />
              <span className={clsx("text-2xl font-semibold tracking-[-0.02em]", s ? BIG[s] : "text-ink-2")}>{s ?? "Checking…"}</span>
              {hb?.paused ? <Chip tone="accent">Paused</Chip> : null}
              {hb?.mode ? <Chip tone={hb.mode === "live" ? "up" : "neutral"}>{hb.mode} mode</Chip> : null}
            </div>
            <p className="mt-1.5 text-sm text-ink">{status?.summary}</p>
            <p className="mt-1 max-w-[60ch] text-sm text-ink-2">{status?.detail}</p>
          </div>
          {hb ? (
            <dl className="grid min-w-[260px] grid-cols-1 gap-x-6 sm:grid-cols-2">
              <Kv k="Last heartbeat" v={<Age at={hb.generated_at} okS={(hb.interval_s || 30) * 2} judge={s !== "STOPPED"} now={now} />} />
              <Kv k="Heartbeat every" v={`${hb.interval_s}s`} />
              <Kv k="Started" v={<span suppressHydrationWarning>{timeIST(hb.started_at, false)}</span>} />
              <Kv k="Uptime" v={fmtAge(hb.uptime_s + (alive ? status?.age_s ?? 0 : 0))} />
              <Kv k="Data provider" v={hb.provider} />
              <Kv k="Market (engine clock)" v={hb.holiday ? `holiday — ${hb.holiday}` : hb.market_phase} />
              <Kv k="Last cycle" v={<Age at={hb.last_cycle_at} okS={open ? 60 : 300} judge={alive} now={now} />} />
              <Kv k="Engine version" v={hb.engine_version} />
            </dl>
          ) : null}
        </div>
      </Panel>

      {!alive ? <StartHelp status={s} /> : null}

      {hb && Object.keys(hb.instruments ?? {}).length ? (
        <Panel>
          <PanelHead title="Pipeline by instrument" sub="When each stage last ran. Dots are judged only while the market is open." right={<Tag kind="engine">heartbeat</Tag>} />
          <div className="overflow-x-auto px-2 pb-3 sm:px-3">
            <table className="w-full min-w-[760px] text-sm">
              <thead>
                <tr className="text-left text-2xs tracking-[0.08em] text-dim uppercase">
                  {["Instrument", "Price", "Data", "Last tick", "Last candle", "Structure", "Option chain", "Evaluation", "Decision"].map((h) => (
                    <th key={h} className="px-2 py-2 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {Object.entries(hb.instruments).map(([k, v]) => (
                  <InstrumentRow key={k} k={k} v={v} open={open} alive={alive} now={now} />
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel>
          <PanelHead title="Connections" />
          <dl className="px-4 pb-4 sm:px-5">
            {hb ? (
              <>
                {Object.entries(hb.publisher ?? {}).map(([kind, p]) => (
                  <Kv
                    key={kind}
                    k={`Website (${kind})`}
                    v={
                      <span className="inline-flex flex-col items-end gap-0.5">
                        <Age at={p.last_ok} okS={(hb.interval_s || 30) * 2} judge={alive} now={now} />
                        {p.error ? <span className="max-w-[40ch] truncate text-2xs text-down" title={p.error}>{p.error}</span> : null}
                      </span>
                    }
                  />
                ))}
                <Kv
                  k="Telegram alerts"
                  v={hb.telegram?.configured ? <span className="inline-flex items-center gap-2">{hb.telegram.enabled ? "on" : "off"} · <Age at={hb.telegram.last_sent_at} okS={86400} judge={false} now={now} /></span> : <span className="text-dim">not configured</span>}
                />
                <Kv
                  k="Telegram commands"
                  v={hb.telegram?.commands?.enabled ? (hb.telegram.commands.error ? <span className="text-down">{hb.telegram.commands.error}</span> : <Age at={hb.telegram.commands.last_poll} okS={60} judge={alive} now={now} />) : <span className="text-dim">off</span>}
                />
                <Kv k="CLI control API" v={hb.control?.ok ? `127.0.0.1:${hb.control.port} (laptop only)` : <span className="text-down">not running</span>} />
                <Kv k="Holiday calendar" v={hb.calendar === "none" ? <span className="text-accent">unknown — weekends only</span> : hb.calendar} />
              </>
            ) : (
              <p className="py-2 text-sm text-dim">No heartbeat yet.</p>
            )}
          </dl>
        </Panel>

        <Panel>
          <PanelHead title="Problems" sub="Notes, data-quality warnings and errors reported by the engine" />
          <div className="flex flex-col gap-2 px-4 pb-4 text-sm sm:px-5">
            {(hb?.notes ?? []).map((n, i) => (
              <p key={`n${i}`} className="rounded-xl border border-accent-line bg-accent-muted px-3 py-2 text-accent">{n}</p>
            ))}
            {(hb?.errors ?? []).map((e, i) => (
              <p key={`e${i}`} className="rounded-xl border border-[#e58c7a40] bg-down-muted px-3 py-2 text-down">{e}</p>
            ))}
            {!hb?.notes?.length && !hb?.errors?.length ? <p className="text-dim">Nothing reported.</p> : null}
          </div>
        </Panel>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel>
          <PanelHead title="Recent engine events" sub="Setups, paper entries/exits, regime changes, data-quality changes, control actions" />
          <ul className="px-4 pb-4 text-sm sm:px-5">
            {(state?.events?.length ? state.events : hb?.events ?? []).slice(-15).reverse().map((e, i) => (
              <li key={i} className="flex gap-3 border-t border-line py-2 first:border-t-0">
                <span className="num w-16 shrink-0 text-dim" suppressHydrationWarning>{timeIST(e.t, false)}</span>
                <Chip tone={e.kind.includes("ERROR") || e.kind === "DATA" ? "down" : e.kind.startsWith("PAPER") || e.kind === "SETUP" ? "accent" : "neutral"}>{e.kind}</Chip>
                <span className="min-w-0 text-ink-2">{e.text}</span>
              </li>
            ))}
            {!(state?.events?.length || hb?.events?.length) ? <li className="py-2 text-dim">No events yet today.</li> : null}
          </ul>
        </Panel>
        <Panel>
          <PanelHead title="Engine settings" sub="As the engine is running them (capital is never published)" right={<Tag kind="engine">config</Tag>} />
          <dl className="px-4 pb-4 sm:px-5">
            {state?.settings ? (
              Object.entries(state.settings)
                .filter(([k]) => k !== "telegram")
                .map(([k, v]) => (
                  <Kv key={k} k={k.replace(/_/g, " ")} v={Array.isArray(v) ? `${v.length} enabled` : typeof v === "object" ? JSON.stringify(v) : String(v)} />
                ))
            ) : (
              <p className="py-2 text-sm text-dim">The engine has not published a full state yet.</p>
            )}
          </dl>
        </Panel>
      </div>
    </div>
  );
}

function InstrumentRow({ k, v, open, alive, now }: { k: string; v: EngineInstrumentBeat; open: boolean; alive: boolean; now: number }) {
  const judge = open && alive;
  return (
    <tr className="border-t border-line align-top">
      <td className="px-2 py-2.5 font-medium text-ink">{k}</td>
      <td className="num px-2 py-2.5 text-ink">
        {v.price != null ? v.price.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : "—"}
        {v.change_pct != null ? <span className={clsx("ml-1.5 text-xs", v.change_pct >= 0 ? "text-up" : "text-down")}>{v.change_pct >= 0 ? "+" : ""}{v.change_pct.toFixed(2)}%</span> : null}
      </td>
      <td className="px-2 py-2.5"><Chip tone={dataTone(v.data_status)}>{v.data_status ?? "—"}</Chip></td>
      <td className="px-2 py-2.5"><Age at={v.last_tick_at} okS={20} judge={judge} now={now} /></td>
      <td className="px-2 py-2.5"><Age at={v.last_candle_at} okS={7 * 60} judge={judge} now={now} /></td>
      <td className="px-2 py-2.5"><Age at={v.last_structure_at} okS={7 * 60} judge={judge} now={now} /></td>
      <td className="px-2 py-2.5">
        <span className="inline-flex flex-col gap-0.5">
          <Age at={v.last_chain_at} okS={3 * 60} judge={judge} now={now} />
          {v.chain_status ? <span className="text-2xs text-dim">{v.chain_status}</span> : null}
        </span>
      </td>
      <td className="px-2 py-2.5"><Age at={v.last_eval_at} okS={7 * 60} judge={judge} now={now} /></td>
      <td className="max-w-[260px] px-2 py-2.5 text-xs text-ink-2">
        {v.regime ? <div className="text-dim">{v.regime.replace(/_/g, " ").toLowerCase()}</div> : null}
        {v.decision ?? "—"}
      </td>
    </tr>
  );
}

function StartHelp({ status }: { status: Liveness | undefined }) {
  return (
    <Panel>
      <PanelHead title={status === "STALE" ? "The engine has gone quiet" : "Start the engine on your laptop"} />
      <div className="px-4 pb-4 text-sm text-ink-2 sm:px-5">
        {status === "STALE" ? (
          <p className="mb-3">Heartbeats stopped arriving. Usually the laptop went to sleep or lost Wi-Fi; the engine re-syncs by itself when it wakes. If it does not, check it from a terminal:</p>
        ) : (
          <p className="mb-3">Nothing on this site is live until the engine is running. From the project folder:</p>
        )}
        <pre className="overflow-x-auto rounded-xl border border-line bg-bg-sunk px-3 py-2.5 text-xs leading-6 text-ink">
{`./trdbot setup      # first time: data provider, website token, Telegram
./trdbot doctor     # check keys and connections
./trdbot start      # run in the background
./trdbot status     # what it is doing
./trdbot logs -f    # follow the log`}
        </pre>
      </div>
    </Panel>
  );
}

export type { EngineHeartbeat };
export { LIVENESS_TONE };
