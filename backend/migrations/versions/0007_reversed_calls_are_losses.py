"""A call that reversed and never came back is graded a loss (DECISIONS D36).

Regrades call-ledger rows recorded before the rule: where the side that was graded is not the
side first called and the row says WIN, it becomes LOSS. The final read is marked
(`flipped_from`, `right` false, `regraded` "D36", and the old value in `right_before`) so every
changed row can be found and the change undone. Raw recordings and signal events are untouched.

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
REVERSED = """
    reads ? 'final' AND final_side IS NOT NULL
    AND COALESCE(reads->'called'->>'side', reads->'locked'->>'side') IS NOT NULL
    AND COALESCE(reads->'called'->>'side', reads->'locked'->>'side') <> final_side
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
            'flipped_from', COALESCE(reads->'called'->>'side', reads->'locked'->>'side'),
            'right_before', reads->'final'->'right', 'right', false, 'regraded', 'D36'))
        WHERE result = 'WIN' AND {REVERSED}"""))
    # 2. rows already a loss: only label them, so the dashboard can say why
    bind.execute(sa.text(f"""
        UPDATE call_records SET
          reads = jsonb_set(reads, '{{final}}', (reads->'final') || jsonb_build_object(
            'flipped_from', COALESCE(reads->'called'->>'side', reads->'locked'->>'side')))
        WHERE result = 'LOSS' AND {REVERSED}"""))


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("call_records"):
        return
    bind.execute(sa.text("""
        UPDATE call_records SET result = 'WIN',
          reads = jsonb_set(reads, '{final}', ((reads->'final') - 'flipped_from' - 'right_before' - 'regraded')
                            || jsonb_build_object('right', COALESCE(reads->'final'->'right_before', 'true'::jsonb)))
        WHERE reads->'final'->>'regraded' = 'D36'"""))
    bind.execute(sa.text("""
        UPDATE call_records SET reads = jsonb_set(reads, '{final}', (reads->'final') - 'flipped_from')
        WHERE reads->'final' ? 'flipped_from'"""))
