import "server-only";
import { databaseConfigured, getPool } from "./db";
import { missingRelation } from "./store/postgres";

/**
 * Read-only queries over the engine's Neon tables (migration 0003). The website never writes trading
 * records and never computes a signal: it only reads what the engine stored. Without a database (local
 * file store) or before the migration, every view answers with `available: false` and says why —
 * never with sample numbers.
 */

export type View<T> = { available: boolean; note?: string; rows: T[] };

async function q<T>(sql: string, params: unknown[] = []): Promise<View<T>> {
  if (!databaseConfigured()) return { available: false, note: "no database configured on this site", rows: [] };
  try {
    const r = await getPool().query(sql, params);
    return { available: true, rows: r.rows as T[] };
  } catch (e) {
    if (missingRelation(e)) return { available: false, note: "engine tables not created yet (apply migration 0003)", rows: [] };
    throw e;
  }
}

export const INSTRUMENTS = ["NIFTY", "SENSEX"] as const;
export type Instrument = (typeof INSTRUMENTS)[number];

export const engineDb = {
  candles: (inst: Instrument, tf: string, limit: number) =>
    q<{ t: string; o: number; h: number; l: number; c: number; v: number | null; source: string; status: string }>(
      `select * from (select t, o, h, l, c, v, source, status from market.candles where instrument = $1 and tf = $2
        order by t desc limit $3) x order by t`,
      [inst, tf, limit],
    ),
  signals: (inst: Instrument | null, limit: number) =>
    q(
      `select id, t, instrument, strategy, direction, state, stage, entry, stop, t1, t2, rr, data_status, validation,
              payload->'reasons' as reasons, payload->'gates' as gates, payload->'evidence' as evidence, payload->>'trigger' as trigger
         from analytics.signals where ($1::text is null or instrument = $1) order by t desc limit $2`,
      [inst, limit],
    ),
  zones: (inst: Instrument, limit: number) =>
    q(
      `select z.id, z.instrument, z.created_at, z.first_seen_at, z.lo, z.hi, z.timeframe, z.side, z.score, z.grade, z.sources,
              z.invalidation, (select json_agg(e order by e.t desc) from (select t, event, status, price from analytics.zone_events
                                where zone_id = z.id order by t desc limit 8) e) as events
         from analytics.zones z where z.instrument = $1 order by z.first_seen_at desc limit $2`,
      [inst, limit],
    ),
  optionMetrics: (inst: Instrument, limit: number) =>
    q(
      `select * from (select t, expiry, atm_iv, call_iv, put_iv, skew, pcr_oi, pcr_volume, max_pain, straddle, expected_move,
              gex_estimate, status from analytics.option_metrics where instrument = $1 order by t desc limit $2) x order by t`,
      [inst, limit],
    ),
  ivDaily: (inst: Instrument) =>
    q(`select d, atm_iv, hv20, expiry from analytics.iv_daily where instrument = $1 order by d desc limit 260`, [inst]),
  positions: (limit: number) =>
    q(
      `select id, instrument, strategy, direction, symbol, strike, kind, expiry, lots, qty, open_qty, status, entry_premium,
              entry_spot, stop_spot, target_spot, target2_spot, trail_spot, opened_at, closed_at, exit_reason, exit_premium,
              exit_spot, gross, charges, net, realized, mark_premium, unrealized, marked_at, data_status, iv, delta
         from trading.paper_positions order by opened_at desc limit $1`,
      [limit],
    ),
  executions: (limit: number) =>
    q(
      `select e.t, o.position_id, o.purpose, e.side, e.qty, e.price, e.price_source, e.spread, e.slippage, e.charges, o.symbol
         from trading.paper_executions e join trading.paper_orders o on o.id = e.order_id order by e.t desc limit $1`,
      [limit],
    ),
  dayState: () => q(`select day, trades, realized, consecutive_losses, circuit_breaker from trading.day_state order by day desc limit 60`),
  forward: (limit: number) =>
    q(
      `select id, instrument, strategy, direction, entry, stop, target, rr, opened_at, status, closed_at, exit_reason, pts, r, data_status
         from trading.forward_trades order by opened_at desc limit $1`,
      [limit],
    ),
  riskEvents: (limit: number) => q(`select t, instrument, kind, detail from trading.risk_events order by t desc limit $1`, [limit]),
  reports: (kind: string | null, limit: number) =>
    q(`select id, kind, trade_date, t, text, sent from ops.reports where ($1::text is null or kind = $1) order by t desc limit $2`, [
      kind,
      limit,
    ]),
  news: (limit: number) =>
    q(
      `select id, published_at, source, headline, url, category, instruments, impact, classification, fact, interpretation
         from ops.news_items order by published_at desc nulls last limit $1`,
      [limit],
    ),
  econ: () => q(`select id, at, d, title, country, category, impact, source from ops.economic_events where d >= current_date - 2 order by d limit 60`),
  notifications: (limit: number) =>
    q(`select key, created_at, kind, instrument, left(text, 400) as text, has_image, status, attempts, sent_at, error
         from ops.notifications where kind <> 'seen' order by created_at desc limit $1`, [limit]),
  events: (limit: number) => q(`select t, level, kind, instrument, text from ops.engine_events order by t desc limit $1`, [limit]),
  strategyPerf: () =>
    q(`select strategy, instrument, source, as_of, trades, win_rate, expectancy_r, net_r, profit_factor, max_dd_r, verdict
         from analytics.strategy_performance order by as_of desc, strategy limit 400`),
  backtests: () => q(`select id, created_at, instrument, date_from, date_to, sessions, summary from analytics.backtest_runs order by created_at desc limit 30`),
  regimes: (inst: Instrument, limit: number) =>
    q(`select t, regime, volatility, labels, reasons from analytics.regimes where instrument = $1 order by t desc limit $2`, [inst, limit]),
  futures: (inst: Instrument, limit: number) =>
    q(`select * from (select t, price, oi, volume, status from market.futures_oi where instrument = $1 order by t desc limit $2) x order by t`, [inst, limit]),
  config: () => q(`select key, value, updated_at, updated_by from ops.system_config order by key`),
  /** the engine's latest stream tick per instrument (written once a second while the market is open) */
  liveTicks: () => q<{ value: { at: string; ticks: Record<string, { p: number; t: string }> }; updated_at: string }>(
    `select value, updated_at from ops.service_state where key = 'live_ticks'`,
  ),
};
