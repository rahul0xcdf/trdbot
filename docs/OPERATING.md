# Running the engine — operating guide

Everything is driven by one command, `./trdbot`, from the project folder (it uses `.venv` automatically).
Add the folder to your PATH to type just `trdbot`.

```
./trdbot setup       # once: data provider keys, database, website, Telegram, money rules
./trdbot db migrate  # once (and after updates): Neon schema (same files as the website's npm run db:migrate)
./trdbot doctor      # check config, keys, provider login, database, website, Telegram
./trdbot up          # ONE command: supervisor + engine in the background
cd web && npm run build && npm start   # local website → http://localhost:3000 (not `npm run dev`: reload loop)
./trdbot ticks                         # watch the live NIFTY / SENSEX ticks the engine receives (--direct: Groww itself)
./trdbot status      # is it running, what is it doing   (--watch to refresh, --json for scripts)
./trdbot logs -f     # follow the log                     (--events for engine events only)
./trdbot down        # stop the engine and the supervisor (the website shows STOPPED)
```

From the website's Engine Control page you can start / stop / restart the engine, pause entries, run an analysis
or a report now, check the data provider, test Telegram, run a backtest, change settings and download the paper
history. That page works only on the local website: the browser talks to the local Next.js server, which forwards
allowlisted operations to the supervisor on 127.0.0.1 with a token the browser never sees.

## What runs where

```
laptop                                                     internet
┌──────────────────────────────────────────────┐
│ trdbot (CLI) ── 127.0.0.1:8765 control API ──┐│
│                                               ││
│ engine service (python -m engine.cli start)  ◄┘│
│   Groww/Kite feed → candles → structure → zones│   HTTPS POST /api/ingest
│   → strategies → decision → paper book         │ ─────────────────────────► website (Vercel)
│   heartbeat every 30 s, full state per 5-min   │   engine_heartbeat / engine   /engine page + header pill
│   Telegram alerts (+ optional /commands)       │ ─────────────────────────► Telegram Bot API
│   SQLite: data/engine/engine.db                │
└──────────────────────────────────────────────┘
```

* Nothing connects **into** the laptop. The control API listens on 127.0.0.1 only; POSTs need
  `ENGINE_CONTROL_TOKEN` (created by `setup` / `start`, kept in `.env`).
* Local mode: run the website on the laptop too (`cd web && npm run build && npm start`) — the engine also posts to
  `http://127.0.0.1:3000/api/ingest` (`[publish] local`) with `WEB_INGEST_TOKEN`, which must equal the site's `INGEST_TOKEN`. Use a blank `DATABASE_URL` locally:
  `web/.env.local` points at the production database.

## Files

| Path | What | Committed? |
|---|---|---|
| `config/engine.toml` | defaults | yes |
| `config/engine.local.toml` | your overrides (`trdbot config set …`, `setup`) | no |
| `.env` | secrets, chmod 600 (`trdbot secrets …`) | no |
| `data/engine/engine.db` | candles, zones ledger, signals, alerts, state | no |
| `data/engine/logs/` | `service.log` (stdout) and `engine-YYYYMMDD.jsonl` (structured) | no |
| `data/engine/heartbeat.json`, `state.json`, `engine.pid` | latest heartbeat / state / process id | no |

## Secrets (`trdbot secrets list | set NAME | unset NAME`)

| Name | For |
|---|---|
| `GROWW_API_KEY` + `GROWW_TOTP_SECRET` | Groww live data (TOTP: no daily approval). Or `GROWW_API_SECRET` (approve daily) / `GROWW_ACCESS_TOKEN` |
| `KITE_API_KEY` + `KITE_ACCESS_TOKEN` | Zerodha alternative (token renewed every morning) |
| `WEB_INGEST_URL` + `WEB_INGEST_TOKEN` | hosted website: `https://<site>/api/ingest` and the site's `INGEST_TOKEN` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (owner first, comma-separated), `TELEGRAM_SHARE_CHAT_IDS` | alerts |
| `ENGINE_CONTROL_TOKEN` | CLI → engine control API |
| `GEMINI_API_KEY` | optional plain-language explanations (never used for numbers) |

Install the provider SDK into the venv: `.venv/bin/pip install growwapi pyotp` (or `kiteconnect`).

## Day-to-day

| Want to… | Command |
|---|---|
| See what it is doing | `trdbot status --watch` or the website's **Engine** page |
| Stop new paper entries and setup alerts, keep analysing | `trdbot pause` / `trdbot resume` (or `/pause` `/resume` in Telegram, owner only) |
| Change a setting | `trdbot config set risk.risk_pct 1.0` — validated first; a running engine reloads it |
| See every setting and where it comes from | `trdbot config show` (local overrides are marked) |
| Push the current state to the website now | `trdbot publish` |
| Check the website receives it | `trdbot web test` (sends the current heartbeat and reads `/api/engine/status` back) |
| Check Telegram | `trdbot telegram status`, `trdbot telegram test`, `trdbot telegram chats` (find chat ids) |
| Research | `trdbot backtest`, `trdbot replay 2026-12-10 --telegram`, `trdbot levels-study`, `trdbot opening-study`, `trdbot backfill --provider groww` |

## What the website shows (Engine page + header pill)

Status comes **only** from the age of the engine's last heartbeat (`web/src/lib/engine-types.ts`):

| Status | Meaning |
|---|---|
| RUNNING | heartbeat within 3 intervals (90 s). Sub-label: live data / research mode / paused |
| STARTING | engine is syncing history before its first analysis |
| STALE | no heartbeat for 90 s – 15 min: laptop asleep or offline; treat engine data as stale |
| OFFLINE | no heartbeat for over 15 min |
| STOPPED | stopped cleanly with `trdbot stop` |
| ERROR | the engine reported a start-up error |
| NOT CONNECTED | no heartbeat has ever reached this site |

The page also shows, per instrument, when the last tick, candle, structure calculation, option chain and
evaluation happened (dots judged only while the market is open), the website/Telegram/control-API
connections, problems reported by the engine, recent events and the running settings. Updates arrive over
Server-Sent Events (`/api/engine/stream`), falling back to polling.

APIs: `GET /api/engine/status` (liveness), `GET /api/engine[?instrument=NIFTY&candles=0]` (full state),
`GET /api/engine/stream` (SSE), `POST /api/ingest` (engine documents; bearer token).

## Telegram commands (optional)

Set `trdbot config set telegram.commands true`. The engine then answers `/status`, `/levels NIFTY`,
`/signals`, `/pause`, `/resume` (owner only), `/help` — only in the configured chats. **Turn off the GitHub
"Telegram Command Listener" workflow first**: two programs reading one bot's updates steal each other's
messages.

## Persistence (Neon)

All engine records live in Neon (`market`, `analytics`, `trading`, `ops` schemas — migration 0003): candles,
zones (immutable) + zone events, signals + evidence, regimes, option snapshots / metrics / daily IV, paper orders,
executions, positions, forward tests, day state, notifications, reports, news, settings saved from the website,
audit log. `data/engine/cache.db` is only a candle cache for research commands (safe to delete).
Without `DATABASE_URL` the engine still analyses and publishes, but refuses paper entries (nothing would be stored).

## Recovery behaviour

* Database down: analysis continues; events / signals / candles queue in memory and replay in order when it
  returns; NEW paper entries are refused; an exit is applied immediately and its write retried every cycle (the
  status page shows "pending writes").
* Live feed silent for 30 s: new entries blocked (data UNAVAILABLE), the stream is restarted with exponential
  backoff (5 s → 5 min), Telegram "feed lost / recovered" once each; history is re-synced on recovery.
* Restart: open paper positions, today's counters and open forward tests are reloaded from Neon and managed again.

* Laptop sleeps / Wi-Fi drops: the website turns STALE then OFFLINE on its own. On wake the engine detects
  the clock jump, re-syncs history before trusting anything, and resumes; the newest state is re-sent (no
  backlog of stale documents).
* Crash: `trdbot status` shows STOPPED (or "process up, not responding"); `trdbot logs` shows why;
  `trdbot start` again. State (paper book, alerts sent, signals) is in `data/engine/engine.db`.
* Website unreachable: analysis continues; publishing retries in the background; `trdbot status` shows the
  last error per target.
