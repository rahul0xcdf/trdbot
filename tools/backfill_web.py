"""
One-off: push history the engine already has to the web terminal.

  * data/premarket_report.json   → an "ai_premarket" snapshot
  * data/signals.db nse_snapshots → the daily PCR / VIX / max pain / FII-DII series

Usage (from the repo root):
  WEB_INGEST_URL=https://<app>.vercel.app/api/ingest WEB_INGEST_TOKEN=... python tools/backfill_web.py
Without WEB_INGEST_URL it writes data/web/*.json instead.
"""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from modules import publish  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def premarket_snapshot() -> dict | None:
    path = ROOT / "data/premarket_report.json"
    if not path.exists():
        return None
    report = json.loads(path.read_text())
    payload = publish.build_ai_premarket_payload(report, nse=None, scan=None)
    # Use the time the report was actually generated, not now.
    try:
        t = datetime.strptime(report["generated_at"].replace(" IST", ""), "%d %b %Y %I:%M %p")
        payload["generated_at"] = t.replace(tzinfo=publish.IST).isoformat(timespec="seconds")
    except Exception as e:
        print(f"[WARN] generated_at not parsed: {e}")
    payload["source"] = {"engine": "trdbot", "backfill": "data/premarket_report.json"}
    return payload


def metrics_rows() -> list[dict]:
    db = ROOT / "data/signals.db"
    if not db.exists():
        return []
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT ts, pcr, vix, max_pain, fii_net, dii_net FROM nse_snapshots ORDER BY ts").fetchall()
    out = []
    for ts, pcr, vix, max_pain, fii, dii in rows:
        t = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)  # logged as naive UTC
        out.append({"ts": t.isoformat(timespec="seconds"), "pcr": pcr, "vix": vix,
                    "max_pain": max_pain, "fii_net": fii, "dii_net": dii, "source": "signals.db"})
    return out


def main():
    snap = premarket_snapshot()
    if snap:
        publish.send(snap)
    rows = metrics_rows()
    if rows:
        publish.send({"schema_version": publish.SCHEMA_VERSION, "session": "metrics",
                      "kind": "metrics", "rows": rows})
    print(f"[OK] backfill: snapshot={'yes' if snap else 'no'} metrics={len(rows)} rows")


if __name__ == "__main__":
    main()
