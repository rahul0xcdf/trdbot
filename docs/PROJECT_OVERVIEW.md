# trdbot — complete project overview

*Written 11 Dec 2026 from the code on the laptop (working tree), not from `main`.*

`main` on GitHub is commit `43b790a` (8 Dec 2026). Everything about the **new engine**, the
**`./trdbot` command** and the website's **Engine page** exists only on the laptop and is not
committed, pushed or deployed. This document describes both: what is live today and what is
built locally.

---

## Contents

1. [The short version](#1-the-short-version)
2. [The three places the project runs](#2-the-three-places-the-project-runs)
3. [System A: GitHub Actions (live today)](#3-system-a-github-actions-live-today)
4. [System B: the website (Vercel + Neon)](#4-system-b-the-website-vercel--neon)
5. [System C: the new engine (laptop, not deployed)](#5-system-c-the-new-engine-laptop-not-deployed)
6. [Every Telegram message you get](#6-every-telegram-message-you-get)
7. [APIs and services in use](#7-apis-and-services-in-use)
8. [What it costs today](#8-what-it-costs-today)
9. [Data API alternatives](#9-data-api-alternatives)
10. [GoCharting: where it fits](#10-gocharting-where-it-fits)
11. [Where the engine should run](#11-where-the-engine-should-run)
12. [Known issues and open decisions](#12-known-issues-and-open-decisions)
13. [Command cheat sheet](#13-command-cheat-sheet)
14. [File map](#14-file-map)
15. [Sources](#15-sources)

---

## 1. The short version

- **What it is:** a NIFTY / SENSEX (and, in the old system, BANK NIFTY) intraday options research bot.
  It reads the market, builds levels and setups, paper-trades them, sends Telegram reports and
  feeds a website. It **never places real orders**.
- **Two generations of code live side by side:**
  - **Old system (live):** Python reports and a paper "Live Desk" running on **GitHub Actions**,
    using **Yahoo Finance** and **scraped NSE website data**. Instruments: NIFTY + BANK NIFTY.
  - **New engine (local only):** `engine/` + `main.py` + `./trdbot`, built after the 10 Dec audit
    (`docs/ENGINE_AUDIT.md`). One calculation for levels, 14 strategies, a strict decision
    hierarchy, option-contract checks, an independent risk gate and paper books. Designed for a
    **paid live feed (Groww or Kite)**. Instruments: NIFTY + SENSEX.
- **The website** (Next.js on Vercel, Neon Postgres) shows both. The Engine page and status pill
  are built locally but not deployed.
- **Current state of the new engine:** it has **never run live**. `growwapi` is not installed and
  there are no Groww keys in `.env`, so its last run (10 Dec) was in *research mode* (delayed
  Yahoo/NSE data, decisions capped at WAIT, never BUY).

---

## 2. The three places the project runs

```
                         ┌───────────────────────────── GitHub Actions (public repo, free) ─────────────────────────────┐
                         │                                                                                                │
                         │  watchdog.yml (cron every 3 h) ─► restarts the chain if it stopped                              │
                         │  timer.yml hops (wait timers, no runner) ─► market-bot.yml at 8:45 / 11:45 / 18:00              │
                         │      bot.py  ─► Telegram: pre-market + 2 charts, stocks, midday, evening, monthly calendar      │
                         │              ─► starts desk.yml (leg 1)                                                          │
                         │  desk.yml  leg 1 08:47–12:30, leg 2 12:31–15:35  ─► live.py (old paper desk, opening check)     │
                         │  telegram-listener.yml (manual only)                                                            │
                         └───────────────┬──────────────────────────────────────────────────────┬────────────────────────┘
                                         │ POST /api/ingest (snapshots, desk, lab, stocks)      │ Telegram Bot API
                                         ▼                                                      ▼
  ┌──────────────── Vercel ────────────────┐                                            your phone + share list
  │ Next.js website (web/)                 │
  │  pages: Today, Desk, Paper, Flow,      │◄──── Neon Postgres (US East): snapshots, desk_state,
  │  Stocks, Report, Events, Plan, Charts… │      paper_trades, paper_settings, metrics
  │  live candles: Yahoo via api/yf.py     │
  │  chart: GoCharting SDK (+ fallback)    │
  └────────────────────▲───────────────────┘
                       │ POST /api/ingest (engine_heartbeat, engine, engine_lab)   ← not deployed yet
  ┌────────────────────┴─────────── Laptop ───────────────────────────────┐
  │ ./trdbot start  →  engine service (python -m engine.cli start)         │
  │   Groww / Kite feed (not set up yet) → candles → structure → zones     │
  │   → 14 strategies → decision → paper book → Telegram + website         │──► Telegram Bot API
  │   SQLite data/engine/engine.db · control API 127.0.0.1:8765            │
  └────────────────────────────────────────────────────────────────────────┘
```

---

## 3. System A: GitHub Actions (live today)

Repository: `rahul0xcdf/trdbot`, **public**. Public repos get standard GitHub-hosted runners free,
which is why this costs nothing.

### 3.1 Workflows

| Workflow | File | Trigger | What it does |
|---|---|---|---|
| Market Intelligence Bot | `.github/workflows/market-bot.yml` | Dispatched by the timer chain (no cron) or by hand | Runs `bot.py` with `RUN_TYPE` = premarket / midday / evening / monthly / stocks / charts |
| Report Timer | `.github/workflows/timer.yml` | Dispatched by `chain.py` | One "hop" of the timer chain (see 3.2) |
| Report Chain Watchdog | `.github/workflows/watchdog.yml` | GitHub cron `17 */3 * * *` | Restarts the timer chain if nothing is queued/running |
| Live Desk | `.github/workflows/desk.yml` | Dispatched by the 8:45 report | Runs `live.py` in two legs (GitHub caps a job at 6 h) |
| Telegram Command Listener | `.github/workflows/telegram-listener.yml` | Manual only | Long-polls Telegram for slash commands for N minutes |

Runs in December so far (to 11 Dec): Market Intelligence Bot 35, Report Timer 82, Watchdog 19, Live Desk 18.
Live Desk runs about **7 hours of runner time per trading day** (leg 1 ≈ 3 h 45 m, leg 2 ≈ 3 h 20 m).

### 3.2 The timer chain (why reports arrive on the minute)

GitHub's own cron started the bot 2.5–7 hours late, so `chain.py` schedules itself:

```
evening report sent ──► timer(wait-480) ─► timer(wait-240) ─► timer(wait-120) ─► … ─► report job
        ▲                                                                                │
        └──────────────────────── books the next slot ◄──────────────────────────────────┘
```

Each hop uses a deployment environment (`wait-15` … `wait-3840`) whose wait timer holds the job
**without a runner**, re-measures the time left and books a shorter hop. The last hop starts the
report a few minutes early; the report builds its message, then waits for the exact minute. The
next run already waiting is the **Monday 14 Dec 8:45 pre-market**.

### 3.3 `bot.py` report flows

| `RUN_TYPE` | When | Builder | Sends |
|---|---|---|---|
| `premarket` | 8:45 AM | `reports.build_premarket` | Pre-market text + one chart image per index (NIFTY, BANK NIFTY); then starts the Live Desk and refreshes the Stocks page/message |
| `stocks` | right after 8:45 (and after each report) | `stocks.build` + `stocks.telegram_summary` | F&O stocks message |
| `midday` | 11:45 AM | `reports.build_midday` | Midday text |
| `evening` | 6:00 PM | `reports.build_evening` | Day wrap + tomorrow's map |
| `monthly` | first trading day, with 8:45 | `reports.build_monthly` | Volatility calendar (RBI, Fed, data, expiries, results, holidays) |
| `charts` | manual | `reports.chart_pack` | Chart images to the owner only |

Each report is also POSTed to the website (`modules/publish.py`, schema v2) and stored in Neon.

### 3.4 Live Desk (`live.py`)

Every ~60 s during market hours it:
- reads NSE (spot, VIX, option chains, futures OI) and Yahoo (5-min / 1-min / 60-min bars);
- rebuilds the 4H price-action map every 15 min (`modules/structure.py`);
- reads order flow (`modules/orderflow.py`: futures price × OI, option writers, PCR, max pain, participant OI, FII/DII);
- writes the analyst note (`modules/desk.py`) and event impact (`modules/event_impact.py`);
- paper-trades 9 textbook strategies side by side (`modules/strategies.py`, `modules/paper.py`), 1 lot each;
- runs the 15-min BOS/CHoCH re-plan (`modules/replan.py`);
- sends the **opening check** to Telegram (leg 1, first 15-min structure break between 10:00 and 11:30, at most once a day);
- POSTs `kind: "desk"` to the website.

Leg 2 squares off, runs the strategy lab (`tools/strategy_lab.py`, `kind: "lab"`), re-runs the
stock track record on Fridays and commits `data/paper/journal.json` and `data/stock_track.json`.
Paper entry/exit messages stay off Telegram unless `PAPER_TELEGRAM=1`.

### 3.5 Old modules (`modules/`)

| Module | Role |
|---|---|
| `market_data.py` | Yahoo (yfinance) bars |
| `nse_data.py` | Scraped NSE website JSON: chain, futures, VIX, FII/DII, holidays |
| `planner.py` | Levels → scenarios → decision (the R:R-driven trigger skipping the audit flagged) |
| `reports.py` | Telegram text for every report |
| `chart_image.py` | matplotlib chart PNGs |
| `ai_engine.py` | Gemini narration (`gemini-2.5-flash` by default) |
| `structure.py`, `levels.py`, `indicators.py` | Pivots, BOS/CHoCH, VWAP, value area, CPR, trendlines (partly reused by the new engine) |
| `replan.py`, `opening_check.py` | 15-min re-plan and the opening-check message |
| `orderflow.py`, `desk.py`, `event_impact.py`, `event_playbook.py`, `calendar_events.py`, `news.py` | Desk analysis, events, news |
| `paper.py`, `strategies.py`, `lab.py` | Old paper desk and strategy lab |
| `stocks.py`, `screener.py` | F&O stock radar |
| `telegram.py`, `commands.py`, `publish.py`, `config.py` | Sending, slash commands, website publishing, settings |

---

## 4. System B: the website (Vercel + Neon)

- **Stack:** Next.js 16, React 19, Tailwind 4, zod, node-postgres on **Neon** (project
  `calm-silence-47085807`, branch `production`, AWS us-east-2). Root directory `web/`.
- **Rule:** the site does not make its own calls; it shows what the Python side published
  (tags `Raw` / `Engine` / `View`). Two exceptions found by the audit: `lib/verdict.ts` ("Trade or
  wait") and `lib/profile.ts` (POC / VA / HVN) recompute in the browser from Yahoo candles.
- **Live prices:** Yahoo's chart endpoint. Vercel's Node runtime gets HTTP 429 from Yahoo, so
  `web/api/yf.py` (a Python function using `curl_cffi`) bridges it.
- **Chart:** GoCharting SDK (`web/src/lib/gocharting.ts`, `GoChart.tsx`), fed from the site's own
  `/api/market/candles` (Yahoo), polled every 15 s; lightweight-charts fallback (`PriceChart.tsx`).
- **No login.** The README says to add Vercel deployment protection before sharing the URL.

### 4.1 Pages

| Page | Shows |
|---|---|
| Today `/` | Latest report, verdict, timeline |
| **Engine `/engine`** *(local only)* | New engine status, per-instrument freshness, connections, problems, events, settings |
| Desk `/desk` | 4H map + analyst note (Live Desk) |
| Paper `/paper` | Strategy leaderboard and each strategy's book |
| Flow `/flow` | Order flow: why it's moving |
| Stocks `/stocks` | F&O stock radar |
| Report `/report` | Which strategy works in this market (lab) |
| Events `/calendar` | Event calendar + impact |
| Plan `/setups` | The report's scenarios with mechanical status (Watch → Triggered → Active → Completed/Stopped) |
| Charts `/charts` | GoCharting live chart with engine levels, BOS/CHoCH marks, paper fills |
| Options, Markets, News, Global, Sectors, History, Performance, Watchlist, Settings | Supporting pages |

### 4.2 API routes

`/api/ingest` (token-protected POST), `/api/latest`, `/api/snapshots`, `/api/snapshots/[id]`,
`/api/desk`, `/api/lab`, `/api/paper/book|settings|trades`, `/api/performance`, `/api/stocks`,
`/api/market/candles`, `/api/market/quotes`, `/api/health`, and *(local only)* `/api/engine`,
`/api/engine/status`, `/api/engine/stream` (Server-Sent Events).

### 4.3 Website changes on the laptop, not on `main`

| File | Change |
|---|---|
| `web/src/app/api/ingest/route.ts`, `web/src/lib/ingest.ts` | Accept `engine_heartbeat`, `engine`, `engine_lab` documents (zod-validated) |
| `web/src/lib/store/*.ts` | `putDoc` / read for engine documents in `desk_state` (no migration needed) |
| `web/src/components/shell/AppShell.tsx`, `nav.ts` | Engine nav item + header status pill |
| `web/src/app/engine/`, `web/src/components/engine/`, `web/src/components/views/EngineView.tsx` | Engine page |
| `web/src/app/api/engine/*`, `web/src/lib/engine-client.ts`, `web/src/lib/engine-types.ts` | Engine APIs, SSE client, types and status rules |

Header pill status comes only from the age of the last heartbeat: **RUNNING** (≤ 90 s),
**STARTING**, **STALE** (90 s – 15 min), **OFFLINE** (> 15 min), **STOPPED**, **ERROR**,
**NOT CONNECTED** (never received one).

---

## 5. System C: the new engine (laptop, not deployed)

### 5.1 Why it exists

The 10 Dec chart drew levels far from where NIFTY actually turned. The audit
(`docs/ENGINE_AUDIT.md`) traced it to: the planner skipping the nearest level to reach 1:2 R:R,
fixed ATR stops, two calculations drawing on one chart, levels as points instead of zones, an
untested Fibonacci leg and no update after 9:15. The engine replaces that with one calculation
that the website, Telegram and backtests all read.

### 5.2 The loop (`engine/service/runner.py`)

| How often | What |
|---|---|
| Every 20 s (`cycle_seconds`) | Read quotes, manage open paper trades (stop / target / invalidation / 15:15), check data freshness |
| Every 55 s | Refresh today's candles from the provider |
| Every 60 s | Sample futures OI (builds an intraday OI series) |
| Every 90 s | Refresh the option chain |
| Every 5-min close | Full analysis → strategies → decision → alerts → publish |
| Every 30 s | Heartbeat to the website (also when the market is closed) |
| On wake from sleep | Detect the clock jump, re-sync history, block decisions until fresh |

### 5.3 Data layer (`engine/market_data/`)

Every piece of data carries a status: **LIVE**, **DELAYED**, **HISTORICAL**, **CACHED**,
**UNAVAILABLE**. Only LIVE data can produce a BUY.

| Provider | File | Status it gives | Notes |
|---|---|---|---|
| Groww Trade API | `providers/groww.py` | LIVE | Recommended. TOTP login (no daily approval). Quotes, chain with greeks, candles. ₹499/month + GST. **Not installed / no keys yet** |
| Zerodha Kite Connect | `providers/kite.py` | LIVE | Alternative, ₹500/month. Daily login. No greeks (engine computes them). Untested |
| Yahoo Finance | `providers/yahoo.py` | HISTORICAL / DELAYED | History only: 5-min ≈ 60 days, 1h ≈ 2 years, daily many years. Index volume from NIFTYBEES proxy |
| NSE website | `providers/nse_public.py` | DELAYED | Chain + futures for NIFTY only (no SENSEX). Research only |

Quality checks (`quality.py`) on every input: stale, gaps, duplicates, out-of-order, bad OHLC,
price jumps, missing strikes, disconnected stream, holiday.

Candles (`candles.py`): normalised to IST; 15m / 30m / 1h anchored at 09:15; NSE-aligned 4H
(09:15–13:15, 13:15–15:30); the official daily close overrides a wrong last intraday bar; live ticks
become 1-minute candles only after the minute closes.

### 5.4 Analysis

| Step | File | What it produces |
|---|---|---|
| Structure | `structure/pivots.py`, `structure/mtf.py` | Confirmed vs developing swing pivots (no look-ahead), HH/HL/LH/LL, BOS / CHoCH on 4H · 1H · 15m · 5m, and whether the timeframes agree |
| Zones | `structure/zones.py` | Support/resistance **zones** built from evidence (prev day/week H/L/C, swings, supply/demand bases, POC/VAH/VAL, CPR, opening range, VWAP, today's H/L, trendlines, OI walls, round numbers), clustered, scored, with reactions and an invalidation rule. Each zone is written once to a ledger and never moved |
| Regime | `regime.py` | STRONG_TRENDING / TRENDING / REVERSAL_TRANSITION / BREAKOUT_TRANSITION / RANGE_BOUND / UNCERTAIN + volatility flag |
| Opening | `opening.py` | Gap, opening range, first candles, VWAP position; behaviours (gap continuation/exhaustion, ORB, false ORB, reversal, VWAP reclaim/rejection, sideways, trend day, gap fill) — nothing labelled before the evidence; WAIT until 09:45 + 15 |
| Context | `context.py` | One `MarketContext` per instrument from closed candles only (same object live and in backtests) |

### 5.5 The 14 strategies (`engine/strategies/`)

| Group | Strategies |
|---|---|
| Trend | HTF_TREND_CONTINUATION, EMA_PULLBACK, VWAP_PULLBACK_CONTINUATION, BREAKOUT_RETEST |
| Reversal | OPENING_RANGE_FAILURE, LIQUIDITY_SWEEP_RECLAIM, FAILED_BREAKDOWN_RECOVERY, FAILED_BREAKOUT_REJECTION |
| Range | VALUE_AREA_REJECTION, VWAP_MEAN_REVERSION, CPR_RANGE_EXPANSION |
| Participation | PRICE_OI_CONFIRMATION, OI_UNWINDING_REVERSAL (need a live futures-OI series), VOLUME_EXPANSION_BREAKOUT (needs real volume) |

Each setup moves through **OPPORTUNITY → DEVELOPING → CONFIRMED → INVALIDATED**. Stops sit beyond
the structure that proves the idea wrong; T1 is the first valid zone in the way.

### 5.6 Decision hierarchy (`engine/decision.py`)

A CONFIRMED setup becomes **BUY CE / BUY PE (paper)** only if every gate passes, in this order:

1. Price confirmation on the 5-min candle that just closed
2. Before 14:45
3. Cross-check: NIFTY and SENSEX 15-min structure not pointing opposite ways
4. R:R ≥ 1:1.5 to the **first** obstacle (entries are never moved to manufacture R:R)
5. Data is LIVE with no blocking quality issue
6. Structure complete on 4H, 1H and 15m
7. Options contract: liquid ATM or 1-ITM, two-sided quote, spread ≤ 1% and ≤ 3 pts, OI ≥ 20% of nearby max, traded today, chain LIVE, **not expiring today**
8. Risk gate passes

Otherwise the result is WAIT, NO TRADE (with the failed gate) or INVALIDATED. The backtest
verdict is attached to each signal as information only; it does not block anything today.

### 5.7 Options (`engine/options/`)

- `pricing.py`: Black-Scholes / Black-76 (forward from the live future when available), IV from
  the bid/ask mid, Greeks checked against textbook values, put-call parity and finite differences.
- `selection.py`: ranks ATM and 1-ITM (1-OTM shown for comparison only) by spread, delta closest to
  0.55 and theta cost; re-prices the option at T1 and at the stop (with an IV-crush allowance).
  `choose_expiry()` exists but nothing calls it, so on expiry days the expiring contract is fetched
  and rejected.

### 5.8 Risk gate (`engine/risk.py`)

Risk per lot is measured on the **option**: (ask − modelled premium at the stop, sold at the bid)
× lot × 1.15 stop-execution factor + slippage + round-trip charges. Lots are rounded **down**; if
one lot doesn't fit, the answer is **NO TRADE — CAPITAL INSUFFICIENT**. Also blocks: daily loss
limit, max trades per day, consecutive losses, one open position per instrument, exposure.

With the defaults (₹20,000 capital, 1% risk = ₹200 per trade) a NIFTY lot (65 units) typically
risks ₹1,500–2,500, so **no trade passes the risk gate** until capital or risk % changes.

### 5.9 Paper books (`engine/paper.py`)

- **Desk:** only RISK_APPROVED trades. Buys at the ask, sells at the bid (or the model price),
  real charges, lots from the risk gate.
- **Forward:** every strategy's CONFIRMED setup with acceptable R:R is recorded on the underlying,
  so each strategy builds a live record even when the risk gate says no or in research mode.

Exits: stop, T1, the setup's invalidation, or 15:15.

### 5.10 Telegram, website, control

| Piece | File | What it does |
|---|---|---|
| Alerts | `service/alerts.py` | Builds and sends messages (section 6.2); each sent once, delivery logged |
| Publisher | `service/publisher.py` | POSTs `engine_heartbeat`, `engine`, `engine_lab` to the local and/or hosted site in a background thread; newest document wins; capital stripped for the hosted site |
| Control API | `service/control.py` | `127.0.0.1:8765` only; `/status`, `/state`, `/events`, POST `/pause` `/resume` `/publish` `/telegram/test` `/reload` with `ENGINE_CONTROL_TOKEN` |
| Telegram commands | `service/tgbot.py` | Optional (`telegram.commands = true`): `/status`, `/levels NIFTY`, `/signals`, `/pause` `/resume` (owner only), `/help`. Don't run it with the GitHub listener |
| Narration | `service/narrate.py` | Optional Gemini explanation; rejected if it contains any number not in the engine's data |
| Storage | `storage.py` | SQLite `data/engine/engine.db`: bars, zones ledger, signals, alerts, events, state |

### 5.11 Default settings (`config/engine.toml`)

| Setting | Default |
|---|---|
| Instruments | NIFTY, SENSEX |
| Provider | groww |
| Capital / risk per trade | ₹20,000 / 1% |
| Max daily loss | 3% |
| Max trades per day / consecutive losses | 3 / 3 |
| Min R:R | 1:1.5 to the first obstacle |
| Max spread | 1% of mid and 3 pts |
| Expiry-day contracts | not allowed |
| Cross-check NIFTY vs SENSEX | on |
| Strategies | all 14 |
| Telegram briefing / end of day | 09:20 / 15:40 |
| "Confirmation approaching" alerts | off |
| Telegram commands | off |

Personal overrides go to `config/engine.local.toml` (`trdbot config set …`), secrets to `.env`
(chmod 600). Both are git-ignored.

### 5.12 Research results so far (real Yahoo data)

**Strategy backtest** (`data/engine/backtest/lab_summary.json`, 34 sessions, 22 Oct – 10 Dec 2026,
underlying only, costs included). A strategy needs ≥ 30 trades plus out-of-sample, walk-forward and
random-baseline checks to be PROMOTED. None is.

| Strategy | NIFTY trades / avg R | SENSEX trades / avg R | Verdict |
|---|---|---|---|
| LIQUIDITY_SWEEP_RECLAIM | 50 / −0.12 | 44 / +0.15 | **REJECTED** (both) |
| BREAKOUT_RETEST | 19 / −0.60 | 17 / −1.13 | insufficient evidence, clearly negative |
| VWAP_PULLBACK_CONTINUATION | 10 / −0.54 | 11 / +0.37 | insufficient evidence |
| HTF_TREND_CONTINUATION | 8 / +0.34 | 7 / +0.50 | insufficient evidence |
| EMA_PULLBACK | 2 / −0.71 | 5 / +0.92 | insufficient evidence |
| OPENING_RANGE_FAILURE | 4 / +0.70 | 5 / +0.91 | insufficient evidence |
| VALUE_AREA_REJECTION | 5 / −1.16 | 1 / −1.18 | insufficient evidence |
| VOLUME_EXPANSION_BREAKOUT | 3 / +0.23 | 0 | insufficient evidence |
| CPR_RANGE_EXPANSION | 2 / +0.70 | 0 | insufficient evidence |
| FAILED_BREAKDOWN_RECOVERY, FAILED_BREAKOUT_REJECTION, VWAP_MEAN_REVERSION | 0–1 each | 0–1 each | insufficient evidence |
| PRICE_OI_CONFIRMATION, OI_UNWINDING_REVERSAL | 0 | 0 | need a live OI series |

**Levels study** (476 sessions, hourly): once touched, engine zones held 34.8% vs 36.0% for random
prices on NIFTY, 35.3% vs 35.3% on SENSEX. Zones are *decision points*, not bounce levels. The
nearest zone sits ~57 pts from the open vs ~90 pts for the old planner trigger.

**Opening study:** "gap-up, red first hour → keeps falling" held 39% on NIFTY (n = 67) and 51% on
SENSEX. Not a rule. (Earlier research: pre-open bias calls the direction only 45–58% of the time.)

---

## 6. Every Telegram message you get

All messages go to the owner + share list (`TELEGRAM_CHAT_ID`, `TELEGRAM_SHARE_CHAT_IDS`). House
rules enforced by tests: one message each, ≤ 2,600 characters, phone-width tables, **no capital
figures, no website links**, never a one-sided "BUY" call before the open.

### 6.1 From GitHub Actions (live today)

| Time (IST) | Message | Condition |
|---|---|---|
| 8:45 | **Pre-market** + 2 chart images (NIFTY, BANK NIFTY) | Every trading day |
| ~8:50 | **F&O stocks** | Every trading day |
| 8:45 (1st trading day) | **Monthly volatility calendar** | First trading day of the month |
| 10:00–11:30 | **Opening check** | Only on days with a 15-min structure break; at most once |
| 11:45 | **Midday** | Every trading day |
| 18:00 | **Day wrap** (evening) | Every trading day |
| any | Failure alert | When a report job fails |

Samples below are rendered by the real report code from the test data, so the **numbers are
synthetic** but the layout is exactly what arrives.

**8:45 pre-market**
```
🌅 Pre-market · Wed 25 Nov
GIFT Nifty +1.18%
VIX 14.2 (calm) · FII -1,234 cr · DII +2,346 cr

             NIFTY  BANKNIFTY
Prev close  26,008     65,398
Prev high   26,141     65,612
Prev low    25,812     63,999
Up above    26,348     66,616
Down below  26,152     66,007
🧭 What the open walks into (context, not a call)
NIFTY: 3 up days in a row (+3.2%) · gap-up opens above yesterday's high 26,141 — it must hold there
BANKNIFTY: daily downtrend · yesterday closed near its high · 5 up days in a row (+5.3%) · …
Pre-open signals pick the side only about half the time — the first 15-min break after 9:45 decides.

🔍 Scenarios after 9:45 — check, don't chase
NIFTY          Up    Down
Trigger    26,348  26,152
Stop       26,296  26,204
Target     26,453  26,070
R:R         1:2.0   1:1.6
Option   26300 CE       —
Premium      ₹219       —
(BANKNIFTY table)
NIFTY down: target only 82 pts away (1:1.6) — no trade from this level; the 15-min re-plan may find room.
⏸ No-trade zone: NIFTY 26,152–26,348 · BANKNIFTY 66,007–66,616. Take only the side that triggers.

✔️ Before any entry — all 4 on your chart
1. A 15-min candle CLOSED past the trigger (a wick doesn't count)
2. Price is on the same side of VWAP
3. Retest held: a 5-min candle closed back past the level
4. Stop goes in the moment you enter
Miss one → no trade. If the market turns, the 11:45 report has the new plan.

📰 Banks lead rebound after Monday's sell-off
Nothing before 9:45 AM. Not advice — check live prices.
```

**11:45 midday**
```
🕚 Midday · 11:45 AM
        NIFTY  BANKNIFTY
Now    25,532     64,378
Day    +0.03%     +0.30%
VWAP    above      above
Trend  choppy         up
High   25,647     64,521
Low    25,413     63,829

Morning plan
NIFTY: no trigger yet
BANKNIFTY: no trigger yet

📐 Structure since the open (15-min)
NIFTY: broke up 10:15 (25,508). Now: plan is in a long from 25,521 (stop 25,466, T1 25,650).

👉 NIFTY: LONG SINCE 11:40: the re-plan bought CE at 25,521 on the retest of 25,508 (+11 pts now).
In it: stop 25,466, T1 25,650; exit on a 15-min close back through the structure.
Not in it: don't chase — wait for the next retest
Keep the stop, never widen it. Square off by 3:15 PM.
```

**6 PM day wrap**
```
🌙 Day wrap · Wed 25 Nov
         NIFTY  BANKNIFTY
Close   26,254     65,161
Change  +2.85%     +1.52%
High    26,262     65,259
Low     25,413     63,857
Day     choppy         up
FII -1,234 cr · DII +2,346 cr
🟢 Private Bank, IT · 🔴 Metal, Pharma

What happened
NIFTY 50 rose 2.85% — choppy range (VWAP crossed many times), closed above VWAP. …

📐 Structure today (15-min)
NIFTY: broke up 10:15 (25,485) → pushed on up 12:15 (25,648) → pushed on up 14:15 (25,914).

Tomorrow
              NIFTY  BANKNIFTY
Lean        Bullish    Bullish
Up above     26,348     65,630
Down below   26,094     64,615
Resistance   26,302     65,630
Support      26,138     64,779
👉 Watch tomorrow: NIFTY up only above 26,348, down only below 26,094; … (15-min close + retest).

📘 A breakout is a question; the retest is the answer — …
📅 Expiry Tue 01 Dec · Results: INFY 10 Dec
```

**F&O stocks** (layout): `📈 F&O stocks · <day>`, a theme line, **Likely to beat the market this
month** (top 5: stock, 1-month %, price), **Likely to lag this month** (bottom 5), "Up most this
week", **News movers** (↑ / ↓ with the catalyst), event playbook lines, and a footer that the month
list is a tilt, not a trade signal.

**Opening check** (layout): which way the first 15-min structure broke, whether it cancels an 8:45
idea, whether the gap held or filled, the one retest-only setup to check, and "Still check on your
chart".

### 6.2 From the new engine (when it runs)

| When | Message | Condition |
|---|---|---|
| 09:20 | **Opening briefing** | Once a day, after the first candles |
| From 09:45, on a 5-min close | **Setup** ("QUANT DESK") | Every CONFIRMED setup, **including NO TRADE / WAIT** results |
| When a paper trade closes | **Paper exit** | Target, stop, invalidation or 15:15 |
| When a setup you were told about fails | **Setup invalidated** | — |
| When the regime changes and holds for 2 evaluations | **Regime change** | Market hours |
| When the feed degrades / recovers | **Data quality** | Market hours |
| 15:40 | **End of day** | Once a day |
| optional | "Confirmation approaching" | Off by default |

The 10 Dec replay confirmed about 7 NIFTY setups, so expect roughly **10–15 setup messages a day**
across both indices with the current rules.

**Setup message** (from the real 10 Dec NIFTY replay; the replay has no historical option chain,
so it stops at the contract gate):
```
NIFTY QUANT DESK · 12:45 IST
LIQUIDITY SWEEP RECLAIM · Bullish
NO TRADE

Structure
  4H: Bearish
  1H: Bullish
 15M: Bullish
  5M: Bearish
Regime: Range Bound

Underlying
Entry  25,861
Stop   25,834
T1     25,941
T2     26,037
R:R    1:2.93
Invalidation: 5m close back below 25,841

Why
• no option chain
Backtest: no result yet
Risk check: not reached
Data: LIVE
Paper trading only. Check the chart before acting.
```
When every gate passes, the third line reads `BUY CE — PAPER` / `BUY PE — PAPER`, and an
`Option:` line shows strike, ask, delta, IV and spread, plus the lots from the risk check.

**Opening briefing** (rendered from the saved 10 Dec engine state, so the zones reflect that
afternoon; at 09:20 live they come from the morning state):
```
OPENING BRIEFING · 10 Dec 09:20 IST

NIFTY · Trending
Open   25,891 (-0.28%)
Prev   25,840–26,042
Res    25,815–25,893
Sup    25,672–25,738
• UPSIDE: 15m close above 26,008 (opening-range high), then a retest that holds, price above VWAP
• DOWNSIDE: 15m close below 25,833 (opening-range low), then a retest that holds, price below VWAP
• NO TRADE: price stays between 25,833 and 26,008

SENSEX · Trending
(same layout)

Map, not a call: wait for the first 15-min close after 9:45 beyond a level, then a retest.
```

**End of day**
```
END OF DAY · 10 Dec close

NIFTY 25,722 (-0.93%) · Trending
Opening: gap fill, opening range breakout, opening reversal, trend day developing
Setups now: 2

SENSEX 83,968 (-0.64%) · Trending
Opening: opening range breakout, opening reversal, vwap rejection, trend day developing
Setups now: 5

Paper desk: 0 trade(s)
(+ "Strategy forward tests: N closed" with each strategy's result in R)
```

**Paper exit** (layout): `NIFTY PAPER EXIT — TARGET` · strategy and direction · index points ·
option premium in → out.

### 6.3 If both systems run on the same day

```
08:45  Pre-market + 2 charts (GitHub)      09:20  Opening briefing (engine)
08:50  F&O stocks (GitHub)                 09:45+ Setup messages, exits, regime, data (engine)
10:00–11:30  Opening check (GitHub)        15:40  End of day (engine)
11:45  Midday (GitHub)
18:00  Day wrap (GitHub)
```
The two systems use **different calculations and different index pairs** (NIFTY + BANK NIFTY vs
NIFTY + SENSEX), so their levels will not match.

---

## 7. APIs and services in use

| Service | Used for | Used by | Official? | Cost |
|---|---|---|---|---|
| Yahoo Finance (yfinance / chart JSON) | Candles, global markets, website prices | GitHub reports, Live Desk, website, engine history | No (unofficial, delayed, 429s) | Free |
| NSE website JSON (scraped) | Option chain, futures OI, VIX, FII/DII, holidays | GitHub reports, Live Desk, engine fallback | No (rate-limited, breaks without notice) | Free |
| Groww Trade API | Live quotes, chain with greeks, candles | Engine (planned) | Yes | ₹499/month + GST — **not subscribed** |
| Zerodha Kite Connect | Alternative live feed | Engine (adapter only) | Yes | ₹500/month |
| Telegram Bot API | All messages, slash commands | Everything | Yes | Free |
| Google Gemini (`gemini-2.5-flash`) | Report narration; optional engine narration | GitHub reports | Yes | Your API key's plan |
| RSS news feeds | Headlines | GitHub reports | — | Free |
| GitHub Actions | Scheduling + running reports and Live Desk | System A | — | Free (public repo) |
| Vercel | Website hosting, `api/yf.py` bridge | System B | — | Plan not visible from here |
| Neon Postgres | Website database | System B | — | Plan not visible from here |
| GoCharting SDK | Live chart drawing | Website | — | Demo key unless `NEXT_PUBLIC_GOCHARTING_KEY` is set (see 10) |

---

## 8. What it costs today

| Item | Cost |
|---|---|
| GitHub Actions | ₹0, only because the repo is public. Live Desk alone uses ~9,000 runner minutes a month, far over a private repo's free allowance |
| Vercel, Neon, Gemini | Free tiers likely; not verified from here |
| Data | ₹0 (Yahoo + scraped NSE, both unofficial) |
| Laptop engine | ₹0, but the laptop must be open and online 9:00–15:40 |
| **Total** | **≈ ₹0/month** |

Hidden costs and risks:
- **Public repo:** code, paper journal and (once pushed) the engine are visible to anyone.
- **GitHub's terms** say Actions should not be used for serverless computing or work unrelated to
  building, testing or deploying the repo's software. A 7-hour daily trading desk is the kind of use
  that can get workflows disabled.
- **Unofficial data** from three places (GitHub runners, Vercel, laptop), each with its own failures.

---

## 9. Data API alternatives

What matters for this engine: (1) logs in by itself every morning so it can run unattended,
(2) SENSEX (BSE) options with bid/ask, (3) history of expired options so backtests can measure real
option P&L instead of index points on ~35 days.

### Free

| Provider | What you get | Catch |
|---|---|---|
| Upstox | Free trading + data APIs: option chain with greeks, V3 live feed (NSE, BSE), historical candles; expired-option history on Upstox Plus (reported free to activate for now) | Daily login token |
| Angel One SmartAPI | Free incl. historical and live feed; TOTP login, no browser step | Conflicting reports on whether a static IP is needed even for data |
| Fyers | Free API: option chain (OI, bid/ask, up to 50 strikes), live feed. Prime (paid) adds 5+ years intraday, 7+ years expired F&O, historical greeks | Prime price not found; daily login |

### Paid

| Provider | ₹/month | What you get | Catch |
|---|---|---|---|
| **Groww** (current plan) | 499 + GST (4,999/year) | Live data, chain with greeks, TOTP login; **adapter already written** | ~3 months intraday history; no expired options found; sources disagree on option bid/ask |
| **Dhan Data API** | 499 + GST | Chain with greeks, OI, bid/ask; full depth; **5 years of expired options** (OHLC, OI, IV, ATM-based strikes) | New adapter needed; check token renewal |
| Zerodha Kite Connect | 500 | Reliable, live feed + historical candles; adapter written | Manual login every morning; no greeks; no expired options. Free plan has no data |
| TrueData (licensed vendor) | Custom quote (older list ₹1,599–2,599) | Exchange-licensed NSE/BSE F&O ticks, greeks | Only worth it if this becomes a product others use |

### Recommendation

- **Best value:** Dhan Data API: same price as Groww plus 5 years of expired options, the engine's
  biggest gap. About a day's work for the adapter. Confirm unattended login first.
- **No new code:** stay on Groww; the adapter exists but is untested on a real account.
- **Free backup feed:** Upstox or Angel One as a second source to cross-check data quality.
- **Skip Kite** for an unattended engine (manual login every morning).

Also: you need a trading account with the broker you choose; since 1 April 2026 API **orders**
must come from a registered static IP (not needed for paper trading); broker APIs are for personal
use, so showing their live prices publicly or sending them to a share list can break their terms.

---

## 10. GoCharting: where it fits

- **The GoCharting app** (gocharting.com) is a charting platform with real-time NSE data, order
  flow / footprint and volume profile (Premium ≈ ₹1,500–1,700/month). It has **no developer data
  API**, so the engine cannot use it as a feed.
- **The GoCharting SDK** (used by the website) is only a drawing library: you supply the data.
  Today the site feeds it Yahoo candles from `/api/market/candles`, polled every 15 s.
- **Best use:** once the engine has a real feed, feed the chart from the engine's candles in Neon,
  so chart, engine and Telegram show the same prices. The SDK also supports live ticks, an option
  OI/greeks overlay (`setOIProfile`: oi, volume, delta, gamma, theta, vega) and footprint charts
  (needs order-flow data).
- **Licence check:** `web/src/lib/gocharting.ts:14` falls back to GoCharting's public demo key.
  The SDK docs say a commercial licence is required for production use; their FAQ (8 Dec) said the
  library was free. Ask GoCharting. The site already falls back to the free lightweight-charts library.

---

## 11. Where the engine should run

| Option | Works with laptop shut? | Cost | Verdict |
|---|---|---|---|
| Laptop (today) | No; sleep → STALE → OFFLINE | ₹0 | Fine for development only |
| Vercel | Only after a rewrite: functions stop after seconds/minutes, so the engine would have to wake every minute, reload state from Neon, decide and exit; no live price stream; per-minute schedules need Pro ($20/month) | ≈ ₹1,700+/month | Keep Vercel for the website |
| GitHub Actions | Yes, but 6-hour job limit, late cron and terms risk | ₹0 while public | Not for a live engine |
| **Small always-on server in India** (DigitalOcean Bangalore, AWS Lightsail Mumbai, 1–2 GB; Oracle Cloud free tier if capacity) | Yes | ≈ ₹500–1,000/month | **Recommended**: runs the same code, exact cron, fixed IP (needed for real API orders) |

### Suggested path

1. **Now, free:** switch off Live Desk and the Command Listener (they duplicate the engine); keep
   the three reports on GitHub for now. Finish the Groww setup (subscribe, `pip install growwapi
   pyotp`, `trdbot setup`, `trdbot doctor`).
2. **One server:** run the engine there with auto-restart; move the three reports to plain cron on
   the same server; delete the timer chain and watchdog. GitHub keeps only the code and tests.
3. **One brain:** build the 8:45 / 11:45 / 6 PM reports from the engine's zones, regime and opening
   playbook (one set of levels everywhere); feed the website chart from the engine's data instead
   of Yahoo; stop recomputing the verdict in the browser; one paid feed instead of three scrapers.

**Monthly cost after:** Groww ₹499 + server ₹500–1,000 + Vercel/Neon/GitHub free tiers ≈
**₹1,000–1,500/month**.

---

## 12. Known issues and open decisions

### Suggested changes to the engine (not made yet)

| # | Change | What it fixes |
|---|---|---|
| 1 | Send setup messages only for paper entries, plus exits, the briefing and end of day | Today every confirmed setup (incl. NO TRADE / WAIT) messages you: ~10–15 a day. Note: with ₹20k / 1% nothing passes the risk gate, so you'd get only briefing + EOD until capital or risk % changes |
| 2 | Block strategies the backtest rejected | Today the verdict is only printed. Would block LIQUIDITY_SWEEP_RECLAIM (REJECTED on both). Open question: also block strategies losing over ≥ 15 trades (would catch BREAKOUT_RETEST)? |
| 3 | Use next week's expiry on expiry days | NIFTY (Tuesday) and SENSEX (Thursday) are blocked all day on their expiry day; `choose_expiry()` exists but is unused (`hub.py:167` always takes the nearest expiry) |
| 4 | Switch off old GitHub workflows | Duplicate/conflicting messages. Open question: everything (loses 8:45 / stocks / 11:45 / 6 PM) or only Live Desk + listener (recommended) |

### Bugs and gaps found

- **Invalidation exit not messaged:** when a setup is invalidated, its paper trade closes but no
  exit message is sent (`engine/service/runner.py:427` ignores the returned events).
- **Engine not live:** `growwapi` not installed, no keys; research mode only.
- **Capital vs risk:** ₹20,000 at 1% never fits one lot; decide capital / risk % in `config/engine.toml`.
- **Two instrument sets:** old system NIFTY + BANK NIFTY, engine NIFTY + SENSEX. `docs/ENGINE_STATUS.md`
  lists "remove BANK NIFTY from the legacy reports" as not done.
- **Website** only shows engine status so far; engine zones/signals are not yet drawn on the charts.
- **Backtest depth:** ~34–40 sessions of 5-min data, underlying only; no strategy can reach 30
  trades. Options-level backtest needs a provider with history (`trdbot backfill --provider …`).
- **Nothing is committed:** engine, CLI, tests, docs and website Engine page are local only.

---

## 13. Command cheat sheet

### New engine (`./trdbot`, from the project folder)

```
./trdbot setup            # provider keys, website, Telegram, money rules
./trdbot doctor           # check config, keys, provider login, website, Telegram
./trdbot start            # background (or --foreground)
./trdbot status --watch   # live status        ./trdbot logs -f --events
./trdbot pause | resume   # stop/restart new paper entries + setup alerts
./trdbot stop | restart
./trdbot config show | get KEY | set KEY VALUE | validate
./trdbot secrets list | set NAME | unset NAME
./trdbot publish          # push state to the website now
./trdbot web test         # send a heartbeat and read the site back
./trdbot telegram status | test | chats
./trdbot backtest | replay 2026-12-10 --telegram | levels-study | opening-study | backfill --provider groww
```

Equivalent research commands: `python main.py run | once | replay | backtest | levels-study |
opening-study | backfill`.

### Old system

- GitHub → Actions → **Market Intelligence Bot** → Run workflow (run_type, audience = owner for tests).
- GitHub → Actions → **Report Chain Watchdog** → Run workflow (restart the chain).
- GitHub → Actions → **Live Desk** → Run workflow (leg = 1 / 2 / once / lab).
- Switch a workflow off / on: `gh workflow disable "<name>"` / `gh workflow enable "<name>"`.

### Website

`cd web && npm run dev` (local; blank `DATABASE_URL` first, because `web/.env.local` points at the
**production** database), `npm run build`, `npm run db:migrate`, `/api/health` on the deployed site.

---

## 14. File map

```
bot.py, chain.py, live.py          old reports, timer chain, old live desk (GitHub Actions)
modules/                           old analysis, reports, Telegram, publishing
tools/                             strategy lab, replan / stock backtests, backfill_web (untracked)
.github/workflows/                 market-bot, timer, watchdog, desk, telegram-listener
data/                              committed report data, paper journal, stock track record
engine/                            NEW engine (local only)
  market_data/  providers/ (groww, kite, yahoo, nse_public), hub, candles, quality
  structure/    pivots, mtf, zones
  strategies/   trend, reversal, range_, base
  options/      pricing, selection
  backtest/     runner, metrics, data, levels_study, opening_study
  service/      runner, alerts, publisher, control, tgbot, narrate
  context, regime, opening, decision, risk, paper, signals, state, storage, clock, config, instruments, cli
main.py, trdbot                    engine entry point and CLI wrapper (local only)
config/engine.toml                 engine defaults (local overrides: config/engine.local.toml, git-ignored)
data/engine/                       engine database, logs, heartbeat, backtests (git-ignored)
tests/                             old system tests; tests/qengine/ engine tests
docs/                              ENGINE_AUDIT.md, ENGINE_STATUS.md, OPERATING.md, this file
web/                               Next.js website (Vercel), Neon migrations in web/db
```

---

## 15. Sources

External facts in sections 9 and 10 (checked 11 Dec 2026; several are third-party, so confirm on
the official page before paying):

- Zerodha Kite Connect: https://zerodha.com/products/api/ · https://kite.trade/forum/discussion/15015/revising-kite-connect-fees-from-2000-to-500-per-month · https://indfolio.com/blog/zerodha-kite-connect-api-charges
- Dhan: https://dhan.co/support/platforms/dhanhq-api/what-are-the-available-api-subscription-plans-and-how-can-i-subscribe-to-them/ · https://dhan.co/support/platforms/dhanhq-api/do-dhan-provides-expired-options-data-via-the-api-s/ · https://madefortrade.in/t/introducing-options-data-and-full-market-depth-on-dhanhq-data-apis/56937 · https://docs.dhanhq.co/api/v2/data-apis
- Upstox: https://upstox.com/trading-api/ · https://upstox.com/developer/api-documentation/backtesting/ · https://upstox.com/developer/api-documentation/get-pc-option-chain/ · https://www.oidata.in/blog/upstox-api-market-data
- Angel One: https://indfolio.com/blog/angel-one-smartapi-algo-trading · https://smartapi.angelone.in/smartapi/forum/topic/5671/asking-for-static-ip-for-getting-api-for-historical-data · https://www.oidata.in/blog/angel-one-api-market-data
- Groww: https://www.marketcalls.in/fintech/groww-enters-the-algo-arena-with-powerful-trading-apis.html · https://www.oidata.in/blog/groww-api-market-data · https://github.com/developerJai/groww-mcp
- Fyers: https://fyers.in/whats-new/enhanced-api-benefits-with-fyers-prime · https://support.fyers.in/portal/en/kb/articles/how-can-i-use-the-data-websocket-in-api-v3-to-access-real-time-data
- TrueData: https://www.truedata.in/market-data-apis · https://community.fyers.in/post/fyers-ties-up-with-truedata-5f40dc9ca9f2036c40234384
- GoCharting: https://gocharting.com/sdk/docs/gocharting-sdk-context.txt · https://gocharting.com/llms-full.txt · https://gocharting.com/in/pricing · https://gocharting.com/pricing · https://www.strike.money/reviews/gocharting · https://onetradejournal.com/platforms/tradingview-vs-gocharting
