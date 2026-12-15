# Setup guide: Groww data feed + terminal engine (data only, no orders)

*Written 14 Dec 2026. The engine only reads market data from Groww; it never places orders (paper trades are
simulated in Neon). The static IP / EC2 part is only needed once real order placement is added: see the last
section.*

## Where things stand (checked 14 Dec, 00:55 IST)

| Check | Result |
|---|---|
| `growwapi` 1.5.0 + `pyotp` in `.venv` | ✓ installed |
| `./trdbot doctor` | ✓ config, Groww keys present, control token · ! no `DATABASE_URL`, no Telegram, no hosted site |
| `./trdbot provider-health` | ✗ Groww refused the login: **403 "Your API token does not have the required permissions"** at the access-token step |
| Step 2 (database) | ✓ done 14 Dec 00:55: `DATABASE_URL` copied to `.env`, migration 0003 applied to Neon (4 new schemas, 35 tables; the 6 old tables untouched) |
| Step 4 (settings) | ✓ done: capital and risk % set in `config/engine.local.toml` (git-ignored) |
| Engine bugs 1–4 below | ✓ fixed 14 Dec, 8 regression tests added (150 tests pass) |
| **Update 14 Dec 02:00** | |
| Groww login (approval key, approved for today) | ✓ works: profile, margin, holdings return 200 |
| Groww **market data** | ✗ every live-data / historical call returns **403 "Access forbidden"**: the account has no Trading API data plan. Subscribe on Groww (₹499/month + GST); nothing else to change |
| Telegram | ✓ bot token + private chat ID in `.env`, test message delivered |
| Engine | ✓ running (`./trdbot up`), research mode on Neon until Groww data works; it then switches by itself |
| Issues 5–7 + the others found | ✓ fixed, 8 more tests (158 pass), website build passes; 10 Dec replay: 16 Telegram messages instead of 40 |
| **Update 14 Dec 09:00** | |
| Groww TOTP key (`GROWW_API_KEY` + `GROWW_TOTP_SECRET`) | ✓ `doctor`: login works, **market data works**; `provider-health`: NIFTY + SENSEX quotes LIVE, 5-min candles, option chains LIVE |
| Engine | ✓ restarted 09:01 to load the new keys: **live mode, provider groww**; `caffeinate` keeps the Mac awake while it runs |
| Old GitHub Actions (Live Desk, Market Intelligence Bot, Telegram Command Listener, Report Timer, Report Chain Watchdog) | ✓ disabled; today's running desk + timer runs cancelled. Undo: `gh workflow enable "<name>"` |
| **Market-hours check 14 Dec 09:15–09:58** | |
| 5-min candles (Groww) | ✓ NIFTY identical to Yahoo bar for bar; SENSEX identical except Yahoo's opening tick / unfinished bar |
| Data status | HISTORICAL until 09:30 by design (first closed 15-min candle), then LIVE; the wait is now worded as such |
| Option chain | ✗→✓ Groww leaves `bid_price`/`offer_price` null for F&O: bid/ask now read from `depth`. Before the fix no setup could pass CONTRACT LIQUIDITY or get a paper fill |
| Lot sizes | ✓ NIFTY 65, SENSEX 20 (Groww master). SENSEX becomes 25 from the 7 Jan 2027 expiry: the lot now comes from the contract, not config |
| IV | ✓ call/put IV agree (17.6/17.5), match Groww's own IV; IV-alert baseline and stored IV history skip the pre-open |
| Paper path (live dry run, isolated) | ✓ NIFTY 25,900 CE 1×65 @ ask+slippage, spread 0.2 %, risk ₹1,873 ≤ ₹2,600; SENSEX 1×20; stop exits at the bid, charges included |
| Futures OI | ✓ OI strategies now see the series; it is reloaded from Neon after a restart |
| Neon writes | ✓ candles, chain snapshots, futures OI, signals, zones, notifications, heartbeats; paper tables empty until a setup confirms |
| Restart | ✗→✓ a quick stop → start hit the supervisor's 3 s spacing and left the engine stopped for ~2 min; `trdbot start` now retries |

The 403 means one of two things: the key in `.env` is the **API key + secret** kind, which must be approved on
Groww every day (it was not approved at 00:55), or the Trading API subscription is not active. Step 1 fixes the
first and tells you if it is the second.

---

## Step 1: Groww API key (TOTP: no daily approval)

1. Make sure the **Trading API** plan (₹499/month + GST) shows as active on your Groww account, with F&O enabled.
2. Open the API keys page: <https://groww.in/trade-api/api-keys> (Groww → Trade API → API keys).
3. Choose **Generate TOTP token** (not "API key & secret"). You get two things; copy both straight away:
   * the **TOTP token**: a long string → goes in `GROWW_API_KEY`
   * the **TOTP secret** (shown with a QR code) → goes in `GROWW_TOTP_SECRET`
4. Skip **Add static IP**. Groww checks the IP only for orders.
5. Save them (values are typed hidden and never printed):

   ```
   ./trdbot secrets set GROWW_API_KEY       # paste the TOTP token
   ./trdbot secrets set GROWW_TOTP_SECRET   # paste the TOTP secret
   ./trdbot secrets unset GROWW_API_SECRET  # old approval-key secret, no longer used
   ./trdbot secrets list
   ```

   The TOTP token and the old approval key are different keys: replace `GROWW_API_KEY`, don't keep the old one.
6. Test. Login, quote, candles and chain all work outside market hours too:

   ```
   ./trdbot provider-health
   ```

   **Pass:** `"ok": true`; for NIFTY and SENSEX: `quote.ok`, `candles_5m.ok` with `bars` > 0, `chain.ok` with
   `legs` > 0 (and `two_sided` > 0 during market hours).

   | If you see | It means |
   |---|---|
   | 403 "required permissions" | subscription not active, or the key was revoked: check the Groww page |
   | 401 / "invalid TOTP" | wrong token/secret pair, or the Mac clock is off: System Settings → General → Date & Time → set automatically |
   | `growwapi is not installed` | `.venv/bin/pip install growwapi pyotp` |

*If you would rather keep the old approval key:* approve it on the API keys page every morning after 06:00
(Groww resets every token at 06:00 IST) and before 9:00.

What the engine does around the reset: after 06:00 it logs in again by itself. A TOTP key just works. With the
approval key it keeps trying every 5 min until you approve; meanwhile it runs on research data. If Groww is still
not connected at 08:30 you get **one** Telegram ("GROWW NOT CONNECTED" + the reason), and a "GROWW CONNECTED" reply
when it switches over. No restart is needed. The same applies to an account without the data plan.

## Step 2: Database (Neon)

The engine stores candles, zones, signals, option snapshots and the paper book in Neon. Its URL is in
`web/.env.local` but the engine reads only the repo `.env`, so copy it across (nothing is printed):

```
grep -E '^DATABASE_URL(_UNPOOLED)?=' web/.env.local >> .env && chmod 600 .env
./trdbot db status        # shows 0003_engine.sql as pending
./trdbot db migrate       # applies it
./trdbot db status        # expect: nothing pending
```

This is the **production** database (the same one the Vercel site uses). Migration 0003 only adds the new
`market`, `analytics`, `trading`, `ops` schemas; it does not change any existing table. Without it the engine
still analyses, but refuses every paper entry.

## Step 3: Telegram (test chat first)

The GitHub Actions bot still posts the old reports to your main chat. While testing, send the engine's messages
to **your own private chat only**, so nothing is duplicated where others see it.

```
./trdbot secrets set TELEGRAM_BOT_TOKEN
./trdbot secrets set TELEGRAM_CHAT_ID       # your private chat id; leave TELEGRAM_SHARE_CHAT_IDS unset
./trdbot telegram status
./trdbot telegram test                      # "TRDBOT TEST" should arrive
```

Chat id unknown: message the bot, then `./trdbot telegram chats`. The GitHub listener may consume the update
first; if so, try again. Leave `telegram.commands` off while the GitHub "Telegram Command Listener" workflow is on.

## Step 4: Settings

```
./trdbot config show                         # every setting and where it comes from
./trdbot config set risk.capital 100000
./trdbot config set risk.risk_pct 1.0
```

Per-trade budget = capital × risk %. In the 11 Dec replay one NIFTY / SENSEX lot needed ₹2,200–2,600 of
risk; below that every setup is refused as CAPITAL INSUFFICIENT. This is paper only: it decides what the engine
opens in the simulated book, nothing else.

## Step 5: Start it

```
./trdbot doctor             # all ✓ except "no hosted website" (fine for now)
./trdbot up                 # supervisor + engine in the background
./trdbot status --watch     # Ctrl-C to leave
./trdbot logs -f            # follow the log
cd web && npm run build && npm start   # http://localhost:3000  (Today · Chart · Trades · Options & flow · Reports & news · Engine control)
```

Use `npm start` (production server), not `npm run dev`. On Next 16.4.6 the dev server sends a "restart" for its
entry chunk each time /terminal compiles, so every open tab reloads every few seconds (14 Dec). The engine posts
to the local site with `WEB_INGEST_TOKEN` (`.env`), which must equal `INGEST_TOKEN` in `web/.env.local`, or every
post is a 401. Both are set.

Keep the Mac awake during market hours: run `caffeinate -dimsu` in a spare terminal tab (Ctrl-C ends it). If
it sleeps, the site goes STALE → OFFLINE and the engine re-syncs on wake. Stop everything with `./trdbot down`.

## Step 6: Market-day checklist

**By 8:30** (the pre-market report goes at 8:45)

- [ ] `./trdbot doctor`: Groww, database, Telegram all ✓
- [ ] `./trdbot provider-health`: `"ok": true`
- [ ] `./trdbot up`

**9:15 – 9:30**

- [ ] `./trdbot status`: running, provider groww, data **LIVE** (not HISTORICAL / research mode)
- [ ] `./trdbot logs --events`: no repeating "feed lost", no Groww errors
- [ ] localhost:3000: header pill **RUNNING · live data**; last tick under 30 s old; option chain
      under ~90 s old; a new candle on every 5-min close
- [ ] NIFTY / SENSEX price on Today matches the Groww app within a point or two
- [ ] /control → *Check data provider* is green
- [ ] Terminal → Signals / Options Analytics / Paper pages fill in (rows are reaching Neon)

**Through the day:** briefing 9:20, midday 11:45, EOD 15:40 arrive in the test chat.

## Engine problems found on 13 Dec

Fixed on 14 Dec (tests in `tests/qengine/test_live_fixes.py`). A replay of 10 Dec as a simulated live Groww feed into a
throwaway Postgres confirmed it: data LIVE from 09:30 with nothing blocked as stale, 234 zone events written with no
database error, carry recovered at 1.20–1.27 % (true 1.2 %), and one paper trade (entry 11:00, a real stop at
11:23 when price traded through it).

1. ✓ 1h / 4h bars were marked "stale" every morning, blocking entries until ~13:15. The check now counts in
   session time (`engine/market_data/quality.py`).
2. ✓ Stops were checked against the confirmation bar that closed *before* the entry. A bar's range now counts
   only if it closed after the position opened; until then only the live price does (`engine/paper.py`).
3. ✓ The weekly chain's IV used the monthly future as its forward. The carry rate is now measured over the
   future's own expiry and applied to every option expiry (`engine/options/pricing.py`, `engine/service/runner.py`).
4. ✓ A zone event could be written before its zone row, so Postgres rejected it and the cycle aborted. Zones are
   now recorded first, and the in-memory test store enforces the same rule (`engine/service/runner.py`).

Fixed on 14 Dec, second round (tests in `tests/qengine/test_feed_and_alerts.py`):

5. ✓ Website times are now IST everywhere (signals history, paper fills, zone ledger, structure events, backtest
   jobs): new `dateTimeIst` in `web/src/components/term/kit.tsx`.
6. ✓ Telegram noise: a zone WATCH alert goes out once per price *area* per day (zone ids change every bar, so
   "once per zone id" sent ~30), at most `telegram.thresholds.zone_max_per_instrument` (3) per index per day, and
   never on the pre-09:30 HISTORICAL frames. "DATA QUALITY" messages only when a LIVE feed degrades (at most one
   per 30 min per index) and when it recovers, no longer for the normal 09:30 HISTORICAL → LIVE switch.
   Replay of 10 Dec: 16 messages instead of 40.
7. ✓ After a loss the refusal says "DAILY LOSS ALLOWANCE: one lot risks ₹X, more than the ₹Y left of today's
   ₹3,000 loss limit"; the per-trade message now shows the rupee budget too.
8. ✓ Groww login/permission errors crashed the engine at start (SDK exceptions were not caught); an account that
   logs in but has no data plan left the engine with no data at all. Now: clear messages, research-data fallback,
   automatic switch to Groww once it works, re-login after the 06:00 reset (`engine/market_data/providers/groww.py`,
   `EngineService.live_check`). `trdbot doctor` and `provider-health` now make a real Groww data call.
9. ✓ Option-chain refresh ran every 180 s instead of the configured 90 s (cache older than the period), and IV
   used the live spot instead of the chain's own: call and put IV drifted apart (10.5 vs 12.0 in the replay). Both fixed.
10. ✓ Entry alerts could print "NoneR avg" for a backtest without an average; nested `<button>` hydration
    warning on /terminal (the glossary tooltip); the local-website publish warning no longer repeats every minute.

The old GitHub Actions workflows were disabled on 14 Dec 09:00 (your OK), so the engine is the only thing posting
to Telegram. The old listener answered Telegram commands; the engine can do the same with
`./trdbot config set telegram.commands true` (off by default).

---

## Later: placing real orders (EC2 static IP)

Only needed when order placement is built. Groww accepts orders only from a registered static IP.

1. AWS account → region **Asia Pacific (Mumbai) ap-south-1**.
2. EC2 → *Launch instance*: Ubuntu 24.04 LTS, **t3.micro** (Free plan eligible), new key pair → save as
   `~/.ssh/groww-ec2.pem`, then `chmod 400 ~/.ssh/groww-ec2.pem`. Security group: SSH (22) from **My IP** only,
   nothing else inbound. Leave IPv6 off.
3. EC2 → *Elastic IPs* → *Allocate* → *Associate* with the instance. This address is your static IP.
4. Groww API keys page → **Add static IP** → primary = the Elastic IP. Changes are limited (about once per 7 days).
5. Tunnel from the Mac and check the exit address:

   ```
   ssh -i ~/.ssh/groww-ec2.pem -N -D 1080 ubuntu@<elastic-ip>
   curl --socks5-hostname 127.0.0.1:1080 https://checkip.amazonaws.com   # must print the Elastic IP
   ```

6. Billing → *Budgets* → a $1 alert. A public IPv4 costs about $0.005/hour (~$3.60/month) and may come out of
   the credits. The Free plan lasts at most 6 months; after that, upgrading keeps the IP, while moving to a new
   server means a new IP to register with Groww.
7. Engine side (not built yet): send only the order calls through the tunnel. The SDK uses `requests`, so a
   SOCKS proxy (`pip install "requests[socks]"`, `socks5h://127.0.0.1:1080`) scoped to the order client is
   enough. The live feed and data calls can stay direct.
