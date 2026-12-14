# trdbot terminal — audit and implementation plan

*11 Dec 2026. Written after reading the repository and running it, not from the READMEs.*

## 0. Status (end of 11 Dec)

Phases 1–8 implemented and tested locally (see docs/ENGINE_STATUS.md §9 for what was executed and §10 for the
honest limitations). Not done: live-feed verification (needs credentials), production migration (needs approval),
GitHub Actions cut-over (needs approval), commit / deploy.

## 1. Baseline (verified by running)

| Check | Result |
|---|---|
| Python tests (`pytest`) | 108 passed (old system 86, engine 22) |
| Website production build (`npm run build`) | passes |
| Engine replay `python main.py replay 2026-12-10 --as-live --telegram` | runs; confirmed setups stop at the contract gate (no historical chain) |
| Engine last service run (`data/engine/heartbeat.json`) | 10 Dec, **research mode**: `growwapi` not installed, no Groww keys |
| Live provider | **never connected** (Groww and Kite adapters untested against a real account) |
| Neon | production, 2 migrations applied (`0001_init`, `0002_desk`) |
| Local Postgres for tests | none installed; Docker daemon not running → `pgserver` (embedded Postgres 16 in the venv) used for DB tests |

## 2. Audit findings

### Working
- Engine analysis core: session-anchored candles incl. NSE 4H, confirmed/developing pivots with no look-ahead
  (prefix-consistency test), BOS/CHoCH per timeframe, MTF summary, evidence-based zones with reactions/breaks/score,
  regime classifier, opening analysis, 14 strategies, decision hierarchy, Black-76 pricing/IV/Greeks (tested),
  contract selection, risk gate (rounds lots down, CAPITAL INSUFFICIENT), paper desk + forward books, backtester
  with OOS / walk-forward / random baseline, replay, CLI, control API (loopback + token), publisher, Telegram text.
- Website: ingest with zod + constant-time token check, Neon store, engine status pill + page, SSE stream.

### Incomplete
- No verified live feed; Groww stream subscribes index values only (no options / futures ticks), no reconnect.
- Option analytics limited to PCR / max pain / OI walls; no IV history, skew, smile, term structure, GEX, straddle.
- Volume profile only as prior-session POC/VAH/VAL inside zones (time profile when no volume); no HVN/LVN,
  developing POC or anchored profile; no liquidity map (equal highs/lows, sweeps) as its own output.
- Regime has no bull/bear split and no high-volatility range state.
- Decision states lack WATCH / CLOSED; no supporting-vs-opposing evidence lists; backtest verdict not used as a gate.
- Paper desk has no orders / executions, no trailing stop, no partial exits, no unrealised P&L, one JSON blob.
- Telegram: text only from the engine; reports at 08:45 / 11:45 / 18:00 come from the old system.
- Website shows engine status only; charts use Yahoo + browser-side calculations; no engine control from the site.

### Bugs
1. **Invalidation exit not messaged/published** — `runner.after_decision` discards the events returned by
   `book.manage(..., invalidated_keys=…)`.
2. **Expiry-day block** — `DataHub.chain()` always fetches the nearest expiry, so NIFTY (Tue) and SENSEX (Thu)
   are blocked all day by the expiry-day rule; `selection.choose_expiry` is never called.
3. **Rejected strategies can trade** — the backtest verdict is attached as text only.
4. **Message volume** — every confirmed setup (incl. NO TRADE / WAIT) is sent: ~10–15 messages a day.
5. `decide()`: `decision = "NO TRADE" if not late else "NO TRADE"` (dead branch).
6. Lab summary is loaded once at start; `reload` does not refresh it.

### Duplicate calculations (old vs new)
Swing pivots ×4, structure labels ×3, S/R levels ×5 (incl. browser `lib/profile.ts`), value area ×2 (Python +
TypeScript), trade decision ×5 (incl. browser `lib/verdict.ts`), cost schedule ×3 — see `docs/ENGINE_AUDIT.md §2.6`.
The engine reuses `modules/structure`, `levels`, `indicators` internally (one implementation each); the browser
duplicates are the ones that must go.

### Data-provider limitations
- Yahoo: unofficial, delayed, 5-min ≈ 60 days, index volume 0 (ETF proxy), HTTP 429 from cloud IPs.
- NSE website JSON: scraped, rate-limited, NIFTY only (no SENSEX chain), DELAYED.
- Groww: chain has no bid/ask (adapter quotes ATM ± 2 strikes); intraday history window ~3 months (third-party
  report); VIX symbol undocumented; unattended TOTP login.
- Kite: daily manual login, no greeks.

### Database
- Engine persists to **SQLite** (`data/engine/engine.db`): a second source of truth, invisible to the hosted site.
- Neon: `desk_state` is used as a generic document store for engine docs (no history, no constraints);
  `paper_trades` is a JSON payload table with no foreign keys; no tables for candles, zones, signals,
  orders, positions, notifications, reports, news, config or audit.
- Migrations: `web/db/migrations` + `schema_migrations` table (good); engine has no migration runner.

### API security
- `/api/ingest`: bearer token, constant-time compare (good). Settings passcode falls back to `INGEST_TOKEN`.
- Engine control API: loopback only + token (good) — but if the engine is stopped there is nothing to call
  "start", so the website cannot start it.
- The hosted site has no login; engine documents are scrubbed of capital before publishing (good).

### Missing tests
DB persistence, paper execution/recovery, duplicate prevention, Telegram delivery/failure, control auth, expiry
selection, invalidation exits, volume profile, liquidity, option analytics, chart rendering, restart recovery.

### Performance
- `DataHub.frames()` re-reads ~60 days of 5m + 2 years 1h + 4 years 1d from SQLite on **every 20-s cycle**.
- Zones: reaction scans per cluster on every 5-min close (HTF parts cached) — acceptable (~0.3 s / evaluation).

## 3. Architecture decisions

| Decision | Why |
|---|---|
| **Neon is the only persistent store** (`market`, `analytics`, `trading`, `ops` schemas, migration `0003`) | one source of truth for engine, website and Telegram; logical separation of raw/normalised data, analytics and trading records |
| Engine DB layer `engine/db/` (psycopg 3 + pool, retries, backoff, circuit breaker, outbox) | recover from Neon disconnects; paper entries refuse to open unless the DB transaction commits |
| SQLite kept **only** as a recoverable candle cache for research/backtests (`data/engine/cache.db`) | years of history for backtests without hitting Neon; safe to delete |
| In-memory bar cache in `DataHub` | removes the per-cycle full history reads |
| `MemoryStore` for tests and no-DB research mode | same interface; paper entries blocked without persistence |
| Supervisor process (`trdbot up`) owns the engine process | the website can start/stop/restart the engine through an allowlisted, token-protected loopback API |
| Website control routes are **local-only** (server-side proxy, Origin check, CSRF token, rate limit) | the browser never sees the control token; the hosted site cannot control the laptop |
| Website charts consume engine candles + analysis from Neon | removes Yahoo-in-the-browser and `lib/verdict.ts` / `lib/profile.ts` duplicates on the engine pages |
| Telegram charts rendered by the engine (matplotlib) from the same state object | Telegram and website show identical analysis |

## 4. Phases (dependencies → priority)

| Phase | Scope | Depends on |
|---|---|---|
| 1 Foundation | this audit; fix bugs 1–6; migration `0003_engine.sql`; `engine/db`; PgStore/MemoryStore; Python migration runner; config validation for DB; hub memory cache | — |
| 2 Live data | provider health checks; stream watchdog + exponential backoff reconnect; multi-expiry chain; data freshness everywhere | 1 |
| 3 Market intelligence | indicators module; volume profile (POC/VAH/VAL/HVN/LVN/developing/anchored); liquidity map; regime bull/bear + high-vol range; monthly/weekly structure | 1 |
| 4 Options intelligence | option analytics (IV, skew, smile, term structure, IV rank/percentile, PCR, max pain, walls, straddle, expected move, GEX/vanna/charm estimates); IV history; contract ranking | 1, 2 |
| 5 Strategy + paper | evidence (supporting/opposing), states WATCH…CLOSED, reversal confirmation strategy, backtest gate (UNVALIDATED/REJECTED), risk extensions, paper orders/positions/executions in Neon, trailing/partial exits, recovery | 1, 3, 4 |
| 6 Telegram | chart renderer; zone/reversal/IV/OI/risk/feed alerts with thresholds + dedupe; 08:45 / 09:20 / 11:45 / 15:40 / weekly / monthly reports from engine state | 3–5 |
| 7 Web terminal | terminal layout; pages on engine data; engine control centre | 1–6 |
| 8 Release | integration + replay tests, migration test, build, docs | all |

Items that need you (cannot be completed from here): Groww subscription + keys, approval to apply migration `0003`
to production Neon, decision on switching off the old GitHub workflows once the live feed is verified.
