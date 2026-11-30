"""SquawkBot (D63): exit details on bot trades, and the triggers a risk filter blocked or a dip never filled.

Revision ID: 0009
Revises: 0008
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

PRICE = sa.Numeric(20, 8)


def upgrade() -> None:
    op.add_column("bot_trades", sa.Column("exit_price", PRICE, nullable=True))
    op.add_column("bot_trades", sa.Column("held_pnl", PRICE, nullable=True))     # the same position held to resolution
    op.add_column("bot_trades", sa.Column("details", JSONB(), nullable=True))    # SquawkBot: mode, stop, exit state
    op.create_table(
        "squawk_triggers",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False, index=True),
        sa.Column("strategy_id", sa.String(48), nullable=False, index=True),
        sa.Column("slug", sa.String(96), nullable=False, index=True),
        sa.Column("asset", sa.String(16), nullable=False),
        sa.Column("horizon", sa.String(8), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),          # blocked | armed_unfilled
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("price", PRICE, nullable=True),
        sa.Column("seconds_left", sa.Numeric(10, 1), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("config_hash", sa.String(16), nullable=False, server_default=""),
        sa.Column("outcome", sa.String(8), nullable=True),          # graded at settlement
        sa.Column("win", sa.Boolean(), nullable=True),
        sa.Column("ev_contract", PRICE, nullable=True),
    )


def downgrade() -> None:
    op.drop_table("squawk_triggers")
    op.drop_column("bot_trades", "details")
    op.drop_column("bot_trades", "held_pnl")
    op.drop_column("bot_trades", "exit_price")
