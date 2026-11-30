"""
Order flow for NIFTY / BANK NIFTY: who is positioning, and why price moves.

NSE publishes no true tape (bid/ask volume per print) for free, so index
"order flow" means reading POSITIONS — what professional F&O desks watch:

  1. Futures price × open interest → long buildup, short buildup, short
     covering, long unwinding (all expiries added up so rollover doesn't
     fake a signal).
  2. Option chain ΔOI by strike → where option WRITERS (the deep-pocketed
     side) are building: fresh call writing = a ceiling, fresh put writing =
     a floor; unwinding = that side giving up.
  3. PCR, max pain, OI walls, IV and the ATM straddle (the move the options
     market is pricing in by expiry).
  4. Participant-wise OI (end of day): how FIIs, Pros and Clients hold index
     futures and options.
  5. FII / DII cash flows.

`explain()` turns the evidence into ranked plain-English reasons, each
tagged bullish / bearish / neutral, plus a −1..+1 flow score.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime, timedelta

import requests

from modules import nse_data

UA = nse_data._HEADERS["User-Agent"]
TIMEOUT = 15
FUT_WATCH = {"NIFTY": "nse50_fut", "BANKNIFTY": "nifty_bank_fut"}
NEAR_STRIKES = {"NIFTY": 8, "BANKNIFTY": 8}

_bhav_cache: dict[date, dict | None] = {}
_part_cache: dict[date, dict | None] = {}


def _r(x, nd=2):
    try:
        return None if x is None else round(float(x), nd)
    except (TypeError, ValueError):
        return None


def _pct(a, b):
    return _r((a - b) / b * 100, 2) if a is not None and b else None


# ── Raw sources ───────────────────────────────────────────────────────────────

def futures_live(key: str) -> list[dict] | None:
    """Index futures right now (NSE derivatives watch): one row per expiry, OI in contracts."""
    data = nse_data._fetch_json(f"/api/liveEquity-derivatives?index={FUT_WATCH[key]}",
                                referer="https://www.nseindia.com/market-data/equity-derivatives-watch")
    rows = []
    for r in (data or {}).get("data", []):
        if r.get("instrumentType") != "FUTIDX" or r.get("underlying") != key:
            continue
        exp = nse_data._parse_date(r.get("expiryDate"))
        rows.append({"expiry": exp, "last": nse_data._num(r.get("lastPrice")),
                     "change": nse_data._num(r.get("change")), "pchange": nse_data._num(r.get("pChange")),
                     "prev_close": _r((nse_data._num(r.get("lastPrice")) or 0) - (nse_data._num(r.get("change")) or 0)),
                     "oi": nse_data._num(r.get("openInterest")), "volume": nse_data._num(r.get("volume")),
                     "spot": nse_data._num(r.get("underlyingValue"))})
    rows.sort(key=lambda x: x["expiry"] or date.max)
    if rows:
        print(f"[OK] futures_live({key}): {len(rows)} expiries, near {rows[0]['last']} OI {rows[0]['oi']}")
    else:
        print(f"[WARN] futures_live({key}): no rows")
    return rows or None


def fo_bhav(day: date) -> dict | None:
    """
    End-of-day F&O bhavcopy (UDiFF) for `day`: index futures only,
    {"NIFTY": [{expiry, close, prev_close, oi, chg_oi, lot}], ...} with OI in
    CONTRACTS (the file reports shares). None if NSE hasn't published it.
    """
    if day in _bhav_cache:
        return _bhav_cache[day]
    url = (f"https://nsearchives.nseindia.com/content/fo/"
           f"BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
    out = None
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.status_code == 200:
            z = zipfile.ZipFile(io.BytesIO(r.content))
            text = z.read(z.namelist()[0]).decode("utf-8", "replace")
            out = {}
            for row in csv.DictReader(io.StringIO(text)):
                if row.get("FinInstrmTp") != "IDF" or row.get("TckrSymb") not in ("NIFTY", "BANKNIFTY"):
                    continue
                lot = nse_data._num(row.get("NewBrdLotQty")) or 1
                out.setdefault(row["TckrSymb"], []).append({
                    "expiry": datetime.strptime(row["XpryDt"], "%Y-%m-%d").date(),
                    "close": nse_data._num(row.get("ClsPric")), "prev_close": nse_data._num(row.get("PrvsClsgPric")),
                    "oi": (nse_data._num(row.get("OpnIntrst")) or 0) / lot,
                    "chg_oi": (nse_data._num(row.get("ChngInOpnIntrst")) or 0) / lot,
                    "spot": nse_data._num(row.get("UndrlygPric")), "lot": lot})
            for v in out.values():
                v.sort(key=lambda x: x["expiry"])
            print(f"[OK] fo_bhav({day}): {sum(len(v) for v in out.values())} index futures")
    except Exception as e:
        print(f"[WARN] fo_bhav({day}): {e}")
    _bhav_cache[day] = out
    return out


def latest_bhav(before_or_on: date, max_back: int = 6) -> tuple[date | None, dict | None]:
    """Most recent bhavcopy on or before the given day."""
    for i in range(max_back):
        d = before_or_on - timedelta(days=i)
        if d.weekday() >= 5:
            continue
        b = fo_bhav(d)
        if b:
            return d, b
    return None, None


def participants(day: date) -> dict | None:
    """
    Participant-wise open interest (contracts) for one session:
    {"FII": {fut_long, fut_short, call_long, call_short, put_long, put_short}, "Pro": …, "Client": …, "DII": …}
    """
    if day in _part_cache:
        return _part_cache[day]
    out = None
    try:
        r = requests.get(f"https://archives.nseindia.com/content/nsccl/fao_participant_oi_{day:%d%m%Y}.csv",
                         headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.status_code == 200 and "Client Type" in r.text:
            lines = r.text.splitlines()
            start = next(i for i, l in enumerate(lines) if l.startswith("Client Type"))
            reader = csv.reader(lines[start:])
            header = [h.strip() for h in next(reader)]
            out = {}
            for row in reader:
                if not row or not row[0].strip() or row[0].strip().upper() == "TOTAL":
                    continue
                d = {h: nse_data._num(v) or 0 for h, v in zip(header[1:], row[1:])}
                out[row[0].strip()] = {
                    "fut_long": d.get("Future Index Long", 0), "fut_short": d.get("Future Index Short", 0),
                    "call_long": d.get("Option Index Call Long", 0), "call_short": d.get("Option Index Call Short", 0),
                    "put_long": d.get("Option Index Put Long", 0), "put_short": d.get("Option Index Put Short", 0),
                }
            print(f"[OK] participants({day}): {list(out)}")
    except Exception as e:
        print(f"[WARN] participants({day}): {e}")
    _part_cache[day] = out
    return out


# ── Futures: price × OI ───────────────────────────────────────────────────────

def classify(price_chg: float | None, oi_chg_pct: float | None, flat_oi: float = 0.5, flat_px: float = 0.1) -> dict:
    """The four-way price/OI matrix, with a 'no conviction' case for flat OI."""
    if price_chg is None or oi_chg_pct is None:
        return {"label": "unknown", "tone": 0, "words": "futures OI unavailable"}
    up = price_chg > 0
    if abs(oi_chg_pct) < flat_oi:
        return {"label": "flat OI", "tone": 0.5 if up else -0.5,
                "words": (f"price {'up' if up else 'down'} but open interest barely changed — the move came from "
                          "existing positions trading, not fresh conviction")}
    if up and oi_chg_pct > 0:
        return {"label": "long buildup", "tone": 1,
                "words": "price up with rising OI — fresh LONGS are being added (healthy, sustainable buying)"}
    if not up and oi_chg_pct > 0:
        return {"label": "short buildup", "tone": -1,
                "words": "price down with rising OI — fresh SHORTS are being added (sellers in control)"}
    if up and oi_chg_pct < 0:
        return {"label": "short covering", "tone": 0.6,
                "words": ("price up while OI falls — SHORTS are buying back to exit. Moves fast, but stalls once "
                          "the covering is done unless fresh longs follow")}
    return {"label": "long unwinding", "tone": -0.6,
            "words": "price down while OI falls — LONGS are exiting (profit-taking / giving up, not fresh shorting)"}


def futures_flow(key: str, live: list[dict] | None, bhav_prev: dict | None,
                 bhav_last: dict | None = None, spot: float | None = None) -> dict | None:
    """
    Today's futures positioning. Live (market hours): NSE watch vs the
    previous session's bhavcopy. After the close: the session's bhavcopy.
    OI is summed across all expiries so a rollover isn't mistaken for buildup.
    """
    if live:
        near = live[0]
        prev_rows = (bhav_prev or {}).get(key) or []
        oi_now = sum(r["oi"] or 0 for r in live)
        oi_prev = sum(r["oi"] or 0 for r in prev_rows) or None
        price_chg = near["change"]
        src = "live (NSE futures watch vs yesterday's bhavcopy)"
        fut_px, spot = near["last"], spot or near["spot"]
        near_oi, exp = near["oi"], near["expiry"]
        pchg = near.get("pchange")
    elif bhav_last and bhav_last.get(key):
        rows = bhav_last[key]
        near = rows[0]
        oi_now = sum(r["oi"] for r in rows)
        oi_prev = oi_now - sum(r["chg_oi"] for r in rows)
        price_chg = (near["close"] or 0) - (near["prev_close"] or 0)
        src = "end of day (NSE bhavcopy)"
        fut_px, spot = near["close"], spot or near["spot"]
        near_oi, exp = near["oi"], near["expiry"]
        pchg = _pct(near["close"], near["prev_close"])
    else:
        return None
    oi_chg = oi_now - oi_prev if oi_prev else None
    oi_pct = _pct(oi_now, oi_prev) if oi_prev else None
    c = classify(price_chg, oi_pct)
    basis = (fut_px - spot) if fut_px and spot else None
    return {"source": src, "expiry": exp, "price": _r(fut_px), "price_chg": _r(price_chg), "price_pct": _r(pchg),
            "oi": _r(oi_now, 0), "oi_prev": _r(oi_prev, 0), "oi_chg": _r(oi_chg, 0), "oi_pct": oi_pct,
            "near_oi": _r(near_oi, 0), "basis": _r(basis), "basis_pct": _pct(fut_px, spot) if basis is not None else None,
            **c}


def intraday_flow(samples: list[dict], minutes: int = 30) -> dict | None:
    """
    Price × OI over the last `minutes` from the live runner's own samples
    [{t, fut, oi}] — catches turns inside the day (e.g. short covering
    starting at lunch) that the full-day number hides.
    """
    if len(samples) < 2:
        return None
    end = samples[-1]
    start = next((s for s in samples if (end["t"] - s["t"]).total_seconds() <= minutes * 60), samples[0])
    if start is end or not start.get("oi") or not end.get("oi"):
        return None
    c = classify(end["fut"] - start["fut"], _pct(end["oi"], start["oi"]), flat_oi=0.15, flat_px=0.02)
    return {"window_min": round((end["t"] - start["t"]).total_seconds() / 60), "price_chg": _r(end["fut"] - start["fut"]),
            "oi_chg": _r(end["oi"] - start["oi"], 0), "oi_pct": _pct(end["oi"], start["oi"]), **c}


# ── Option chain ──────────────────────────────────────────────────────────────

def chain_flow(key: str, chain: dict | None) -> dict | None:
    """Writers' positioning around the money from one expiry's chain."""
    rows = (chain or {}).get("rows") or []
    spot = (chain or {}).get("spot")
    if not rows or not spot:
        return None
    ks = sorted(r["strike"] for r in rows)
    step = min((b - a for a, b in zip(ks, ks[1:]) if b > a), default=50)
    atm = min(ks, key=lambda k: abs(k - spot))
    n = NEAR_STRIKES.get(key, 8)
    near = [r for r in rows if abs(r["strike"] - atm) <= n * step]
    near.sort(key=lambda r: r["strike"])

    def g(r, side, f):
        return (r.get(side) or {}).get(f) or 0

    strikes = [{"strike": r["strike"], "ce_oi": g(r, "CE", "oi"), "ce_chg": g(r, "CE", "chg_oi"),
                "pe_oi": g(r, "PE", "oi"), "pe_chg": g(r, "PE", "chg_oi"),
                "ce_ltp": (r.get("CE") or {}).get("ltp"), "pe_ltp": (r.get("PE") or {}).get("ltp"),
                "ce_iv": (r.get("CE") or {}).get("iv"), "pe_iv": (r.get("PE") or {}).get("iv"),
                "ce_vol": g(r, "CE", "volume"), "pe_vol": g(r, "PE", "volume")} for r in near]
    ce_chg = sum(s["ce_chg"] for s in strikes)
    pe_chg = sum(s["pe_chg"] for s in strikes)
    ce_oi = sum(s["ce_oi"] for s in strikes)
    pe_oi = sum(s["pe_oi"] for s in strikes)
    above = [s for s in strikes if s["strike"] >= spot]
    below = [s for s in strikes if s["strike"] <= spot]

    def best(xs, f, sign=1):
        xs = [x for x in xs if sign * x[f] > 0]
        return max(xs, key=lambda x: sign * x[f]) if xs else None

    call_wall = max(above, key=lambda s: s["ce_oi"]) if above else None
    put_wall = max(below, key=lambda s: s["pe_oi"]) if below else None
    atm_row = next((s for s in strikes if s["strike"] == atm), None)
    straddle = (atm_row["ce_ltp"] or 0) + (atm_row["pe_ltp"] or 0) if atm_row and atm_row["ce_ltp"] and atm_row["pe_ltp"] else None
    otm_put = next((s for s in strikes if s["strike"] == atm - 2 * step), None)
    otm_call = next((s for s in strikes if s["strike"] == atm + 2 * step), None)
    skew = (_r((otm_put["pe_iv"] or 0) - (otm_call["ce_iv"] or 0), 1)
            if otm_put and otm_call and otm_put["pe_iv"] and otm_call["ce_iv"] else None)
    summ = chain.get("summary") or {}
    exp = chain.get("expiry")
    return {
        "expiry": exp, "spot": _r(spot), "atm": atm, "step": step, "strikes": strikes,
        "pcr": summ.get("pcr"), "pcr_near": _r(pe_oi / ce_oi, 2) if ce_oi else None,
        "pcr_chg": _r(pe_chg / ce_chg, 2) if ce_chg > 0 and pe_chg > 0 else None,
        "ce_chg_near": _r(ce_chg, 0), "pe_chg_near": _r(pe_chg, 0),
        "net_writing": _r(pe_chg - ce_chg, 0),  # >0: puts written more than calls → floor building
        "max_pain": summ.get("max_pain"), "atm_iv": summ.get("atm_iv"), "iv_skew": skew,
        "call_wall": call_wall and {"strike": call_wall["strike"], "oi": call_wall["ce_oi"], "chg": call_wall["ce_chg"]},
        "put_wall": put_wall and {"strike": put_wall["strike"], "oi": put_wall["pe_oi"], "chg": put_wall["pe_chg"]},
        "top_call_writing": (lambda b: b and {"strike": b["strike"], "chg": b["ce_chg"]})(best(above, "ce_chg")),
        "top_put_writing": (lambda b: b and {"strike": b["strike"], "chg": b["pe_chg"]})(best(below, "pe_chg")),
        "top_call_unwinding": (lambda b: b and {"strike": b["strike"], "chg": b["ce_chg"]})(best(strikes, "ce_chg", -1)),
        "top_put_unwinding": (lambda b: b and {"strike": b["strike"], "chg": b["pe_chg"]})(best(strikes, "pe_chg", -1)),
        "straddle": _r(straddle), "range_low": _r(spot - straddle) if straddle else None,
        "range_high": _r(spot + straddle) if straddle else None,
    }


# ── Participants ──────────────────────────────────────────────────────────────

def participant_view(day: date, max_back: int = 6) -> dict | None:
    """FII / Pro / Client index positioning for the latest session + change vs the one before."""
    got = []
    d = day
    for _ in range(max_back * 2):
        if d.weekday() < 5:
            p = participants(d)
            if p:
                got.append((d, p))
                if len(got) == 2:
                    break
        d -= timedelta(days=1)
    if not got:
        return None
    (d0, p0), prev = got[0], (got[1] if len(got) > 1 else (None, None))
    out = {"date": d0, "prev_date": prev[0], "groups": {}}
    for g in ("FII", "Pro", "Client", "DII"):
        a = p0.get(g)
        if not a:
            continue
        b = (prev[1] or {}).get(g) or {}
        fl, fs = a["fut_long"], a["fut_short"]
        net = fl - fs
        prev_net = (b.get("fut_long", 0) - b.get("fut_short", 0)) if b else None
        out["groups"][g] = {
            "fut_long": fl, "fut_short": fs, "fut_net": net,
            "fut_net_chg": net - prev_net if prev_net is not None else None,
            "long_pct": _r(fl / (fl + fs) * 100, 1) if fl + fs else None,
            "prev_long_pct": _r(b["fut_long"] / (b["fut_long"] + b["fut_short"]) * 100, 1)
                             if b and b.get("fut_long", 0) + b.get("fut_short", 0) else None,
            "call_net": a["call_long"] - a["call_short"], "put_net": a["put_long"] - a["put_short"],
            "call_net_chg": (a["call_long"] - a["call_short"]) - (b["call_long"] - b["call_short"]) if b else None,
            "put_net_chg": (a["put_long"] - a["put_short"]) - (b["put_long"] - b["put_short"]) if b else None,
        }
    return out


# ── The "why" ─────────────────────────────────────────────────────────────────

def _fmt_k(x) -> str:
    x = float(x or 0)
    return f"{x / 1e5:,.1f} L" if abs(x) >= 1e5 else f"{x / 1e3:,.0f} K" if abs(x) >= 1e3 else f"{x:,.0f}"


def explain(key: str, fut: dict | None, intra: dict | None, ch: dict | None,
            parts: dict | None, cash: dict | None, spot_chg_pct: float | None) -> dict:
    """
    Evidence → reasons. Each reason: {tone: +1 bullish / −1 bearish / 0, weight, title, text}.
    score = weighted average tone (−1..+1). Strongest evidence first.
    """
    rs: list[dict] = []

    def add(tone, weight, title, text):
        rs.append({"tone": tone, "weight": weight, "title": title, "text": text})

    if fut and fut.get("label") not in (None, "unknown"):
        add(fut["tone"], 3, f"Futures: {fut['label']}",
            f"{key} futures {fut['price_chg']:+,.0f} pts with total OI {fut['oi_pct']:+.2f}% "
            f"({_fmt_k(fut['oi_chg'])} contracts) — {fut['words']}." if fut.get("oi_pct") is not None
            else fut["words"])
        if fut.get("basis") is not None and fut.get("source", "").startswith("live"):
            prem = fut["basis"]
            add(0, 0.5, "Futures premium",
                f"Near-month future trades {prem:+,.0f} pts vs spot ({fut['basis_pct']:+.2f}%). "
                + ("A discount to spot is a bearish tell (shorts pressing)." if prem < 0 else
                   "A normal carry premium." if fut["basis_pct"] is not None and fut["basis_pct"] < 0.6 else
                   "A rich premium — buyers paying up for futures."))
    if intra and intra.get("label") not in (None, "unknown"):
        add(intra["tone"], 2, f"Last {intra['window_min']} min: {intra['label']}",
            f"Futures {intra['price_chg']:+,.0f} pts, OI {intra['oi_pct']:+.2f}% — {intra['words']}.")
    if ch:
        nw = ch.get("net_writing") or 0
        tot = abs(ch.get("ce_chg_near") or 0) + abs(ch.get("pe_chg_near") or 0)
        if tot:
            lean = nw / tot
            tone = 1 if lean > 0.25 else -1 if lean < -0.25 else 0
            add(tone, 2.5, "Option writers " + ("building a floor" if tone > 0 else "building a ceiling" if tone < 0 else "two-sided"),
                f"Near the money, put OI changed {_fmt_k(ch['pe_chg_near'])} vs calls {_fmt_k(ch['ce_chg_near'])}. "
                + ("Writers sell puts where they expect price to HOLD — more put writing than call writing means "
                   "they're defending the downside." if tone > 0 else
                   "Writers sell calls where they expect price to STALL — more call writing means they're capping "
                   "the upside." if tone < 0 else "Neither side dominates."))
        tcu, tpu = ch.get("top_call_unwinding"), ch.get("top_put_unwinding")
        big = max([abs(x[f]) for x in ch.get("strikes", []) for f in ("ce_chg", "pe_chg")] or [0])
        tcu = tcu if tcu and big and abs(tcu["chg"]) >= 0.2 * big else None  # ignore noise
        tpu = tpu if tpu and big and abs(tpu["chg"]) >= 0.2 * big else None
        if tcu:
            add(0.7, 1.5, f"Call unwinding at {tcu['strike']:,.0f}",
                f"{_fmt_k(-tcu['chg'])} call contracts closed at {tcu['strike']:,.0f} — call writers there are "
                "covering (they no longer trust that ceiling). This often fuels a squeeze higher.")
        if tpu:
            add(-0.7, 1.5, f"Put unwinding at {tpu['strike']:,.0f}",
                f"{_fmt_k(-tpu['chg'])} put contracts closed at {tpu['strike']:,.0f} — put writers are giving up "
                "that floor; supports below become fragile.")
        cw, pw = ch.get("call_wall"), ch.get("put_wall")
        if cw and pw:
            add(0, 1, "OI walls",
                f"Biggest call OI {cw['strike']:,.0f} ({_fmt_k(cw['oi'])}) = ceiling sellers will defend; biggest put "
                f"OI {pw['strike']:,.0f} ({_fmt_k(pw['oi'])}) = floor. Expiry tends to pin between them.")
        if ch.get("straddle"):
            add(0, 1, "Expected move",
                f"ATM straddle {ch['straddle']:,.0f} → options price a range of about {ch['range_low']:,.0f}–"
                f"{ch['range_high']:,.0f} by the {ch['expiry']:%d %b} expiry. A move outside it is a genuine surprise.")
        pcr = ch.get("pcr")
        if pcr is not None:
            add(0.5 if pcr >= 1.2 else -0.5 if pcr <= 0.7 else 0, 1, f"PCR {pcr}",
                "PCR above ~1.2: put writers dominate (supportive, though very high readings can mean an overbought "
                "market). Below ~0.7: call writers dominate (capping)." if pcr >= 1.2 or pcr <= 0.7 else
                "PCR in the neutral 0.7–1.2 band.")
        if ch.get("iv_skew") is not None:
            sk = ch["iv_skew"]
            if abs(sk) >= 1.5:
                add(-0.5 if sk > 0 else 0.5, 0.75, "IV skew",
                    f"OTM puts are priced {abs(sk):.1f} IV pts {'above' if sk > 0 else 'below'} OTM calls — "
                    + ("traders are paying up for downside protection (fear)." if sk > 0 else
                       "traders are paying up for upside calls (chasing)."))
    if parts and parts.get("groups", {}).get("FII"):
        f = parts["groups"]["FII"]
        lp = f.get("long_pct")
        if lp is not None:
            chg = f.get("fut_net_chg")
            tone = 0.6 if (chg or 0) > 0 else -0.6 if (chg or 0) < 0 else 0
            add(tone, 2, f"FII index futures: {lp:.0f}% long",
                f"FIIs hold {_fmt_k(f['fut_long'])} long vs {_fmt_k(f['fut_short'])} short index futures "
                f"(as of {parts['date']:%d %b}); net {'+' if (chg or 0) >= 0 else ''}{_fmt_k(chg)} contracts vs the "
                "session before. "
                + ("They're heavily SHORT — any rally forces them to cover, which makes up-moves sharp."
                   if lp < 30 else "They're net LONG — they are positioned for upside." if lp > 55 else
                   "Their positioning is balanced."))
        cc, pc = f.get("call_net_chg"), f.get("put_net_chg")
        if cc is not None and pc is not None and (abs(cc) + abs(pc)) > 0:
            o_tone = (1 if cc > 0 else -1 if cc < 0 else 0) + (1 if pc < 0 else -1 if pc > 0 else 0)
            add(0.5 if o_tone > 0 else -0.5 if o_tone < 0 else 0, 1.25, "FII index options",
                f"Net calls {_fmt_k(f['call_net'])} ({'+' if cc >= 0 else ''}{_fmt_k(cc)}), net puts "
                f"{_fmt_k(f['put_net'])} ({'+' if pc >= 0 else ''}{_fmt_k(pc)}) vs the session before. "
                + ("They added calls / cut puts — leaning more bullish." if o_tone > 0 else
                   "They added puts / cut calls — leaning more bearish or hedging harder." if o_tone < 0 else
                   "Mixed changes — no clear tilt."))
        c = parts["groups"].get("Client")
        if c and c.get("long_pct") is not None:
            add(0, 0.5, f"Retail (clients) {c['long_pct']:.0f}% long",
                "Retail positioning is often the contrarian side at extremes." if c["long_pct"] > 65 or c["long_pct"] < 35
                else "Retail positioning is not extreme.")
    if cash and cash.get("fii_net_buy_sell") is not None:
        fv, dv = cash["fii_net_buy_sell"], cash.get("dii_net_buy_sell")
        tone = 0.5 if fv > 1000 else -0.5 if fv < -1000 else 0
        add(tone, 1.5, f"FII cash {fv:+,.0f} cr",
            f"FIIs {'bought' if fv >= 0 else 'sold'} ₹{abs(fv):,.0f} cr in cash"
            + (f", DIIs {'bought' if dv >= 0 else 'sold'} ₹{abs(dv):,.0f} cr" if dv is not None else "")
            + f" ({cash.get('date') or 'latest'}). "
            + ("DIIs absorbing FII selling usually limits the downside." if fv < 0 and (dv or 0) > abs(fv) * 0.8 else ""))
    tot_w = sum(r["weight"] for r in rs if r["tone"] != 0) or 1
    score = sum(r["tone"] * r["weight"] for r in rs) / tot_w
    rs.sort(key=lambda r: -(r["weight"] * (abs(r["tone"]) + 0.3)))
    lean = "bullish" if score >= 0.25 else "bearish" if score <= -0.25 else "mixed"
    headline = _headline(key, fut, ch, lean, spot_chg_pct)
    return {"score": _r(score, 2), "lean": lean, "headline": headline, "reasons": rs}


def _headline(key, fut, ch, lean, spot_chg_pct) -> str:
    mv = (f"{key} is {'up' if spot_chg_pct >= 0 else 'down'} {abs(spot_chg_pct):.2f}%" if spot_chg_pct is not None
          else key)
    bits = []
    if fut and fut.get("label") not in (None, "unknown"):
        bits.append(f"futures show {fut['label']}")
    if ch and ch.get("net_writing") is not None:
        bits.append("option writers are defending the downside" if ch["net_writing"] > 0
                    else "option writers are capping the upside")
    why = " and ".join(bits) if bits else "positioning data is limited"
    return f"{mv}: {why} — flow reads {lean}."
