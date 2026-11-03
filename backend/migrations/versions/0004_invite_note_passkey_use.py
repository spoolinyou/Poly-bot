"""Invite notes and passkey last-used time.

Revision ID: 0004
Revises: 0003
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invites", sa.Column("note", sa.String(80), nullable=False, server_default=""))
    op.add_column("webauthn_credentials", sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("webauthn_credentials", "last_used_at")
    op.drop_column("invites", "note")
