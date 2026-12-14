"""CLI config overlay, control API security, liveness-relevant heartbeat fields, publisher behaviour."""

from __future__ import annotations

import json
import socket
import time
import tomllib

import pytest
import requests

from engine import cli
from engine.service.control import LOOPBACK, ControlServer
from engine.service.publisher import Publisher


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeService:
    def __init__(self):
        self.paused = False
        self.events = [{"t": "2026-12-10T10:00:00+05:30", "kind": "SETUP", "text": "x"}]
        self.last_doc = {"kind": "engine"}

    def heartbeat(self):
        return {"kind": "engine_heartbeat", "state": "running", "paused": self.paused}

    def set_paused(self, on, by):
        self.paused = on

    def publish_now(self):
        return {"local": {"last_ok": 1}}

    def telegram_test(self):
        return True, None

    def reload_config(self):
        return True, None


def test_control_api_is_loopback_only_and_needs_token(monkeypatch):
    monkeypatch.setenv("ENGINE_CONTROL_TOKEN", "secret-token")
    svc = FakeService()
    port = _free_port()
    srv = ControlServer(svc, port)
    assert srv.start()
    try:
        assert srv.httpd.server_address[0] == LOOPBACK == "127.0.0.1"
        base = f"http://127.0.0.1:{port}"
        assert requests.get(f"{base}/status", timeout=3).json()["state"] == "running"
        assert requests.post(f"{base}/pause", timeout=3).status_code == 401
        assert requests.post(f"{base}/pause", headers={"X-Engine-Token": "wrong"}, timeout=3).status_code == 401
        r = requests.post(f"{base}/pause", headers={"X-Engine-Token": "secret-token"}, timeout=3)
        assert r.status_code == 200 and svc.paused
        requests.post(f"{base}/resume", headers={"X-Engine-Token": "secret-token"}, timeout=3)
        assert not svc.paused
        assert requests.get(f"{base}/events", timeout=3).json()["events"][0]["kind"] == "SETUP"
    finally:
        srv.stop()


def test_control_api_refuses_post_without_configured_token(monkeypatch):
    monkeypatch.delenv("ENGINE_CONTROL_TOKEN", raising=False)
    port = _free_port()
    srv = ControlServer(FakeService(), port)
    assert srv.start()
    try:
        assert requests.post(f"http://127.0.0.1:{port}/pause", headers={"X-Engine-Token": ""}, timeout=3).status_code == 401
    finally:
        srv.stop()


def test_parse_value_and_toml_roundtrip():
    assert cli.parse_value("1.5") == 1.5 and cli.parse_value("3") == 3 and cli.parse_value("true") is True
    assert cli.parse_value("NIFTY,SENSEX") == ["NIFTY", "SENSEX"] and cli.parse_value("groww") == "groww"
    d = {"risk": {"capital": 150000, "risk_pct": 1.0, "min_rr": 2}, "telegram": {"commands": False},
         "strategies": {"enabled": ["A", "B"]}, "engine": {"provider": "groww"}}
    assert tomllib.loads(cli.toml_dump(d)) == d


def test_config_set_validates_before_writing(tmp_path, monkeypatch):
    from engine import config
    local = tmp_path / "engine.local.toml"
    monkeypatch.setattr(config, "LOCAL", local)
    cli.local_set("risk.capital", 150000)
    assert tomllib.loads(local.read_text())["risk"]["capital"] == 150000
    assert config.load(local=local).risk.capital == 150000
    with pytest.raises(SystemExit):
        cli.local_set("risk.risk_pct", 50)          # outside the allowed range → refused, file unchanged
    assert "risk_pct" not in tomllib.loads(local.read_text())["risk"]
    with pytest.raises(SystemExit):
        cli.local_set("engine.instruments", ["NIFTY", "BANKNIFTY"])   # out of scope


def test_env_write_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ENV", tmp_path / ".env")
    cli.env_write({"WEB_INGEST_TOKEN": "abc123456"})
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    assert cli.env_read()["WEB_INGEST_TOKEN"] == "abc123456"
    assert "abc123456" not in cli.mask("WEB_INGEST_TOKEN", "abc123456")


def test_publisher_background_newest_wins_and_strips_capital(monkeypatch):
    sent = []

    def fake_post(self, url, doc, attempts=3):
        sent.append((url, doc))
        return True, None

    monkeypatch.setattr(Publisher, "_post", fake_post)
    p = Publisher("http://127.0.0.1:1/api/ingest", "https://example.test/api/ingest", "t", log=lambda *_: None)
    doc = {"kind": "engine", "instruments": {}, "risk": {"budget": 200, "config": {"capital": 20000}, "ok": False}}
    p.publish(doc)
    p.flush(5)
    time.sleep(0.2)
    hosted = [d for u, d in sent if "example.test" in u][-1]
    local = [d for u, d in sent if "127.0.0.1" in u][-1]
    assert "capital" not in json.dumps(hosted) and "budget" not in json.dumps(hosted)
    assert local["risk"]["budget"] == 200
    assert p.health()["hosted"]["last_ok"] is not None


def test_telegram_commands_owner_only(monkeypatch):
    from engine.service.tgbot import CommandBot
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111,222")

    class Store:
        def get_state(self, k, d=None):
            return d

        def set_state(self, k, v):
            pass

    svc = FakeService()
    svc.store = Store()
    svc.states = {"NIFTY": {"price": 25722.4, "zones": {"support": [{"lo": 25672, "hi": 25738, "why": "PDL"}],
                                                         "resistance": [], "far": {"resistance": "none near"}},
                            "decision": {"headline": "WAIT", "signals": []}}}
    svc.heartbeat = lambda: {"state": "running", "paused": svc.paused, "mode": "research", "provider": "groww",
                             "market_phase": "post", "instruments": {"NIFTY": {"price": 25722.4, "data_status": "DELAYED"}}}
    bot = CommandBot(svc, "token")
    assert "Only the owner" in bot.handle("/pause", "222") and not svc.paused
    assert "Paused" in bot.handle("/pause", "111") and svc.paused
    assert "ENGINE STATUS" in bot.handle("/status", "222")
    assert "25,672" in bot.handle("/levels NIFTY", "222")
    assert bot.handle("/unknown", "111") is None
