"""TimescaleDB hypertables, compression and retention for market data.

Skips cleanly when the timescaledb extension isn't installed (plain PostgreSQL in
local tests); production runs the timescale/timescaledb image.

Revision ID: 0002
Revises: 0001
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# table, segment-by columns, chunk interval, compress after, keep raw for
HYPERTABLES = [
    ("index_ticks", "asset", "1 day", "3 days", None),
    ("book_snapshots", "slug", "1 day", "2 days", "180 days"),
    ("venue_trades", "slug", "1 day", "3 days", None),
    ("spot_ticks", "exchange, symbol", "1 day", "2 days", "120 days"),
    ("feed_health", "feed", "7 days", "7 days", "60 days"),
]


def _timescale_available(conn) -> bool:  # type: ignore[no-untyped-def]
    row = conn.execute(text("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'")).first()
    return row is not None


def upgrade() -> None:
    conn = op.get_bind()
    if not _timescale_available(conn):
        print("timescaledb not available: keeping plain tables")  # noqa: T201
        return
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
    for table, segment_by, chunk, compress_after, retain in HYPERTABLES:
        conn.execute(text(
            f"SELECT create_hypertable('{table}', 'ts', chunk_time_interval => INTERVAL '{chunk}', "
            "if_not_exists => TRUE, migrate_data => TRUE)"
        ))
        conn.execute(text(
            f"ALTER TABLE {table} SET (timescaledb.compress, timescaledb.compress_segmentby = '{segment_by}', "
            "timescaledb.compress_orderby = 'ts DESC')"
        ))
        conn.execute(text(
            f"SELECT add_compression_policy('{table}', INTERVAL '{compress_after}', if_not_exists => TRUE)"
        ))
        if retain:
            conn.execute(text(f"SELECT add_retention_policy('{table}', INTERVAL '{retain}', if_not_exists => TRUE)"))


def downgrade() -> None:
    conn = op.get_bind()
    if not _timescale_available(conn):
        return
    for table, *_ in HYPERTABLES:
        conn.execute(text(f"SELECT remove_retention_policy('{table}', if_exists => TRUE)"))
        conn.execute(text(f"SELECT remove_compression_policy('{table}', if_exists => TRUE)"))
