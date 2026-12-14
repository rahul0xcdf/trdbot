"""
trdbot quantitative engine — NIFTY 50 + SENSEX market structure, setups,
options contract checks, risk gate and paper trading.

Runs locally (`python main.py run`). Every number the web desk and Telegram
show comes from the objects built here; nothing is recomputed elsewhere.
See docs/ENGINE_AUDIT.md for why it exists and docs/OPERATING.md to run it.
"""

__version__ = "1.0.0"
