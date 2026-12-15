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

## 5. Pages (reworked 15 Dec 2026 — one source: the engine)

**Classic site** (rounded-card design) — 5 pages; Today / Chart / Trades from the engine, plus `/markets`
(Stocks radar — rebuilt by the engine at 08:30 and 18:00, `POST /stocks` on the control port for now — Global,
Sectors heatmap, Watchlist; Yahoo prices go through web/api/yf.py, which `trdbot up` starts on 127.0.0.1:5328): `/` Today (live prices, the 4H/1H/30m plan,
clean chart, what the engine is doing, paper P&L, today's trades, Telegram alerts) · `/charts` Chart (4H / 1H / 30m /
15m / 5m; support/resistance, trend lines, HH/HL/LH/LL, the engine's entries/exits with entry/SL/target lines; the
forming candle moves with every tick) · `/paper` Trades · `/markets` · `/terminal`. The other classic pages (desk,
plan/setups, flow, report, events, news, history, performance, settings, engine) were removed; their URLs redirect
(web/next.config.ts) — detail views live in the terminal.

**Terminal** (`/terminal`, dense) — unchanged pages, except the Live Terminal and Market Structure charts now draw
price action only (the same clean chart) and the Live Terminal shows the plan panel. Engine Control: `/control`.

Prices: the local site streams every Groww tick from the engine (`/api/live/stream` → control API `/ticks`, SSE);
the hosted site polls `/api/live` (the engine writes `ops.service_state['live_ticks']` once a second in market hours).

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
2. **Index volume does not exist — futures volume stands in (since 14 Dec 2026).** With the Groww feed the
   DataHub joins the front-month futures contract's 5-min / 1-min candles onto the index candles
   (`engine/analytics/orderflow.py`): VWAP is volume-weighted, relative volume and VOLUME_EXPANSION_BREAKOUT work,
   and every bar carries an ESTIMATED buy − sell delta (close location of the 1-min futures candles — the exchange
   does not publish the aggressor side). SENSEX futures trade thinly, so its delta is noisier. Futures candles are
   kept in memory only (refetched on start); backtests and replays on stored candles do not have them.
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

## 10b. Order flow and a variable R:R (14 Dec 2026)

Why: on 14 Dec the engine bought a NIFTY 25,900 CE at 10:15 (OPENING_RANGE_FAILURE, R:R 1:1.59, target 25,986)
while sellers controlled the session (estimated futures delta −127k of 706k); its target sat inside the morning's
selling, price turned at 25,947 and the stop hit at 11:00 (−₹1,230). The trades that worked that day were the
absorption at 25,800 (12:05–12:15: ~4× usual volume could not extend the low) and the rejection under 25,900.

What changed:
- **Volume zones** (`orderflow.summary` → `ctx.flow`): 5-min turns on ≥ the usual volume that moved price
  ≥ 12 % of the daily ATR (SELLERS above / BUYERS below, today and the previous session, dropped when a close goes
  through them) and today's high-volume areas, labelled by the side whose delta won there.
- **Targets come from the market:** T1 = the nearest obstacle — structure zone, the OPPOSITE side's volume zone or a
  high-volume area (`strategies/base.targets`).
- **The R:R floor is not fixed:** `risk.min_rr` (1.5) is the base; against the session flow it is +0.5 (2.0), with
  the session flow (and the last 30 min not against) −0.3 (1.2) — `orderflow.required_rr`, shown in the RISK/REWARD
  gate.
- **ORDER FLOW gate:** no long inside a live seller zone (no short inside a buyer zone); no trade whose trigger
  candle was hit hard by the other side (delta ≤ −30 % of its volume).
- **VOLUME_ZONE_REVERSAL** (16th strategy): rejection at a seller / buyer zone or high-volume area with delta, or
  absorption at a new session extreme (≥ 1.8× usual volume over 3 candles, price cannot extend, last candle closes
  in its upper / lower 40 %).
- **Exits:** at T1 a single-lot paper position rolls to T2 and locks half the move when the last candle's delta
  still presses ≥ 20 % in its favour (`paper.flow_extend`); otherwise it exits at T1 as before.
- Replay of 14 Dec with these rules: the 10:15 long is refused (0.34× volume; R:R 1:0.19 into the seller zone
  25,927–25,950); the 25,800 absorption long (12:20, R:R 1:2.3 against a 2.0 floor) and the 25,885 short under the
  sellers' area (12:45, R:R 1:1.73) reach the option-contract check. One day is an illustration, not evidence:
  the thresholds are round numbers chosen before looking at more days, and need forward results.
- Fixed with it: a numpy boolean could pass any hard gate (`ok is not False`); forward-test ids collided when two
  setups of one strategy confirmed in the same second; a trailed stop was lost on restart.

## 10c. Day plan, PLAN_LEVEL, tick fast path, data fixes (15 Dec 2026)

Why: on 14 Dec the website's Plan page (old GitHub-Actions snapshot, daily/weekly trend) said bullish while 4H and
1H were making lower highs and the day sold off; the website and the terminal showed different data.

- `engine/plan.py`: bias from 4H (×3) / 1H (×2) / 30m (×1) swing structure (≥ +3 bullish, ≤ −3 bearish, else
  two-sided; daily = context only), S/R levels = clustered confirmed 4H/1H/30m swings + PDH/PDL (nearest 3 each
  side), both-side scenarios (15m break; with-bias pullback rejection), targets = the next levels. Published as
  `instruments[k].plan`; `instruments[k].chart[tf]` = swings + trend lines per timeframe. Telegram 8:45 / opening /
  EOD use the same plan.
- `PLAN_LEVEL` (17th strategy, `engine/strategies/plan_level.py`): acts on the 5-min close that completes a 15-min
  candle through a plan level (bias direction, both ways when two-sided) or a with-bias rejection at the nearest
  opposing level. Backtest 33 sessions (Oct 23 – Dec 14, after 6 warm-up): NIFTY 13 trades, 54 % wins, +2.69R net,
  PF 1.41; SENSEX 14 trades, 64 % wins, +3.96R net, PF 1.85. Small sample — watch forward results.
- Tick fast path: every stream tick is logged (`DataHub.tick_range`), a tick through an open position's stop /
  target or a plan trigger wakes the loop at once (`hub.wake`), stops/targets see every tick since the entry, the
  loop also wakes 5 s after each 5-min close and fetches that candle until it is in (`runner._bar_due`).
- Data fixes: (1) Groww 1h candles are clock-aligned (10:00 …) and lose the first hour; mixed with Yahoo's 09:15
  bars they gave two interleaved 1h series → 1h/4h structure was wrong. 1h is now rebuilt from 5m for every day
  the 5m covers, and only NSE-aligned provider bars are used for older days. (2) Groww's daily candle fetched after
  midnight carried a different High/Low (NIFTY 14 Dec low 25,539 vs 25,798 in its own 5m/1h) → PDH/PDL wrong.
  Daily O/H/L now come from the day's 5m candles, the official close from the daily bar. Tests:
  tests/qengine/test_plan_live.py.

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
