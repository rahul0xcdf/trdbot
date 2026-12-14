"""Reversal confirmation (all six price conditions required; false reversal → INVALIDATED) and the
supervisor's security rules (loopback only, token, Origin, allowlist, rate limit)."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from types import SimpleNamespace

import pandas as pd
import pytest

from engine.clock import IST
from engine.strategies.reversal_confirm import ReversalConfirmation


def _bars(rows, start="2026-12-10 09:15"):
    idx = pd.date_range(start, periods=len(rows), freq="5min", tz=IST)
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx).assign(Volume=0.0)


def _ctx(rows, sweep_i=6, vwap=25010.0, choch=True):
    today = _bars(rows)
    zone = SimpleNamespace(id="NIF-z1", lo=24940.0, hi=24960.0, score=60, why="PDL, swing_1h; 3 reactions",
                           created_at="2026-12-09T15:00:00+05:30", mid=24950.0)
    res = SimpleNamespace(id="NIF-r1", lo=25150.0, hi=25170.0, score=55, why="PDH", created_at="2026-12-09T12:00:00+05:30",
                          mid=25160.0)
    sw_t = today.index[sweep_i].isoformat()
    events = [{"t": sw_t, "event": "sweep", "side": "sell_side", "level": 24945.0, "pool": "PDL", "extreme": 24930.0,
               "words": "swept sell-side liquidity below PDL 24,945 and closed back above"}]
    s5 = SimpleNamespace(events=[{"t": today.index[sweep_i + 2], "kind": "CHoCH", "dir": "up", "level": 24990.0}] if choch else [])
    return SimpleNamespace(instrument="NIFTY", t=today.index[-1] + pd.Timedelta(minutes=5), today5=today,
                           price=float(today["Close"].iloc[-1]), atr_d=250.0, buf=lambda: 5.0, vwap_now=vwap,
                           zones={"zones": [zone, res]}, liquidity={"events": events}, struct={"5m": s5, "15m": None},
                           indicators={"rvol_5m": None}, futures_oi=None, options=None)


DOWN_THEN_REVERSE = [  # 09:15 … falling into the 24,940–24,960 demand zone, sweep at bar 6, reversal
    (25100, 25105, 25060, 25070), (25070, 25075, 25030, 25040), (25040, 25045, 25000, 25010),
    (25010, 25015, 24980, 24990), (24990, 24995, 24965, 24970), (24970, 24975, 24950, 24955),
    (24955, 24958, 24930, 24952),   # sweep below 24,945 and close back above (upper half)
    (24952, 24985, 24950, 24980), (24980, 25000, 24975, 24995), (24995, 25005, 24990, 25000),
    (25000, 25040, 24998, 25036),   # strong bullish close above VWAP 25,010
]


def test_bullish_reversal_confirmed_only_with_all_price_conditions():
    rows = DOWN_THEN_REVERSE + [(25036, 25060, 25030, 25058)] * 3          # → last bar after 10:00 (entry window)
    ctx = _ctx(rows)
    out = ReversalConfirmation().evaluate(ctx)
    bull = next(s for s in out if s.direction == "BULLISH")
    assert bull.stage == "CONFIRMED", bull.trigger
    assert bull.stop["price"] < 24930 and bull.entry == rows[-1][3]
    assert all(c["done"] for c in bull.confirmation)
    assert any("volume: unavailable" in r for r in bull.reasons)          # evidence says what is missing


def test_missing_vwap_reclaim_or_structure_keeps_it_developing():
    rows = DOWN_THEN_REVERSE + [(25036, 25060, 25030, 25058)] * 3
    no_vwap = ReversalConfirmation().evaluate(_ctx(rows, vwap=25100.0))
    assert next(s for s in no_vwap if s.direction == "BULLISH").stage == "DEVELOPING"
    no_choch = ReversalConfirmation().evaluate(_ctx(rows, choch=False))
    s = next(s for s in no_choch if s.direction == "BULLISH")
    assert s.stage == "DEVELOPING" and "structure break" in s.trigger


def test_false_reversal_is_invalidated():
    rows = DOWN_THEN_REVERSE + [(25036, 25040, 24900, 24905)] + [(24905, 24910, 24880, 24890)] * 2
    s = next(x for x in ReversalConfirmation().evaluate(_ctx(rows)) if x.direction == "BULLISH")
    assert s.stage == "INVALIDATED" and "false reversal" in s.trigger


# ── supervisor ────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def sup(monkeypatch):
    monkeypatch.setenv("ENGINE_CONTROL_TOKEN", "tok-123")
    from engine.service.supervisor import Supervisor
    s = Supervisor(_free_port(), autostart=False, log=lambda *_: None)
    assert s.serve()
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


def _req(sup, method, path, body=None, token="tok-123", origin=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["X-Engine-Token"] = token
    if origin:
        h["Origin"] = origin
    r = urllib.request.Request(f"http://127.0.0.1:{sup.port}{path}", method=method,
                               data=json.dumps(body or {}).encode() if method == "POST" else None, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_supervisor_is_loopback_only_and_needs_token_and_local_origin(sup):
    assert sup.httpd.server_address[0] == "127.0.0.1"
    code, body = _req(sup, "GET", "/status", token=None)
    assert code == 200 and body["engine"]["state"] in ("stopped", "unreachable")
    assert _req(sup, "POST", "/pause", token=None)[0] == 401
    assert _req(sup, "POST", "/pause", token="wrong")[0] == 401
    assert _req(sup, "POST", "/pause", origin="https://evil.example")[0] == 403
    assert _req(sup, "GET", "/status", origin="https://evil.example")[0] == 403


def test_supervisor_allowlist_validation_and_rate_limit(sup):
    code, body = _req(sup, "POST", "/config", {"key": "engine.provider", "value": "kite"})
    assert code == 400 and "cannot be changed" in body["error"]
    code, body = _req(sup, "POST", "/report", {"kind": "rm -rf"})
    assert code == 400
    assert _req(sup, "POST", "/strategies", {"id": "NOT_A_STRATEGY", "enabled": True})[0] == 400
    assert _req(sup, "POST", "/no/such/op")[0] == 404
    first = _req(sup, "POST", "/publish")[0]
    assert first in (200, 503)                     # engine not running → 503 from the proxy
    assert _req(sup, "POST", "/publish")[0] == 429
