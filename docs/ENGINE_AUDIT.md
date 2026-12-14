# Engine audit — trdbot (market-bot), 10 Dec 2026

Scope: every Python module under the repo root, `modules/`, `tools/`, `tests/`,
the five GitHub Actions workflows, the Neon schema (`web/db/migrations`), and
the Next.js app under `web/` (pages, API routes, chart code). This audit was
written from the source, not from the READMEs, and checked against real NIFTY
candles for 10 Dec 2026.

---

## 0. The trigger for this audit: the 10 Dec chart

The 8:45 Telegram chart for Thu 10 Dec drew:

| Line on the chart | Price | Where it came from |
|---|---|---|
| UP above / stop / T1 | 26,049 / 25,999 / 26,150 | `planner.build_scenarios` → `_side("bull")` |
| Bullish only above | 25,967 | `chart_image.structure_lines` (30-min swing via `replan.structure_walk`) |
| Prev close | 25,963 | daily bar |
| Expected open | 25,844 | GIFT-implied |
| Bearish only below / Prev low | 25,840 | 30-min swing low = PDL |
| Target below | 25,771 | next 30-min swing low |
| DOWN below / stop / T1 | 25,747 / 25,797 / 25,598 | `planner._side("bear")` |

What NIFTY actually did (Yahoo 5-min, IST): open 25,891 (gap −0.28%), first
15 min ran to 25,997, high 26,008 at 9:30, then reversed. The 9:15–9:45
opening range was 25,833–26,008. The first 15-min close below the PDL / OR-low
pair (25,833–25,840) came on the 13:00 candle (close 25,819); the retest at
13:20 (high 25,830) held and NIFTY fell to 25,704, closing 25,719.

What went wrong, mechanically:

1. **The planner's triggers are chosen to satisfy R:R, not structure.**
   `planner._side` takes the nearest level beyond the expected open and, if the
   next level gives less than 1:2 (`MIN_RR = 2.0`), *skips it and uses the
   second level out* as the trigger. On 10 Dec the real decision zone below was
   25,833–25,840 (PDL + opening-range low); because the next level under it
   was only ~70 pts away, the planner jumped to 25,747 — 93 pts lower. Its short
   only triggered at 14:00–14:15 with ~40 pts of move left. The upside trigger
   26,049 sat above the 25,963–26,008 resistance cluster where price actually
   turned. **Entries were pushed further out to manufacture R:R.**
2. **Stops are a fixed ATR buffer**, not structure (`sl_buf = 0.15 × daily ATR`
   ≈ 50 pts). R:R is therefore computed against an arbitrary stop, which feeds
   back into point 1.
3. **Two engines draw on one chart and disagree.** "Bullish only above 25,967"
   and "Bearish only below 25,840" (30-min structure) are a different
   calculation from the UP/DOWN boxes (planner levels soup). The trader sees
   four candidate triggers and no rule for which one counts.
4. **Levels are points, not zones.** PDC 25,963, 30-min swing 25,967, Fib 23.6%
   25,980 and the 26,000 round number are four separate lines; together they
   were one resistance zone (25,963–26,008) — the exact place the open failed.
5. **The Fibonacci leg is arbitrary** (`chart_image.last_leg` = the window's
   highest high and lowest low over ~1 month). It was never tested (the module
   says so) yet it is drawn as five labelled levels.
6. **Nothing updates the map after 9:15.** The opening check fires once, only
   on a 15-min break between 10:00 and 11:30; the opening-range low (25,833),
   which became the decisive level, is not on the morning chart and no message
   added it.

---

## 1. Architecture today

```
GitHub Actions cron/timer chain ─► bot.py (8:45 / 11:45 / 18:00 reports)
        │                              ├─ modules/market_data.py   (Yahoo, yfinance)
        │                              ├─ modules/nse_data.py      (NSE website JSON, scraped)
        │                              ├─ modules/planner.py       (levels → scenarios → decision)
        │                              ├─ modules/reports.py       (Telegram text)
        │                              ├─ modules/chart_image.py   (matplotlib PNG)
        │                              ├─ modules/ai_engine.py     (Gemini narration)
        │                              └─ modules/publish.py ─► web /api/ingest (snapshots)
        └─► desk.yml (dispatched by 8:45 run) ─► live.py (2 legs, 8:47–15:35)
                                       ├─ modules/structure.py     (4H / 1D / 1H map)
                                       ├─ modules/replan.py        (15-min BOS / CHoCH re-plan)
                                       ├─ modules/orderflow.py     (futures OI, chain ΔOI, participants)
                                       ├─ modules/paper.py + strategies.py (10 paper strategies)
                                       ├─ modules/opening_check.py (one Telegram msg 10:00–11:30)
                                       └─ modules/desk.py ─► web /api/ingest (kind "desk")
web/ (Next.js 16, Vercel, Neon Postgres)
   snapshots / desk_state / paper_trades / paper_settings / metrics tables
   /api/market/candles + /api/market/quotes ─► Yahoo directly (and api/yf.py bridge)
   GoCharting SDK live chart (GoChart.tsx) + lightweight-charts fallback (PriceChart.tsx)
   lib/profile.ts (POC / VA / HVN in the browser), lib/verdict.ts ("Trade or wait" in the browser)
```

---

## 2. Findings by the ten questions

### 2.1 What works

- **`modules/structure.py`** — NSE-aligned 4H candles (09:15–13:15, 13:15–15:30,
  last candle closed at the official close), fractal pivots with an explicit
  `confirmed_i`, a no-look-ahead BOS/CHoCH walk, trendlines that reject lines
  closed through, supply/demand bases with freshness. This is the best piece of
  the codebase and is reused by the new engine.
- **`modules/replan.py`** — closed-candle walk with prefix-consistency tests
  (`tests/test_replan.py`), the opening-range seed. Replayed over 58 sessions.
- **`modules/levels.py`** — VWAP, value area (bins with even spread),
  opening range, sessions, floor pivots/CPR: correct and reused.
- **`modules/paper.py`** — fills at bid/ask from the live chain, conservative
  stop fills, the current F&O cost schedule, journal deduplication fixed.
- **Research discipline already present**: walk-forward notes in docstrings
  (pre-open bias ≈ coin flip over ~1,200 sessions; first-hour width small
  effect; 59-session replay of the opening-range gate). These conclusions are
  carried into the new engine's defaults.
- Website plumbing: token-authenticated `/api/ingest`, zod validation, Neon
  store abstraction (postgres / file / memory), GoCharting datafeed.

### 2.2 Partially implemented

- **Multi-timeframe**: 4H / 1D / 1H exist (`structure.multi_tf`), 15-min lives in
  `replan`, 5-min in `planner._intraday` — three different pivot functions
  (`levels.swings`, `structure.pivots`, `replan.structure_walk`) with different
  rules, never combined into one MTF verdict.
- **Order flow** (`orderflow.py`) reads positions correctly but only from the
  scraped NSE chain every 3 min; no intraday futures-OI series is stored, so
  OI-based strategies cannot be backtested.
- **Opening analysis**: gap words + opening-range gate; no classification of
  the opening behaviour and no statistics on it.
- **Strategy lab** (`lab.py`, `tools/strategy_lab.py`): forward paper results
  only; no historical backtest per strategy, no regime/time-of-day breakdown,
  no out-of-sample split, no baseline.

### 2.3 Synthetic or estimated data

- **Index VWAP / value area use ETF proxy volume** (NIFTYBEES/BANKBEES) because
  Yahoo reports 0 volume for NSE indices. Labelled in places (`weight_source`)
  but shown as "VWAP" on charts.
- **Option premiums at trigger/stop/target are Black-Scholes estimates**
  (`options.trade_premiums`) using chain IV or VIX — used to size real-looking
  rupee risk.
- **Backtest rupees** (`tools/replan_backtest.py`): `pts × 0.5 × lot − ₹70`.
  Documented as approximate, but the strategy lab and memory notes quote them
  as results.
- **GIFT-implied open** is an estimate (GIFT last vs NSE same-expiry future).
- Demo JSON (`web/src/demo/*`) served when `DEMO_MODE=1` — flagged, fine.

### 2.4 Delayed or unreliable data

- **Yahoo Finance is the primary price feed** for every calculation (bars, 4H,
  replan, paper management). NSE index data on Yahoo is not an authorised
  real-time feed; 5-min bars have been seen frozen for the last ~15 min of a
  session (30 Nov: last 5-min 25,972 vs official close 26,151) and `next dev`
  hammering it returns HTTP 429.
- **NSE website JSON is scraped** (`nse_data.py`: cookie dance + browser
  headers). It is near-real-time but unauthorised, rate-limited and breaks
  without notice. It is the only source of option chain, futures OI, VIX,
  FII/DII and the holiday list.
- **No data-quality layer**: nothing checks staleness, gaps, duplicates,
  out-of-order bars or OHLC consistency; nothing labels output LIVE vs DELAYED
  except the website's own "Raw/Engine" tags.
- **GitHub Actions timing**: the repo documents cron starting "2.5–7 hours
  late"; a timer-hop chain (`chain.py`, `timer.yml`, `watchdog.yml`) works
  around it. Live processing on a shared runner is not reliable infrastructure.

### 2.5 Incorrect or misleading levels

- `planner._side`: R:R-driven trigger skipping (section 0, point 1). **Root
  cause of "levels too far".**
- `planner.build_scenarios`: fixed ATR stop buffer; `reach = 0.8 × ATR` lets a
  trigger sit ~200+ pts from the open; `cluster()` merges points by a
  0.1%-of-price tolerance and returns the *mean* price — a zone collapsed to a
  line that may sit where no candle reacted.
- `planner.reference_levels`: a soup of 14+ named points (PDH/L/C, VWAP, VA,
  floor pivots R1/R2/S1/S2, 20/50 EMA, daily swings, trendline projections,
  OI walls) with equal standing. No reaction history, no strength, no
  invalidation; EMA values and R2/S2 are treated as levels.
- `chart_image.fib_levels`: untested Fibonacci of an arbitrary leg.
- `structure.sr_levels`: clusters pivots but counts every pivot as a touch —
  several pivots from the *same* move count as independent confirmations.
- The website recomputes levels in the browser (`lib/profile.ts` POC/VA/HVN,
  `lib/verdict.ts` verdict) from Yahoo candles — the site's numbers can differ
  from the engine's.

### 2.6 Duplicated calculations

| Concept | Implementations |
|---|---|
| Swing pivots | `levels.swings`, `structure.pivots`, `replan.structure_walk`, `indicators.swing_levels` |
| Market structure label | `levels.structure`, `indicators.market_structure`, `structure.trend_read` |
| S/R levels | `planner.reference_levels/intraday_levels`, `structure.sr_levels`, `paper.obstacles`, `chart_image.structure_lines`, `web/lib/profile.ts` |
| Trendlines | `levels.trendlines` (daily), `structure.trendlines` (4H) |
| Value area | `levels.value_area` (Python), `lib/profile.ts` (TypeScript) |
| Trade decision | `planner.decide`, `planner.midday_plan`, `replan.run`, `paper.find_signals`, `web/lib/verdict.ts` |
| Cost schedule | `paper.charges`, `planner.account().costs_per_lot` (flat ₹100), backtest `COST = 70` |

### 2.7 Not validated against history

- `planner` scenarios beyond the opening-range gate (validated only as a whole,
  59 sessions, one instrument pair).
- S/R strength of any level source — no measurement of whether price reacts at
  the drawn levels more than at random prices.
- Supply/demand zones, trendlines, Fibonacci, OI walls as targets.
- The 9 textbook strategies in `strategies.py` (forward paper only, a few weeks).
- `score_bias` confluence weights (+1 / +0.5 …) — hand-set.

### 2.8 Reusable

`levels.py` primitives (VWAP, value area, OR, sessions, pivots/CPR, resample),
`structure.py` (4H candles, pivots, BOS/CHoCH, trendlines, SD zones),
`replan.structure_walk` ideas, `options.bs` (as a cross-check), `paper.Desk`
journal + `charges`, `orderflow.classify/futures_flow/chain_flow`,
`nse_data` (as a *fallback, research-only* source), `event_impact` /
`calendar_events`, `telegram.py` sender, the whole web store/ingest stack and
the GoCharting integration.

### 2.9 Needs redesign

- Level generation → evidence-based **zones** with reactions, strength,
  provenance, invalidation and a stored ledger (no retroactive moves).
- Trade construction → **strategies** with hypotheses, regime eligibility,
  structure stops, zone targets; the entry is never moved to satisfy R:R.
- One **decision hierarchy** (data → structure → regime → eligibility → setup
  → confirmation → contract → risk → decision) shared by Telegram and web.
- **Data layer**: provider abstraction, LIVE/DELAYED/HISTORICAL/CACHED/
  UNAVAILABLE status, quality monitor; trades disabled unless LIVE.
- **Risk** as an independent gate with premium-based position risk and no
  "1-lot minimum" exception.
- **Execution**: a local always-on service instead of Actions legs.
- **Backtesting**: bar replay, no look-ahead, costs, walk-forward, baseline.

### 2.10 Remove / retire

- BANK NIFTY from active analysis, reports and the paper desk (scope is
  NIFTY + SENSEX).
- `chart_image` Fibonacci and the planner's UP/DOWN boxes on the morning chart
  (replaced by the engine's zone map).
- Browser-side level/decision maths (`lib/profile.ts`, `lib/verdict.ts`) once the
  engine publishes the same fields.
- `desk.yml` auto-dispatch from the 8:45 report (live processing moves to the
  laptop); `timer.yml`/`watchdog.yml` once reports move to the local engine.
- `backtest.py` / `signals.py` (old signals table) — superseded.

---

## 3. Data-source limitations (researched 10 Dec 2026)

| Source | Real-time? | Chain / Greeks | Futures OI | History | Cost | Verdict |
|---|---|---|---|---|---|---|
| Yahoo Finance | No (indices delayed, bars can freeze) | No | No | 5m ≈ 60 days, 1h ≈ 2 y | free | HISTORICAL / DELAYED only — never a trade feed |
| NSE website JSON | near-RT, **scraped** | chain, no Greeks | yes | no | free | DELAYED, research-only fallback |
| **Groww Trade API** (`growwapi`) | WebSocket (`GrowwFeed`, 1,000 subs) | `get_option_chain` with Greeks + IV | yes (quote `open_interest`) | candles 1m…1M **since 2020 incl. F&O with OI** | ₹499/mo + GST | **Recommended** — Rahul already trades on Groww |
| Zerodha Kite Connect | WebSocket (`KiteTicker`, full mode with depth/OI) | no Greeks (compute) | yes | minute candles, `oi=1` | ₹500/mo (Connect plan) | Good alternative; needs a Zerodha account |
| DhanHQ | WebSocket, 20-level depth | chain with Greeks | yes | yes | ₹499/mo (Data API) | Good alternative; needs a Dhan account |
| Upstox | WebSocket V3 (`option_greeks` mode) | chain with Greeks | yes | yes | plan-dependent | Alternative |
| GoCharting SDK | — | — | — | — | free library | **Chart only**; the host supplies all data |

Facts that shape the design:

- Without a broker data subscription the engine has **no LIVE source**. It then
  runs in research mode: structure, zones and setups are computed and shown, but
  every decision is capped at `WAIT — data delayed` and no BUY is ever sent.
- Groww historical candles back to 2020 *with option OI* make an honest
  options-level backtest possible; Yahoo cannot (≈60 days of 5-min, no options).
- Groww's API-key token needs a daily approval; the TOTP flow does not expire —
  use TOTP for an unattended laptop service.
- India VIX symbol on Groww is not documented; the adapter resolves it from the
  instruments CSV at start-up and reports it UNAVAILABLE if absent.

---

## 4. Replacement architecture

```
providers (Groww | Kite | Yahoo | NSE-public)     engine/market_data/providers/*
      │  every bar/quote carries source, status, exchange_ts, received_ts
      ▼
normalise + candles (IST, session-anchored 1m…4H, 1D)   engine/market_data/candles.py
      ▼
data-quality monitor (stale, gaps, dupes, order, jumps, OHLC, strikes, holidays)
      ▼                                                 engine/market_data/quality.py
structure (pivots: confirmed vs developing, HH/HL/LH/LL, BOS/CHoCH per TF)
zones (evidence → clustered zones, independent reactions, strength, invalidation)
regime + opening classification                          engine/structure, regime, opening
      ▼
strategies (14, each: hypothesis, regimes, trigger, structure stop, zone targets)
      ▼
decision hierarchy ─► options contract (Black-76 IV/Greeks, liquidity, spread)
                  ─► risk gate (premium risk, costs, daily loss, streaks)  ─► Signal
      ▼
service (local, one command): SQLite store, scheduler, reconnect, sleep detection,
         publisher (POST kind "engine" to local and/or hosted /api/ingest),
         Telegram alerts from the SAME Signal objects (dedupe + delivery log)
      ▼
web: Overview · Charts (GoCharting, light) · Structure · Options · Strategy Lab ·
     Signals · Order Flow · Events · Journal · Settings — reads the engine state,
     SSE stream for updates, freshness bar on every page
```

Migration plan: the new `engine/` package runs alongside the legacy modules.
Legacy reports keep working until the local engine has run live sessions; then
the Actions report chain is switched off with one repository variable. BANK
NIFTY is removed from active analysis immediately.

Implementation status per phase is tracked in `docs/ENGINE_STATUS.md`.
