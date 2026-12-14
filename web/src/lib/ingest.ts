/**
 * Validation for what the engine POSTs. Deliberately loose on the inner
 * data (every engine layer is best-effort and may be missing) but strict on
 * the envelope so a bad payload can't break the terminal.
 */
import { z } from "zod";
import { snapshotId } from "./derive";
import type { MetricRow, Snapshot } from "./types";

const SessionZ = z.enum(["premarket", "midday", "evening", "monthly"]);

export const SnapshotIn = z.object({
  // v1 came from the old AI engine; only the rules-based engine (v2) is accepted now.
  schema_version: z.number().int().min(2, "schema_version 2+ (rules-based engine) required"),
  session: SessionZ,
  generated_at: z.string().refine((s) => !Number.isNaN(Date.parse(s)), "generated_at must be an ISO time"),
  trade_date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable().optional(),
  plan_for: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable().optional(),
  market_status: z.string().nullable().optional(),
  source: z.record(z.string(), z.any()).optional(),
  data: z.record(z.string(), z.any()),
  indices: z.partialRecord(z.enum(["NIFTY", "BANKNIFTY"]), z.record(z.string(), z.any())).optional(),
  decision: z.record(z.string(), z.any()).nullable().optional(),
  account: z.record(z.string(), z.any()).nullable().optional(),
  ai: z.record(z.string(), z.string()).nullable().optional(),
  note: z.string().nullable().optional(),
  telegram_html: z.string().max(60_000).nullable().optional(),
});

const MetricZ = z.object({
  ts: z.string().refine((s) => !Number.isNaN(Date.parse(s))),
  pcr: z.number().nullable(),
  vix: z.number().nullable(),
  max_pain: z.number().nullable(),
  fii_net: z.number().nullable(),
  dii_net: z.number().nullable(),
  source: z.string().optional(),
});

/** Live desk payload (live.py). Loose inside, strict on the envelope. */
export const DeskIn = z.object({
  kind: z.literal("desk"),
  schema: z.number().int().min(1),
  generated_at: z.string().refine((s) => !Number.isNaN(Date.parse(s)), "generated_at must be an ISO time"),
  mode: z.enum(["live", "pre", "eod"]),
  indices: z.record(z.string(), z.any()),
  paper: z.record(z.string(), z.any()),
  trades: z.array(z.object({ id: z.string().min(3).max(64), date: z.string(), key: z.string(), status: z.string() }).passthrough()).max(50).optional(),
  history: z.array(z.object({ id: z.string().min(3).max(64), date: z.string(), key: z.string(), status: z.string() }).passthrough()).max(2000).nullable().optional(),
}).passthrough();

/** Strategy lab report (tools/strategy_lab.py). */
export const LabIn = z.object({
  kind: z.literal("lab"),
  ok: z.literal(true),
  generated_at: z.string().refine((s) => !Number.isNaN(Date.parse(s)), "generated_at must be an ISO time"),
  strategies: z.array(z.record(z.string(), z.any())).max(30),
}).passthrough();

/** Stock options radar (modules/stocks.py via bot.py). */
export const StocksIn = z.object({
  kind: z.literal("stocks"),
  ok: z.literal(true),
  schema: z.number().int().min(1),
  generated_at: z.string().refine((s) => !Number.isNaN(Date.parse(s)), "generated_at must be an ISO time"),
  lists: z.record(z.string(), z.record(z.string(), z.array(z.string()).max(20))),
  stocks: z.record(z.string(), z.record(z.string(), z.any())),
  universe: z.array(z.object({ symbol: z.string().min(1).max(32) }).passthrough()).max(400),
}).passthrough();

const IsoTime = z.string().refine((s) => !Number.isNaN(Date.parse(s)), "generated_at must be an ISO time");
const Inst = z.enum(["NIFTY", "SENSEX"]);

/** Local engine heartbeat (engine/service/runner.heartbeat) — small, every ~30 s while the engine runs. */
export const EngineHeartbeatIn = z.object({
  kind: z.literal("engine_heartbeat"),
  schema_version: z.number().int().min(1),
  generated_at: IsoTime,
  state: z.enum(["starting", "running", "stopped", "error"]),
  interval_s: z.number().positive().max(3600),
  instruments: z.record(Inst, z.record(z.string(), z.any())).optional(),
}).passthrough();

/** Full engine state (engine/state.document) — structure, zones, decisions, paper book. */
export const EngineIn = z.object({
  kind: z.literal("engine"),
  schema_version: z.number().int().min(1),
  generated_at: IsoTime,
  mode: z.string().max(20),
  instruments: z.record(Inst, z.record(z.string(), z.any())),
}).passthrough();

/** Engine strategy-lab backtest reports (python main.py backtest --publish). */
export const EngineLabIn = z.object({
  kind: z.literal("engine_lab"),
  generated_at: IsoTime,
  reports: z.array(z.record(z.string(), z.any())).max(10),
}).passthrough();

export const MetricsIn = z.object({
  kind: z.literal("metrics"),
  rows: z.array(MetricZ).max(5000),
});

export function toSnapshot(p: z.infer<typeof SnapshotIn>): Snapshot {
  return {
    id: snapshotId(p.session, p.generated_at),
    schema_version: p.schema_version,
    session: p.session,
    generated_at: p.generated_at,
    trade_date: p.trade_date ?? null,
    plan_for: p.plan_for ?? null,
    market_status: p.market_status ?? null,
    source: p.source as Snapshot["source"],
    data: p.data as Snapshot["data"],
    indices: (p.indices ?? {}) as Snapshot["indices"],
    decision: (p.decision ?? null) as Snapshot["decision"],
    account: (p.account ?? null) as Snapshot["account"],
    ai: p.ai ?? null,
    note: p.note ?? null,
    telegram_html: p.telegram_html ?? null,
    received_at: new Date().toISOString(),
  };
}

export function toMetricRows(p: z.infer<typeof MetricsIn>): MetricRow[] {
  return p.rows.map((r) => ({ ...r, ts: new Date(r.ts).toISOString() }));
}

/** Constant-time compare so the token can't be guessed byte by byte. */
export function tokenOk(header: string | null, expected: string | undefined): boolean {
  if (!expected) return false;
  const got = (header ?? "").replace(/^Bearer\s+/i, "");
  if (got.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < got.length; i++) diff |= got.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}
