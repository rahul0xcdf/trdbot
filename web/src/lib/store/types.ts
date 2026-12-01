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
}

/** Split a desk payload into what is stored as "latest" and the trades to upsert. */
export function splitDesk(p: DeskPayload): { latest: DeskPayload; trades: PaperTrade[] } {
  const trades = [...(p.history ?? []), ...(p.trades ?? [])];
  const latest = { ...p, received_at: new Date().toISOString() };
  delete latest.history;
  delete latest.trades;
  return { latest, trades };
}
