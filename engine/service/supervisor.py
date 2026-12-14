"""
Supervisor — the always-on local process that owns the engine (`./trdbot up`).

Why: the engine's own control API disappears when the engine stops, so nothing could START it from the
website. The supervisor is small, starts in a second, and exposes an ALLOWLIST of operations on
127.0.0.1 only. The browser never talks to it directly: the local Next.js server proxies requests
(web/src/app/api/control/…) after its own Origin, CSRF and rate-limit checks, adding the token server-side.

  listens   127.0.0.1:<control.port> (default 8765) — refuses any other bind address
  engine    child process `python -m engine.cli start --foreground`, its control API on port + 1
  auth      every POST needs X-Engine-Token = ENGINE_CONTROL_TOKEN (.env, chmod 600); a request carrying a
            browser Origin that is not http://127.0.0.1:* / http://localhost:* is refused
  limits    per-operation minimum interval (start/stop 3 s, backtest 120 s, health check 20 s, others 1 s)

Operations (no shell, no user-supplied commands or paths — every argument is validated):
  GET  /status /state /events /logs?n= /jobs /config /export/paper.csv
  POST /engine/start /engine/stop /engine/restart
  POST /pause /resume /publish /reload /telegram/test /analyse /report {kind}
  POST /config {key, value}            allowlisted keys (engine/config.editable), validated, saved to Neon
                                       (ops.system_config) or the local override file, then the engine reloads
  POST /strategies {id, enabled}
  POST /provider/health                provider probe (quote, candles, chain) without touching the engine
  POST /backtest {instruments}          runs `python main.py backtest NIFTY SENSEX` as a tracked job
  POST /shutdown                       stop the engine, then the supervisor (`./trdbot down`)
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOOPBACK = "127.0.0.1"
ROOT = Path(__file__).resolve().parents[2]
SERVICE_LOG = ROOT / "data/engine/logs/service.log"
SUP_PID = ROOT / "data/engine/supervisor.pid"
ENGINE_PID = ROOT / "data/engine/engine.pid"
ORIGIN_OK = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$")
MIN_INTERVAL = {"engine": 3.0, "backtest": 120.0, "provider": 20.0}
REPORT_KINDS = ("premarket", "opening", "midday", "eod", "weekly", "monthly")


class Supervisor:
    def __init__(self, port: int, autostart: bool = True, log=print):
        self.port = port
        self.engine_port = port + 1
        self.autostart = autostart
        self.log = log
        self.proc: subprocess.Popen | None = None
        self.started_at = time.time()
        self.jobs: dict[str, dict] = {}
        self.last_op: dict[str, float] = {}
        self.httpd: ThreadingHTTPServer | None = None
        self.stop_flag = threading.Event()
        self.token = os.environ.get("ENGINE_CONTROL_TOKEN", "").strip()
        self.lock = threading.Lock()

    # ── engine process ───────────────────────────────────────────────────
    def engine_pid(self) -> int | None:
        if self.proc is not None and self.proc.poll() is None:
            return self.proc.pid
        try:
            pid = int(ENGINE_PID.read_text().strip())
            os.kill(pid, 0)
            return pid
        except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
            return None

    def start_engine(self) -> dict:
        with self.lock:
            pid = self.engine_pid()
            if pid:
                return {"ok": True, "pid": pid, "note": "already running"}
            SERVICE_LOG.parent.mkdir(parents=True, exist_ok=True)
            logf = open(SERVICE_LOG, "a")
            logf.write(f"\n===== start (supervisor) {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
            logf.flush()
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "ENGINE_INTERNAL_PORT": str(self.engine_port)}
            self.proc = subprocess.Popen([sys.executable, "-m", "engine.cli", "start", "--foreground"], cwd=ROOT,
                                         stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         start_new_session=True, env=env)
            self.log(f"supervisor: engine started (pid {self.proc.pid})")
            return {"ok": True, "pid": self.proc.pid}

    def stop_engine(self, timeout: float = 25.0) -> dict:
        with self.lock:
            pid = self.engine_pid()
            if not pid:
                return {"ok": True, "note": "not running"}
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return {"ok": True, "note": "already gone"}
            t0 = time.time()
            while time.time() - t0 < timeout:
                if not self.engine_pid():
                    self.log("supervisor: engine stopped")
                    return {"ok": True, "stopped_in_s": round(time.time() - t0, 1)}
                time.sleep(0.4)
            os.kill(pid, signal.SIGKILL)
            ENGINE_PID.unlink(missing_ok=True)
            return {"ok": True, "note": "killed after timeout"}

    def engine_call(self, method: str, path: str, body: dict | None = None, timeout: float = 8.0) -> tuple[int, dict]:
        req = urllib.request.Request(f"http://{LOOPBACK}:{self.engine_port}{path}", method=method,
                                     data=json.dumps(body or {}).encode() if method == "POST" else None,
                                     headers={"X-Engine-Token": self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except Exception:
                return e.code, {"error": str(e)}
        except Exception as e:
            return 503, {"error": f"engine not reachable: {type(e).__name__}", "state": "stopped" if not self.engine_pid() else "unreachable"}

    # ── operations ───────────────────────────────────────────────────────
    def status(self) -> dict:
        code, eng = self.engine_call("GET", "/status", timeout=3)
        return {"supervisor": {"pid": os.getpid(), "port": self.port, "uptime_s": int(time.time() - self.started_at),
                               "engine_pid": self.engine_pid(), "jobs": list(self.jobs.values())[-5:]},
                "engine": eng if code == 200 else {"state": "stopped" if not self.engine_pid() else "unreachable",
                                                   "detail": eng.get("error")}}

    def set_config(self, key: str, value) -> dict:
        from engine import config
        from engine.storage import open_store
        if not config.editable(key):
            return {"ok": False, "error": f"{key} cannot be changed from the website"}
        store = open_store(log=lambda *_: None)
        try:
            current = store.get_config() if store.durable and store.available else {}
            config.load(db={**current, key: value})          # validate the whole result first
            if store.durable and store.available:
                store.set_config(key, value, by="web")
                where = "database"
            else:
                from engine import cli
                cli.local_set(key, value)
                where = "config/engine.local.toml (database unavailable)"
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            store.close()
        code, r = self.engine_call("POST", "/reload") if self.engine_pid() else (200, {"ok": True, "note": "engine not running"})
        return {"ok": True, "saved_to": where, "reload": r}

    def current_config(self) -> dict:
        """Effective settings incl. money rules (local only — the hosted site never gets capital)."""
        from engine import config
        from engine.storage import open_store
        store = open_store(log=lambda *_: None)
        try:
            over = store.get_config() if store.durable and store.available else {}
        finally:
            store.close()
        try:
            cfg = config.load(db=over)
        except Exception as e:
            return {"error": str(e), "overrides": over}
        return {**cfg.public(), "risk": cfg.risk.as_dict(), "overrides": over,
                "editable_prefixes": list(config.EDITABLE_PREFIXES), "editable_keys": list(config.EDITABLE_KEYS)}

    def provider_health(self) -> dict:
        from engine import config
        from engine.market_data.providers import make
        cfg = config.load()
        try:
            p = make(cfg.provider)
            p.probe()
        except Exception as e:
            return {"ok": False, "provider": cfg.provider, "error": str(e),
                    "fallback": make("yahoo").health_check(cfg.instruments)}
        return p.health_check(cfg.instruments)

    def backtest(self, instruments: list[str]) -> dict:
        ins_ = [x for x in instruments if x in ("NIFTY", "SENSEX")] or ["NIFTY", "SENSEX"]
        jid = f"bt-{datetime.now():%Y%m%d-%H%M%S}"
        out = ROOT / f"data/engine/logs/{jid}.log"
        out.parent.mkdir(parents=True, exist_ok=True)
        f = open(out, "w")
        p = subprocess.Popen([sys.executable, "main.py", "backtest", *ins_], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        job = {"id": jid, "kind": "backtest", "instruments": ins_, "pid": p.pid, "started_at": datetime.now().isoformat(),
               "status": "running", "log": str(out.relative_to(ROOT))}
        self.jobs[jid] = job

        def wait():
            rc = p.wait()
            job.update(status="done" if rc == 0 else f"failed ({rc})", finished_at=datetime.now().isoformat())
            if rc == 0 and self.engine_pid():
                self.engine_call("POST", "/reload")          # pick up the new lab summary
        threading.Thread(target=wait, daemon=True).start()
        return {"ok": True, "job": job}

    def export_paper_csv(self) -> str:
        from engine.storage import open_store
        store = open_store(log=lambda *_: None)
        try:
            rows = store.positions_since("2000-01-01") if store.available else []
        finally:
            store.close()
        cols = ["id", "instrument", "strategy", "direction", "symbol", "strike", "kind", "expiry", "lots", "qty",
                "opened_at", "entry_premium", "entry_spot", "stop_spot", "target_spot", "status", "closed_at",
                "exit_reason", "exit_premium", "exit_spot", "gross", "charges", "net", "data_status"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        return buf.getvalue()

    def tail(self, n: int) -> list[str]:
        try:
            return SERVICE_LOG.read_text(errors="replace").splitlines()[-max(1, min(n, 1000)):]
        except FileNotFoundError:
            return []

    def rate_ok(self, op: str) -> bool:
        group = "engine" if op.startswith("engine") else "backtest" if op == "backtest" else \
            "provider" if op.startswith("provider") else op
        gap = MIN_INTERVAL.get(group, 1.0)
        now = time.time()
        if now - self.last_op.get(group, 0) < gap:
            return False
        self.last_op[group] = now
        return True

    # ── HTTP ─────────────────────────────────────────────────────────────
    def serve(self) -> bool:
        sup = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code: int, body, ctype: str = "application/json"):
                data = body.encode() if isinstance(body, str) else json.dumps(body, default=str).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _origin_ok(self) -> bool:
                o = self.headers.get("Origin")
                return o is None or bool(ORIGIN_OK.match(o))

            def do_GET(self):
                if not self._origin_ok():
                    return self._send(403, {"error": "origin not allowed"})
                path, _, qs = self.path.partition("?")
                path = path.rstrip("/") or "/status"
                if path == "/status":
                    return self._send(200, sup.status())
                if path in ("/state", "/events"):
                    code, r = sup.engine_call("GET", path)
                    return self._send(code, r)
                if path == "/logs":
                    m = re.search(r"(?:^|&)n=(\d+)", qs)
                    return self._send(200, {"lines": sup.tail(int(m.group(1)) if m else 200)})
                if path == "/jobs":
                    return self._send(200, {"jobs": list(sup.jobs.values())})
                if path == "/config":
                    return self._send(200, sup.current_config())
                if path == "/export/paper.csv":
                    return self._send(200, sup.export_paper_csv(), "text/csv")
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                if not self._origin_ok():
                    return self._send(403, {"error": "origin not allowed"})
                got = self.headers.get("X-Engine-Token", "")
                if not sup.token or not hmac.compare_digest(got, sup.token):
                    return self._send(401, {"error": "missing or wrong X-Engine-Token"})
                n = int(self.headers.get("Content-Length") or 0)
                if n > 64_000:
                    return self._send(413, {"error": "body too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._send(400, {"error": "body must be a JSON object"})
                op = self.path.split("?")[0].strip("/").replace("/", ".")
                if not sup.rate_ok(op):
                    return self._send(429, {"error": f"{op}: too many requests — wait a moment"})
                sup.audit(op, body)
                if op == "engine.start":
                    return self._send(200, sup.start_engine())
                if op == "engine.stop":
                    return self._send(200, sup.stop_engine())
                if op == "engine.restart":
                    sup.stop_engine()
                    return self._send(200, sup.start_engine())
                if op in ("pause", "resume", "publish", "reload", "telegram.test", "analyse"):
                    code, r = sup.engine_call("POST", "/" + op.replace(".", "/"), timeout=60 if op == "analyse" else 10)
                    return self._send(code, r)
                if op == "report":
                    kind = body.get("kind")
                    if kind not in REPORT_KINDS:
                        return self._send(400, {"error": f"kind must be one of {REPORT_KINDS}"})
                    code, r = sup.engine_call("POST", "/report", {"kind": kind}, timeout=120)
                    return self._send(code, r)
                if op == "config":
                    key, val = body.get("key"), body.get("value")
                    if not isinstance(key, str) or not re.fullmatch(r"[a-z_]+(\.[a-z0-9_]+){1,3}", key):
                        return self._send(400, {"error": "key must look like section.name"})
                    r = sup.set_config(key, val)
                    return self._send(200 if r["ok"] else 400, r)
                if op == "strategies":
                    from engine import config, strategies
                    sid, en = body.get("id"), body.get("enabled")
                    if sid not in strategies.BY_ID or not isinstance(en, bool):
                        return self._send(400, {"error": "id must be a strategy id and enabled a boolean"})
                    cur = sorted(config.load(db=None).enabled)
                    new = sorted(set(cur) | {sid}) if en else [x for x in cur if x != sid]
                    r = sup.set_config("strategies.enabled", new)
                    return self._send(200 if r["ok"] else 400, r)
                if op == "provider.health":
                    return self._send(200, sup.provider_health())
                if op == "backtest":
                    ins_ = body.get("instruments") or []
                    if not isinstance(ins_, list):
                        return self._send(400, {"error": "instruments must be a list"})
                    return self._send(200, sup.backtest([str(x) for x in ins_]))
                if op == "shutdown":
                    sup.stop_engine()
                    threading.Thread(target=sup.shutdown, daemon=True).start()
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": f"unknown operation {op}"})

        try:
            self.httpd = ThreadingHTTPServer((LOOPBACK, self.port), H)
        except OSError as e:
            self.log(f"[ERROR] supervisor cannot listen on {LOOPBACK}:{self.port}: {e}")
            return False
        threading.Thread(target=self.httpd.serve_forever, name="supervisor-http", daemon=True).start()
        return True

    def audit(self, op: str, body: dict):
        line = {"t": datetime.now().astimezone().isoformat(), "op": op,
                "body": {k: v for k, v in body.items() if "token" not in k.lower()}}
        try:
            with open(ROOT / "data/engine/logs/control-audit.jsonl", "a") as f:
                f.write(json.dumps(line, default=str) + "\n")
        except OSError:
            pass

    def shutdown(self):
        time.sleep(0.3)
        self.stop_flag.set()

    def run(self) -> int:
        if not self.token:
            self.log("[ERROR] ENGINE_CONTROL_TOKEN is not set — run `./trdbot setup` (or `./trdbot up`, which creates it)")
            return 1
        if not self.serve():
            return 1
        SUP_PID.parent.mkdir(parents=True, exist_ok=True)
        SUP_PID.write_text(str(os.getpid()))
        signal.signal(signal.SIGTERM, lambda *_: self.stop_flag.set())
        signal.signal(signal.SIGINT, lambda *_: self.stop_flag.set())
        self.log(f"supervisor on http://{LOOPBACK}:{self.port} (local only); engine control on {self.engine_port}")
        if self.autostart:
            self.start_engine()
        while not self.stop_flag.wait(2.0):
            pass
        self.stop_engine()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        SUP_PID.unlink(missing_ok=True)
        self.log("supervisor stopped")
        return 0
