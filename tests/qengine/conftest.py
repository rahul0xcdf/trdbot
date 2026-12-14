"""Shared fixtures: an embedded PostgreSQL (pgserver) with every migration applied."""

from __future__ import annotations

import tempfile

import pytest


@pytest.fixture(scope="session")
def pg_url():
    try:
        import pgserver
        import psycopg  # noqa: F401
    except ImportError:
        pytest.skip("pgserver / psycopg not installed")
    d = tempfile.mkdtemp(prefix="trdbot-pg-")
    srv = pgserver.get_server(d, cleanup_mode="stop")
    from engine.db import migrate
    uri = srv.get_uri()
    migrate.apply(uri, log=lambda *_: None)
    yield uri
    srv.cleanup()


@pytest.fixture()
def pg_store(pg_url):
    import psycopg
    from engine.db.pgstore import PgStore
    with psycopg.connect(pg_url, autocommit=True) as c:      # clean slate per test (keep instruments)
        c.execute("truncate market.candles, market.option_chain_snapshots, analytics.zones, analytics.signals, "
                  "ops.notifications, ops.engine_events, ops.service_state, ops.engine_documents, trading.paper_executions, "
                  "trading.paper_orders, trading.paper_positions, trading.day_state, trading.forward_trades, "
                  "trading.risk_events, ops.reports, ops.system_config, ops.audit_log cascade")
    st = PgStore(pg_url, log=lambda *_: None)
    yield st
    st.close()
