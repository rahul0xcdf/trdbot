import type { Pool } from "pg";
import { getPool } from "../db";
import { toMeta } from "../derive";
import type { MetricRow, Session, Snapshot, SnapshotMeta } from "../types";
import type { DeskPayload, LabReport, PaperSettings, PaperTrade } from "../desk-types";
import type { StockRadar } from "../stock-types";
import { splitDesk, type EngineDocId, type ListFilter, type Store } from "./types";

/**
 * Snapshots and metrics in Lakebase Postgres on Neon (node-postgres, pooled
 * DATABASE_URL). The schema lives in db/migrations and is applied with
 * `npm run db:migrate` — this class never runs DDL on the request path.
 */
export class PostgresStore implements Store {
  kind = "postgres" as const;
  note = "Lakebase Postgres on Neon";
  private get pool(): Pool {
    return getPool();
  }

  private async q<T = Record<string, unknown>>(sql: string, params: unknown[] = []): Promise<T[]> {
    try {
      return (await this.pool.query(sql, params)).rows as T[];
    } catch (e) {
      const err = e as { code?: string; message: string };
      if (err.code === "42P01") throw new Error("Database tables are missing — run `npm run db:migrate`.");
      throw e;
    }
  }

  async putSnapshot(s: Snapshot) {
    const meta = toMeta(s);
    await this.q(
      `insert into snapshots (id, session, generated_at, trade_date, bias, meta, payload)
       values ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb)
       on conflict (id) do update set payload = excluded.payload, meta = excluded.meta,
         bias = excluded.bias, trade_date = excluded.trade_date, received_at = now()`,
      [s.id, s.session, s.generated_at, s.trade_date, meta.bias, JSON.stringify(meta), JSON.stringify(s)],
    );
  }

  async getSnapshot(id: string) {
    const rows = await this.q<{ payload: Snapshot }>(`select payload from snapshots where id = $1`, [id]);
    return rows[0]?.payload ?? null;
  }

  async listMeta(f: ListFilter = {}): Promise<SnapshotMeta[]> {
    const where: string[] = [];
    const params: unknown[] = [];
    if (f.session) where.push(`session = $${params.push(f.session)}`);
    if (f.from) where.push(`(generated_at at time zone 'Asia/Kolkata')::date >= $${params.push(f.from)}::date`);
    if (f.to) where.push(`(generated_at at time zone 'Asia/Kolkata')::date <= $${params.push(f.to)}::date`);
    const rows = await this.q<{ meta: SnapshotMeta }>(
      `select meta from snapshots ${where.length ? `where ${where.join(" and ")}` : ""}
       order by generated_at desc limit $${params.push(f.limit ?? 200)}`,
      params,
    );
    return rows.map((r) => r.meta);
  }

  async latestBySession() {
    const rows = await this.q<{ payload: Snapshot }>(
      `select distinct on (session) payload from snapshots order by session, generated_at desc`,
    );
    const out: Partial<Record<Session, Snapshot>> = {};
    rows.forEach((r) => (out[r.payload.session] = r.payload));
    return out;
  }

  async recent(session: Session, n: number) {
    const rows = await this.q<{ payload: Snapshot }>(
      `select payload from snapshots where session = $1 order by generated_at desc limit $2`,
      [session, n],
    );
    return rows.map((r) => r.payload);
  }

  async putMetrics(rows: MetricRow[]) {
    if (!rows.length) return 0;
    // One statement for the whole batch (backfill sends ~40+ rows).
    await this.q(
      `insert into metrics (ts, pcr, vix, max_pain, fii_net, dii_net, source)
       select * from unnest($1::timestamptz[], $2::float8[], $3::float8[], $4::float8[], $5::float8[], $6::float8[], $7::text[])
       on conflict (ts) do update set pcr = excluded.pcr, vix = excluded.vix, max_pain = excluded.max_pain,
         fii_net = excluded.fii_net, dii_net = excluded.dii_net, source = excluded.source`,
      [
        rows.map((r) => r.ts),
        rows.map((r) => r.pcr),
        rows.map((r) => r.vix),
        rows.map((r) => r.max_pain),
        rows.map((r) => r.fii_net),
        rows.map((r) => r.dii_net),
        rows.map((r) => r.source ?? null),
      ],
    );
    return rows.length;
  }

  async listMetrics(limit = 120) {
    const rows = await this.q<MetricRow & { ts: Date }>(
      `select ts, pcr, vix, max_pain, fii_net, dii_net, source
         from (select * from metrics order by ts desc limit $1) t order by ts asc`,
      [limit],
    );
    return rows.map((r) => ({ ...r, ts: new Date(r.ts).toISOString() }));
  }

  async version() {
    const rows = await this.q<{ s: string; m: string; n: number }>(
      `select coalesce(max(received_at)::text, 'none') as s,
              (select coalesce(max(ts)::text, 'none') from metrics) as m,
              count(*)::int as n
         from snapshots`,
    );
    return `pg:${rows[0].s}:${rows[0].m}:${rows[0].n}`;
  }

  async putDesk(p: DeskPayload) {
    const { latest, trades } = splitDesk(p);
    await this.q(
      `insert into desk_state (id, generated_at, payload) values ('latest', $1, $2::jsonb)
       on conflict (id) do update set generated_at = excluded.generated_at, payload = excluded.payload, received_at = now()`,
      [latest.generated_at, JSON.stringify(latest)],
    );
    if (!trades.length) return;
    await this.q(
      `insert into paper_trades (id, trade_date, index_key, status, net_pnl, payload)
       select * from unnest($1::text[], $2::date[], $3::text[], $4::text[], $5::float8[], $6::jsonb[])
       on conflict (id) do update set status = excluded.status, net_pnl = excluded.net_pnl,
         payload = excluded.payload, updated_at = now()`,
      [
        trades.map((t) => t.id),
        trades.map((t) => t.date),
        trades.map((t) => t.key),
        trades.map((t) => t.status),
        trades.map((t) => t.pnl?.net ?? null),
        trades.map((t) => JSON.stringify(t)),
      ],
    );
  }

  async getDesk() {
    const rows = await this.q<{ payload: DeskPayload }>(`select payload from desk_state where id = 'latest'`);
    return rows[0]?.payload ?? null;
  }

  async listTrades(limit = 500) {
    const rows = await this.q<{ payload: PaperTrade }>(
      `select payload from paper_trades order by trade_date desc, id desc limit $1`,
      [limit],
    );
    return rows.map((r) => r.payload);
  }

  async getSettings() {
    const rows = await this.q<{ settings: Partial<PaperSettings>; updated_at: Date }>(
      `select settings, updated_at from paper_settings where id = 1`,
    );
    return rows[0] ? { settings: rows[0].settings, updated_at: new Date(rows[0].updated_at).toISOString() } : null;
  }

  async putSettings(s: Partial<PaperSettings>) {
    await this.q(
      `insert into paper_settings (id, settings) values (1, $1::jsonb)
       on conflict (id) do update set settings = excluded.settings, updated_at = now()`,
      [JSON.stringify(s)],
    );
  }

  async putLab(r: LabReport) {
    await this.q(
      `insert into desk_state (id, generated_at, payload) values ('lab', $1, $2::jsonb)
       on conflict (id) do update set generated_at = excluded.generated_at, payload = excluded.payload, received_at = now()`,
      [r.generated_at, JSON.stringify(r)],
    );
  }

  async getLab() {
    const rows = await this.q<{ payload: LabReport }>(`select payload from desk_state where id = 'lab'`);
    return rows[0]?.payload ?? null;
  }

  /** Stock radar: one row in desk_state (id = 'stocks'), like the lab report — no migration needed. */
  async putStocks(r: StockRadar) {
    await this.q(
      `insert into desk_state (id, generated_at, payload) values ('stocks', $1, $2::jsonb)
       on conflict (id) do update set generated_at = excluded.generated_at, payload = excluded.payload, received_at = now()`,
      [r.generated_at, JSON.stringify(r)],
    );
  }

  async getStocks() {
    const rows = await this.q<{ payload: StockRadar; received_at: Date }>(`select payload, received_at from desk_state where id = 'stocks'`);
    return rows[0] ? { ...rows[0].payload, received_at: new Date(rows[0].received_at).toISOString() } : null;
  }

  /** Local engine documents: one desk_state row per id (no migration — same table as the lab / stocks rows). */
  /**
   * Engine documents live in ops.engine_documents (migration 0003; the engine writes them directly).
   * Before that migration is applied they fall back to the old desk_state rows (ingest path).
   */
  async putDoc(id: EngineDocId, generatedAt: string, payload: unknown) {
    try {
      await this.pool.query(
        `insert into ops.engine_documents (kind, generated_at, payload) values ($1, $2, $3::jsonb)
         on conflict (kind) do update set generated_at = excluded.generated_at, payload = excluded.payload, updated_at = now()`,
        [id, generatedAt, JSON.stringify(payload)],
      );
      return;
    } catch (e) {
      if (!missingRelation(e)) throw e;
    }
    await this.q(
      `insert into desk_state (id, generated_at, payload) values ($1, $2, $3::jsonb)
       on conflict (id) do update set generated_at = excluded.generated_at, payload = excluded.payload, received_at = now()`,
      [id, generatedAt, JSON.stringify(payload)],
    );
  }

  async getDoc<T = unknown>(id: EngineDocId) {
    try {
      const r = await this.pool.query(`select payload, updated_at from ops.engine_documents where kind = $1`, [id]);
      if (r.rows[0]) return { payload: r.rows[0].payload as T, received_at: new Date(r.rows[0].updated_at).toISOString() };
    } catch (e) {
      if (!missingRelation(e)) throw e;
    }
    const rows = await this.q<{ payload: T; received_at: Date }>(`select payload, received_at from desk_state where id = $1`, [id]);
    return rows[0] ? { payload: rows[0].payload, received_at: new Date(rows[0].received_at).toISOString() } : null;
  }

  /** Round-trip check for /api/health. */
  async ping() {
    const rows = await this.q<{ now: Date; snapshots: number; metrics: number; migrations: string[] }>(
      `select now(),
              (select count(*)::int from snapshots) as snapshots,
              (select count(*)::int from metrics) as metrics,
              (select coalesce(array_agg(name order by name), '{}') from schema_migrations) as migrations`,
    );
    return rows[0];
  }
}

/** 42P01 undefined_table, 3F000 invalid_schema_name — the engine migration (0003) is not applied yet. */
export function missingRelation(e: unknown): boolean {
  const code = (e as { code?: string })?.code;
  return code === "42P01" || code === "3F000";
}
