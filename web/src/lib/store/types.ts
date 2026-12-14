import type { DeskPayload, LabReport, PaperSettings, PaperTrade } from "../desk-types";
import type { MetricRow, Session, Snapshot, SnapshotMeta } from "../types";
import type { StockRadar } from "../stock-types";

export interface ListFilter {
  limit?: number;
  session?: Session;
  from?: string; // YYYY-MM-DD (IST trade/generation date)
  to?: string;
}

export interface Store {
  kind: "postgres" | "file" | "memory" | "demo";
  note?: string;
  putSnapshot(s: Snapshot): Promise<void>;
  getSnapshot(id: string): Promise<Snapshot | null>;
  listMeta(f?: ListFilter): Promise<SnapshotMeta[]>;
  latestBySession(): Promise<Partial<Record<Session, Snapshot>>>;
  /** Most recent N snapshots of one session, newest first (full payloads). */
  recent(session: Session, n: number): Promise<Snapshot[]>;
  putMetrics(rows: MetricRow[]): Promise<number>;
  listMetrics(limit?: number): Promise<MetricRow[]>;
  /** Changes whenever anything new is stored — lets clients skip unchanged polls. */
  version(): Promise<string>;
  /** Live desk: latest payload (trades stripped) + paper trades upserted from it. */
  putDesk(p: DeskPayload): Promise<void>;
  getDesk(): Promise<DeskPayload | null>;
  listTrades(limit?: number): Promise<PaperTrade[]>;
  getSettings(): Promise<{ settings: Partial<PaperSettings>; updated_at: string } | null>;
  putSettings(s: Partial<PaperSettings>): Promise<void>;
  /** Strategy lab report (tools/strategy_lab.py). */
  putLab(r: LabReport): Promise<void>;
  getLab(): Promise<LabReport | null>;
  /** Stock options radar (modules/stocks.py). */
  putStocks(r: StockRadar): Promise<void>;
  getStocks(): Promise<StockRadar | null>;
  /** Local engine documents (engine / engine_heartbeat / engine_lab): one desk_state row each, newest wins. */
  putDoc(id: EngineDocId, generatedAt: string, payload: unknown): Promise<void>;
  getDoc<T = unknown>(id: EngineDocId): Promise<{ payload: T; received_at: string } | null>;
}

export type EngineDocId = "engine" | "engine_heartbeat" | "engine_lab";

/** Split a desk payload into what is stored as "latest" and the trades to upsert. */
export function splitDesk(p: DeskPayload): { latest: DeskPayload; trades: PaperTrade[] } {
  // One row per trade id: Postgres rejects an upsert that touches the same id twice ("ON CONFLICT
  // DO UPDATE command cannot affect row a second time" → HTTP 500 on the afternoon leg's first
  // publish, whose history repeated the morning's trades). Today's copy is the fresher one.
  const byId = new Map<string, PaperTrade>();
  for (const t of [...(p.history ?? []), ...(p.trades ?? [])]) byId.set(t.id, t);
  const trades = [...byId.values()];
  const latest = { ...p, received_at: new Date().toISOString() };
  delete latest.history;
  delete latest.trades;
  return { latest, trades };
}
