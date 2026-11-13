"""Fill call_records for markets graded before the Engine kept a live ledger, from the logged
state changes (signal_events). Idempotent: markets that already have a row are skipped."""

from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.signals.ledger import history_reads, mark_reversed
from ticklock.store import current_settings
from ticklock.venue.fees import DEFAULT_TAKER_THETA

log = logging.getLogger(__name__)


def build_history_row(market: Any, events: list[tuple[Any, str, str | None, float | None, float | None]],
                      resolved: tuple[str | None, dict[str, Any]], windows: set[str]) -> dict[str, Any]:
    start, end = market.window_start.timestamp(), market.window_end.timestamp()
    span = max(1.0, end - start)
    evs = [(max(0.0, (ts.timestamp() - start) / span), state, side, conf, price)
           for ts, state, side, conf, price in events if ts.timestamp() <= end]
    side, inputs = resolved
    outcome = inputs.get("outcome")
    theta = getattr(market, "fee_coefficient", None) or DEFAULT_TAKER_THETA
    reads = history_reads(evs, outcome, Decimal(str(theta)))
    if side:
        src = reads.get("locked") if reads.get("locked", {}).get("side") == side else reads.get("called")
        reads["final"] = {**(src or {"conf": None, "price": None, "fee": None, "frac": None, "p_up": None}),
                          "side": side, "state": (src or {}).get("state", ""),
                          "right": None if outcome is None else side == outcome}
        if reads["final"]["conf"] is None:
            reads.pop("final")
    flips = sum(1 for _, st, _, _, _ in evs if st == "FLIPPED")
    result = inputs.get("result") or "VOID"
    # Markets graded before D36 called a reversed call a WIN when the side it ended on won. The rule
    # applies to the market's result whether or not a final read could be rebuilt.
    first = inputs.get("first_side") or (reads.get("called") or reads.get("locked") or {}).get("side")
    mark_reversed(reads, first, side, outcome)
    if first and side and first != side and result == "WIN":
        result = "LOSS"
    return {"slug": market.slug, "asset": market.asset, "horizon": market.horizon,
            "window_start": market.window_start, "window_end": market.window_end, "outcome": outcome,
            "result": result, "final_side": side,
            "final_state": (reads.get("final") or {}).get("state") or "", "observed_from": None, "flips": flips,
            "reads": reads, "source": "history", "traded_window": market.horizon in windows}


async def backfill_call_records(batch: int = 400, max_markets: int = 60_000) -> int:
    done = 0
    async with session_scope() as s:
        runtime, _ = await current_settings(s)
        have = set((await s.execute(select(m.CallRecord.slug))).scalars())
        resolved = (await s.execute(select(m.SignalEvent.slug, m.SignalEvent.side, m.SignalEvent.inputs).where(
            m.SignalEvent.state == "RESOLVED"))).all()
    todo = {slug: (side, inputs or {}) for slug, side, inputs in resolved if slug not in have}
    slugs = list(todo)[:max_markets]
    windows = set(runtime.windows)
    for i in range(0, len(slugs), batch):
        chunk = slugs[i:i + batch]
        async with session_scope() as s:
            markets = {mk.slug: mk for mk in (await s.execute(select(m.Market).where(m.Market.slug.in_(chunk)))).scalars()}
            evs: dict[str, list[tuple[Any, str, str | None, float | None, float | None]]] = defaultdict(list)
            for slug, ts, state, side, conf, price in (await s.execute(
                    select(m.SignalEvent.slug, m.SignalEvent.ts, m.SignalEvent.state, m.SignalEvent.side,
                           m.SignalEvent.confidence, m.SignalEvent.market_price)
                    .where(m.SignalEvent.slug.in_(chunk), m.SignalEvent.state != "RESOLVED")
                    .order_by(m.SignalEvent.ts))).all():
                evs[slug].append((ts, state, side, None if conf is None else float(conf),
                                  None if price is None else float(price)))
            for slug in chunk:
                mk = markets.get(slug)
                if mk is None:
                    continue
                s.add(m.CallRecord(**build_history_row(mk, evs.get(slug, []), todo[slug], windows)))
                done += 1
    if done:
        log.info("call ledger: %d markets rebuilt from logged state changes", done)
    return done
