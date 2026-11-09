"""Call ledger (call_records) and dashboard backtest jobs (backtest_jobs).

Revision ID: 0005
Revises: 0004
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "call_records",
        sa.Column("slug", sa.String(96), primary_key=True),
        sa.Column("asset", sa.String(16), nullable=False),
        sa.Column("horizon", sa.String(8), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(8), nullable=True),
        sa.Column("result", sa.String(8), nullable=False),
        sa.Column("final_side", sa.String(8), nullable=True),
        sa.Column("final_state", sa.String(24), nullable=False),
        sa.Column("observed_from", sa.Numeric(6, 4), nullable=True),
        sa.Column("flips", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("reads", JSONB, nullable=False, server_default="{}"),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("traded_window", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_call_records_asset", "call_records", ["asset"])
    op.create_index("ix_call_records_horizon", "call_records", ["horizon"])
    op.create_index("ix_call_records_window_end", "call_records", ["window_end"])
    op.create_index("ix_call_records_source", "call_records", ["source"])
    op.create_table(
        "backtest_jobs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("label", sa.String(80), nullable=False, server_default=""),
        sa.Column("params", JSONB, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_backtest_jobs_created_at", "backtest_jobs", ["created_at"])


def downgrade() -> None:
    op.drop_table("backtest_jobs")
    op.drop_table("call_records")
