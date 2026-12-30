"""Connection pool and a tiny migration runner."""
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).parent / "migrations"


def _configure(conn: psycopg.Connection) -> None:
    conn.autocommit = True         # multi-statement writes use conn.transaction() explicitly
    conn.row_factory = dict_row
    conn.prepare_threshold = None  # stay compatible with transaction-mode poolers


def make_pool(url: str) -> ConnectionPool:
    # min_size=0 and the liveness check let a scale-to-zero database (Neon) go to sleep.
    return ConnectionPool(
        url, min_size=0, max_size=4, max_idle=60, timeout=30,
        configure=_configure, check=ConnectionPool.check_connection, open=True,
    )


def connect(url: str) -> psycopg.Connection:
    conn = psycopg.connect(url)
    _configure(conn)
    return conn


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply migrations that have not run yet. Safe to call on every start."""
    applied = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(727001)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done:
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
    return applied
