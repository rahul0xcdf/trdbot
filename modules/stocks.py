"""
Stock options radar — F&O stocks for option trades: which are moving, which
are likely to keep beating / lagging the market this month, which have news
that could move them, and how liquid their options are.

Universe: every stock with F&O contracts (NSE's F&O bhavcopy, ~220 names).
Only stocks whose near-expiry options trade ≥ ₹6 crore of premium a day
(liquidity A/B) and that are not in the F&O ban make the lists.

  This month · likely higher / lower — a cross-sectional rank of
      12-month momentum (skipping the last month) + 5-session futures buildup
      + put/call OI ratio + trend strength (ADX). Walk-forward over the last
      year (tools/stock_backtest.py): the top 10 beat the bottom 10 by ~1–2.7%
      a month in ~70% of months, in every third of the year. A modest tilt —
      stronger at flagging laggards than winners.
  This week · moving now — the actual biggest gainers / losers over 5
      sessions, each tagged with HOW it is moving (fresh longs, short
      covering, shorts piling in, longs exiting). Nothing we tested predicts
      next week reliably, so this list describes, it does not forecast.
  News · might go higher / lower — Gemini reads the last 7 days of headlines
      and NSE filings (keyword fallback without the AI). Not backtested.

Every number comes from NSE or Yahoo; a source that fails is reported as
missing — nothing is made up.

  build(now, session) → the website payload {"kind": "stocks", ...}
"""

from __future__ import annotations

import csv
import io
import math
import re
import time
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from modules import indicators, nse_data, orderflow

UA = nse_data._HEADERS["User-Agent"]
TIMEOUT = 20

FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
CM_URL = "https://archives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
BAN_URL = "https://nsearchives.nseindia.com/archives/fo/sec_ban/fo_secban_{d:%d%m%Y}.csv"
N500_URL = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
GNEWS_URL = "https://news.google.com/rss/search?"

# Month model: percentile ranks, weighted (validated walk-forward — see tools/stock_backtest.py).
MONTH_MODEL = {"mom_12_1": 1.0, "futures": 1.0, "pcr": 1.0, "adx": 0.5}
LIST_N = 10
NEWS_MAX = 60           # stocks whose headlines are fetched + read by the AI
TRACK_PATH = "data/stock_track.json"
LIQ_A, LIQ_B = 25.0, 6.0  # ₹ crore of near-expiry option premium traded per day (median F&O stock ≈ 18)
LIQ_ATM_MIN = 300         # …and at least this many contracts on the 5 strikes around ATM

_fo_cache: dict[date, dict | None] = {}


def _num(v):
    return nse_data._num(v)


def _r(x, nd=2):
    try:
        if x is None or (isinstance(x, float) and math.isnan(x)):
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _pct(a, b):
    return _r((a / b - 1) * 100) if a is not None and b else None


def _get(url: str, timeout: int = TIMEOUT):
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
        return r if r.status_code == 200 else None
    except Exception as e:
        print(f"[WARN] stocks._get {url.rsplit('/', 1)[-1][:60]}: {e}")
        return None


# ── Raw sources ───────────────────────────────────────────────────────────────

def fo_day(d: date) -> dict | None:
    """
    Stock futures + options from the F&O bhavcopy for one session:
    {SYMBOL: {lot, spot, fut: [{expiry, close, prev, oi, chg_oi, vol}],
              opt: [{expiry, strike, kind, close, oi, chg_oi, vol}]}}
    OI is in SHARES (as NSE reports it), volume in CONTRACTS. None if not published.
    """
    if d in _fo_cache:
        return _fo_cache[d]
    out = None
    r = _get(FO_URL.format(d=d), 30)
    if r is not None:
        try:
            z = zipfile.ZipFile(io.BytesIO(r.content))
            text = z.read(z.namelist()[0]).decode("utf-8", "replace")
            out = {}
            for row in csv.DictReader(io.StringIO(text)):
                tp = row.get("FinInstrmTp")
                if tp not in ("STF", "STO"):
                    continue
                s = out.setdefault(row["TckrSymb"], {"lot": None, "spot": None, "fut": [], "opt": []})
                s["lot"] = s["lot"] or _num(row.get("NewBrdLotQty"))
                s["spot"] = s["spot"] or _num(row.get("UndrlygPric"))
                rec = {"expiry": date.fromisoformat(row["XpryDt"]), "close": _num(row.get("ClsPric")),
                       "prev": _num(row.get("PrvsClsgPric")), "oi": _num(row.get("OpnIntrst")) or 0.0,
                       "chg_oi": _num(row.get("ChngInOpnIntrst")) or 0.0, "vol": _num(row.get("TtlTradgVol")) or 0.0}
                if tp == "STF":
                    s["fut"].append(rec)
                else:
                    rec.update(strike=_num(row.get("StrkPric")), kind=row.get("OptnTp"))
                    s["opt"].append(rec)
            for s in out.values():
                s["fut"].sort(key=lambda x: x["expiry"])
            print(f"[OK] stocks.fo_day({d}): {len(out)} F&O stocks")
        except Exception as e:
            print(f"[WARN] stocks.fo_day({d}): {e}")
            out = None
    _fo_cache[d] = out
    return out


def delivery_day(d: date) -> dict | None:
    """{SYMBOL: {pct, qty}} — delivery % of traded quantity (EQ series) from the cash bhavcopy."""
    r = _get(CM_URL.format(d=d))
    if r is None:
        return None
    try:
        lines = r.text.splitlines()
        head = [h.strip() for h in lines[0].split(",")]
        i_sym, i_ser, i_qty, i_dp = (head.index(k) for k in ("SYMBOL", "SERIES", "TTL_TRD_QNTY", "DELIV_PER"))
        out = {}
        for line in lines[1:]:
            p = [x.strip() for x in line.split(",")]
            if len(p) > i_dp and p[i_ser] == "EQ":
                out[p[i_sym]] = {"pct": _num(p[i_dp]), "qty": _num(p[i_qty])}
        return out or None
    except Exception as e:
        print(f"[WARN] stocks.delivery_day({d}): {e}")
        return None


def delivery_history(sessions: list[date], n: int = 6) -> list[tuple[date, dict]]:
    """The latest n published delivery files among the given sessions (newest first)."""
    out = []
    for d in sorted(sessions, reverse=True)[: n + 3]:
        m = delivery_day(d)
        if m:
            out.append((d, m))
        if len(out) >= n:
            break
    print(f"[OK] stocks.delivery_history: {len(out)} sessions")
    return out


def ban_list(sessions: list[date], today: date) -> tuple[date | None, set[str]]:
    """Stocks in the F&O ban period (no fresh positions) — today's list, else the latest published."""
    for d in [today] + sorted((s for s in sessions if s < today), reverse=True)[:3]:
        r = _get(BAN_URL.format(d=d))
        if r is not None and "Securities in Ban" in r.text:
            syms = {ln.split(",", 1)[1].strip() for ln in r.text.splitlines()[1:] if "," in ln}
            return d, {s for s in syms if s}
    return None, set()


def company_info() -> dict[str, dict]:
    """{SYMBOL: {name, industry}} from the NIFTY 500 list (covers almost every F&O stock)."""
    r = _get(N500_URL)
    if r is None:
        return {}
    out = {}
    try:
        for row in csv.DictReader(io.StringIO(r.text)):
            name = re.sub(r"\s+(Ltd\.?|Limited)$", "", (row.get("Company Name") or "").strip())
            out[(row.get("Symbol") or "").strip()] = {"name": name, "industry": (row.get("Industry") or "").strip()}
    except Exception as e:
        print(f"[WARN] stocks.company_info: {e}")
    return out


def prices(symbols: list[str], period: str = "2y") -> dict[str, pd.DataFrame]:
    """Daily OHLCV from Yahoo for every symbol (+ "NIFTY" = ^NSEI) in one batch."""
    import yfinance as yf
    ticks = [f"{s}.NS" for s in symbols] + ["^NSEI"]
    try:
        data = yf.download(ticks, period=period, interval="1d", auto_adjust=True, group_by="ticker",
                           threads=True, progress=False)
    except Exception as e:
        print(f"[ERROR] stocks.prices: {e}")
        return {}
    out = {}
    for s, t in zip(symbols + ["NIFTY"], ticks):
        try:
            df = data[t][["Open", "High", "Low", "Close", "Volume"]].apply(pd.to_numeric, errors="coerce")
            df = df.dropna(subset=["Close"])
            if len(df) >= 30:
                df.index = pd.to_datetime(df.index).tz_localize(None)
                out[s] = df
        except Exception:
            continue
    print(f"[OK] stocks.prices: {len(out) - ('NIFTY' in out)}/{len(symbols)} stocks")
    return out


_MATERIAL = re.compile(r"result|outcome of board|press release|acquisition|order|contract|credit rating|"
                       r"action\(s\)|insolvency|management|resignation|merger|amalgamation|scheme|"
                       r"fund rais|allotment|buyback|dividend|bonus|split|business update|"
                       r"spurt|clarification|litigation|penalt|fraud|default", re.I)


def announcements(today: date, days: int = 7) -> dict[str, list[dict]]:
    """Material NSE filings of the last `days` days, {SYMBOL: [{date, what, text, link}]} newest first."""
    frm = (today - timedelta(days=days)).strftime("%d-%m-%Y")
    data = nse_data._fetch_json(f"/api/corporate-announcements?index=equities&from_date={frm}&to_date={today:%d-%m-%Y}",
                                referer="https://www.nseindia.com/companies-listing/corporate-filings-announcements") or []
    out: dict[str, list[dict]] = {}
    for a in data if isinstance(data, list) else []:
        what = (a.get("desc") or "").strip()
        if not _MATERIAL.search(what) or re.search(r"newspaper|trading window|analyst|investor meet|esop", what, re.I):
            continue
        text = re.sub(r"\s+", " ", (a.get("attchmntText") or "").strip())
        out.setdefault(a.get("symbol"), []).append({
            "date": (a.get("sort_date") or a.get("an_dt") or "")[:16], "what": what,
            "text": text[:240] + ("…" if len(text) > 240 else ""), "link": a.get("attchmntFile")})
    for v in out.values():
        v.sort(key=lambda x: x["date"], reverse=True)
    print(f"[OK] stocks.announcements: {sum(len(v) for v in out.values())} material filings")
    return out


def results_calendar(today: date, days: int = 21) -> dict[str, dict]:
    """Next board meeting per symbol in the coming `days` days: {SYMBOL: {date, what}}."""
    to = today + timedelta(days=days)
    data = nse_data._fetch_json(f"/api/event-calendar?index=equities&from_date={today:%d-%m-%Y}&to_date={to:%d-%m-%Y}") or []
    out = {}
    for ev in data if isinstance(data, list) else []:
        d = nse_data._parse_date(ev.get("date") or "")
        sym = ev.get("symbol")
        if d and sym and (sym not in out or d < date.fromisoformat(out[sym]["date"])):
            out[sym] = {"date": d.isoformat(), "what": (ev.get("purpose") or "Board meeting").strip()}
    return out


def live_oi() -> dict[str, dict]:
    """Intraday futures OI for every F&O underlying (NSE 'OI spurts'): {SYMBOL: {oi, prev_oi}}."""
    data = nse_data._fetch_json("/api/live-analysis-oi-spurts-underlyings",
                                referer="https://www.nseindia.com/market-data/oi-spurts") or {}
    out = {}
    for r in (data.get("data") if isinstance(data, dict) else None) or []:
        if r.get("symbol") and r.get("latestOI") and r.get("prevOI"):
            out[r["symbol"]] = {"oi": float(r["latestOI"]), "prev_oi": float(r["prevOI"])}
    return out


_JUNK = re.compile(r"stock price, news, quote|share price (today|live)|stock price today|outlook for the week|"
                   r"price chart|share price - live|technical analysis today", re.I)


def stock_news(symbol: str, name: str | None, days: int = 7, n: int = 5) -> list[dict]:
    """Recent headlines for one stock from Google News search (titles + links only)."""
    try:
        import feedparser
    except ImportError:
        return []
    q = f'"{name}" share when:{days}d' if name else f"{symbol} share NSE when:{days}d"
    url = GNEWS_URL + urllib.parse.urlencode({"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    try:
        r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return []
        items = []
        for e in feedparser.parse(r.content).entries:
            title = (e.get("title") or "").strip()
            src = ((e.get("source") or {}).get("title") or "").strip()
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            if not title or _JUNK.search(title):
                continue
            t = e.get("published_parsed")
            items.append({"title": title, "source": src or None, "link": e.get("link"),
                          "date": time.strftime("%Y-%m-%d", t) if t else None})
        items.sort(key=lambda x: x["date"] or "", reverse=True)
        seen, out = set(), []
        for it in items:
            key = re.sub(r"\W+", " ", it["title"].lower())[:60]
            if key not in seen:
                seen.add(key)
                out.append(it)
        return out[:n]
    except Exception as e:
        print(f"[WARN] stocks.stock_news {symbol}: {e}")
        return []


# ── Features ──────────────────────────────────────────────────────────────────

def _ret(close: pd.Series, n: int) -> float | None:
    return _pct(float(close.iloc[-1]), float(close.iloc[-1 - n])) if len(close) > n else None


def tech(df: pd.DataFrame, partial: bool, nifty: pd.DataFrame | None) -> dict | None:
    """Price / volume features. `partial` = the last bar is today's unfinished session."""
    snap = indicators.compute_snapshot(df)
    if snap is None or len(df) < 60:
        return None
    close = df["Close"]
    done = df.iloc[:-1] if partial else df  # completed sessions, for volume maths
    ncl = nifty["Close"] if nifty is not None else None
    out = {k: snap.get(k) for k in ("price", "change_pct", "rsi", "ema20", "ema50", "ema200", "atr_pct", "structure",
                                    "adx", "supertrend")}
    out.update(ret_1w=_ret(close, 5), ret_1m=_ret(close, 21), ret_3m=_ret(close, 63))
    # 12-month momentum skipping the latest month (the classic, most robust momentum measure)
    out["mom_12_1"] = _pct(float(close.iloc[-22]), float(close.iloc[-253])) if len(close) > 253 else None
    n1w = _ret(ncl, 5) if ncl is not None else None
    n1m = _ret(ncl, 21) if ncl is not None else None
    out["rs_1w"] = _r(out["ret_1w"] - n1w) if out["ret_1w"] is not None and n1w is not None else None
    out["rs_1m"] = _r(out["ret_1m"] - n1m) if out["ret_1m"] is not None and n1m is not None else None
    prior = df.iloc[:-1]
    out.update(hi20=_r(prior["High"].tail(20).max()), lo20=_r(prior["Low"].tail(20).min()),
               hi5=_r(df["High"].tail(5).max()), lo5=_r(df["Low"].tail(5).min()),
               hi52=_r(df["High"].tail(250).max()), lo52=_r(df["Low"].tail(250).min()))
    d10 = done.tail(11)
    moves = d10["Close"].diff().iloc[1:]
    vols = d10["Volume"].iloc[1:]
    tot = float(vols.sum())
    out["buyers_pct"] = _r(float(vols[moves > 0].sum()) / tot * 100, 0) if tot > 0 else None
    v = done["Volume"]
    avg20 = float(v.iloc[-21:-1].mean()) if len(v) >= 21 else 0
    out["rvol"] = _r(float(v.iloc[-1]) / avg20) if avg20 > 0 else None
    out["last_move_pct"] = _pct(float(done["Close"].iloc[-1]), float(done["Close"].iloc[-2])) if len(done) > 1 else None
    out["avg_volume"] = _r(avg20, 0)
    out["spark"] = [_r(x) for x in close.tail(22).tolist()]
    return out


def fut_flow(now_s: dict | None, old_s: dict | None, rollover: bool, live: dict | None,
             live_chg: float | None) -> dict:
    """Futures positioning: today (live during market hours, else the last session) and 5 sessions."""
    out = {"day": None, "week": None}
    if now_s and now_s["fut"]:
        lot = now_s["lot"] or 1
        oi = sum(f["oi"] for f in now_s["fut"])
        prev = sum(f["oi"] - f["chg_oi"] for f in now_s["fut"])
        near = now_s["fut"][0]
        px = _pct(near["close"], near["prev"])
        oi_pct = _pct(oi, prev)
        out["day"] = {**orderflow.classify(px, oi_pct), "price_pct": px, "oi_pct": oi_pct,
                      "oi": _r(oi / lot, 0), "oi_chg": _r((oi - prev) / lot, 0), "live": False}
        if old_s and old_s["fut"]:
            oi0 = sum(f["oi"] for f in old_s["fut"])
            px5 = _pct(now_s["spot"], old_s["spot"])
            oi5 = _pct(oi, oi0)
            out["week"] = {**orderflow.classify(px5, oi5, flat_oi=2.0, flat_px=0.3), "price_pct": px5, "oi_pct": oi5,
                           "oi_chg": _r((oi - oi0) / lot, 0), "rollover": rollover}
    if live and live_chg is not None:
        lot = (now_s or {}).get("lot") or 1
        oi_pct = _pct(live["oi"], live["prev_oi"])
        out["day"] = {**orderflow.classify(live_chg, oi_pct), "price_pct": live_chg, "oi_pct": oi_pct,
                      "oi": None, "oi_chg": None, "live": True}
    return out


def _strike_step(strikes: list[float]) -> float | None:
    s = sorted(set(strikes))
    gaps = [b - a for a, b in zip(s, s[1:]) if b > a]
    return min(gaps) if gaps else None


def opt_flow(s: dict | None, ref_day: date) -> dict | None:
    """Option positioning + liquidity on the near expiry (the next one if the near expiry is ≤ 2 days away)."""
    if not s or not s["opt"]:
        return None
    exps = sorted({o["expiry"] for o in s["opt"] if o["expiry"] >= ref_day})
    if not exps:
        return None
    exp = exps[1] if (exps[0] - ref_day).days <= 2 and len(exps) > 1 else exps[0]
    legs = [o for o in s["opt"] if o["expiry"] == exp and o["strike"] is not None]
    spot, lot = s["spot"], s["lot"] or 1
    ce = [o for o in legs if o["kind"] == "CE"]
    pe = [o for o in legs if o["kind"] == "PE"]
    if not ce or not pe or not spot:
        return None
    ce_oi, pe_oi = sum(o["oi"] for o in ce), sum(o["oi"] for o in pe)
    ce_d, pe_d = sum(o["chg_oi"] for o in ce), sum(o["chg_oi"] for o in pe)
    strikes = sorted({o["strike"] for o in ce} & {o["strike"] for o in pe})
    if not strikes:
        return None
    atm = min(strikes, key=lambda k: abs(k - spot))
    i = strikes.index(atm)
    near = set(strikes[max(0, i - 2): i + 3])
    atm_vol = sum(o["vol"] for o in legs if o["strike"] in near)
    above = [o for o in ce if o["strike"] >= spot]
    below = [o for o in pe if o["strike"] <= spot]
    wall_c = max(above, key=lambda o: o["oi"]) if above else None
    wall_p = max(below, key=lambda o: o["oi"]) if below else None
    leg = lambda k: next((o for o in legs if o["strike"] == atm and o["kind"] == k), None)  # noqa: E731
    c, p = leg("CE"), leg("PE")
    prem_cr = sum((o["close"] or 0) * o["vol"] * lot for o in legs) / 1e7
    grade = ("A" if prem_cr >= LIQ_A and atm_vol >= 5 * LIQ_ATM_MIN else
             "B" if prem_cr >= LIQ_B and atm_vol >= LIQ_ATM_MIN else "C")
    tot_oi = ce_oi + pe_oi
    return {
        "expiry": exp.isoformat(), "pcr": _r(pe_oi / ce_oi) if ce_oi else None,
        "ce_oi": _r(ce_oi / lot, 0), "pe_oi": _r(pe_oi / lot, 0),
        "ce_oi_chg": _r(ce_d / lot, 0), "pe_oi_chg": _r(pe_d / lot, 0),
        "writers": _r((pe_d - ce_d) / tot_oi, 4) if tot_oi else None,
        "call_wall": _r(wall_c["strike"]) if wall_c else None, "put_wall": _r(wall_p["strike"]) if wall_p else None,
        "atm": _r(atm), "step": _strike_step(strikes), "lot": int(lot),
        "ce": {"close": c["close"], "oi": _r(c["oi"] / lot, 0), "vol": c["vol"]} if c else None,
        "pe": {"close": p["close"], "oi": _r(p["oi"] / lot, 0), "vol": p["vol"]} if p else None,
        "volume": _r(sum(o["vol"] for o in legs), 0), "atm_volume": _r(atm_vol, 0),
        "premium_cr": _r(prem_cr),
        "liquidity": grade,
        "liq_words": {"A": "very liquid — tight spreads, easy in and out",
                      "B": "tradable — check the bid/ask before entering",
                      "C": "thin — wide spreads, avoid buying options here"}[grade],
    }


def idea(s: dict | None, side: str, horizon: str, today: date) -> dict | None:
    """ATM option on an expiry that leaves enough time for the move (week ≥ 7 days, month ≥ 20 days)."""
    if not s or not s["opt"] or not s["spot"]:
        return None
    need = 7 if horizon == "week" else 20
    exps = sorted({o["expiry"] for o in s["opt"] if (o["expiry"] - today).days >= need})
    if not exps:
        return None
    kind = "CE" if side == "up" else "PE"
    legs = [o for o in s["opt"] if o["expiry"] == exps[0] and o["kind"] == kind and o["strike"] is not None]
    if not legs:
        return None
    o = min(legs, key=lambda x: abs(x["strike"] - s["spot"]))
    lot = s["lot"] or 1
    return {"kind": kind, "strike": _r(o["strike"]), "expiry": exps[0].isoformat(), "premium": o["close"],
            "lot": int(lot), "lot_cost": _r((o["close"] or 0) * lot, 0), "oi": _r(o["oi"] / lot, 0), "vol": o["vol"]}


# ── Layers ────────────────────────────────────────────────────────────────────

def _f(x, d=0):
    return "n/a" if x is None else f"{x:,.{d}f}"


def _sp(x, d=1):
    return "n/a" if x is None else f"{x:+.{d}f}%"


def layers(t: dict, fut: dict, opt: dict | None, deliv: dict | None, sector_rs: float | None) -> dict:
    """Every layer except news: {name: {"v": −1..1, "text": str}} plus horizon-specific variants."""
    L = {}
    p, e20, e50, e200 = t["price"], t["ema20"], t["ema50"], t["ema200"]
    v, bits = 0.0, []
    if p and e20:
        v += 0.25 if p > e20 else -0.25
        bits.append(f"{'above' if p > e20 else 'below'} the 20-day average")
    if e20 and e50:
        v += 0.25 if e20 > e50 else -0.25
    if e50 and e200:
        v += 0.2 if e50 > e200 else -0.2
        bits.append(f"50-day {'above' if e50 > e200 else 'below'} the 200-day")
    st = t.get("structure") or ""
    if "uptrend" in st:
        v += 0.3
        bits.append("higher highs & higher lows")
    elif "downtrend" in st:
        v -= 0.3
        bits.append("lower highs & lower lows")
    L["trend"] = {"v": _r(_clip(v)), "text": "; ".join(bits) or "no clear trend"}

    def mom(ret, rs, scale):
        if ret is None:
            return 0.0
        return math.tanh((0.6 * (rs if rs is not None else 0) + 0.4 * ret) / scale)
    L["momentum_week"] = {"v": _r(mom(t["ret_1w"], t["rs_1w"], 3)),
                          "text": f"{_sp(t['ret_1w'])} this week ({_sp(t['rs_1w'])} vs NIFTY)"}
    L["momentum_month"] = {"v": _r(mom(t["ret_1m"], t["rs_1m"], 8)),
                           "text": f"{_sp(t['ret_1m'])} this month ({_sp(t['rs_1m'])} vs NIFTY)"}

    def fv(f):
        if not f or f.get("label") == "unknown":
            return 0.0
        strength = 0.5 + 0.5 * min(abs(f.get("oi_pct") or 0) / 8, 1)
        val = f["tone"] * (0.5 if f["label"] == "flat OI" else strength)
        if abs(f.get("price_pct") or 0) < 0.3:
            val *= 0.5
        return val
    d, w = fut.get("day"), fut.get("week")
    f1, f5 = fv(d), fv(w) * (0.5 if (w or {}).get("rollover") else 1)
    words = []
    if d and d.get("label") != "unknown":
        words.append(f"{'today' if d.get('live') else 'last session'}: {d['label']} (price {_sp(d['price_pct'])}, OI {_sp(d['oi_pct'])})")
    if w:
        words.append(f"5 sessions: {w['label']} (price {_sp(w['price_pct'])}, OI {_sp(w['oi_pct'])})"
                     + (" — expiry rollover inside, read lightly" if w.get("rollover") else ""))
    L["futures_week"] = {"v": _r(_clip(0.5 * f1 + 0.5 * f5) if w else _clip(f1)), "text": "; ".join(words) or "futures data n/a"}
    L["futures_month"] = {"v": _r(_clip(f5) if w else 0.5 * _clip(f1)), "text": L["futures_week"]["text"]}

    v, bits = 0.0, []
    if t.get("buyers_pct") is not None:
        v += (t["buyers_pct"] / 100 - 0.5) * 2.4
        bits.append(f"buyers {t['buyers_pct']:.0f}% / sellers {100 - t['buyers_pct']:.0f}% of 10-day volume")
    lm = t.get("last_move_pct") or 0
    if (t.get("rvol") or 0) >= 1.5 and abs(lm) >= 0.5:
        v += 0.3 if lm > 0 else -0.3
        bits.append(f"volume {t['rvol']:.1f}× normal on a {'rise' if lm > 0 else 'fall'}")
    if deliv and deliv.get("pct") is not None and deliv.get("avg") is not None:
        if deliv["pct"] >= deliv["avg"] * 1.15 and abs(lm) >= 0.3:
            v += 0.2 if lm > 0 else -0.2
            bits.append(f"delivery {deliv['pct']:.0f}% vs {deliv['avg']:.0f}% usual — real {'buying' if lm > 0 else 'selling'}, not just intraday churn")
        else:
            bits.append(f"delivery {deliv['pct']:.0f}% (usual {deliv['avg']:.0f}%)")
    L["volume"] = {"v": _r(_clip(v)), "text": "; ".join(bits) or "volume data n/a"}

    v, bits = 0.0, []
    if opt:
        if opt.get("pcr") is not None:
            v += _clip((opt["pcr"] - 0.7) / 0.5) * 0.4
            bits.append(f"put/call OI {opt['pcr']:.2f}")
        if opt.get("writers") is not None:
            v += _clip(opt["writers"] * 10) * 0.6
            if abs(opt["writers"]) >= 0.01:
                bits.append("fresh put writing (traders selling puts = expect support)" if opt["writers"] > 0
                            else "fresh call writing (traders selling calls = expect a ceiling)")
        if opt.get("put_wall") and opt.get("call_wall"):
            bits.append(f"support {_f(opt['put_wall'])} · resistance {_f(opt['call_wall'])}")
    L["options"] = {"v": _r(_clip(v)), "text": "; ".join(bits) or "option data n/a"}

    p, hi20, lo20, hi52, lo52, rsi = t["price"], t["hi20"], t["lo20"], t["hi52"], t["lo52"], t.get("rsi")
    v, txt = 0.0, "inside its 20-day range"
    if p and hi20 and p >= hi20 * 0.995:
        v, txt = 0.6, f"breaking out above the 20-day high {_f(hi20)}"
    elif p and lo20 and p <= lo20 * 1.005:
        v, txt = -0.6, f"breaking down below the 20-day low {_f(lo20)}"
    if rsi is not None and rsi >= 78 and v > 0:
        v -= 0.3
        txt += f" — but RSI {rsi:.0f} is stretched, a pause is common"
    if rsi is not None and rsi <= 22 and v < 0:
        v += 0.3
        txt += f" — but RSI {rsi:.0f} is deeply oversold, a bounce is common"
    L["levels_week"] = {"v": _r(v), "text": txt}
    v, txt = 0.0, "mid-way in its 52-week range"
    if p and hi52 and p >= hi52 * 0.98:
        v, txt = 0.8, f"at a 52-week high ({_f(hi52)}) — no overhead sellers"
    elif p and hi52 and p >= hi52 * 0.93:
        v, txt = 0.4, f"within 7% of its 52-week high {_f(hi52)}"
    elif p and lo52 and p <= lo52 * 1.02:
        v, txt = -0.8, f"at a 52-week low ({_f(lo52)})"
    elif p and lo52 and p <= lo52 * 1.07:
        v, txt = -0.4, f"within 7% of its 52-week low {_f(lo52)}"
    L["levels_month"] = {"v": _r(v), "text": txt}

    L["sector"] = ({"v": _r(math.tanh(sector_rs / 2)), "text": f"sector {_sp(sector_rs)} vs NIFTY this week"}
                   if sector_rs is not None else {"v": 0.0, "text": "sector n/a"})
    return L


def _ranks(rows: list[dict], key) -> dict[str, float]:
    """Percentile rank (0…1) of key(row) across rows; missing values get the middle."""
    vals = [(r["symbol"], key(r)) for r in rows]
    have = sorted((v, sym) for sym, v in vals if v is not None)
    n = len(have)
    out = {sym: 0.5 for sym, _ in vals}
    for i, (v, sym) in enumerate(have):
        out[sym] = (i + 0.5) / n if n else 0.5
    return out


def month_model(rows: list[dict]) -> dict[str, dict]:
    """Cross-sectional month score (−100…+100) for the eligible stocks, with each input's rank."""
    getters = {"mom_12_1": lambda r: r["tech"].get("mom_12_1"),
               "futures": lambda r: (r["layers"].get("futures_week") or {}).get("v"),
               "pcr": lambda r: (r["opt"] or {}).get("pcr"),
               "adx": lambda r: r["tech"].get("adx")}
    ranks = {k: _ranks(rows, g) for k, g in getters.items()}
    tot = sum(MONTH_MODEL.values())
    out = {}
    for r in rows:
        sym = r["symbol"]
        rk = {k: ranks[k][sym] for k in MONTH_MODEL}
        sc = sum(MONTH_MODEL[k] * rk[k] for k in MONTH_MODEL) / tot
        out[sym] = {"score": int(round((sc - 0.5) * 200)), "ranks": {k: _r(v * 100, 0) for k, v in rk.items()}}
    return out


def move_quality(t: dict, fut: dict, side: str) -> dict:
    """HOW a weekly mover is moving: the 5-session futures buildup read for a gainer / loser."""
    w = fut.get("week") or fut.get("day") or {}
    lab = w.get("label")
    up = side == "up"
    table = {
        ("up", "long buildup"): ("good", "Fresh buying — new longs added in futures; the healthiest kind of rise"),
        ("up", "short covering"): ("ok", "Short covering — shorts buying back; fast, but can fade once they are done"),
        ("up", "short buildup"): ("warn", "Shorts are building into the rise — over the last year such gainers "
                                          "often gave back gains the next week"),
        ("up", "long unwinding"): ("warn", "Rising while longs exit — thin support under the move"),
        ("up", "flat OI"): ("ok", "Rising on existing positions — no fresh conviction either way"),
        ("down", "short buildup"): ("bad", "Fresh shorts — sellers adding positions; weakness tended to continue"),
        ("down", "long unwinding"): ("ok", "Longs exiting — profit-taking; selling can exhaust once they are out"),
        ("down", "long buildup"): ("warn", "Buyers adding on the fall — watch for a bounce"),
        ("down", "short covering"): ("warn", "Falling while shorts cover — selling pressure is thinning"),
        ("down", "flat OI"): ("ok", "Falling on existing positions — no fresh conviction either way"),
    }
    tone, text = table.get(("up" if up else "down", lab), ("ok", "Futures positioning unavailable"))
    if t.get("buyers_pct") is not None:
        text += f". Buyers took {t['buyers_pct']:.0f}% of the last 10 sessions' volume"
    return {"label": lab, "tone": tone, "text": text + "."}


_POS = re.compile(r"\b(bags?|wins?|won|order|contract|acquir\w*|upgrade\w*|buy rating|target (raised|hike)|beats?|"
                  r"record|surges?|jumps?|soars?|rall(y|ies)|profit (rises|jumps|up|grows)|approval|approved|"
                  r"launch\w*|expan\w*|buyback|bonus|dividend|highest|outperform\w*|strong)\b", re.I)
_NEG = re.compile(r"\b(downgrade\w*|sell rating|target cut|miss(es|ed)?|plunge\w*|slump\w*|tumbles?|crash\w*|probe|"
                  r"penalt\w*|fined?|raid\w*|fraud|resign\w*|default\w*|loss widens|weak\w*|pledge\w*|scrutin\w*|"
                  r"lawsuit|recall|warning|52-week low|slides?|falls?|drops?|sinks?|leak\w*|sebi order|orders passed|"
                  r"show cause|insolvency)\b", re.I)


def keyword_tone(news: list[dict], filings: list[dict]) -> int:
    """−1 / 0 / +1 from headline / filing words — the cautious fallback when the AI is unavailable
    (needs at least two more items one way than the other; only the AI gives ±2)."""
    t = 0
    for h in news + [{"title": f"{f['text']}", "reg": re.search(r"action\(s\)|orders passed", f["what"], re.I)}
                     for f in filings]:
        p, n = bool(_POS.search(h["title"])) and not h.get("reg"), bool(_NEG.search(h["title"])) or bool(h.get("reg"))
        t += (p and not n) - (n and not p)
    return 1 if t >= 2 else -1 if t <= -2 else 0


def _why_month(L: dict, mm: dict, side: str) -> str:
    rk = mm["ranks"]
    up = side == "up"
    bits = []
    m = rk.get("mom_12_1") or 50
    if (m >= 70) if up else (m <= 30):
        bits.append(f"{'one of the stronger' if up else 'one of the weaker'} 12-month performers in F&O")
    f = rk.get("futures") or 50
    if (f >= 65) if up else (f <= 35):
        bits.append(L["futures_week"]["text"].split(";")[-1].strip())
    p = rk.get("pcr") or 50
    if (p >= 65) if up else (p <= 35):
        bits.append("option writers favour " + ("support (high put/call)" if up else "a ceiling (low put/call)"))
    out = "; ".join(bits) or "a mix of the four inputs"
    return out[0].upper() + out[1:] + "."


# ── Build ─────────────────────────────────────────────────────────────────────

def _sessions(nifty: pd.DataFrame | None, today: date) -> list[date]:
    if nifty is not None and len(nifty):
        return [d.date() for d in nifty.index]
    out, d = [], today
    while len(out) < 30:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def load_track() -> dict | None:
    try:
        import json
        from pathlib import Path
        return json.loads(Path(TRACK_PATH).read_text())
    except Exception:
        return None


def build(now: datetime, session: str = "manual", use_ai: bool = True, news_fetch=stock_news) -> dict:
    t0 = time.time()
    today = now.date()
    # 1. Universe = stocks in the latest F&O bhavcopy (today's appears in the evening)
    fo_now, d_now = None, None
    for i in range(8):
        d = today - timedelta(days=i)
        if d.weekday() < 5 and (fo_now := fo_day(d)):
            d_now = d
            break
    if not fo_now:
        return {"kind": "stocks", "ok": False, "reason": "NSE F&O bhavcopy unavailable"}
    symbols = sorted(fo_now)
    px = prices(symbols)
    nifty = px.get("NIFTY")
    sessions = _sessions(nifty, today)
    prior = [s for s in sessions if s < d_now]
    d_old = prior[-5] if len(prior) >= 5 else None
    fo_old = fo_day(d_old) if d_old else None
    expired = ({f["expiry"] for s in (fo_old or {}).values() for f in s["fut"]} -
               {f["expiry"] for s in fo_now.values() for f in s["fut"]})
    rollover = bool(expired)

    open_now = now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 30)
    # today's Yahoo bar is still forming until the close
    partial = bool(nifty is not None and len(nifty) and nifty.index[-1].date() == today and
                   (now.hour, now.minute) < (15, 30))
    live = live_oi() if open_now else {}
    dh = delivery_history([s for s in sessions if s <= today])
    info = company_info()
    ban_day, banned = ban_list(sessions, today)
    filings = announcements(today)
    events = results_calendar(today)

    # 2. Per-stock facts
    rows: dict[str, dict] = {}
    for sym in symbols:
        df = px.get(sym)
        if df is None:
            continue
        t = tech(df, partial, nifty)
        if not t:
            continue
        dv = None
        if dh:
            last = dh[0][1].get(sym)
            hist = [m[sym]["pct"] for _, m in dh[1:] if sym in m and m[sym]["pct"] is not None]
            if last and last.get("pct") is not None:
                dv = {"pct": last["pct"], "avg": _r(sum(hist) / len(hist), 1) if hist else None,
                      "date": dh[0][0].isoformat()}
        fut = fut_flow(fo_now.get(sym), (fo_old or {}).get(sym), rollover, live.get(sym),
                       t["change_pct"] if open_now else None)
        opt = opt_flow(fo_now.get(sym), today)
        meta = info.get(sym) or {}
        rows[sym] = {"symbol": sym, "name": meta.get("name") or sym, "sector": meta.get("industry") or None,
                     "tech": t, "fut": fut, "opt": opt, "deliv": dv, "banned": sym in banned,
                     "event": events.get(sym), "filings": (filings.get(sym) or [])[:4]}

    n1w = _ret(nifty["Close"], 5) if nifty is not None else None
    by_sec: dict[str, list[float]] = {}
    for r in rows.values():
        if r["sector"] and r["tech"]["ret_1w"] is not None:
            by_sec.setdefault(r["sector"], []).append(r["tech"]["ret_1w"])
    sec_rs = {k: _r(sum(v) / len(v) - (n1w or 0)) for k, v in by_sec.items() if len(v) >= 3}
    for r in rows.values():
        r["layers"] = layers(r["tech"], r["fut"], r["opt"], r["deliv"], sec_rs.get(r["sector"]))
        r["eligible"] = bool(r["opt"] and r["opt"]["liquidity"] in ("A", "B") and not r["banned"])
    el = [r for r in rows.values() if r["eligible"]]

    # 3. Lists: month model (validated tilt) and this week's movers (descriptive)
    mm = month_model(el)
    for r in el:
        r["month"] = mm[r["symbol"]]
    by_m = sorted(el, key=lambda r: -r["month"]["score"])
    lists = {"month": {"up": [r["symbol"] for r in by_m[:LIST_N]],
                       "down": [r["symbol"] for r in by_m[::-1][:LIST_N]]}}
    by_w = sorted((r for r in el if r["tech"]["ret_1w"] is not None), key=lambda r: -r["tech"]["ret_1w"])
    lists["week"] = {"up": [r["symbol"] for r in by_w if r["tech"]["ret_1w"] > 0][:LIST_N],
                     "down": [r["symbol"] for r in by_w[::-1] if r["tech"]["ret_1w"] < 0][:LIST_N]}

    # 4. News: the listed stocks + liquid stocks with fresh material filings
    cands = [s for h in ("month", "week") for side in ("up", "down") for s in lists[h][side]]
    fresh = sorted((r for r in el if r["filings"]), key=lambda r: r["filings"][0]["date"], reverse=True)
    cands = list(dict.fromkeys(cands + [r["symbol"] for r in fresh]))[:NEWS_MAX]
    for sym in cands:
        rows[sym]["news"] = news_fetch(sym, rows[sym]["name"] if rows[sym]["name"] != sym else None)
    ai = {}
    if use_ai and cands:
        try:
            from modules import ai_engine
            ai = ai_engine.stock_notes(_ai_facts(rows, cands, n1w)) or {}
        except Exception as e:
            print(f"[WARN] stocks AI skipped: {e}")
    notes = ai.get("stocks") or {}
    for sym in cands:
        r = rows[sym]
        a = notes.get(sym) or {}
        tone, src = a.get("tone"), "ai"
        if not isinstance(tone, (int, float)):
            tone, src = keyword_tone(r.get("news") or [], r["filings"]), "keywords"
        r["news_tone"] = {"v": max(-2, min(2, int(round(tone)))), "source": src,
                          "n": len(r.get("news") or []) + len(r["filings"])}
        r["ai"] = {k: str(a.get(k) or "").strip() for k in ("why", "catalyst", "risk")} if a else None
    newsy = [rows[s] for s in cands if rows[s]["news_tone"]["v"] != 0 and rows[s]["news_tone"]["n"] > 0]
    lists["news"] = {
        "up": [r["symbol"] for r in sorted((r for r in newsy if r["news_tone"]["v"] > 0),
                                           key=lambda r: (-r["news_tone"]["v"], -(r["month"]["score"] if "month" in r else 0)))][:LIST_N],
        "down": [r["symbol"] for r in sorted((r for r in newsy if r["news_tone"]["v"] < 0),
                                             key=lambda r: (r["news_tone"]["v"], r["month"]["score"] if "month" in r else 0))][:LIST_N]}

    # 5. Detail for every listed stock
    picked = list(dict.fromkeys(s for h in lists.values() for side in h.values() for s in side))
    detail = {}
    for sym in picked:
        r = rows[sym]
        side_m = "up" if sym in lists["month"]["up"] else "down" if sym in lists["month"]["down"] else None
        side_w = "up" if sym in lists["week"]["up"] else "down" if sym in lists["week"]["down"] else None
        side_n = "up" if sym in lists["news"]["up"] else "down" if sym in lists["news"]["down"] else None
        detail[sym] = {
            **{k: r[k] for k in ("symbol", "name", "sector", "banned", "event", "filings")},
            "tech": r["tech"], "fut": r["fut"], "opt": r["opt"], "deliv": r["deliv"],
            "news": r.get("news") or [], "news_tone": r.get("news_tone"), "ai": r.get("ai"),
            "layers": r["layers"], "month": r.get("month"),
            "why_month": _why_month(r["layers"], r["month"], side_m) if side_m else None,
            "move": move_quality(r["tech"], r["fut"], side_w) if side_w else None,
            "ideas": {h: _idea_block(fo_now.get(sym), r, h, side, today) for h, side in
                      (("month", side_m), ("news", side_n)) if side},
        }

    universe = [{
        "symbol": r["symbol"], "sector": r["sector"], "price": r["tech"]["price"], "chg": r["tech"]["change_pct"],
        "w": r["tech"]["ret_1w"], "m": r["tech"]["ret_1m"], "month": (r.get("month") or {}).get("score"),
        "fut": (r["fut"].get("day") or {}).get("label"), "fut_oi": (r["fut"].get("day") or {}).get("oi_pct"),
        "fut5": (r["fut"].get("week") or {}).get("label"),
        "buyers": r["tech"]["buyers_pct"], "rvol": r["tech"]["rvol"], "deliv": (r["deliv"] or {}).get("pct"),
        "deliv_avg": (r["deliv"] or {}).get("avg"), "pcr": (r["opt"] or {}).get("pcr"),
        "liq": (r["opt"] or {}).get("liquidity"), "prem_cr": (r["opt"] or {}).get("premium_cr"),
        "lot": (r["opt"] or {}).get("lot"),
        "atm_cost": _r(((r["opt"] or {}).get("ce") or {}).get("close", 0) * ((r["opt"] or {}).get("lot") or 0), 0)
                    if (r["opt"] or {}).get("ce") else None,
        "banned": r["banned"], "event": (r["event"] or {}).get("date"),
    } for r in sorted(rows.values(), key=lambda r: -(r["tech"]["ret_1w"] or 0))]

    builds: dict[str, int] = {}
    for r in rows.values():
        lab = (r["fut"].get("day") or {}).get("label")
        if lab and lab != "unknown":
            builds[lab] = builds.get(lab, 0) + 1
    upcoming = sorted(({"symbol": s, **e} for s, e in events.items() if s in rows), key=lambda e: e["date"])[:40]
    try:
        from modules import event_playbook
        hol = [d for h in nse_data.get_trading_holidays() if (d := nse_data._parse_date(h["date"]))]
        playbook = event_playbook.build(now, rows, events, use_ai=use_ai, holidays=hol)
    except Exception as e:
        print(f"[WARN] event playbook skipped: {e}")
        playbook = None
    out = {
        "kind": "stocks", "schema": 1, "ok": True, "generated_at": now, "session": session,
        "as_of": {"prices": nifty.index[-1].date().isoformat() if nifty is not None else None,
                  "prices_live": partial, "fo": d_now.isoformat(), "fo_compare": d_old.isoformat() if d_old else None,
                  "delivery": dh[0][0].isoformat() if dh else None, "ban": ban_day.isoformat() if ban_day else None,
                  "live_oi": bool(live)},
        "market": {"nifty_1w": n1w, "nifty_1m": _ret(nifty["Close"], 21) if nifty is not None else None,
                   "nifty": _r(float(nifty["Close"].iloc[-1])) if nifty is not None else None,
                   "up_1w": sum(1 for r in rows.values() if (r["tech"]["ret_1w"] or 0) > 0), "total": len(rows),
                   "eligible": len(el), "buildup": builds,
                   "sectors": sorted(({"sector": k, "rs_1w": v, "n": len(by_sec[k])} for k, v in sec_rs.items()),
                                     key=lambda x: -(x["rs_1w"] or 0)),
                   "theme": (ai.get("theme") or "").strip() or None},
        "lists": lists, "stocks": detail, "universe": universe, "events": upcoming, "playbook": playbook,
        "banned": sorted(banned), "rollover": rollover, "track": load_track(),
        "ai_model": ai.get("model") if ai else None, "news_checked": len(cands),
        "model": {"month": MONTH_MODEL, "liquidity_cr": {"A": LIQ_A, "B": LIQ_B}},
        "runtime_s": round(time.time() - t0, 1),
    }
    print(f"[OK] stocks.build: {len(rows)} stocks, {len(el)} liquid, {len(picked)} listed, "
          f"{len(cands)} news checks, AI {'on' if ai else 'off'}, {out['runtime_s']}s")
    return out


def _idea_block(s: dict | None, r: dict, h: str, side: str, today: date) -> dict | None:
    """ATM option on an expiry with time for the move: month list ≥ 20 days, news ≥ 7 days."""
    o = idea(s, side, "month" if h == "month" else "week", today)
    if not o:
        return None
    t = r["tech"]
    inval = (t["lo20"] if side == "up" else t["hi20"]) if h == "month" else (t["lo5"] if side == "up" else t["hi5"])
    o["invalid"] = inval
    o["invalid_words"] = f"idea is wrong on a daily close {'below' if side == 'up' else 'above'} {_f(inval)}"
    if r.get("event") and r["event"]["date"] <= o["expiry"]:
        o["event_warning"] = (f"{r['event']['what']} on {r['event']['date']} — option premiums usually drop sharply "
                              "after results (IV crush); an option buyer needs a big move")
    return o


def _ai_facts(rows: dict, cands: list[str], n1w) -> dict:
    out = {"nifty_1w_pct": n1w, "stocks": {}}
    for sym in cands:
        r = rows[sym]
        t, d, w = r["tech"], r["fut"].get("day") or {}, r["fut"].get("week") or {}
        out["stocks"][sym] = {
            "name": r["name"], "sector": r["sector"], "ret_1w_pct": t["ret_1w"], "ret_1m_pct": t["ret_1m"],
            "momentum_12m_pct": t.get("mom_12_1"), "futures_today": d.get("label"), "futures_5d": w.get("label"),
            "buyers_pct_10d": t["buyers_pct"], "pcr": (r["opt"] or {}).get("pcr"),
            "upcoming_board_meeting": r["event"],
            "headlines": [f"{h['date']}: {h['title']} ({h['source']})" for h in r.get("news") or []],
            "nse_filings": [f"{f['date'][:10]} {f['what']}: {f['text']}" for f in r["filings"]],
        }
    return out


# ── Telegram (one short message after the 8:45 report) ───────────────────────

def _esc(s) -> str:
    import html
    return html.escape(str(s or ""), quote=False)


def telegram_summary(p: dict, n: int = 5) -> str:
    """Phone-sized: the month model's top / bottom 5, this week's top movers, the news movers."""
    st, L = p["stocks"], p["lists"]

    def table(syms: list[str]) -> str:
        rows = [(s, f"{st[s]['tech']['ret_1m']:+.1f}%" if st[s]["tech"].get("ret_1m") is not None else "n/a",
                 f"{st[s]['tech']['price']:,.0f}") for s in syms[:n] if s in st]
        if not rows:
            return "<i>none qualifies right now</i>"
        head = ("Stock", "1M", "Price")
        w = [max(len(r[i]) for r in rows + [head]) for i in range(3)]
        lines = [f"{r[0]:<{w[0]}}  {r[1]:>{w[1]}}  {r[2]:>{w[2]}}" for r in [head] + rows]
        return "<pre>" + _esc("\n".join(lines)) + "</pre>"

    when = p["generated_at"].strftime("%a %d %b") if hasattr(p["generated_at"], "strftime") else str(p["generated_at"])[:10]
    out = [f"📈 <b>F&amp;O stocks · {when}</b>"]
    if (p.get("market") or {}).get("theme"):
        out.append(f"<i>{_esc(p['market']['theme'][:220])}</i>")
    out += ["", "🟢 <b>Likely to beat the market this month</b>", table(L["month"]["up"]),
            "🔴 <b>Likely to lag this month</b>", table(L["month"]["down"])]
    wk = [f"{s} {st[s]['tech']['ret_1w']:+.1f}%" for s in L["week"]["up"][:3] if s in st]
    if wk:
        out.append("🔥 Up most this week: " + _esc(", ".join(wk)))
    news = []
    for side, arrow in (("up", "↑"), ("down", "↓")):
        for s in L["news"][side][:2]:
            d = st.get(s) or {}
            what = ((d.get("ai") or {}).get("catalyst") or (d.get("filings") or [{}])[0].get("what")
                    or (d.get("news") or [{}])[0].get("title") or "")
            if len(what) > 60:
                what = what[:60].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"
            news.append(f"{arrow} {s}" + (f" — {what}" if what else ""))
    if news:
        out += ["📰 <b>News movers</b>"] + [_esc(x) for x in news]
    try:
        from modules import event_playbook
        gen = p["generated_at"]
        ev = event_playbook.telegram_lines(p.get("playbook"), today=gen.date() if hasattr(gen, "date") else None)
    except Exception as e:
        print(f"[WARN] playbook lines: {e}")
        ev = []
    if ev:
        out += [""] + ev
    track = ((p.get("track") or {}).get("month_model") or {})
    edge = (f"past year: top beat bottom by {track['spread_avg']:+.1f}%/month, {track['spread_pos_pct']}% of months"
            if track.get("spread_avg") is not None else "a tilt, not a trade signal")
    out.append(f"<i>Month list = {edge}. Liquid options only. Event moves are the usual direction, not a "
               "forecast — trade the chart after the news.</i>")
    return "\n".join(out)
