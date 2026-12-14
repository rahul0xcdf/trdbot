-- 0003 — the quant engine's persistent store (Neon is the single source of truth).
--
-- Four schemas keep the layers apart:
--   market     raw + normalised market data (candles, sampled quotes, futures OI, option chains)
--   analytics  derived analysis (zones + zone events, regimes, volume profiles, option metrics,
--              signals + evidence, strategy configs / performance, backtest runs)
--   trading    paper trading records (orders, executions, positions, forward tests, day state,
--              portfolio snapshots, risk events)
--   ops        engine operations (heartbeats, latest state documents, events, notifications,
--              reports, news, economic events, config, key/value service state, audit log)
--
-- All timestamps are timestamptz (stored UTC, shown in IST). Every table that the engine
-- writes repeatedly has a natural key so ingestion is idempotent (insert … on conflict).
-- Applied with `npm run db:migrate` (web) or `./trdbot db migrate` (engine) — both use the
-- same schema_migrations table. Never edit an applied migration; add 0004_*.sql.

create schema if not exists market;
create schema if not exists analytics;
create schema if not exists trading;
create schema if not exists ops;

-- ── market ──────────────────────────────────────────────────────────────────

create table if not exists market.instruments (
  key             text primary key,                       -- NIFTY, SENSEX (engine/instruments.py)
  label           text not null,
  exchange        text not null,                          -- NSE | BSE
  segment         text not null default 'INDEX',
  lot_size        integer not null check (lot_size > 0),
  strike_step     double precision not null check (strike_step > 0),
  expiry_weekday  smallint check (expiry_weekday between 0 and 6),
  active          boolean not null default true,
  meta            jsonb not null default '{}'::jsonb,
  updated_at      timestamptz not null default now()
);

create table if not exists market.candles (
  instrument  text not null references market.instruments(key),
  tf          text not null check (tf in ('1m','3m','5m','15m','30m','1h','4h','1d','1w','1mo')),
  t           timestamptz not null,                        -- bar OPEN time
  o           double precision not null,
  h           double precision not null,
  l           double precision not null,
  c           double precision not null,
  v           double precision,                            -- traded volume; null when the source has none
  oi          double precision,
  w           double precision,                            -- labelled proxy weight (e.g. ETF volume); never called volume
  source      text not null,
  status      text not null check (status in ('LIVE','DELAYED','HISTORICAL','CACHED','UNAVAILABLE')),
  updated_at  timestamptz not null default now(),
  primary key (instrument, tf, t),
  check (h >= l)
);
create index if not exists candles_tf_t_idx on market.candles (tf, t desc);

-- sampled quotes (one per instrument per minute at most — not every tick)
create table if not exists market.quotes (
  instrument  text not null,                               -- engine key or option/future symbol
  t           timestamptz not null,
  ltp         double precision,
  bid         double precision,
  ask         double precision,
  bid_qty     double precision,
  ask_qty     double precision,
  volume      double precision,
  oi          double precision,
  source      text not null,
  status      text not null,
  primary key (instrument, t)
);

create table if not exists market.futures_oi (
  instrument  text not null references market.instruments(key),
  t           timestamptz not null,
  symbol      text,
  price       double precision,
  oi          double precision,
  volume      double precision,
  source      text not null,
  status      text not null,
  primary key (instrument, t)
);

create table if not exists market.option_chain_snapshots (
  id             bigserial primary key,
  instrument     text not null references market.instruments(key),
  expiry         date not null,
  t              timestamptz not null,                     -- when the engine received it
  spot           double precision,
  futures_price  double precision,
  source         text not null,
  status         text not null check (status in ('LIVE','DELAYED','HISTORICAL','CACHED','UNAVAILABLE')),
  legs           integer not null default 0,
  raw            jsonb,                                    -- optional vendor payload (off by default)
  unique (instrument, expiry, t)
);
create index if not exists chain_snap_inst_t_idx on market.option_chain_snapshots (instrument, t desc);

create table if not exists market.option_quotes (
  snapshot_id  bigint not null references market.option_chain_snapshots(id) on delete cascade,
  strike       double precision not null,
  kind         text not null check (kind in ('CE','PE')),
  symbol       text,
  ltp          double precision,
  bid          double precision,
  ask          double precision,
  bid_qty      double precision,
  ask_qty      double precision,
  volume       double precision,
  oi           double precision,
  chg_oi       double precision,
  iv           double precision,                           -- engine model IV, % (null when not solvable)
  delta        double precision,
  gamma        double precision,
  theta        double precision,                           -- per calendar day
  vega         double precision,                           -- per vol point
  rho          double precision,
  vendor_iv    double precision,
  primary key (snapshot_id, strike, kind)
);

-- ── analytics ───────────────────────────────────────────────────────────────

-- Zones are immutable once created (boundaries + evidence as first seen). Status changes are
-- appended to zone_events, never written back over the original row.
create table if not exists analytics.zones (
  id             text primary key,
  instrument     text not null references market.instruments(key),
  created_at     timestamptz not null,                     -- formation time of the newest evidence
  first_seen_at  timestamptz not null default now(),
  lo             double precision not null,
  hi             double precision not null,
  timeframe      text,
  side           text,                                     -- buyer | seller | level (role when first seen)
  score          integer,
  grade          text,
  sources        text[] not null default '{}',
  invalidation   text,
  payload        jsonb not null,
  check (hi >= lo)
);
create index if not exists zones_inst_idx on analytics.zones (instrument, first_seen_at desc);

create table if not exists analytics.zone_events (
  id       bigserial primary key,
  zone_id  text not null references analytics.zones(id) on delete cascade,
  t        timestamptz not null,
  event    text not null check (event in ('created','approach','touch','reaction','break','flip','status')),
  status   text,
  price    double precision,
  detail   jsonb not null default '{}'::jsonb,
  unique (zone_id, t, event)
);

create table if not exists analytics.regimes (
  instrument  text not null references market.instruments(key),
  t           timestamptz not null,
  regime      text not null,
  volatility  text,
  labels      text[] not null default '{}',
  reasons     jsonb not null default '[]'::jsonb,
  metrics     jsonb not null default '{}'::jsonb,
  primary key (instrument, t)
);

create table if not exists analytics.volume_profiles (
  instrument     text not null references market.instruments(key),
  session        date not null,
  kind           text not null check (kind in ('session','previous','developing','anchored','composite')),
  t              timestamptz not null,
  poc            double precision,
  vah            double precision,
  val            double precision,
  hvn            jsonb not null default '[]'::jsonb,
  lvn            jsonb not null default '[]'::jsonb,
  bins           jsonb not null default '[]'::jsonb,
  volume_source  text not null,                            -- real | proxy | time (no volume)
  primary key (instrument, session, kind, t)
);

create table if not exists analytics.option_metrics (
  instrument     text not null references market.instruments(key),
  expiry         date not null,
  t              timestamptz not null,
  atm_strike     double precision,
  atm_iv         double precision,
  call_iv        double precision,
  put_iv         double precision,
  skew           double precision,
  pcr_oi         double precision,
  pcr_volume     double precision,
  max_pain       double precision,
  call_wall      double precision,
  put_wall       double precision,
  straddle       double precision,
  expected_move  double precision,
  gex_estimate   double precision,
  source         text not null,
  status         text not null,
  payload        jsonb not null default '{}'::jsonb,
  primary key (instrument, expiry, t)
);

-- one row per instrument per session: the basis of IV rank / IV percentile
create table if not exists analytics.iv_daily (
  instrument  text not null references market.instruments(key),
  d           date not null,
  expiry      date,
  atm_iv      double precision,
  hv20        double precision,
  source      text not null,
  primary key (instrument, d)
);

create table if not exists analytics.signals (
  id           text not null,                              -- engine signal id (stable per setup)
  t            timestamptz not null,                       -- evaluation time of this state
  instrument   text not null references market.instruments(key),
  strategy     text not null,
  direction    text not null check (direction in ('BULLISH','BEARISH')),
  state        text not null check (state in ('WATCH','DEVELOPING','CONFIRMED','BUY CE','BUY PE',
                                              'WAIT','NO TRADE','INVALIDATED','CLOSED')),
  stage        text,
  setup_key    text not null,
  entry        double precision,
  stop         double precision,
  t1           double precision,
  t2           double precision,
  rr           double precision,
  data_status  text not null,
  validation   text,                                       -- PROMOTED | UNVALIDATED | REJECTED …
  payload      jsonb not null,
  primary key (id, t)
);
create index if not exists signals_inst_t_idx on analytics.signals (instrument, t desc);
create index if not exists signals_key_idx on analytics.signals (setup_key, t desc);
create index if not exists signals_state_idx on analytics.signals (state, t desc);

create table if not exists analytics.signal_evidence (
  signal_id  text not null,
  t          timestamptz not null,
  seq        smallint not null,
  side       text not null check (side in ('support','oppose','gate')),
  item       text not null,
  ok         boolean,
  detail     text,
  primary key (signal_id, t, seq),
  foreign key (signal_id, t) references analytics.signals(id, t) on delete cascade
);

create table if not exists analytics.strategy_configs (
  strategy    text primary key,
  enabled     boolean not null default true,
  params      jsonb not null default '{}'::jsonb,
  validation  text not null default 'UNVALIDATED'
              check (validation in ('PROMOTED','UNVALIDATED','INSUFFICIENT EVIDENCE','REJECTED')),
  updated_at  timestamptz not null default now()
);

create table if not exists analytics.strategy_performance (
  strategy       text not null,
  instrument     text not null,
  source         text not null check (source in ('backtest','forward','paper')),
  as_of          date not null,
  trades         integer not null default 0,
  win_rate       double precision,
  expectancy_r   double precision,
  net_r          double precision,
  profit_factor  double precision,
  max_dd_r       double precision,
  verdict        text,
  payload        jsonb not null default '{}'::jsonb,
  primary key (strategy, instrument, source, as_of)
);

create table if not exists analytics.backtest_runs (
  id          text primary key,
  created_at  timestamptz not null default now(),
  instrument  text not null,
  date_from   date,
  date_to     date,
  sessions    integer,
  params      jsonb not null default '{}'::jsonb,
  summary     jsonb not null default '{}'::jsonb,
  report      jsonb
);

-- ── trading (paper only — no broker orders exist anywhere in this system) ────

create table if not exists trading.day_state (
  day                 date primary key,
  trades              integer not null default 0,
  realized            double precision not null default 0,
  consecutive_losses  integer not null default 0,
  circuit_breaker     boolean not null default false,
  updated_at          timestamptz not null default now()
);

create table if not exists trading.paper_positions (
  id              text primary key,
  setup_key       text not null unique,                    -- one paper position per setup, ever
  signal_id       text,
  instrument      text not null references market.instruments(key),
  strategy        text not null,
  direction       text not null check (direction in ('BULLISH','BEARISH')),
  symbol          text not null,
  strike          double precision not null,
  kind            text not null check (kind in ('CE','PE')),
  expiry          date,
  lot_size        integer not null check (lot_size > 0),
  lots            integer not null check (lots > 0),
  qty             integer not null check (qty > 0),
  open_qty        integer not null check (open_qty >= 0),
  status          text not null check (status in ('open','closed')),
  entry_premium   double precision not null,
  entry_spot      double precision,
  stop_spot       double precision not null,
  target_spot     double precision not null,
  target2_spot    double precision,
  trail_spot      double precision,
  iv              double precision,
  delta           double precision,
  opened_at       timestamptz not null,
  closed_at       timestamptz,
  exit_reason     text,
  exit_premium    double precision,
  exit_spot       double precision,
  gross           double precision,
  charges         double precision,
  net             double precision,
  realized        double precision not null default 0,
  mark_premium    double precision,
  unrealized      double precision,
  marked_at       timestamptz,
  data_status     text not null,
  payload         jsonb not null default '{}'::jsonb
);
create unique index if not exists one_open_position_per_instrument
  on trading.paper_positions (instrument) where status = 'open';
create index if not exists positions_opened_idx on trading.paper_positions (opened_at desc);

create table if not exists trading.paper_orders (
  id               text primary key,
  idempotency_key  text not null unique,
  position_id      text references trading.paper_positions(id),
  signal_id        text,
  instrument       text not null references market.instruments(key),
  symbol           text not null,
  side             text not null check (side in ('BUY','SELL')),
  qty              integer not null check (qty > 0),
  purpose          text not null check (purpose in ('entry','stop','target','partial','trail','time',
                                                    'invalidation','manual','risk')),
  status           text not null check (status in ('new','filled','rejected','cancelled')),
  reason           text,
  created_at       timestamptz not null default now()
);

create table if not exists trading.paper_executions (
  id            bigserial primary key,
  order_id      text not null unique references trading.paper_orders(id),
  position_id   text not null references trading.paper_positions(id),
  t             timestamptz not null,
  side          text not null check (side in ('BUY','SELL')),
  qty           integer not null check (qty > 0),
  price         double precision not null check (price >= 0),
  price_source  text not null,                             -- ask | bid | model | entry (no quote)
  spread        double precision,
  slippage      double precision,
  charges       double precision
);

-- closed positions are the trade history
create or replace view trading.paper_trades as
  select * from trading.paper_positions where status = 'closed';

-- each strategy's own forward test on the underlying (independent of the risk gate)
create table if not exists trading.forward_trades (
  id           text primary key,
  setup_key    text not null unique,
  instrument   text not null references market.instruments(key),
  strategy     text not null,
  direction    text not null check (direction in ('BULLISH','BEARISH')),
  entry        double precision not null,
  stop         double precision not null,
  target       double precision not null,
  risk_pts     double precision,
  rr           double precision,
  opened_at    timestamptz not null,
  status       text not null check (status in ('open','closed')),
  closed_at    timestamptz,
  exit_reason  text,
  exit_spot    double precision,
  pts          double precision,
  r            double precision,
  data_status  text not null
);
create index if not exists forward_opened_idx on trading.forward_trades (opened_at desc);

create table if not exists trading.portfolio_snapshots (
  t               timestamptz primary key,
  day             date not null,
  capital         double precision,
  realized        double precision not null default 0,
  unrealized      double precision not null default 0,
  open_positions  integer not null default 0,
  exposure        double precision not null default 0,
  delta           double precision,
  gamma           double precision,
  theta           double precision,
  vega            double precision,
  payload         jsonb not null default '{}'::jsonb
);

create table if not exists trading.risk_events (
  id          bigserial primary key,
  t           timestamptz not null default now(),
  instrument  text,
  signal_id   text,
  kind        text not null,                               -- blocked | limit | circuit_breaker | warning
  detail      text not null,
  payload     jsonb not null default '{}'::jsonb
);
create index if not exists risk_events_t_idx on trading.risk_events (t desc);

-- ── ops ─────────────────────────────────────────────────────────────────────

create table if not exists ops.engine_heartbeats (
  engine_id  text not null default 'local',
  t          timestamptz not null,
  state      text not null,
  payload    jsonb not null,
  primary key (engine_id, t)
);

-- latest documents the website reads (heartbeat / full state / lab), one row per kind
create table if not exists ops.engine_documents (
  kind          text primary key check (kind in ('engine','engine_heartbeat','engine_lab')),
  generated_at  timestamptz not null,
  payload       jsonb not null,
  updated_at    timestamptz not null default now()
);

create table if not exists ops.engine_events (
  id          bigserial primary key,
  t           timestamptz not null default now(),
  level       text not null default 'info',
  kind        text not null,
  instrument  text,
  text        text not null,
  detail      jsonb not null default '{}'::jsonb
);
create index if not exists engine_events_t_idx on ops.engine_events (t desc);

create table if not exists ops.notifications (
  key         text primary key,                            -- dedupe key: each event is sent once
  created_at  timestamptz not null default now(),
  channel     text not null default 'telegram',
  kind        text not null,
  instrument  text,
  text        text not null,
  has_image   boolean not null default false,
  status      text not null check (status in ('queued','sent','failed','dry-run','suppressed')),
  attempts    integer not null default 0,
  sent_at     timestamptz,
  error       text
);
create index if not exists notifications_created_idx on ops.notifications (created_at desc);

create table if not exists ops.reports (
  id          text primary key,                            -- premarket-2026-12-14
  kind        text not null check (kind in ('premarket','opening','midday','eod','weekly','monthly','manual')),
  trade_date  date not null,
  t           timestamptz not null,
  text        text not null,
  payload     jsonb not null default '{}'::jsonb,
  sent        boolean not null default false
);
create index if not exists reports_t_idx on ops.reports (t desc);

create table if not exists ops.news_items (
  id              text primary key,                        -- hash of source + url/headline
  published_at    timestamptz,
  fetched_at      timestamptz not null default now(),
  source          text not null,
  headline        text not null,
  url             text,
  category        text,
  instruments     text[] not null default '{}',
  impact          text check (impact in ('HIGH','MEDIUM','LOW')),
  classification  text check (classification in ('bullish','bearish','neutral','unclassified')),
  fact            text,                                    -- what was reported
  interpretation  text,                                    -- engine's reading, labelled as such
  payload         jsonb not null default '{}'::jsonb
);
create index if not exists news_published_idx on ops.news_items (published_at desc nulls last);

create table if not exists ops.economic_events (
  id        text primary key,
  at        timestamptz,
  d         date not null,
  title     text not null,
  country   text,
  category  text,
  impact    text check (impact in ('HIGH','MEDIUM','LOW')),
  source    text not null,
  payload   jsonb not null default '{}'::jsonb
);
create index if not exists econ_d_idx on ops.economic_events (d);

create table if not exists ops.system_config (
  key         text primary key,                            -- dotted engine config key, e.g. risk.capital
  value       jsonb not null,
  updated_at  timestamptz not null default now(),
  updated_by  text not null default 'engine'
);

create table if not exists ops.service_state (
  key         text primary key,
  value       jsonb not null,
  updated_at  timestamptz not null default now()
);

create table if not exists ops.audit_log (
  id      bigserial primary key,
  t       timestamptz not null default now(),
  actor   text not null,                                   -- cli | web | telegram | engine
  action  text not null,
  target  text,
  detail  jsonb not null default '{}'::jsonb
);
create index if not exists audit_t_idx on ops.audit_log (t desc);

-- Retention: high-frequency rows are pruned; trading records, signals, zones, reports and
-- notifications are kept. Called by the engine once a day after the close.
create or replace function ops.apply_retention() returns jsonb language plpgsql as $$
declare
  out jsonb := '{}'::jsonb;
  n bigint;
begin
  delete from market.candles where tf in ('1m','3m') and t < now() - interval '45 days';
  get diagnostics n = row_count; out := out || jsonb_build_object('candles_1m', n);
  delete from market.quotes where t < now() - interval '30 days';
  get diagnostics n = row_count; out := out || jsonb_build_object('quotes', n);
  delete from market.option_chain_snapshots where t < now() - interval '90 days';
  get diagnostics n = row_count; out := out || jsonb_build_object('chain_snapshots', n);
  delete from ops.engine_heartbeats where t < now() - interval '7 days';
  get diagnostics n = row_count; out := out || jsonb_build_object('heartbeats', n);
  delete from ops.engine_events where t < now() - interval '120 days';
  get diagnostics n = row_count; out := out || jsonb_build_object('events', n);
  return out;
end $$;

insert into market.instruments (key, label, exchange, segment, lot_size, strike_step, expiry_weekday)
values ('NIFTY', 'NIFTY 50', 'NSE', 'INDEX', 65, 50, 1),
       ('SENSEX', 'SENSEX', 'BSE', 'INDEX', 20, 100, 3)
on conflict (key) do nothing;
