"""
Local control API — how the `trdbot` CLI talks to a running engine.

  GET  /status            heartbeat: process, mode, provider, phase, per-instrument health
  GET  /state             the full published engine document (local copy, incl. account figures)
  GET  /events            recent engine events
  GET  /ticks             Server-Sent Events: every live tick as it arrives (the local website's price feed)
  POST /pause             stop opening new paper trades and sending setup alerts (data + analysis continue)
  POST /resume
  POST /publish           publish the current state now
  POST /stocks            rebuild the website's stock radar now (background)
  POST /telegram/test     send a test message through the engine's Telegram sender
  POST /reload            re-read config/engine.toml + engine.local.toml (risk, strategies, Telegram)

Security: the server binds to 127.0.0.1 only — it refuses any other host — so
nothing outside this laptop can reach it and no port is exposed publicly.
POST requests must carry `X-Engine-Token: <ENGINE_CONTROL_TOKEN>` (created by
`trdbot setup`, stored in .env); without a configured token POSTs are refused.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOOPBACK = "127.0.0.1"


class ControlServer:
    def __init__(self, service, port: int):
        self.service = service
        self.port = port
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.error: str | None = None

    def start(self) -> bool:
        svc = self.service
        token = os.environ.get("ENGINE_CONTROL_TOKEN", "").strip()

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):   # keep the engine log clean
                pass

            def _send(self, code: int, body: dict):
                data = json.dumps(body, default=str).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = self.path.split("?")[0].rstrip("/")
                if path in ("", "/status"):
                    return self._send(200, svc.heartbeat())
                if path == "/state":
                    return self._send(200, svc.last_doc or {"empty": True})
                if path == "/events":
                    return self._send(200, {"events": svc.events[-100:]})
                if path == "/ticks":
                    return self._ticks()
                if path == "/health":
                    return self._send(200, {"database": svc.store.health(), "feed": svc.feed,
                                            "process": svc.process_stats()})
                return self._send(404, {"error": "not found"})

            def _ticks(self):
                """Server-Sent Events: every stream tick as it arrives ({i, p, t, rx}); a ping every 10 s."""
                import queue as _q
                import time as _t
                hub = svc.hub
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-transform")
                self.end_headers()
                self.close_connection = True       # one stream per connection: no keep-alive read after it ends
                q = hub.subscribe()
                try:
                    for k, v in list(hub.last_tick.items()):
                        msg = {"i": k, "p": round(float(v[1]), 2), "t": int(v[0].timestamp() * 1000),
                               "rx": int(_t.time() * 1000), "snapshot": True}
                        self.wfile.write(f"data: {json.dumps(msg)}\n\n".encode())
                    self.wfile.flush()
                    while not svc.stop_flag.is_set():
                        try:
                            msg = q.get(timeout=10)
                            self.wfile.write(f"data: {json.dumps(msg)}\n\n".encode())
                        except _q.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    hub.unsubscribe(q)

            def do_POST(self):
                got = self.headers.get("X-Engine-Token", "")
                if not token or not hmac.compare_digest(got, token):
                    return self._send(401, {"error": "missing or wrong X-Engine-Token (see ENGINE_CONTROL_TOKEN in .env)"})
                path = self.path.split("?")[0].rstrip("/")
                if path == "/pause":
                    svc.set_paused(True, "control")
                    return self._send(200, {"ok": True, "paused": True})
                if path == "/resume":
                    svc.set_paused(False, "control")
                    return self._send(200, {"ok": True, "paused": False})
                if path == "/stocks":
                    return self._send(200, {"ok": True, "started": svc.stock_radar("manual")})
                if path == "/publish":
                    return self._send(200, {"ok": True, "result": svc.publish_now()})
                if path == "/telegram/test":
                    ok, err = svc.telegram_test()
                    return self._send(200 if ok else 502, {"ok": ok, "error": err})
                if path == "/reload":
                    ok, err = svc.reload_config()
                    return self._send(200 if ok else 400, {"ok": ok, "error": err})
                if path == "/analyse":
                    return self._send(200, {"ok": True, **svc.analyse_now()})
                if path == "/report":
                    n = int(self.headers.get("Content-Length") or 0)
                    try:
                        kind = (json.loads(self.rfile.read(n) or b"{}") if n else {}).get("kind")
                    except ValueError:
                        kind = None
                    if kind not in ("premarket", "opening", "midday", "eod", "weekly", "monthly"):
                        return self._send(400, {"error": "unknown report kind"})
                    return self._send(200, svc.report_now(kind))
                return self._send(404, {"error": "not found"})

        try:
            self.httpd = ThreadingHTTPServer((LOOPBACK, self.port), H)
        except OSError as e:
            self.error = f"control API not started on {LOOPBACK}:{self.port}: {e}"
            return False
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="control-api", daemon=True)
        self.thread.start()
        return True

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
