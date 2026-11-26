"""Paper positions hold to settlement, like live ones (DECISIONS D31).

Saves a new settings version with exit_policy = "hold" when the newest saved version still has
"exit_if_better". Nothing else in the saved settings changes; the owner can switch it back on the
Settings page, and the previous version stays in the history.

Revision ID: 0006
Revises: 0005
"""
from __future__ import annotations

import hashlib
import json

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

REASON = ("Paper now holds to settlement like live (D31): early exits sold on model noise and paid "
          "spread and fees twice — 177 paper exits realized −$324 vs +$26 had they been held (2026-11-10 → 11-12).")


def upgrade() -> None:
    bind = op.get_bind()
    row = bind.execute(sa.text("SELECT version, data FROM settings_versions ORDER BY version DESC LIMIT 1")).first()
    if row is None:
        return                      # no saved settings yet: the code default ("hold") applies
    version, data = row[0], row[1]
    if isinstance(data, str):
        data = json.loads(data)
    if data.get("exit_policy") != "exit_if_better":
        return
    data = {**data, "exit_policy": "hold"}
    try:                            # the hash the app would compute for these settings
        from ticklock.config_schema import parse_settings
        digest = parse_settings(data).config_hash()
    except Exception:               # noqa: BLE001 - informational column; never block a deploy on it
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]
    bind.execute(sa.text("INSERT INTO settings_versions (version, created_by, reason, data, config_hash) "
                         "VALUES (:v, 'system:D31', :r, CAST(:d AS jsonb), :h)"),
                 {"v": version + 1, "r": REASON, "d": json.dumps(data), "h": digest})


def downgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM settings_versions WHERE created_by = 'system:D31'"))
