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
