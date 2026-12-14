"""
Publisher — pushes engine documents to the website's /api/ingest.

  local mode   ENGINE_LOCAL_INGEST_URL / [publish] local_ingest_url (default
               http://127.0.0.1:3000/api/ingest): the Next.js app on this laptop;
               full documents including account figures
  hosted mode  WEB_INGEST_URL (the Vercel site): outbound HTTPS only — nothing
               connects INTO the laptop; account figures are stripped (state.public)

Documents: kind "engine" (full state), "engine_heartbeat" (small, every
heartbeat_seconds, even when the market is closed), "engine_lab".
Bearer token: WEB_INGEST_TOKEN.

Sending happens on a background thread so a slow or unreachable website never
stalls the analysis loop. Per (target, kind) only the NEWEST document is kept:
after a network outage the site receives the current state, not a backlog of
stale ones. The website itself marks a heartbeat older than ~3 intervals as
STALE / OFFLINE — old data is never shown as live.
"""

from __future__ import annotations

import json
import threading
import time

import requests

from engine import state as st


class Publisher:
    def __init__(self, local_url: str | None, hosted_url: str | None, token: str | None, log=print):
        self.targets = [(u, kind) for u, kind in ((local_url, "local"), (hosted_url, "hosted")) if u]
        self.token = token
        self.log = log
        self.pending: dict[tuple[str, str], dict] = {}
        self.last_ok: dict[str, float] = {}
        self.last_err: dict[str, str] = {}
        self.sent = 0
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self._err_logged: dict[str, float] = {}

    # ── transport ────────────────────────────────────────────────────────
    def _post(self, url: str, doc: dict, attempts: int = 3) -> tuple[bool, str | None]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = json.dumps(doc, default=str, allow_nan=False)
        err = None
        for attempt in range(attempts):
            try:
                r = requests.post(url, data=body, headers=headers, timeout=15)
                if r.ok:
                    return True, None
                err = f"HTTP {r.status_code} {r.text[:160]}"
                if r.status_code in (400, 401, 403, 413, 422):
                    return False, err          # not retryable
            except requests.RequestException as e:
                err = f"{type(e).__name__}: {str(e)[:120]}"
            if attempt < attempts - 1:
                time.sleep(0.8 * (2 ** attempt))
        return False, err

    def _record(self, kind: str, ok: bool, err: str | None):
        if ok:
            if kind in self.last_err:
                self.log(f"publish {kind}: reachable again")
            self.last_ok[kind] = time.time()
            self.last_err.pop(kind, None)
            self._err_logged.pop(kind, None)
            self.sent += 1
        else:
            first = kind not in self.last_err
            self.last_err[kind] = err or "failed"
            # a target that stays down (e.g. the local website not started) is logged once, then hourly
            if first or time.time() - self._err_logged.get(kind, 0) > 3600:
                self._err_logged[kind] = time.time()
                self.log(f"[WARN] publish {kind}: {err}" + (" — retrying quietly" if first else " — still failing"))

    def _docs_for(self, doc: dict) -> list[tuple[str, str, dict]]:
        return [(url, kind, doc if kind == "local" else st.public(doc)) for url, kind in self.targets]

    # ── API ──────────────────────────────────────────────────────────────
    def publish(self, doc: dict, wait: bool = False) -> dict:
        """Queue `doc` for every target (newest wins). wait=True sends now and returns {target: ok}."""
        if wait:
            out = {}
            for url, kind, d in self._docs_for(doc):
                ok, err = self._post(url, d)
                self._record(kind, ok, err)
                out[kind] = ok
            return out
        with self._cv:
            for url, kind, d in self._docs_for(doc):
                self.pending[(kind, str(doc.get("kind")))] = {"url": url, "doc": d}
            self._cv.notify()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="publisher", daemon=True)
            self._thread.start()
        return {kind: None for _, kind in self.targets}

    def _loop(self):
        while True:
            with self._cv:
                while not self.pending:
                    self._cv.wait(timeout=30)
                key, item = next(iter(self.pending.items()))
                del self.pending[key]
            ok, err = self._post(item["url"], item["doc"])
            self._record(key[0], ok, err)
            if not ok:
                with self._cv:   # keep the newest copy for the next attempt unless a newer one arrived
                    self.pending.setdefault(key, item)
                time.sleep(5)

    def flush(self, timeout: float = 10.0):
        t0 = time.time()
        while self.pending and time.time() - t0 < timeout:
            time.sleep(0.2)

    def health(self) -> dict:
        return {k: {"last_ok": self.last_ok.get(k), "error": self.last_err.get(k),
                    "pending": any(p[0] == k for p in self.pending)} for _, k in self.targets}
