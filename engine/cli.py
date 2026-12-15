"""
trdbot — command-line control for the local engine.

  trdbot setup                    guided setup: data provider keys, website API, Telegram, money rules
  trdbot doctor                   check everything (config, keys, provider login, website, Telegram, engine)

  trdbot up                       start the supervisor + engine in the background (one command; the website's
                                  Engine Control page can then start / stop / restart the engine)
  trdbot down                     stop the engine and the supervisor
  trdbot start [--foreground]     start the engine (through the supervisor when it runs; logs in data/engine/logs/service.log)
  trdbot stop [--force]           stop it gracefully (publishes "stopped" to the website)
  trdbot restart
  trdbot status [--json] [--watch]
  trdbot logs [-f] [-n 80] [--events]
  trdbot pause | resume           stop / restart new paper entries and setup alerts (analysis keeps running)
  trdbot publish                  push the current state to the website now

  trdbot config show | path | validate | edit
  trdbot config get risk.capital
  trdbot config set risk.risk_pct 1.0      (writes config/engine.local.toml, reloads a running engine)
  trdbot secrets list | set NAME | unset NAME   (.env, chmod 600; values are never printed)

  trdbot db status | migrate      Neon schema migrations (same files as the website's npm run db:migrate)
  trdbot provider-health          probe the data provider (quote, candles, option chain)
  trdbot ticks [NIFTY] [--direct] watch the live index prices tick by tick (from the running engine, or Groww directly)
  trdbot web status | test        what the website sees / send a heartbeat and read it back
  trdbot telegram status | test | chats

  trdbot backtest | replay | once | levels-study | opening-study | backfill | health   research tools (main.py)
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets as pysecrets
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

ENV = ROOT / ".env"
PID = ROOT / "data/engine/engine.pid"
HB = ROOT / "data/engine/heartbeat.json"
SUP_PID = ROOT / "data/engine/supervisor.pid"
SERVICE_LOG = ROOT / "data/engine/logs/service.log"
SECRET_NAMES = ("GROWW_API_KEY", "GROWW_TOTP_SECRET", "GROWW_API_SECRET", "GROWW_ACCESS_TOKEN",
                "KITE_API_KEY", "KITE_ACCESS_TOKEN", "WEB_INGEST_URL", "WEB_INGEST_TOKEN",
                "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_SHARE_CHAT_IDS", "ENGINE_CONTROL_TOKEN",
                "GEMINI_API_KEY", "ENGINE_LOCAL_INGEST_URL")
NOT_SECRET = {"WEB_INGEST_URL", "TELEGRAM_CHAT_ID", "TELEGRAM_SHARE_CHAT_IDS", "ENGINE_LOCAL_INGEST_URL"}

# ── terminal helpers ─────────────────────────────────────────────────────────

TTY = sys.stdout.isatty()


def c(text, code):
    return f"\033[{code}m{text}\033[0m" if TTY else str(text)


def ok(t):
    return c("✓ " + t, "32")


def bad(t):
    return c("✗ " + t, "31")


def warn(t):
    return c("! " + t, "33")


def dim(t):
    return c(t, "2")


def bold(t):
    return c(t, "1")


def ask(prompt: str, default: str | None = None, secret: bool = False) -> str:
    hint = f" [{default}]" if default not in (None, "") and not secret else (" [keep current]" if secret and default else "")
    v = (getpass.getpass(f"{prompt}{hint}: ") if secret else input(f"{prompt}{hint}: ")).strip()
    return v or (default or "")


def yes(prompt: str, default: bool = True) -> bool:
    v = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not v else v.startswith("y")


def ago(iso: str | float | None) -> str:
    if not iso:
        return "never"
    t = iso if isinstance(iso, (int, float)) else datetime.fromisoformat(str(iso)).timestamp()
    s = time.time() - t
    if s < 0:
        s = 0
    return f"{s:.0f}s ago" if s < 90 else f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.1f} h ago"


# ── .env ─────────────────────────────────────────────────────────────────────

def env_read() -> dict[str, str]:
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def env_write(updates: dict[str, str | None]):
    cur = env_read()
    for k, v in updates.items():
        if v is None:
            cur.pop(k, None)
        else:
            cur[k] = v
    lines = ["# trdbot engine secrets — local only, never commit (git-ignored). Edit with `trdbot secrets`."]
    lines += [f"{k}={v}" for k, v in cur.items()]
    ENV.write_text("\n".join(lines) + "\n")
    os.chmod(ENV, 0o600)
    for k, v in updates.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def load_env():
    for k, v in env_read().items():
        os.environ.setdefault(k, v)


def mask(name: str, v: str | None) -> str:
    if not v:
        return dim("not set")
    if name in NOT_SECRET:
        return v
    return f"set ({len(v)} chars, …{v[-3:]})" if len(v) > 6 else "set"


# ── local config overlay (TOML) ──────────────────────────────────────────────

def _toml_val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    return json.dumps(str(v))


def toml_dump(d: dict) -> str:
    out = ["# Personal overrides of config/engine.toml (written by trdbot; git-ignored)."]
    for sec, vals in d.items():
        if not isinstance(vals, dict):
            continue
        out.append(f"\n[{sec}]")
        for k, v in vals.items():
            out.append(f"{k} = {_toml_val(v)}")
    return "\n".join(out) + "\n"


def local_read() -> dict:
    import tomllib
    from engine.config import LOCAL
    return tomllib.loads(Path(LOCAL).read_text()) if Path(LOCAL).exists() else {}


def parse_value(s: str):
    t = s.strip()
    if t.lower() in ("true", "false", "yes", "no", "on", "off"):
        return t.lower() in ("true", "yes", "on")
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if re.fullmatch(r"-?\d*\.\d+", t):
        return float(t)
    if "," in t:
        return [parse_value(x) for x in t.split(",") if x.strip()]
    return t


def local_set(dotted: str, value):
    from engine import config
    if "." not in dotted:
        raise SystemExit(bad("use section.key, e.g. risk.capital"))
    sec, key = dotted.split(".", 1)
    data = local_read()
    data.setdefault(sec, {})[key] = value
    tmp = Path(str(config.LOCAL) + ".tmp")
    tmp.write_text(toml_dump(data))
    try:
        config.load(local=tmp)          # validate before replacing
    except Exception as e:
        tmp.unlink()
        raise SystemExit(bad(f"rejected: {e}"))
    tmp.replace(config.LOCAL)


# ── engine process ───────────────────────────────────────────────────────────

def pid_alive() -> int | None:
    try:
        pid = int(PID.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None
    try:
        os.kill(pid, 0)
        return pid
    except (ProcessLookupError, PermissionError):
        return None


def sup_alive() -> int | None:
    try:
        pid = int(SUP_PID.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        return None


def control(method: str, path: str, timeout: float = 3.0, body: dict | None = None) -> tuple[int | None, dict | None]:
    import requests
    from engine import config
    try:
        port = config.load().control_port
    except Exception:
        port = 8765
    url = f"http://127.0.0.1:{port}{path}"
    try:
        if method == "GET":
            r = requests.get(url, timeout=timeout)
        else:
            r = requests.post(url, headers={"X-Engine-Token": os.environ.get("ENGINE_CONTROL_TOKEN", "")}, timeout=timeout,
                              json=body or {})
        out = r.json()
        if path == "/status" and isinstance(out, dict) and "supervisor" in out:   # supervisor wraps the engine status
            eng = out.get("engine") or {}
            return (r.status_code if eng.get("kind") == "engine_heartbeat" else 503), eng
        return r.status_code, out
    except Exception:
        return None, None


def read_status() -> tuple[str, dict | None]:
    """('running' | 'unresponsive' | 'stopped', heartbeat)."""
    pid = pid_alive()
    code, hb = control("GET", "/status")
    if code == 200 and hb:
        return "running", hb
    try:
        hb = json.loads(HB.read_text())
    except Exception:
        hb = None
    return ("unresponsive" if pid else "stopped"), hb


# ── commands ─────────────────────────────────────────────────────────────────

def _ensure_token():
    if not os.environ.get("ENGINE_CONTROL_TOKEN"):
        tok = pysecrets.token_urlsafe(24)
        env_write({"ENGINE_CONTROL_TOKEN": tok})
        os.environ["ENGINE_CONTROL_TOKEN"] = tok
        print(ok("created ENGINE_CONTROL_TOKEN in .env"))


YF_BRIDGE_PORT = 5328
YF_BRIDGE_PID = ROOT / "data" / "engine" / "yf_bridge.pid"


def _port_open(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def yf_bridge_up() -> bool:
    """The website's Yahoo bridge (web/api/yf.py, curl_cffi) on 127.0.0.1:5328 — the local site's Markets page
    (global, sectors, watchlist prices) goes through it because Yahoo answers Node on this laptop with HTTP 429."""
    if _port_open(YF_BRIDGE_PORT):
        return True
    log = open(SERVICE_LOG.parent / "yf-bridge.log", "a")
    env = {k: v for k, v in os.environ.items() if k != "INGEST_TOKEN"}   # loopback only: no token needed
    p = subprocess.Popen([sys.executable, str(ROOT / "web" / "api" / "yf.py")], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, env={**env, "PORT": str(YF_BRIDGE_PORT)})
    YF_BRIDGE_PID.write_text(str(p.pid))
    for _ in range(20):
        time.sleep(0.25)
        if _port_open(YF_BRIDGE_PORT):
            return True
    return False


def yf_bridge_down():
    try:
        pid = int(YF_BRIDGE_PID.read_text().strip())
        os.kill(pid, signal.SIGTERM)
    except (FileNotFoundError, ValueError, ProcessLookupError):
        pass
    YF_BRIDGE_PID.unlink(missing_ok=True)


def cmd_up(a):
    """Supervisor (always-on, loopback only) + engine, in the background."""
    _ensure_token()
    SERVICE_LOG.parent.mkdir(parents=True, exist_ok=True)
    print(ok("Yahoo bridge for the website on 127.0.0.1:5328") if yf_bridge_up() else warn("Yahoo bridge did not start (see data/engine/logs/yf-bridge.log)"))
    if sup_alive():
        code, r = control("POST", "/engine/start", timeout=10)
        print(ok(f"supervisor already running (pid {sup_alive()}); engine: {(r or {}).get('note') or 'started'}"))
        return 0
    SERVICE_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(SERVICE_LOG.parent / "supervisor.log", "a")
    proc = subprocess.Popen([sys.executable, "-m", "engine.cli", "supervisor"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    for _ in range(40):
        time.sleep(0.5)
        if proc.poll() is not None:
            print(bad("supervisor exited — see data/engine/logs/supervisor.log"))
            return 1
        if sup_alive():
            print(ok(f"supervisor up (pid {proc.pid}) · engine starting · `trdbot status --watch` to follow"))
            print(dim("website: run `cd web && npm run build && npm start` and open http://localhost:3000"))
            return 0
    print(warn("supervisor started but has not answered yet — see data/engine/logs/supervisor.log"))
    return 0


def cmd_down(a):
    yf_bridge_down()
    pid = sup_alive()
    if not pid:
        print(dim("supervisor is not running"))
        return cmd_stop(argparse.Namespace(force=False))
    control("POST", "/shutdown", timeout=30)
    for _ in range(60):
        time.sleep(0.5)
        if not sup_alive():
            print(ok("engine and supervisor stopped"))
            return 0
    os.kill(pid, signal.SIGTERM)
    print(warn("supervisor did not stop in time — sent SIGTERM"))
    return 1


def cmd_supervisor(a):
    from engine import config
    from engine.service.supervisor import Supervisor
    cfg = config.load()
    return Supervisor(cfg.control_port, autostart=not getattr(a, "no_engine", False)).run()


def cmd_db(a):
    from engine.db import migrate
    try:
        if a.action == "migrate":
            done = migrate.apply()
            print(ok(f"{len(done)} migration(s) applied") if done else dim("database already up to date"))
        st = migrate.status()
    except Exception as e:
        print(bad(f"database: {e}"))
        return 1
    for x in st["applied"]:
        print(f"  {ok('applied')}  {x['name']}  {dim(x['applied_at'][:16])}")
    for n in st["pending"]:
        print(f"  {warn('pending')}  {n}")
    if st["pending"]:
        print(dim("apply with: trdbot db migrate  (uses DATABASE_URL_UNPOOLED from .env)"))
    return 0


def cmd_provider_health(a):
    from engine import config
    from engine.service.supervisor import Supervisor
    cfg = config.load()
    r = Supervisor(cfg.control_port, autostart=False).provider_health()
    print(json.dumps(r, indent=1, default=str))
    return 0 if r.get("ok") else 1


def cmd_ticks(a):
    from engine import feed
    return feed.main([*a.instrument] + (["--direct"] if a.direct else []))


def cmd_start(a):
    if not a.foreground and sup_alive():
        code, r = control("POST", "/engine/start", timeout=10)
        for _ in range(10):      # the supervisor spaces engine commands 3 s apart (a quick stop → start hits it)
            if code != 429:
                break
            time.sleep(1.0)
            code, r = control("POST", "/engine/start", timeout=10)
        print(ok(f"engine starting via the supervisor (pid {(r or {}).get('pid')})") if code == 200 else bad(str(r)))
        return 0 if code == 200 else 1
    pid = pid_alive()
    if pid:
        print(warn(f"engine already running (pid {pid}) — `trdbot status`"))
        return 0
    from engine import config
    try:
        cfg = config.load()
    except Exception as e:
        print(bad(f"config invalid: {e}"))
        return 1
    if not os.environ.get("ENGINE_CONTROL_TOKEN"):
        env_write({"ENGINE_CONTROL_TOKEN": pysecrets.token_urlsafe(24)})
        print(ok("created ENGINE_CONTROL_TOKEN in .env"))
    if a.foreground:
        from engine.service.runner import EngineService
        EngineService(cfg).run()
        return 0
    SERVICE_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(SERVICE_LOG, "a")
    log.write(f"\n===== start {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
    log.flush()
    proc = subprocess.Popen([sys.executable, "-m", "engine.cli", "start", "--foreground"], cwd=ROOT,
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                            env={**os.environ, "PYTHONUNBUFFERED": "1"})
    print(f"starting engine (pid {proc.pid}) · provider {cfg.provider} · logs: {SERVICE_LOG.relative_to(ROOT)}")
    for _ in range(60):
        time.sleep(1)
        if proc.poll() is not None:
            print(bad(f"engine exited with code {proc.returncode} — last log lines:"))
            print("\n".join(SERVICE_LOG.read_text().splitlines()[-15:]))
            return 1
        code, hb = control("GET", "/status", timeout=1)
        if code == 200:
            print(ok(f"engine {hb['state']} · {hb['mode']} mode · control API on 127.0.0.1:{cfg.control_port}"))
            print(dim("history sync can take a minute on the first start; `trdbot status --watch` to follow"))
            return 0
    print(warn("engine started but the control API has not answered yet — check `trdbot logs`"))
    return 0


def cmd_stop(a):
    if sup_alive():
        code, r = control("POST", "/engine/stop", timeout=40)
        print(ok("engine stopped (supervisor keeps running; `trdbot down` stops both)") if code == 200 else bad(str(r)))
        return 0 if code == 200 else 1
    pid = pid_alive()
    if not pid:
        print(dim("engine is not running"))
        return 0
    os.kill(pid, signal.SIGTERM)
    print(f"stopping engine (pid {pid})…", end="", flush=True)
    for _ in range(40):
        time.sleep(0.5)
        if not pid_alive():
            print(" " + ok("stopped"))
            return 0
    if a.force:
        os.kill(pid, signal.SIGKILL)
        PID.unlink(missing_ok=True)
        print(" " + warn("killed"))
        return 0
    print(" " + warn("still shutting down — `trdbot stop --force` to kill"))
    return 1


def cmd_restart(a):
    cmd_stop(argparse.Namespace(force=False))
    return cmd_start(argparse.Namespace(foreground=False))


def print_status(state: str, hb: dict | None):
    head = {"running": ok("RUNNING"), "unresponsive": warn("PROCESS UP, NOT RESPONDING"), "stopped": bad("STOPPED")}[state]
    if state == "running" and hb and hb.get("state") in ("starting", "error"):
        head = warn(hb["state"].upper()) if hb["state"] == "starting" else bad("ERROR")
    print(f"{bold('Engine')}  {head}" + (f"  {warn('PAUSED')}" if hb and hb.get("paused") else ""))
    if not hb:
        print(dim("  no heartbeat yet — `trdbot start`"))
        return
    print(f"  mode        {hb.get('mode')} · provider {hb.get('provider')} · market {hb.get('market_phase')}"
          + (f" · holiday: {hb['holiday']}" if hb.get("holiday") else ""))
    print(f"  heartbeat   {ago(hb.get('generated_at'))} (every {hb.get('interval_s')}s) · up {int(hb.get('uptime_s', 0)) // 60} min"
          f" · last cycle {ago(hb.get('last_cycle_at'))}")
    for k, v in (hb.get("instruments") or {}).items():
        st = v.get("data_status") or "—"
        col = "32" if st == "LIVE" else "33" if st in ("DELAYED", "HISTORICAL", "CACHED") else "31"
        price = f"{v['price']:,.2f}" if v.get("price") else "—"
        print(f"  {k:<11} {price:>11}  {c(st, col):<10} candle {ago(v.get('last_candle_at'))} · eval {ago(v.get('last_eval_at'))}"
              f" · chain {ago(v.get('last_chain_at'))}")
        if v.get("decision"):
            print(dim(f"              {v.get('regime')} · {v['decision']}"))
    for kind, p in (hb.get("publisher") or {}).items():
        line = f"  web/{kind:<7} last ok {ago(p.get('last_ok'))}"
        print(line + (f" · {c(p['error'][:80], '31')}" if p.get("error") else ""))
    t = hb.get("telegram") or {}
    print(f"  telegram    {'configured' if t.get('configured') else dim('not configured')} · last sent {ago(t.get('last_sent_at'))}"
          f" · commands {'on' if (t.get('commands') or {}).get('enabled') else 'off'}")
    for n in hb.get("notes") or []:
        print(warn(n))
    for e in hb.get("errors") or []:
        print(bad(e))


def cmd_status(a):
    while True:
        state, hb = read_status()
        if a.json:
            print(json.dumps({"process": state, "heartbeat": hb}, indent=1, default=str))
            return 0 if state == "running" else 1
        if a.watch:
            print("\033[2J\033[H", end="")
        print_status(state, hb)
        if not a.watch:
            return 0 if state == "running" else 1
        time.sleep(5)


def cmd_logs(a):
    if a.events:
        code, j = control("GET", "/events")
        for e in (j or {}).get("events", [])[-a.n:]:
            print(f"{e['t'][11:19]}  {e['kind']:<12} {e['text']}")
        return 0
    if not SERVICE_LOG.exists():
        print(dim("no log yet"))
        return 0
    if a.follow:
        os.execvp("tail", ["tail", "-n", str(a.n), "-f", str(SERVICE_LOG)])
    print("\n".join(SERVICE_LOG.read_text().splitlines()[-a.n:]))
    return 0


def _post(path: str, label: str):
    code, j = control("POST", path, timeout=30)
    if code is None:
        print(bad("engine not running (no control API on 127.0.0.1)"))
        return 1
    print(ok(label) if code == 200 else bad(f"{label} failed: {j}"))
    return 0 if code == 200 else 1


def cmd_pause(a):
    return _post("/pause", "paused: no new paper entries or setup alerts")


def cmd_resume(a):
    return _post("/resume", "resumed")


def cmd_publish(a):
    return _post("/publish", "published")


def cmd_config(a):
    from engine import config
    if a.action == "path":
        print(f"defaults  {config.PATH}\noverrides {config.LOCAL}\nsecrets   {ENV}")
        return 0
    if a.action == "validate":
        try:
            cfg = config.load()
        except Exception as e:
            print(bad(str(e)))
            return 1
        print(ok(f"valid · provider {cfg.provider} · capital ₹{cfg.risk.capital:,.0f} · risk {cfg.risk.risk_pct}% · "
                 f"min R:R {cfg.risk.min_rr} · {len(cfg.enabled)} strategies"))
        return 0
    if a.action == "show":
        raw = config.read_raw()
        local = local_read()
        for sec, vals in raw.items():
            print(bold(f"[{sec}]"))
            for k, v in vals.items():
                mark = c(" (local)", "36") if k in (local.get(sec) or {}) else ""
                print(f"  {k} = {_toml_val(v)}{mark}")
        return 0
    if a.action == "get":
        raw = config.read_raw()
        sec, key = a.key.split(".", 1)
        print(_toml_val((raw.get(sec) or {}).get(key)))
        return 0
    if a.action == "set":
        local_set(a.key, parse_value(a.value))
        print(ok(f"{a.key} = {a.value} (config/engine.local.toml)"))
        if pid_alive():
            _post("/reload", "running engine reloaded the configuration")
        return 0
    if a.action == "edit":
        p = Path(config.LOCAL)
        if not p.exists():
            p.write_text(toml_dump({}))
        subprocess.call([os.environ.get("EDITOR", "nano"), str(p)])
        return cmd_config(argparse.Namespace(action="validate"))
    return 1


def cmd_secrets(a):
    cur = env_read()
    if a.action == "list":
        for n in SECRET_NAMES:
            print(f"  {n:<26} {mask(n, cur.get(n))}")
        return 0
    if a.action == "set":
        v = input(f"{a.name}: ") if a.name in NOT_SECRET else getpass.getpass(f"{a.name} (hidden): ")
        env_write({a.name: v.strip()})
        print(ok(f"{a.name} saved to .env"))
        return 0
    if a.action == "unset":
        env_write({a.name: None})
        print(ok(f"{a.name} removed"))
        return 0
    return 1


# ── web / telegram ───────────────────────────────────────────────────────────

def _targets() -> list[tuple[str, str]]:
    from engine import config
    cfg = config.load()
    out = []
    for kind, url in (("local", cfg.local_url), ("hosted", cfg.hosted_url)):
        if url:
            out.append((kind, url))
    return out


def _base(url: str) -> str:
    return url.rsplit("/api/ingest", 1)[0]


def cmd_web(a):
    import requests
    targets = _targets()
    if not targets:
        print(warn("no website configured — `trdbot setup` or `trdbot secrets set WEB_INGEST_URL`"))
        return 1
    rc = 0
    if a.action == "test":
        state, hb = read_status()
        if state != "running":
            from engine import config
            cfg = config.load()
            hb = {**(hb or {}), "kind": "engine_heartbeat", "schema_version": 1, "state": "stopped",
                  "generated_at": datetime.now().astimezone().isoformat(), "provider": cfg.provider,
                  "interval_s": cfg.heartbeat_every, "instruments": (hb or {}).get("instruments") or {}}
        from engine.service.publisher import Publisher
        from engine import config
        cfg = config.load()
        res = Publisher(cfg.local_url, cfg.hosted_url, cfg.token, log=lambda *_: None).publish(hb, wait=True)
        for kind, url in targets:
            print((ok if res.get(kind) else bad)(f"{kind}: POST {url} → {'accepted' if res.get(kind) else 'failed'}"))
            rc |= 0 if res.get(kind) else 1
    for kind, url in targets:
        try:
            r = requests.get(f"{_base(url)}/api/engine/status", timeout=10)
            j = r.json()
            print(f"{bold(kind)} {_base(url)} → website shows engine {c(j.get('status'), '36')} "
                  f"(heartbeat {ago((j.get('heartbeat') or {}).get('generated_at'))})")
        except Exception as e:
            print(bad(f"{kind}: cannot read {_base(url)}/api/engine/status — {e}"))
            rc = 1
    return rc


def tg_api(method: str, **params):
    import requests
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        raise SystemExit(bad("TELEGRAM_BOT_TOKEN not set — `trdbot setup` or `trdbot secrets set TELEGRAM_BOT_TOKEN`"))
    r = requests.post(f"https://api.telegram.org/bot{tok}/{method}", json=params, timeout=15)
    return r.json()


def cmd_telegram(a):
    if a.action == "status":
        me = tg_api("getMe")
        if not me.get("ok"):
            print(bad(f"token rejected: {me.get('description')}"))
            return 1
        print(ok(f"bot @{me['result']['username']} · chats {os.environ.get('TELEGRAM_CHAT_ID') or dim('none set')}"))
        wh = tg_api("getWebhookInfo").get("result") or {}
        if wh.get("url"):
            print(warn("a webhook is set on this bot — getUpdates commands will not work while it is"))
        return 0
    if a.action == "test":
        from engine.service import alerts
        okk, err = alerts.send(alerts.short("TRDBOT TEST", "Telegram is connected to the local engine.",
                                            datetime.now().strftime("%H:%M")))
        print(ok("sent") if okk else bad(f"failed: {err}"))
        return 0 if okk else 1
    if a.action == "chats":
        res = tg_api("getUpdates", timeout=0).get("result", [])
        seen = {}
        for u in res:
            ch = (u.get("message") or u.get("channel_post") or {}).get("chat") or {}
            if ch:
                seen[str(ch["id"])] = ch.get("title") or ch.get("username") or ch.get("first_name")
        if not seen:
            print(dim("no recent messages — send any message to the bot, then run this again"))
        for i, n in seen.items():
            print(f"  {i:<16} {n}")
        print(dim("note: this reads pending updates; the GitHub listener workflow may consume them first"))
        return 0
    return 1


# ── setup / doctor ───────────────────────────────────────────────────────────

def cmd_setup(a):
    from engine import config
    print(bold("trdbot setup") + dim("  — secrets go to .env (chmod 600), settings to config/engine.local.toml"))
    cur = env_read()
    updates: dict[str, str] = {}

    print(bold("\n1. Market data provider"))
    print("  groww  Groww Trade API (₹499/mo) — live feed, option chain with Greeks, history since 2020 (recommended)")
    print("  kite   Zerodha Kite Connect (₹500/mo) — needs a fresh access token every morning")
    print("  none   research mode — Yahoo + NSE website, decisions capped at WAIT (no paper entries)")
    prov = ask("provider", config.read_raw().get("engine", {}).get("provider", "groww")).lower()
    if prov == "groww":
        updates["GROWW_API_KEY"] = ask("Groww API key", cur.get("GROWW_API_KEY"), secret=True) or cur.get("GROWW_API_KEY", "")
        how = ask("auth: totp (no daily approval) or secret", "totp")
        if how.startswith("t"):
            updates["GROWW_TOTP_SECRET"] = ask("Groww TOTP secret", cur.get("GROWW_TOTP_SECRET"), secret=True) or cur.get("GROWW_TOTP_SECRET", "")
        else:
            updates["GROWW_API_SECRET"] = ask("Groww API secret", cur.get("GROWW_API_SECRET"), secret=True) or cur.get("GROWW_API_SECRET", "")
    elif prov == "kite":
        updates["KITE_API_KEY"] = ask("Kite API key", cur.get("KITE_API_KEY"), secret=True) or cur.get("KITE_API_KEY", "")
        updates["KITE_ACCESS_TOKEN"] = ask("Kite access token (today's)", cur.get("KITE_ACCESS_TOKEN"), secret=True) or cur.get("KITE_ACCESS_TOKEN", "")
    env_write({k: v for k, v in updates.items() if v})
    local_set("engine.provider", prov if prov in ("groww", "kite") else "none")
    if prov in ("groww", "kite"):
        try:
            from engine.market_data.providers import make
            q = make(prov).quote("NIFTY")
            print(ok(f"{prov} login works · NIFTY {q.price} ({q.status.value})") if q.price else warn(f"{prov}: no quote ({q.status.value})"))
        except Exception as e:
            print(warn(f"{prov} check failed: {e}"))
            if "not installed" in str(e):
                print(dim(f"  install: .venv/bin/pip install {'growwapi pyotp' if prov == 'groww' else 'kiteconnect'}"))

    print(bold("\n2. Website"))
    site = ask("hosted website URL (e.g. https://your-app.vercel.app, blank = none)",
               _base(cur.get("WEB_INGEST_URL", "")) if cur.get("WEB_INGEST_URL") else "")
    if site:
        env_write({"WEB_INGEST_URL": site.rstrip("/") + "/api/ingest"})
        tok = ask("ingest token (the site's INGEST_TOKEN)", cur.get("WEB_INGEST_TOKEN"), secret=True)
        if tok:
            env_write({"WEB_INGEST_TOKEN": tok})
    local_set("publish.local", yes("also publish to the website running on this laptop (npm start, port 3000)?", True))

    print(bold("\n3. Telegram"))
    if yes("send alerts to Telegram?", True):
        tok = ask("bot token (from @BotFather)", cur.get("TELEGRAM_BOT_TOKEN"), secret=True)
        if tok:
            env_write({"TELEGRAM_BOT_TOKEN": tok})
        chats = ask("chat id(s), comma-separated, owner first (blank = detect)", cur.get("TELEGRAM_CHAT_ID", ""))
        if not chats:
            input("  send any message to your bot now, then press Enter… ")
            res = tg_api("getUpdates", timeout=0).get("result", [])
            ids = list(dict.fromkeys(str(((u.get("message") or {}).get("chat") or {}).get("id")) for u in res if u.get("message")))
            chats = ",".join(ids[:1])
            print(f"  detected: {chats or 'none'}")
        if chats:
            env_write({"TELEGRAM_CHAT_ID": chats})
        local_set("telegram.enabled", True)
        local_set("telegram.commands", yes("answer /status /levels /signals /pause /resume in Telegram?", False))
    else:
        local_set("telegram.enabled", False)

    print(bold("\n4. Money rules (paper trading)"))
    raw = config.read_raw().get("risk", {})
    local_set("risk.capital", parse_value(ask("capital ₹", str(raw.get("capital", 20000)))))
    local_set("risk.risk_pct", parse_value(ask("max risk per trade, % of capital", str(raw.get("risk_pct", 1.0)))))
    local_set("risk.max_daily_loss_pct", parse_value(ask("max daily loss, % of capital", str(raw.get("max_daily_loss_pct", 3.0)))))
    local_set("risk.min_rr", parse_value(ask("minimum reward:risk to the first obstacle", str(raw.get("min_rr", 1.5)))))

    if not env_read().get("ENGINE_CONTROL_TOKEN"):
        env_write({"ENGINE_CONTROL_TOKEN": pysecrets.token_urlsafe(24)})
    print(bold("\nDone.") + " Next: " + c("trdbot doctor", "36") + " then " + c("trdbot start", "36"))
    return 0


def cmd_doctor(a):
    import importlib.util
    from engine import config
    rc = 0
    print(ok(f"python {sys.version.split()[0]}") if sys.version_info >= (3, 11) else bad("python ≥ 3.11 required"))
    for mod in ("pandas", "numpy", "requests", "yfinance"):
        print(ok(f"{mod} installed") if importlib.util.find_spec(mod) else bad(f"{mod} missing (pip install -r requirements.txt)"))
    try:
        cfg = config.load()
        print(ok(f"config valid · provider {cfg.provider} · risk {cfg.risk.risk_pct}% · {len(cfg.enabled)} strategies"))
    except Exception as e:
        print(bad(f"config: {e}"))
        return 1
    if cfg.provider == "groww":
        need = importlib.util.find_spec("growwapi")
        print(ok("growwapi installed") if need else bad("growwapi missing: .venv/bin/pip install growwapi pyotp"))
        have = os.environ.get("GROWW_API_KEY") and (os.environ.get("GROWW_TOTP_SECRET") or os.environ.get("GROWW_API_SECRET")
                                                    or os.environ.get("GROWW_ACCESS_TOKEN"))
        print(ok("Groww credentials set") if have else bad("Groww credentials missing — `trdbot setup`"))
        rc |= 0 if (need and have) else 1
        if need and have:
            try:
                from engine.market_data.providers import make
                g = make("groww")
                print(ok("Groww login works"))
                g.probe()
                q = g.quote("NIFTY")
                print(ok(f"Groww market data works · NIFTY {q.price}") if q.price else
                      warn(f"Groww market data: no NIFTY price right now ({q.status.value})"))
            except Exception as e:
                print(bad(str(e)))
                print(dim("  the engine still runs on research data (Yahoo + NSE, no paper entries) and switches to "
                          "Groww by itself once this works"))
                rc |= 1
    elif cfg.provider == "kite":
        have = os.environ.get("KITE_API_KEY") and os.environ.get("KITE_ACCESS_TOKEN")
        print(ok("Kite credentials set") if have else bad("Kite credentials missing"))
    else:
        print(warn("research mode (provider none): no LIVE data → decisions capped at WAIT"))
    from engine.clock import load_calendar
    cal = load_calendar()
    print((ok if cal.source != "none" else warn)(f"holiday calendar: {cal.source} ({len(cal.holidays)} holidays)"))
    print(ok("ENGINE_CONTROL_TOKEN set") if os.environ.get("ENGINE_CONTROL_TOKEN") else warn("ENGINE_CONTROL_TOKEN not set (created on start)"))
    if os.environ.get("ENGINE_DATABASE_URL") or os.environ.get("DATABASE_URL"):
        try:
            from engine.db import migrate, redact
            st = migrate.status()
            url = os.environ.get("ENGINE_DATABASE_URL") or os.environ.get("DATABASE_URL")
            print((ok if not st["pending"] else warn)(f"database reachable ({redact(url).split('@')[-1].split('?')[0]}) · "
                                                    f"{len(st['applied'])} migrations applied"
                                                    + (f", PENDING: {', '.join(st['pending'])} — `trdbot db migrate`" if st["pending"] else "")))
        except Exception as e:
            print(bad(f"database not reachable: {type(e).__name__}: {str(e)[:160]}"))
    else:
        print(warn("DATABASE_URL not set — nothing is persisted and paper entries are refused (add it to .env)"))
    if cfg.hosted_url:
        print(ok(f"hosted website {_base(cfg.hosted_url)}") if cfg.token else bad("WEB_INGEST_TOKEN missing"))
    else:
        print(warn("no hosted website configured"))
    if cfg.telegram.get("enabled"):
        if cfg.telegram.get("token"):
            try:
                me = tg_api("getMe")
                print(ok(f"telegram bot @{me['result']['username']}") if me.get("ok") else bad(f"telegram: {me.get('description')}"))
            except Exception as e:
                print(bad(f"telegram: {e}"))
        else:
            print(warn("telegram enabled but TELEGRAM_BOT_TOKEN missing (messages are printed only)"))
    state, hb = read_status()
    print((ok if state == "running" else warn)(f"engine {state}" + (f" · heartbeat {ago(hb.get('generated_at'))}" if hb else "")))
    return rc


def cmd_research(a, extra):
    import main as research
    return research.main([a.cmd] + extra)


def build() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="trdbot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("up").set_defaults(fn=cmd_up)
    sub.add_parser("down").set_defaults(fn=cmd_down)
    p = sub.add_parser("supervisor")
    p.add_argument("--no-engine", action="store_true")
    p.set_defaults(fn=cmd_supervisor)
    p = sub.add_parser("db")
    p.add_argument("action", choices=["status", "migrate"])
    p.set_defaults(fn=cmd_db)
    sub.add_parser("provider-health").set_defaults(fn=cmd_provider_health)
    p = sub.add_parser("ticks", help="watch the live index prices the engine receives")
    p.add_argument("instrument", nargs="*")
    p.add_argument("--direct", action="store_true", help="connect to Groww yourself (engine not running)")
    p.set_defaults(fn=cmd_ticks)
    p = sub.add_parser("start")
    p.add_argument("--foreground", "-f", action="store_true")
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser("stop")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_stop)
    sub.add_parser("restart").set_defaults(fn=cmd_restart)
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p.add_argument("--watch", "-w", action="store_true")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("logs")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", type=int, default=80)
    p.add_argument("--events", action="store_true")
    p.set_defaults(fn=cmd_logs)
    sub.add_parser("pause").set_defaults(fn=cmd_pause)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)
    sub.add_parser("publish").set_defaults(fn=cmd_publish)
    p = sub.add_parser("config")
    p.add_argument("action", choices=["show", "get", "set", "validate", "edit", "path"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(fn=cmd_config)
    p = sub.add_parser("secrets")
    p.add_argument("action", choices=["list", "set", "unset"])
    p.add_argument("name", nargs="?", choices=SECRET_NAMES)
    p.set_defaults(fn=cmd_secrets)
    p = sub.add_parser("web")
    p.add_argument("action", choices=["status", "test"])
    p.set_defaults(fn=cmd_web)
    p = sub.add_parser("telegram")
    p.add_argument("action", choices=["status", "test", "chats"])
    p.set_defaults(fn=cmd_telegram)
    for name in ("backtest", "replay", "once", "levels-study", "opening-study", "backfill", "health"):
        sub.add_parser(name, add_help=False).set_defaults(fn=None)
    return ap


def main(argv=None):
    load_env()
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build()
    research = ("backtest", "replay", "once", "levels-study", "opening-study", "backfill", "health")
    if argv and argv[0] in research:
        return cmd_research(argparse.Namespace(cmd=argv[0]), argv[1:])
    a = ap.parse_args(argv)
    if a.cmd == "config" and a.action in ("get", "set") and not a.key:
        ap.error("config get/set needs a key like risk.capital")
    if a.cmd == "config" and a.action == "set" and a.value is None:
        ap.error("config set needs a value")
    if a.cmd == "secrets" and a.action in ("set", "unset") and not a.name:
        ap.error(f"secrets {a.action} needs a NAME: {', '.join(SECRET_NAMES)}")
    try:
        return a.fn(a) or 0
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
