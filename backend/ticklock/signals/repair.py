"""Repairing call records written by an Engine that joined the window late (owner's report 2026-11-27).

Before the Engine restored a window's call state from the signal log after a restart, such a record
held only the calls made after the restart: BTC 15 min 12:00 UTC was CALLED DOWN at 7%, the Engine
restarted at 98.8%, saw a LOCKED UP, and the record (and today's tally) graded it a win. This puts
back the window's real first lean / called / locked from the log, its flips, and — when the call ended
on the other side from where it started — the D36 verdict (the final call is graded wrong). Re-running
it changes nothing.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.db import models as m
from ticklock.signals.ledger import mark_reversed, merge_restored, reads_from_log
from ticklock.venue.fees import DEFAULT_TAKER_THETA

log = logging.getLogger("ticklock.engine")

LATE = 0.02            # the Engine first saw the window after 2% of it had gone


def repaired(rec: m.CallRecord, events: list[tuple[int, str, str | None, float | None, float | None]],
             theta: Decimal | None = None) -> dict[str, Any] | None:
    """The record's corrected fields, or None when the log adds nothing."""
    start, end = int(rec.window_start.timestamp() * 1000), int(rec.window_end.timestamp() * 1000)
    hist, flips, first_side, _last = reads_from_log(events, start, end, theta or DEFAULT_TAKER_THETA)
    reads = merge_restored({k: dict(v) for k, v in (rec.reads or {}).items()}, hist)
    for r in reads.values():
        r["right"] = None if rec.outcome is None else r.get("side") == rec.outcome
    reversed_ = mark_reversed(reads, first_side, rec.final_side, rec.outcome)
    result = "LOSS" if reversed_ and rec.outcome is not None and rec.result == "WIN" else rec.result
    new = {"reads": reads, "flips": max(int(rec.flips or 0), flips), "result": result}
    if new == {"reads": rec.reads, "flips": rec.flips, "result": rec.result}:
        return None
    return new


async def repair_late_records(s: AsyncSession, since: datetime) -> int:
    recs = (await s.execute(select(m.CallRecord).where(
        m.CallRecord.source == "live", m.CallRecord.observed_from > LATE, m.CallRecord.window_end >= since))).scalars().all()
    fixed = 0
    for rec in recs:
        rows = (await s.execute(select(m.SignalEvent).where(
            m.SignalEvent.slug == rec.slug, m.SignalEvent.ts >= rec.window_start, m.SignalEvent.ts <= rec.window_end)
            .order_by(m.SignalEvent.ts).limit(2000))).scalars().all()
        events = [(int(r.ts.timestamp() * 1000), (r.inputs or {}).get("call") or r.state, r.side,
                   float(r.confidence) if r.confidence is not None else None,
                   float(r.market_price) if r.market_price is not None else None) for r in rows]
        new = repaired(rec, events)
        if new is None:
            continue
        rec.reads, rec.flips, rec.result = new["reads"], new["flips"], new["result"]
        fixed += 1
    if fixed:
        log.info("repaired %d call records written after a late start (of %d checked)", fixed, len(recs))
    return fixed
