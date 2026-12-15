"""Groww login renewal (06:00 reset) and fallback to research data, Telegram noise rules, and the risk wording
(14 Dec fixes, docs/SETUP_GUIDE.md)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from engine import risk
from engine.clock import IST
from engine.db.memstore import MemoryStore
from engine.market_data import providers as provmod
from engine.market_data.providers import groww as gw
from engine.market_data.providers.base import Capabilities, Provider, ProviderError
from engine.structure.zones import Zone
from engine.types import DataStatus
from tests.qengine.test_service import FakeHistory, _service
from tests.qengine import synth


@pytest.fixture(autouse=True)
def _dry(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "1")


class GErr(Exception):
    """Shape of growwapi's exceptions: message + .code."""

    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


# ── Groww: token reset at 06:00, clear errors, probe ─────────────────────────

class FakeApi:
    def __init__(self, n, fail=None):
        self.n, self.fail = n, fail

    def get_quote(self, **kw):
        if self.fail:
            raise self.fail
        return {"last_price": 25000.0 + self.n, "last_trade_time": None, "ohlc": {}}


def _groww(monkeypatch, start, logins):
    clock = {"t": start}
    monkeypatch.setattr(gw, "ist_now", lambda: clock["t"])
    monkeypatch.setattr(gw, "RELOGIN_EVERY_S", 0)

    def fake_login(self):
        nxt = logins.pop(0)
        if isinstance(nxt, Exception):
            self.auth_error = gw.explain(nxt, "login")
            raise ProviderError(self.auth_error) from nxt
        self._token_at, self.auth_error = clock["t"], None
        return nxt

    monkeypatch.setattr(gw.GrowwProvider, "_login", fake_login)
    return gw.GrowwProvider(), clock


def test_groww_logs_in_again_after_the_0600_reset(monkeypatch):
    p, clock = _groww(monkeypatch, datetime(2026, 12, 14, 5, 50, tzinfo=IST), [FakeApi(1), FakeApi(2)])
    assert p.quote("NIFTY").price == 25001.0
    assert not p.token_expired()
    clock["t"] = datetime(2026, 12, 14, 6, 5, tzinfo=IST)
    assert p.token_expired()
    assert p.quote("NIFTY").price == 25002.0                       # renewed with a fresh login
    assert not p.token_expired()


def test_groww_unapproved_key_after_reset_is_explained_not_crashed(monkeypatch):
    refused = GErr("Authorisation failed. Your API token does not have the required permissions.", "403")
    p, clock = _groww(monkeypatch, datetime(2026, 12, 14, 5, 0, tzinfo=IST), [FakeApi(1), refused, refused])
    clock["t"] = datetime(2026, 12, 14, 7, 0, tzinfo=IST)
    q = p.quote("NIFTY")
    assert q.price is None and q.status is DataStatus.UNAVAILABLE
    assert "approve today's API key" in p.auth_error and "06:00" in p.auth_error
    with pytest.raises(ProviderError):
        p.probe()


def test_groww_probe_says_market_data_is_not_enabled(monkeypatch):
    forbidden = GErr("Access forbidden for this request.", "403")
    p, _ = _groww(monkeypatch, datetime(2026, 12, 14, 10, 0, tzinfo=IST), [FakeApi(1, fail=forbidden)])
    with pytest.raises(ProviderError, match="market data is not enabled"):
        p.probe()


def test_select_falls_back_to_research_data_when_live_provider_fails(monkeypatch):
    class LoginOkNoData(Provider):
        id = "groww"
        caps = Capabilities(live_quotes=True, intraday_history=True, option_chain=True)

        def probe(self):
            raise ProviderError("Groww market data is not enabled on this account (403)")

    real = provmod.make

    def fake_make(name):
        if name == "groww":
            return LoginOkNoData()
        if name == "kite":
            raise RuntimeError("SDK blew up")                 # not a ProviderError: must not crash the engine
        return real(name)

    monkeypatch.setattr(provmod, "make", fake_make)
    for name in ("groww", "kite"):
        live, hist, chain, notes = provmod.select(name, log=lambda *a: None)
        assert live is None and hist.id == "yahoo" and chain.id == "nse_public"
        assert "research mode" in notes[0] and "switches to live data by itself" in notes[0]


# ── engine: switch to live data when it works, back to research when it fails ─

class FakeLive(Provider):
    id = "groww"
    caps = Capabilities(live_quotes=True)

    def __init__(self, ok=True):
        self.ok = ok

    def probe(self):
        if not self.ok:
            raise ProviderError("Groww refused the login (403): approve today's API key")

    def quote(self, instrument):
        from engine.types import Quote
        return Quote(instrument, 25000.0, self.id, DataStatus.LIVE, datetime.now(IST))

    def start_stream(self, instruments, on_tick):
        return False

    def stream_alive(self):
        return None

    def stop_stream(self):
        pass


def test_engine_attaches_live_after_approval_and_detaches_when_it_fails(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    from engine.service import runner
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    svc._injected = False
    svc.cfg.provider = "groww"
    b5, h1, d1 = synth.history(30)
    made = {"live": FakeLive(ok=False)}
    monkeypatch.setattr(runner, "make_provider",
                        lambda n: made["live"] if n == "groww" else FakeHistory(b5, h1, d1))

    t = datetime(2026, 12, 10, 8, 40, tzinfo=IST)
    svc.live_check(t, "closed")                                 # not approved yet → stays research, one nudge
    assert svc.live is None and "approve" in svc.health["live_error"]
    nudges = [k for k in store.alerts if k.startswith("live|missing|")]
    assert len(nudges) == 1
    svc.timers.clear()
    svc.live_check(t + timedelta(minutes=5), "closed")
    assert len([k for k in store.alerts if k.startswith("live|missing|")]) == 1   # once a day

    made["live"] = FakeLive(ok=True)                            # approved on the Groww website
    svc.timers.clear()
    svc.live_check(t + timedelta(minutes=10), "closed")
    assert svc.live is made["live"] and svc.mode == "live" and svc.hub.live is made["live"]
    assert "live|on|20261210" in store.alerts                   # answers the morning nudge

    made["live"].ok = False                                     # token refused later (e.g. next 06:00)
    made["live"].auth_error = "expired"
    svc.timers.clear()
    svc.live_check(datetime(2026, 12, 10, 10, 0, tzinfo=IST), "open")
    assert svc.live is None and svc.mode == "research" and svc.hub.live is None


# ── Telegram noise ───────────────────────────────────────────────────────────

def _zone(zid, lo, hi):
    return Zone(id=zid, instrument="NIFTY", lo=lo, hi=hi, evidence=[], score=90, grade="strong", role="support")


def test_zone_alerts_once_per_area_capped_and_not_on_stale_data(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=IST)
    svc.hub.sync_history("NIFTY", now, full=True)
    svc.cycle(now, force=True)
    ctx = svc.ctxs["NIFTY"]
    base = ctx.price
    store.alerts.clear()                                        # the set-up cycle may alert on the synthetic zones
    store.set_state("zone_alert_areas", None)

    def zone_alerts():
        return [k for k in store.alerts if k.startswith("zone|")]

    ctx.status = DataStatus.HISTORICAL                          # pre-09:30 frames: recorded, not announced
    ctx.zones = {**ctx.zones, "support": [_zone("Z0", base - 5, base + 5)], "resistance": []}
    svc._zone_alerts("NIFTY", ctx, now)
    assert zone_alerts() == [] and "Z0" in store.zones

    ctx.status = DataStatus.LIVE
    for i, zid in enumerate(["A", "B", "C"]):                    # same area, the id drifts every bar
        ctx.zones = {**ctx.zones, "support": [_zone(zid, base - 5 + i, base + 5 + i)], "resistance": []}
        svc._zone_alerts("NIFTY", ctx, now + timedelta(minutes=5 * i))
    assert len(zone_alerts()) == 1

    for j in range(1, 6):                                       # five new areas as price travels: cap 3 / day
        ctx.price = base + 300 * j
        ctx.zones = {**ctx.zones, "support": [_zone(f"N{j}", ctx.price - 5, ctx.price + 5)], "resistance": []}
        svc._zone_alerts("NIFTY", ctx, now + timedelta(minutes=30 + j))
    assert len(zone_alerts()) == 3


def test_data_quality_alerts_only_for_a_degrading_live_feed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    t = datetime(2026, 12, 10, 9, 30, tzinfo=IST)

    def data_alerts():
        return sorted(k for k in store.alerts if k.startswith("data|"))

    svc._data_alert("NIFTY", "HISTORICAL", "LIVE", t)          # the normal morning switch
    assert data_alerts() == []
    svc._data_alert("NIFTY", "LIVE", "UNAVAILABLE", t + timedelta(minutes=10))
    svc._data_alert("NIFTY", "UNAVAILABLE", "LIVE", t + timedelta(minutes=11))
    svc._data_alert("NIFTY", "LIVE", "UNAVAILABLE", t + timedelta(minutes=15))   # flapping: within 30 min
    assert len(data_alerts()) == 2                             # one loss + one recovery


# ── risk wording ─────────────────────────────────────────────────────────────

def test_refusal_names_the_daily_loss_allowance_when_that_is_the_limit():
    cfg = risk.RiskConfig(capital=100000, risk_pct=2.6, max_daily_loss_pct=3.0)
    contract = {"model": {"entry_premium": 160.0, "premium_at_stop": 131.0, "premium_at_t1": 230.0}}
    fresh = risk.check(cfg, risk.DayState(date="2026-12-10"), "NIFTY", contract, 65, 2.0)
    assert fresh["ok"] and fresh["lots"] == 1
    after_loss = risk.check(cfg, risk.DayState(date="2026-12-10", realized=-1500.0), "NIFTY", contract, 65, 2.0)
    assert not after_loss["ok"]
    why = " ".join(after_loss["reasons"])
    assert "DAILY LOSS ALLOWANCE" in why and "₹1,500 left" in why and "per-trade budget" not in why


# ── 14 Dec market open: stale price, pre-open IV baseline, "connected" after a restart ──────────────

def test_connected_reply_answers_a_nudge_sent_by_the_previous_engine_process(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    from engine.service import runner
    store = MemoryStore()
    store.put_alert("live|missing|20261214", "feed", "GROWW NOT CONNECTED", "sent")   # before the restart
    svc = _service(monkeypatch, store)
    svc._injected = False
    svc.cfg.provider = "groww"
    b5, h1, d1 = synth.history(30)
    monkeypatch.setattr(runner, "make_provider", lambda n: FakeLive(ok=True) if n == "groww" else FakeHistory(b5, h1, d1))
    t = datetime(2026, 12, 14, 9, 1, tzinfo=IST)
    svc.live_check(t, "preopen")
    assert svc.mode == "live" and "live|on|20261214" in store.alerts
    del store.alerts["live|on|20261214"]
    svc.live_check(t + timedelta(minutes=1), "preopen")
    assert "live|on|20261214" not in store.alerts                  # checked once a day


def test_no_connected_reply_without_a_nudge(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    from engine.service import runner
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    svc._injected = False
    svc.cfg.provider = "groww"
    b5, h1, d1 = synth.history(30)
    monkeypatch.setattr(runner, "make_provider", lambda n: FakeLive(ok=True) if n == "groww" else FakeHistory(b5, h1, d1))
    svc.live_check(datetime(2026, 12, 14, 7, 0, tzinfo=IST), "closed")
    assert svc.mode == "live" and not [k for k in store.alerts if k.startswith("live|")]


def test_iv_alert_baseline_ignores_the_pre_open_chain(monkeypatch, tmp_path):
    """Options do not trade in the pre-open: an IV from the previous close against today's spot is no baseline
    (14 Dec: a false "NIFTY IV CRUSH -4.1 pts" at 09:16)."""
    monkeypatch.chdir(tmp_path)
    from engine.service import runner
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    day = datetime(2026, 12, 14, tzinfo=IST)

    class Ch:
        spot, expiry, legs, received_at = 25900.0, "2026-12-15", [1], day

    ivs = iter([23.1, 19.0, 19.2, 15.0])

    def analyse(ch, spot, now, *a, first_today=None, **k):
        iv = next(ivs)
        return {"t": now.isoformat(), "atm_iv": iv, "status": "LIVE", "rows": [], "oi_moves": [],
                "iv_change_day": round(iv - first_today["atm_iv"], 2) if first_today else None}

    monkeypatch.setattr(svc.hub, "chain", lambda *a, **k: Ch())
    monkeypatch.setattr(svc.hub, "expiries", lambda *a, **k: [])
    monkeypatch.setattr(svc.hub, "frames", lambda *a, **k: type("F", (), {"df": lambda self, tf: None})())
    monkeypatch.setattr(runner.oa, "analyse", analyse)
    monkeypatch.setattr(runner.oa, "metrics_row", lambda a: {})
    monkeypatch.setattr(store, "put_chain", lambda *a, **k: None)
    monkeypatch.setattr(store, "put_option_metrics", lambda *a, **k: None)
    svc.ctxs.clear()
    iv_alerts = lambda: [k for k in store.alerts if k.startswith("iv|")]
    for hh, mm in ((9, 5), (9, 16), (9, 21)):
        svc._refresh_chain("NIFTY", day.replace(hour=hh, minute=mm), None)
        assert not iv_alerts()
    assert svc.opt_first["NIFTY"]["atm_iv"] == 19.2              # first settled chain after the open
    svc._refresh_chain("NIFTY", day.replace(hour=9, minute=40), None)
    assert iv_alerts() == ["iv|NIFTY|20261214|CRUSH"]            # a real move from the settled baseline


def test_price_follows_ticks_between_5min_evaluations(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=IST)
    svc.hub.sync_history("NIFTY", now, full=True)
    svc.cycle(now, force=True)
    s = svc.states["NIFTY"]
    p0, prev = s["price"], s.get("prev_close")
    svc.hub.last_tick["NIFTY"] = (now + timedelta(minutes=2), p0 + 40)
    svc._tick_prices()
    assert s["price"] == round(p0 + 40, 2)
    if prev:
        assert s["change_pct"] == round((p0 + 40 - prev) / prev * 100, 2)
    assert svc.heartbeat()["instruments"]["NIFTY"]["price"] == round(p0 + 40, 2)
    svc.hub.last_tick["NIFTY"] = (now + timedelta(minutes=1), 1.0)   # older than the price shown: ignored
    svc._tick_prices()
    assert s["price"] == round(p0 + 40, 2)


def test_before_0930_the_decision_says_it_waits_for_candles_not_research_mode(monkeypatch, tmp_path):
    """09:16 on a live feed: the newest closed candle is the previous session's (HISTORICAL), which is the
    normal wait for today's first candles, not "research mode"."""
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    svc = _service(monkeypatch, store)
    b5, _, _ = synth.history(30)
    nxt = b5.index[-1].date() + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    now = datetime(nxt.year, nxt.month, nxt.day, 9, 16, tzinfo=IST)
    svc.hub.sync_history("NIFTY", now, full=True)
    svc.cycle(now, force=True)
    d = svc.states["NIFTY"]["decision"]
    assert svc.states["NIFTY"]["status"] == "HISTORICAL"
    assert d["headline"] == "NO TRADE — waiting for the first candles (09:30)"
    gate = next(g for g in d["gates"] if g["gate"] == "DATA QUALITY")
    assert "09:30" in gate["detail"] and "research" not in gate["detail"]


# ── 14 Dec: option bid/ask from Groww's market depth ─────────────────────────

def test_groww_bid_ask_come_from_depth_when_the_flat_fields_are_null():
    q = {"bid_price": None, "offer_price": None, "last_price": 103.8,
         "depth": {"buy": [{"price": 106.1, "quantity": 130}, {"price": 106.05, "quantity": 65}],
                   "sell": [{"price": 0, "quantity": 0}, {"price": 106.35, "quantity": 260}]}}
    assert gw.top_of_book(q) == (106.1, 106.35)                       # empty level skipped
    assert gw.top_of_book({"bid_price": 10.0, "offer_price": 10.5}) == (10.0, 10.5)
    assert gw.top_of_book({"depth": {}}) == (None, None)


def test_groww_chain_quotes_open_position_strikes_too(monkeypatch):
    from engine.types import Quote
    p = gw.GrowwProvider.__new__(gw.GrowwProvider)
    strikes = {str(s): {"CE": {"trading_symbol": f"N{s}CE", "ltp": 10.0}, "PE": {"trading_symbol": f"N{s}PE", "ltp": 10.0}}
               for s in range(25500, 26501, 50)}
    p._call = lambda fn, what: {"underlying_ltp": 25950.0, "strikes": strikes}
    p.api = None
    p.lot_size = lambda u, e: 65
    asked = []

    def quote(instrument, sym, exch, seg):
        asked.append(sym)
        return Quote(instrument, 11.0, "groww", DataStatus.LIVE, datetime.now(IST), bid=10.9, ask=11.1)

    p.quote = quote
    ch = p.option_chain("NIFTY", "2026-12-15", extra_strikes=[25600.0])
    assert "N25600CE" in asked and "N25600PE" in asked                # 350 points away: still quoted
    assert ch.leg(25600, "CE").bid == 10.9 and ch.leg(25950, "PE").ask == 11.1
    assert ch.lot == 65 and len(asked) == 12                          # ATM±2 (10) + the open strike (2)


def test_futures_oi_series_survives_a_restart(monkeypatch, tmp_path):
    """The OI strategies need ≥ 6 futures OI samples; a restart used to start the series from empty."""
    monkeypatch.chdir(tmp_path)
    store = MemoryStore()
    day = datetime(2026, 12, 14, 9, 15, tzinfo=IST)
    for i in range(8):
        store.put_futures("NIFTY", {"t": (day + timedelta(minutes=i)).isoformat(), "price": 26000.0 + i, "oi": 180000 + i})
    store.put_futures("NIFTY", {"t": (day - timedelta(days=3)).isoformat(), "price": 1.0, "oi": 1})   # another day
    svc = _service(monkeypatch, store)
    svc._seed_futures(day + timedelta(minutes=40))
    assert len(svc.fut_series["NIFTY"]) == 8 and svc.fut_series["NIFTY"][-1]["price"] == 26007.0
    svc.fut_series["NIFTY"].append({"t": (day + timedelta(minutes=41)).isoformat(), "price": 1, "oi": 1})
    svc._seed_futures(day + timedelta(minutes=42))                  # once a day: no reload over live samples
    assert len(svc.fut_series["NIFTY"]) == 9


def test_restart_retries_the_start_when_the_supervisor_says_wait(monkeypatch):
    """14 Dec: a quick stop → start hit the supervisor's 3 s spacing (429) and left the engine STOPPED."""
    import argparse
    from engine import cli
    answers = [(429, {"error": "engine.start: too many requests — wait a moment"})] * 2 + [(200, {"pid": 42})]
    calls = []
    monkeypatch.setattr(cli, "sup_alive", lambda: True)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli, "control", lambda *a, **k: calls.append(a) or answers.pop(0))
    assert cli.cmd_start(argparse.Namespace(foreground=False)) == 0 and len(calls) == 3
