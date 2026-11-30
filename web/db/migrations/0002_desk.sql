-- 0002 — live desk + paper trading.
--   desk_state      latest payload from live.py (one row, id = 'latest')
--   paper_trades    every paper trade, upserted as it opens / updates / closes
--   paper_settings  capital & risk settings edited on the Settings page (id = 1)

create table if not exists desk_state (
  id            text primary key,
  generated_at  timestamptz not null,
  payload       jsonb not null,
  received_at   timestamptz not null default now()
);

create table if not exists paper_trades (
  id          text primary key,             -- 20261201-NIFTY-1
  trade_date  date not null,
  index_key   text not null,
  status      text not null,                -- open | closed
  net_pnl     double precision,
  payload     jsonb not null,
  updated_at  timestamptz not null default now()
);
create index if not exists paper_trades_date_idx on paper_trades (trade_date desc, id);

create table if not exists paper_settings (
  id          int primary key default 1,
  settings    jsonb not null,
  updated_at  timestamptz not null default now()
);
