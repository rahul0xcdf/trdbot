import { isoDateIST } from "../format";
import { toMeta } from "../derive";
import type { MetricRow, Session, Snapshot, SnapshotMeta } from "../types";
import type { DeskPayload, LabReport, PaperSettings, PaperTrade } from "../desk-types";
import type { StockRadar } from "../stock-types";
import { splitDesk, type EngineDocId, type ListFilter, type Store } from "./types";

/** In-memory store. Also the base for the file store and the demo store. */
export class MemoryStore implements Store {
  kind: Store["kind"] = "memory";
  note?: string;
  protected snaps = new Map<string, Snapshot>();
  protected metrics = new Map<string, MetricRow>();
  protected rev = 0;
  protected desk: DeskPayload | null = null;
  protected trades = new Map<string, PaperTrade>();
  protected settings: { settings: Partial<PaperSettings>; updated_at: string } | null = null;
  protected lab: LabReport | null = null;
  protected stocks: StockRadar | null = null;
  protected docs = new Map<EngineDocId, { payload: unknown; received_at: string }>();

  async putSnapshot(s: Snapshot) {
    this.snaps.set(s.id, s);
    this.rev++;
    await this.persist();
  }
  async getSnapshot(id: string) {
    return this.snaps.get(id) ?? null;
  }
  protected sorted(): Snapshot[] {
    return [...this.snaps.values()].sort((a, b) => +new Date(b.generated_at) - +new Date(a.generated_at));
  }
  async listMeta(f: ListFilter = {}): Promise<SnapshotMeta[]> {
    return this.sorted()
      .filter((s) => !f.session || s.session === f.session)
      .filter((s) => !f.from || isoDateIST(s.generated_at) >= f.from)
      .filter((s) => !f.to || isoDateIST(s.generated_at) <= f.to)
      .slice(0, f.limit ?? 200)
      .map(toMeta);
  }
  async latestBySession() {
    const out: Partial<Record<Session, Snapshot>> = {};
    for (const s of this.sorted()) if (!out[s.session]) out[s.session] = s;
    return out;
  }
  async recent(session: Session, n: number) {
    return this.sorted().filter((s) => s.session === session).slice(0, n);
  }
  async putMetrics(rows: MetricRow[]) {
    rows.forEach((r) => this.metrics.set(new Date(r.ts).toISOString(), r));
    this.rev++;
    await this.persist();
    return rows.length;
  }
  async listMetrics(limit = 120) {
    return [...this.metrics.values()].sort((a, b) => +new Date(a.ts) - +new Date(b.ts)).slice(-limit);
  }
  async version() {
    const newest = this.sorted()[0];
    return `${this.kind}:${this.rev}:${newest?.id ?? "none"}`;
  }
  async putDesk(p: DeskPayload) {
    const { latest, trades } = splitDesk(p);
    this.desk = latest;
    trades.forEach((t) => this.trades.set(t.id, t));
    await this.persist();
  }
  async getDesk() {
    return this.desk;
  }
  async listTrades(limit = 500) {
    return [...this.trades.values()].sort((a, b) => (a.id < b.id ? 1 : -1)).slice(0, limit);
  }
  async getSettings() {
    return this.settings;
  }
  async putSettings(s: Partial<PaperSettings>) {
    this.settings = { settings: s, updated_at: new Date().toISOString() };
    this.rev++;
    await this.persist();
  }
  async putLab(r: LabReport) {
    this.lab = r;
    await this.persist();
  }
  async getLab() {
    return this.lab;
  }
  async putStocks(r: StockRadar) {
    this.stocks = { ...r, received_at: new Date().toISOString() };
    await this.persist();
  }
  async getStocks() {
    return this.stocks;
  }
  async putDoc(id: EngineDocId, _generatedAt: string, payload: unknown) {
    this.docs.set(id, { payload, received_at: new Date().toISOString() });
    if (id !== "engine_heartbeat") this.rev++;
    await this.persist();
  }
  async getDoc<T = unknown>(id: EngineDocId) {
    const d = this.docs.get(id);
    return d ? { payload: d.payload as T, received_at: d.received_at } : null;
  }
  protected async persist() {}
}
