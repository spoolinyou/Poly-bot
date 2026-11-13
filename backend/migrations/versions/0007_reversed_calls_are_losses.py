"""A call that reversed and never came back is graded a loss (DECISIONS D36).

Regrades call-ledger rows recorded before the rule: where the side that was graded is not the
side first called and the row says WIN, it becomes LOSS. Every row this migration touches is
marked in its final read (`regraded: "D36"` with the old value in `right_before`, or
`labelled: "D36"` where only the explanation was added), so the downgrade restores exactly those
rows and leaves alone anything written by the Engine afterwards. Raw recordings and signal events
are untouched.

Revision ID: 0007
Revises: 0006
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# the first call's side: the first CALLED read, else the LOCKED read (a lock never reverses)
FIRST = "COALESCE(reads->'called'->>'side', reads->'locked'->>'side')"
REVERSED = f"""
    jsonb_typeof(reads->'final') = 'object' AND final_side IS NOT NULL
    AND {FIRST} IS NOT NULL AND {FIRST} <> final_side
    AND NOT (reads->'final' ? 'flipped_from')
"""


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("call_records"):
        return
    # 1. rows graded WIN on the side the call ended on: now a loss
    bind.execute(sa.text(f"""
        UPDATE call_records SET result = 'LOSS',
          reads = jsonb_set(reads, '{{final}}', (reads->'final') || jsonb_build_object(
            'flipped_from', {FIRST}, 'right_before', COALESCE(reads->'final'->'right', 'null'::jsonb),
            'right', false, 'regraded', 'D36'))
        WHERE result = 'WIN' AND {REVERSED}"""))
    # 2. rows already a loss (or void): only label them, so the dashboard can say why
    bind.execute(sa.text(f"""
        UPDATE call_records SET
          reads = jsonb_set(reads, '{{final}}', (reads->'final') || jsonb_build_object(
            'flipped_from', {FIRST}, 'labelled', 'D36'))
        WHERE result IN ('LOSS', 'VOID') AND {REVERSED}"""))


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("call_records"):
        return
    bind.execute(sa.text("""
        UPDATE call_records SET result = 'WIN',
          reads = jsonb_set(reads, '{final}', CASE
            WHEN jsonb_typeof(reads->'final'->'right_before') = 'null'
              THEN (reads->'final') - 'flipped_from' - 'right_before' - 'regraded' - 'right'
            ELSE ((reads->'final') - 'flipped_from' - 'right_before' - 'regraded')
                 || jsonb_build_object('right', reads->'final'->'right_before') END)
        WHERE reads->'final'->>'regraded' = 'D36'"""))
    bind.execute(sa.text("""
        UPDATE call_records SET reads = jsonb_set(reads, '{final}', (reads->'final') - 'flipped_from' - 'labelled')
        WHERE reads->'final'->>'labelled' = 'D36'"""))
