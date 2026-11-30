"""
Strategy lab: replay every strategy over the recent market and publish the
comparison report to the website (kind "lab"), or to data/web/lab.json with
DRY_RUN=1 / no WEB_INGEST_URL. Runs nightly from the Live Desk workflow.

  python tools/strategy_lab.py [sessions=40]

Option prices are modelled (see modules/lab.py) — the live desk is the real test.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import desk, lab  # noqa: E402


def main(days: int = 40):
    settings = desk.fetch_settings() or {}
    rep = lab.run(days=days, settings=settings)
    if not rep.get("ok"):
        print(f"[ERROR] lab: {rep.get('reason')}")
        return
    print(f"\n{'strategy':32} {'trades':>6} {'win%':>5} {'net ₹':>9} {'PF':>5} {'maxDD ₹':>9} {'trend':>8} {'range':>8} {'last10':>8}")
    for r in rep["strategies"]:
        s = r["stats"]
        print(f"{r['name'][:32]:32} {s.get('trades', 0):>6} {s.get('win_rate') or 0:>5.0f} {s.get('net') or 0:>9,.0f} "
              f"{s.get('profit_factor') or 0:>5.2f} {s.get('max_drawdown') or 0:>9,.0f} "
              f"{r['by_regime']['trend']['net'] or 0:>8,.0f} {r['by_regime']['range']['net'] or 0:>8,.0f} {r['recent']['net'] or 0:>8,.0f}")
    print()
    for f in rep["findings"]:
        print(f"• {f['title']}: {f['text']}")
    desk.publish(rep)


if __name__ == "__main__":
    main(*(int(x) for x in sys.argv[1:2]))
