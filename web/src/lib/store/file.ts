import { promises as fs } from "fs";
import path from "path";
import type { DeskPayload, LabReport, PaperSettings, PaperTrade } from "../desk-types";
import type { StockRadar } from "../stock-types";
import type { MetricRow, Snapshot } from "../types";
import { MemoryStore } from "./memory";

/**
 * JSON-file store for local development (no DATABASE_URL). On Vercel the
 * filesystem is read-only except /tmp, which does not survive between
 * function instances — the UI says so, and you should set DATABASE_URL.
 */
export class FileStore extends MemoryStore {
  private loaded = false;
  constructor(private dir: string, ephemeral: boolean) {
    super();
    this.kind = ephemeral ? "memory" : "file";
    this.note = ephemeral
      ? "No DATABASE_URL — snapshots are kept in /tmp and will be lost. Set DATABASE_URL."
      : `Local files in ${dir}`;
  }
  async load() {
    if (this.loaded) return;
    this.loaded = true;
    try {
      const raw = await fs.readFile(path.join(this.dir, "store.json"), "utf8");
      const j = JSON.parse(raw) as {
        snapshots: Snapshot[];
        metrics: MetricRow[];
        desk?: DeskPayload | null;
        trades?: PaperTrade[];
        settings?: { settings: Partial<PaperSettings>; updated_at: string } | null;
        lab?: LabReport | null;
        stocks?: StockRadar | null;
        docs?: [string, { payload: unknown; received_at: string }][];
      };
      j.snapshots.forEach((s) => this.snaps.set(s.id, s));
      j.metrics.forEach((m) => this.metrics.set(new Date(m.ts).toISOString(), m));
      this.desk = j.desk ?? null;
      (j.trades ?? []).forEach((t) => this.trades.set(t.id, t));
      this.settings = j.settings ?? null;
      this.lab = j.lab ?? null;
      this.stocks = j.stocks ?? null;
      (j.docs ?? []).forEach(([k, v]) => this.docs.set(k as never, v));
    } catch {
      /* first run */
    }
  }
  protected async persist() {
    try {
      await fs.mkdir(this.dir, { recursive: true });
      const body = JSON.stringify({
        snapshots: [...this.snaps.values()],
        metrics: [...this.metrics.values()],
        desk: this.desk,
        trades: [...this.trades.values()],
        settings: this.settings,
        lab: this.lab,
        stocks: this.stocks,
        docs: [...this.docs.entries()],
      });
      await fs.writeFile(path.join(this.dir, "store.json"), body);
    } catch (e) {
      console.warn("[store] file persist failed", e);
    }
  }
}
