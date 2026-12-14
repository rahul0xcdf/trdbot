# trdbot terminal — status

*11 Dec 2026 · nothing in this list is committed, pushed or deployed yet; migration 0003 is NOT applied to the
production Neon database. Plan and audit: docs/IMPLEMENTATION_PLAN.md · operating guide: docs/OPERATING.md.*

## 1. Architecture (as built)

```
LAPTOP (or a VPS later — nothing in the engine assumes a laptop)
 ├─ ./trdbot up ──► supervisor (127.0.0.1:8765, allowlisted ops, token)        engine/service/supervisor.py
 │                    └─► engine service (control API 127.0.0.1:8766)           engine/service/runner.py
 │                         ├─ market data: provider abstraction (Groww | Kite | Yahoo | NSE), LIVE/DELAYED/HISTORICAL/
 │                         │  CACHED/UNAVAILABLE on every input, quality checks, stream watchdog + backoff reconnect,
 │                         │  in-memory candles, next week's expiry on expiry days, 3 expiries for term structure
 │                         ├─ analysis: MTF structure 1mo→5m (BOS/CHoCH, confirmed pivots), evidence zones (immutable
 │                         │  ledger), liquidity map (pools, equal highs/lows, sweeps, failed breaks), volume profile
 │                         │  (POC/VAH/VAL/HVN/LVN, developing, anchored, composite), indicators as context, regime
 │                         │  (bull/bear split, high-vol range), options analytics (IV, skew, smile, term structure,
 │                         │  surface, IV rank/pct, HV20, PCR, max pain, walls, straddle, expected move, GEX/vanna/charm
 │                         │  ESTIMATES), 15 strategies incl. REVERSAL_CONFIRMATION
 │                         ├─ decision: 13 checks + TIME + BACKTEST + CROSS-CHECK, states WATCH…CLOSED, supporting /
 │                         │  opposing evidence, no fabricated confidence
 │                         ├─ risk gate (option-premium risk, circuit breaker, exposure, limits) → paper book (orders,
 │                         │  executions, positions in one Neon transaction; trailing, partials, unrealised P&L, recovery)
 │                         ├─ Telegram: chart images (engine/charts.py) + alerts by kind with dedupe + daily cap + reports
 │                         └─ persistence: Neon (engine/db) with retries, circuit breaker, outbox; SQLite = candle cache only
 ├─ local Next.js website (http://localhost:3000) ─► /terminal (17 pages) + /control → /api/control/* → supervisor
 └─ Neon PostgreSQL (schemas market · analytics · trading · ops) ◄─ the hosted Vercel site reads the same tables
```

One engine, one source of truth: the website pages, the Telegram text and the Telegram chart images are all
built from the same `instrument_state` object the decision engine produced; the browser computes nothing.

## 2. Files

**Created (engine):** `engine/db/{__init__,pgstore,memstore,migrate}.py`, `engine/analytics/{indicators,
volume_profile,liquidity,options}.py`, `engine/strategies/reversal_confirm.py`, `engine/charts.py`,
`engine/reports.py`, `engine/service/supervisor.py`.
**Rewritten:** `engine/decision.py`, `engine/paper.py`, `engine/service/runner.py`, `engine/service/alerts.py`,
`engine/storage.py`. **Changed:** `engine/{config,context,regime,risk,signals,state,types}.py`,
`engine/market_data/{hub,candles}.py`, `engine/market_data/providers/{base,groww,nse_public}.py`,
`engine/structure/{mtf,pivots}.py`, `engine/options/pricing.py` (rho, vanna, charm), `engine/backtest/data.py`,
`engine/service/control.py`, `engine/cli.py`, `engine/strategies/__init__.py`, `main.py`, `config/engine.toml`.
**Database:** `web/db/migrations/0003_engine.sql`.
**Website:** `web/src/app/terminal/**` (16 pages + layout), `web/src/app/control/{layout,page}.tsx`,
`web/src/app/api/engine/data/route.ts`, `web/src/app/api/control/[op]/route.ts`, `web/src/components/term/{kit,
TermShell,TermChart,panels}.tsx`, `web/src/lib/{engine-db,control,term-data,glossary}.ts`; changed
`web/src/lib/store/postgres.ts`, `web/src/components/shell/{AppShell.tsx,nav.ts}`, `web/src/app/globals.css`.
**Tests:** `tests/qengine/{conftest,test_db,test_analytics,test_service,test_reversal_control}.py`.
**Docs:** `docs/IMPLEMENTATION_PLAN.md`, `docs/ENGINE_STATUS.md` (this), `docs/OPERATING.md`, `docs/PROJECT_OVERVIEW.md`.

## 3. Database (migration 0003, additive — no existing table changed)

| Schema | Tables |
|---|---|
| market | instruments, candles (PK instrument/tf/t, FK instrument, h ≥ l), quotes (sampled), futures_oi, option_chain_snapshots (unique instrument/expiry/t), option_quotes (FK snapshot, cascade) |
| analytics | zones (immutable; hi ≥ lo), zone_events (unique zone/t/event), regimes, volume_profiles, option_metrics, iv_daily, signals (PK id/t, state enum, 3 indexes), signal_evidence (FK signal), strategy_configs, strategy_performance, backtest_runs |
| trading | day_state, paper_positions (setup_key UNIQUE; partial unique index: one OPEN position per instrument), paper_orders (idempotency_key UNIQUE), paper_executions (order UNIQUE), view paper_trades, forward_trades (setup_key UNIQUE), portfolio_snapshots, risk_events |
| ops | engine_heartbeats, engine_documents (latest heartbeat / state / lab), engine_events, notifications (dedupe key + delivery log), reports, news_items, economic_events, system_config, service_state, audit_log; function `ops.apply_retention()` (1m candles 45 d, quotes 30 d, chain snapshots 90 d, heartbeats 7 d, events 120 d) |

All timestamps `timestamptz` (UTC stored, IST shown). Ingestion is idempotent (`on conflict`). Paper entries and
exits are single transactions; an entry that cannot commit does not happen; an exit that cannot commit stays
pending in memory, is retried every cycle and is shown as pending. Same `schema_migrations` table for
`npm run db:migrate` and `./trdbot db migrate`.

## 4. API endpoints (new)

| Endpoint | What |
|---|---|
| `GET /api/engine/data?view=signals\|zones\|options\|paper\|reports\|news\|notifications\|events\|strategies\|candles\|regimes\|futures\|config\|risk` | read-only views over the Neon tables (zod-validated params; "unavailable + why" before migration / without DB) |
| `GET /api/control/csrf`, `GET /api/control/status\|logs\|jobs\|config_get\|export` | local-only proxy to the supervisor |
| `POST /api/control/engine.start\|engine.stop\|engine.restart\|pause\|resume\|publish\|reload\|telegram.test\|analyse\|report\|config\|strategies\|provider.health\|backtest` | allowlisted actions; localhost Host + same Origin + CSRF (HttpOnly cookie ↔ header) + rate limit; token added server-side; refused on Vercel |
| Supervisor `127.0.0.1:8765` | `GET /status /state /events /logs /jobs /config /export/paper.csv`, `POST` the actions above + `/shutdown`; token + local Origin + per-op rate limit; audit in `data/engine/logs/control-audit.jsonl` and `ops.audit_log` |

`/api/engine`, `/api/engine/status`, `/api/engine/stream` now read `ops.engine_documents` (fallback: old `desk_state`).

## 5. Pages (`/terminal`, dark Bloomberg-style, real engine data only)

Overview · Live Terminal (watchlist / chart / decision / tape-alerts-positions-trades-events, panel + layer toggles
saved per browser) · Market Structure · Liquidity Map · Volume Profile · Options Chain · Options Analytics ·
Order Flow · Signals · Strategies · Paper Trading · Backtesting · Reports · News & Events · Performance · Settings ·
Engine Control (`/control`). Every major metric has a glossary tooltip; unavailable data is labelled with the reason.
The classic pages (`/`, `/desk`, …) are unchanged and still show the old GitHub-Actions system.

## 6. Telegram

Kinds (config `[telegram.alerts]`; default ON marked ✓): premarket ✓ (text + one 4H chart image per index with the
three scenarios), briefing ✓, midday ✓ (+ live charts), eod ✓, weekly ✓, monthly ✓, entry ✓ (setup chart image +
option, Greeks, evidence, risk), exit ✓ (incl. partials), risk ✓ (circuit breaker, losing streak, persistence
refusal), feed ✓ (lost / recovered), zone ✓ (WATCH: strong buyer/seller zone approached, once per zone per day),
iv ✓ (expansion / crush vs the first snapshot), sweep, reversal (confirmed reversal that did not become an entry),
setup, invalidated, regime, oi, developing (off). Thresholds in `[telegram.thresholds]`; WATCH alerts capped
(`max_alerts_per_day`, default 30); every message deduped by key and logged in `ops.notifications`. House rules
kept: ≤ 2,600 chars (captions ≤ 1,024), no capital / %-of-capital figures, no website mentions, pre-market is a
two-sided map with no BUY wording.

## 7. Commands

```
./trdbot up            # supervisor + engine (background)        ./trdbot down     # stop both
./trdbot status --watch | logs -f | doctor | db status | db migrate | provider-health
cd web && npm run dev  # local website → http://localhost:3000/terminal  and  /control
```

## 8. Environment variables

| Name | Where | Needed for |
|---|---|---|
| `DATABASE_URL` (pooled) / `DATABASE_URL_UNPOOLED` (migrations) | repo `.env` + `web/.env.local` | Neon persistence (engine) / website reads. Without it the engine runs but refuses paper entries |
| `ENGINE_CONTROL_TOKEN` | repo `.env` (created by `./trdbot up`) | supervisor + engine control; the local website reads it from `../.env` |
| `GROWW_API_KEY` + `GROWW_TOTP_SECRET` (or `KITE_API_KEY` + `KITE_ACCESS_TOKEN`) | `.env` | a LIVE feed (only LIVE data can produce a paper BUY) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_SHARE_CHAT_IDS` | `.env` | Telegram (`DRY_RUN=1` prints instead) |
| `WEB_INGEST_URL`, `WEB_INGEST_TOKEN` | `.env` | optional with `DATABASE_URL` (the site reads Neon directly) |
| `ENGINE_CONTROL_URL`, `TRDBOT_LOCAL_CONTROL=0` | `web/.env.local` | optional: other supervisor port / disable local control |

## 9. Tests executed (11 Dec 2026)

- `pytest`: **142 passed** (old system 86 + engine 56): DB (migrations idempotent, idempotent candles, immutable
  zones, signal history on state change with evidence, notification dedupe, atomic paper entry, duplicate +
  one-open-per-instrument prevention, refusal when the DB is down, outbox replay, retention), analytics (vanna /
  charm / rho vs finite differences, flat-vol IV recovery, skew, walls, IV rank, OI build-up, volume profile =
  value area, HVN/LVN, supertrend, liquidity sweep with no look-ahead), decision (research / delayed data never BUY,
  full BUY path with all gates, REJECTED blocked, CAPITAL INSUFFICIENT, expiry choice, circuit breaker), paper
  (partial at T1 + trail + exit, restart recovery, exit pending during a DB outage then persisted), reports house
  rules, chart rendering, full offline service cycle, Telegram policy/dedupe/cap, reversal confirmation / developing
  / false reversal, supervisor security (loopback, token, Origin, allowlist, rate limit).
- `tsc --noEmit` clean; `npm run build` passes (all 17 terminal pages + new routes).
- End-to-end on this machine with a real local PostgreSQL 16 (no production systems touched, Telegram dry-run):
  migrations applied twice; supervisor + engine (research mode, Yahoo + NSE) wrote 14,619 candles, zones + events,
  signals + evidence, regimes, option chain snapshot + metrics, 3-expiry term structure, profiles, EOD + weekly
  reports; production website build served the data; control proxy checks verified (CSRF, Origin, foreign Host,
  allowlist, rate limit); a setting saved from the website reached Neon, the engine reloaded it, audit rows written;
  restart via the website path; pages inspected in a browser (Live Terminal, Options Analytics, Liquidity, Control).
- Real-data replay of 10 Dec (`main.py replay 2026-12-10 --as-live`) runs; the new LIQUIDITY gate blocked one setup.

## 10. Known limitations (honest)

1. **No live feed verified.** Groww / Kite adapters are untested against real accounts (no credentials here). Until
   then everything runs in research mode and no paper trade can open. The Groww stream subscribes index values
   only (no option / futures ticks); option bid/ask comes from per-strike quotes (ATM ± 2); bid/ask quantities are
   not populated by the current adapters.
2. **Index volume does not exist.** VWAP uses the ETF proxy (labelled), relative-volume checks and
   VOLUME_EXPANSION_BREAKOUT are "unavailable" on index data until a futures-volume feed is wired in.
3. **Backtests are on the underlying, ~35–40 sessions (Yahoo).** No strategy is PROMOTED; options-level backtests
   need expired-option history (e.g. Dhan Data API — docs/PROJECT_OVERVIEW.md §9).
4. **Strategies:** the 14 original strategies keep their own rules; the new shared gates (HTF, zone, volume,
   liquidity, options, IV/Greeks, backtest verdict) and evidence apply to all of them. Per-strategy re-tuning was
   deliberately not done without more data (no parameter optimisation).
5. **IV rank / percentile** need ≥ 20 sessions of stored ATM IV — they start accumulating once the engine runs.
6. **News** items are stored as facts and stay "unclassified" (no invented reading); economic events come from the
   calendar module inside the pre-market report.
7. **Website:** no automated UI tests; classic pages still use Yahoo + browser calculations (old system). Engine
   control works only on the local website by design.
8. **Old GitHub Actions** (reports, timer chain, watchdog, Live Desk) are still active — see §11.

## 11. Remaining steps before live-feed paper trading (need you)

1. Apply migration 0003 to production Neon: `./trdbot db migrate` (with `DATABASE_URL` / `DATABASE_URL_UNPOOLED` in
   `.env`) — additive, no existing table changes. *Needs your approval.*
2. Add `DATABASE_URL`, `DATABASE_URL_UNPOOLED`, Telegram variables to the repo `.env` (`./trdbot setup`).
3. Live feed: subscribe to the Groww Trading API (₹499/month), `.venv/bin/pip install growwapi pyotp`, add
   `GROWW_API_KEY` + `GROWW_TOTP_SECRET`, run `./trdbot provider-health` and `./trdbot doctor` during market hours.
4. Decide capital / risk %: at ₹20,000 and 1% one NIFTY lot never fits (CAPITAL INSUFFICIENT) — set it in
   Terminal → Settings.
5. Cut over Telegram from GitHub Actions to the engine (avoids duplicates) once step 3 works:
   `gh workflow disable "Live Desk"`, `gh workflow disable "Telegram Command Listener"`, then
   `gh workflow disable "Market Intelligence Bot"`, `"Report Timer"`, `"Report Chain Watchdog"` (reversible with
   `gh workflow enable …`; no history is deleted). *Needs your approval — I have not run these.*
6. Commit, push and deploy (Vercel) when you are happy; the hosted site then shows the terminal read-only.
