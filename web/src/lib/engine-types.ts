/**
 * Types for the local engine's documents (engine/service/runner.py heartbeat,
 * engine/state.py full state) and the one rule that decides whether the engine
 * is alive. The website never infers "live" from its own refreshing: only from
 * the age of the engine's last heartbeat.
 */

export type EngineRunState = "starting" | "running" | "stopped" | "error";
export type DataStatus = "LIVE" | "DELAYED" | "HISTORICAL" | "CACHED" | "UNAVAILABLE";

export interface EngineInstrumentBeat {
  price: number | null;
  change_pct: number | null;
  data_status: DataStatus | null;
  regime: string | null;
  decision: string | null;
  last_tick_at: string | null;
  last_candle_at: string | null;
  last_structure_at: string | null;
  last_eval_at: string | null;
  last_chain_at: string | null;
  chain_status: DataStatus | null;
}

export interface EngineEvent {
  t: string;
  kind: string;
  text: string;
}

export interface EngineHeartbeat {
  kind: "engine_heartbeat";
  schema_version: number;
  generated_at: string;
  state: EngineRunState;
  paused: boolean;
  mode: "live" | "research" | string;
  provider: string;
  market_phase: "closed" | "preopen" | "open" | "post" | string;
  holiday: string | null;
  interval_s: number;
  started_at: string;
  uptime_s: number;
  engine_version: string;
  last_cycle_at: string | null;
  instruments: Record<string, EngineInstrumentBeat>;
  publisher: Record<string, { last_ok: number | null; error: string | null; pending: boolean }>;
  telegram: {
    enabled: boolean;
    configured: boolean;
    last_sent_at: string | null;
    commands: { enabled: boolean; last_poll: number | null; error: string | null };
  };
  control: { port: number; ok: boolean };
  calendar: string;
  notes: string[];
  errors: string[];
  events: EngineEvent[];
}

export type Liveness = "RUNNING" | "STARTING" | "STALE" | "OFFLINE" | "STOPPED" | "ERROR" | "NOT CONNECTED";

export interface EngineStatus {
  status: Liveness;
  /** one line for badges */
  summary: string;
  /** why this status (for the page) */
  detail: string;
  age_s: number | null;
  heartbeat: EngineHeartbeat | null;
  received_at: string | null;
  server_time: string;
  /** full-state document timestamp (structure / decisions), separate from the heartbeat */
  state_generated_at: string | null;
}

/** RUNNING while heartbeats arrive within 3 intervals; STALE up to 15 min (laptop asleep / Wi-Fi); OFFLINE after. */
export function liveness(hb: EngineHeartbeat | null, receivedAt: string | null, now = Date.now(), stateAt: string | null = null): EngineStatus {
  const base = { heartbeat: hb, received_at: receivedAt, server_time: new Date(now).toISOString(), state_generated_at: stateAt };
  if (!hb) {
    return { ...base, status: "NOT CONNECTED", summary: "Engine not connected", detail: "No heartbeat has ever reached this website. Start the engine on your laptop with `trdbot start`.", age_s: null };
  }
  const age = Math.max(0, (now - Date.parse(hb.generated_at)) / 1000);
  const iv = hb.interval_s || 30;
  if (hb.state === "stopped") {
    return { ...base, status: "STOPPED", summary: "Engine stopped", detail: `Stopped cleanly ${fmtAge(age)} ago (trdbot stop).`, age_s: age };
  }
  if (age > 15 * 60) {
    return { ...base, status: "OFFLINE", summary: "Engine offline", detail: `Last heartbeat ${fmtAge(age)} ago — the laptop is off, asleep or disconnected. Nothing on this site is live.`, age_s: age };
  }
  if (age > 3 * iv) {
    return { ...base, status: "STALE", summary: `No heartbeat for ${fmtAge(age)}`, detail: `Expected every ${iv}s. The laptop may be asleep or offline; treat all engine data as stale.`, age_s: age };
  }
  if (hb.state === "error") {
    return { ...base, status: "ERROR", summary: "Engine error", detail: hb.errors?.[hb.errors.length - 1] ?? "The engine reported an error at start-up.", age_s: age };
  }
  if (hb.state === "starting") {
    return { ...base, status: "STARTING", summary: "Engine starting", detail: "Syncing history before the first analysis.", age_s: age };
  }
  const data = Object.values(hb.instruments ?? {}).map((i) => i.data_status).filter(Boolean);
  const live = hb.mode === "live" && data.length > 0 && data.every((d) => d === "LIVE");
  const summary = `Engine running · ${hb.paused ? "paused · " : ""}${live ? "LIVE data" : hb.mode === "research" ? "research mode" : `data ${data.join("/") || "—"}`}`;
  const detail =
    hb.mode === "research"
      ? "No authorised live feed is configured, so every decision is capped at WAIT (no paper entries)."
      : live
        ? "Receiving live data; decisions and paper trades are active" + (hb.paused ? " — but paused from the CLI / Telegram." : ".")
        : "Running, but at least one instrument's data is not LIVE — new trade decisions are blocked for it.";
  return { ...base, status: "RUNNING", summary, detail, age_s: age };
}

export function fmtAge(s: number): string {
  if (s < 90) return `${Math.round(s)}s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${(s / 3600).toFixed(1)} h`;
  return `${Math.round(s / 86400)} days`;
}

export const LIVENESS_TONE: Record<Liveness, "up" | "down" | "accent" | "neutral"> = {
  RUNNING: "up",
  STARTING: "accent",
  STALE: "accent",
  ERROR: "down",
  OFFLINE: "down",
  STOPPED: "neutral",
  "NOT CONNECTED": "neutral",
};
