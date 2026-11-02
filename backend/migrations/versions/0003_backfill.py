"""Backfill tables: venue price history and 1-minute index.

Revision ID: 0003
Revises: 0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_points",
        sa.Column("slug", sa.String(96), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("long_price", sa.Numeric(20, 8)),
        sa.Column("short_price", sa.Numeric(20, 8)),
    )
    op.create_table(
        "index_minutes",
        sa.Column("asset", sa.String(16), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("close", sa.Numeric(20, 8), nullable=False),
    )
    conn = op.get_bind()
    if conn.execute(text("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'")).first():
        for table in ("price_points", "index_minutes"):
            conn.execute(text(f"SELECT create_hypertable('{table}', 'ts', chunk_time_interval => INTERVAL '7 days', "
                              "if_not_exists => TRUE, migrate_data => TRUE)"))


def downgrade() -> None:
    op.drop_table("index_minutes")
    op.drop_table("price_points")
