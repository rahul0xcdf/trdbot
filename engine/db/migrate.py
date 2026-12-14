"""
Schema migrations for the engine — the SAME files and the SAME `schema_migrations`
table as the website's `npm run db:migrate` (web/db/migrations/*.sql), so either tool
can bring a database up to date and neither re-applies the other's work.

  ./trdbot db status     which migrations are applied / pending
  ./trdbot db migrate    apply pending migrations (each in its own transaction)

Migrations should run over the DIRECT (unpooled) connection: set
ENGINE_DATABASE_URL_UNPOOLED or DATABASE_URL_UNPOOLED; the pooled URL is used as a fallback.
"""

from __future__ import annotations

import os
from pathlib import Path

DIR = Path(__file__).resolve().parents[2] / "web" / "db" / "migrations"


def migration_url() -> str:
    for k in ("ENGINE_DATABASE_URL_UNPOOLED", "DATABASE_URL_UNPOOLED", "ENGINE_DATABASE_URL", "DATABASE_URL"):
        if os.environ.get(k):
            return os.environ[k]
    raise RuntimeError("no database URL: set DATABASE_URL (and DATABASE_URL_UNPOOLED for migrations) in .env")


def files(directory: Path = DIR) -> list[Path]:
    return sorted(p for p in directory.glob("*.sql"))


def status(url: str | None = None, directory: Path = DIR) -> dict:
    import psycopg
    with psycopg.connect(url or migration_url(), autocommit=True, prepare_threshold=None) as c:
        c.execute("create table if not exists schema_migrations (name text primary key, "
                  "applied_at timestamptz not null default now())")
        done = {r[0]: r[1] for r in c.execute("select name, applied_at from schema_migrations").fetchall()}
    fs = [p.name for p in files(directory)]
    return {"applied": [{"name": n, "applied_at": done[n].isoformat()} for n in fs if n in done],
            "pending": [n for n in fs if n not in done], "unknown_applied": sorted(set(done) - set(fs))}


def apply(url: str | None = None, directory: Path = DIR, log=print) -> list[str]:
    import psycopg
    applied: list[str] = []
    with psycopg.connect(url or migration_url(), autocommit=True, prepare_threshold=None) as c:
        c.execute("create table if not exists schema_migrations (name text primary key, "
                  "applied_at timestamptz not null default now())")
        done = {r[0] for r in c.execute("select name from schema_migrations").fetchall()}
        for p in files(directory):
            if p.name in done:
                continue
            sql = p.read_text()
            with c.transaction():
                c.execute(sql)
                c.execute("insert into schema_migrations (name) values (%s)", (p.name,))
            applied.append(p.name)
            log(f"[migrate] applied {p.name}")
    return applied
