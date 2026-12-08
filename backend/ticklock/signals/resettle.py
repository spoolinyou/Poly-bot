"""Re-settling windows the Engine voided or never graded while its settlement scan was stuck (D74).

2026-12-06/07: the venue resolved 151 Up/Down windows with no price to beat. The Engine never graded
them, they pinned its settlement scan, and from 07:00 UTC on 7 Dec it voided every 5 m / 15 m window (and
from 21:00 UTC every 1 h window) two hours after its end: call records with no outcome, paper positions
closed VOID at $0, and the 151 windows' positions left open.

This puts back what the venue actually paid, window by window, from the venue's own market record:
  * live call records with no outcome: outcome, result (D36: a call that reversed for good is a loss),
    each read's right/wrong, and the window's RESOLVED signal event;
  * windows the Engine tracked but never wrote a record for: a record rebuilt from the signal log
    (source "history": the checkpoint reads were only in memory), and a RESOLVED signal event;
  * paper trades closed VOID at resolution: WIN / LOSS and P&L, as the Engine pays them;
  * the market row: status, settlement and outcome.
Live trades are never touched (the venue's own positions are the record there). A window the venue
has not resolved stays as it is. Re-running it changes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, select

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.research.calls_backfill import build_history_row
from ticklock.signals.engine import State
from ticklock.signals.ledger import FIRST_SIDE_STATES, mark_reversed
from ticklock.venue.models import UpDownMarket

log = logging.getLogger("ticklock.engine")

NOTE = "re-graded from the venue's result after the settlement scan was stuck (D74)"


@dataclass
class Repaired:
    records: int = 0                 # live records that had no outcome
    rebuilt: int = 0                 # tracked windows that had no record
    trades: list[tuple[str, datetime, Decimal]] = field(default_factory=list)   # (strategy, closed_at, new P&L)
    unresolved: int = 0              # the venue has no result either: left as they are
    looked_up: int = 0


def regrade(reads: dict[str, dict[str, Any]], final_side: str | None, outcome: str) -> tuple[dict[str, Any], str]:
    """A record's reads and result once its outcome is known, by the Engine's own rules: each read is right
    when its side is the outcome; the result is VOID with no call, LOSS when the call reversed and never
    came back (the final read carries `flipped_from`, D36), else WIN / LOSS on the final side."""
    out = {k: dict(v) for k, v in (reads or {}).items()}
    for r in out.values():
        r["right"] = r.get("side") == outcome
    final = out.get("final") or {}
    mark_reversed(out, final.get("flipped_from"), final_side, outcome)
    if not final_side:
        return out, "VOID"
    if final.get("flipped_from") and final.get("flipped_from") != final_side:
        return out, "LOSS"
    return out, "WIN" if final_side == outcome else "LOSS"


def final_from_log(events: list[tuple[str, str | None]]) -> tuple[str | None, str | None]:
    """(first called side, graded side) from a window's logged calls, oldest first, as the Engine grades:
    the locked side, else the last called side."""
    first = locked = called = None
    for state, side in events:
        try:
            st = State(state)
        except ValueError:
            continue
        if not side:
            continue
        if first is None and st in FIRST_SIDE_STATES:
            first = side
        if st in (State.LOCKED, State.LOCKED_AT_RISK):
            locked = locked or side
        if st in (State.CALLED, State.NO_TRADE_NO_EDGE, State.FLIPPED):
            called = side
    return first, locked or called


def paper_pnl(t: m.BotTrade, outcome: str) -> tuple[str, Decimal]:
    """As the Engine pays a position held to resolution: $1 a contract on the winning side, less cost."""
    cost = t.qty * t.avg_cost + t.fees
    win = t.side == outcome
    return ("WIN" if win else "LOSS"), ((t.qty if win else Decimal(0)) - cost).quantize(Decimal("0.0001"))


async def _candidates(since: datetime, until: datetime, windows: list[str]) -> tuple[set[str], set[str], set[str]]:
    async with session_scope() as s:
        void = set((await s.execute(select(m.CallRecord.slug).where(
            m.CallRecord.source == "live", m.CallRecord.outcome.is_(None),
            m.CallRecord.window_end >= since, m.CallRecord.window_end < until))).scalars())
        missing = set((await s.execute(select(m.Market.slug).where(
            m.Market.window_end >= since, m.Market.window_end < until, m.Market.horizon.in_(windows),
            ~exists().where(m.CallRecord.slug == m.Market.slug),
            exists().where(m.SignalEvent.slug == m.Market.slug)))).scalars())
        trades = set((await s.execute(select(m.BotTrade.slug).where(
            m.BotTrade.mode == "paper", m.BotTrade.outcome == "VOID", m.BotTrade.exit_reason == "RESOLVED",
            m.BotTrade.opened_at >= since, m.BotTrade.opened_at < until))).scalars())
    return void, missing, trades


async def _apply(mk: UpDownMarket, outcome: str, rebuild: bool, windows: set[str], out: Repaired) -> None:
    async with session_scope() as s:
        row = await s.get(m.Market, mk.slug)
        if row is not None:
            row.status, row.outcome = mk.status, outcome
            if mk.settlement_price is not None:
                row.settlement_price = mk.settlement_price
            if row.price_to_beat is None and mk.price_to_beat is not None:
                row.price_to_beat = mk.price_to_beat
        rec = await s.get(m.CallRecord, mk.slug)
        resolved_ev = (await s.execute(select(m.SignalEvent).where(
            m.SignalEvent.slug == mk.slug, m.SignalEvent.state == State.RESOLVED.value)
            .order_by(m.SignalEvent.ts.desc()).limit(1))).scalars().first()
        if rec is not None and rec.outcome is None:
            reads, result = regrade(rec.reads or {}, rec.final_side, outcome)
            rec.outcome, rec.result, rec.reads = outcome, result, reads
            if resolved_ev is not None:
                resolved_ev.inputs = {**(resolved_ev.inputs or {}), "outcome": outcome, "result": result,
                                      "regraded": NOTE}
                resolved_ev.reason = f"{result} (outcome {outcome}; {NOTE})"
            out.records += 1
        elif rec is None and rebuild and row is not None:
            evs = (await s.execute(select(m.SignalEvent.ts, m.SignalEvent.state, m.SignalEvent.side,
                                          m.SignalEvent.confidence, m.SignalEvent.market_price, m.SignalEvent.inputs)
                                   .where(m.SignalEvent.slug == mk.slug, m.SignalEvent.state != State.RESOLVED.value)
                                   .order_by(m.SignalEvent.ts).limit(2000))).all()
            log_calls = [((inp or {}).get("call") or st, side) for _ts, st, side, _c, _p, inp in evs]
            first, side = final_from_log(log_calls)
            result = "VOID" if not side else "LOSS" if first and first != side else (
                "WIN" if side == outcome else "LOSS")
            history = [(ts, (inp or {}).get("call") or st, sd, None if c is None else float(c),
                        None if p is None else float(p)) for ts, st, sd, c, p, inp in evs]
            fields = build_history_row(row, history, (side, {"outcome": outcome, "result": result,
                                                            "first_side": first}), windows)
            s.add(m.CallRecord(**fields))
            if resolved_ev is None:      # (the Engine's trace id for the window, as runner.trace_for)
                s.add(m.SignalEvent(slug=mk.slug, state=State.RESOLVED.value, prev_state=None, side=side,
                                    reason=f"{result} (outcome {outcome}; {NOTE})",
                                    inputs={"outcome": outcome, "result": result, "first_side": first,
                                            "regraded": NOTE},
                                    trace_id=hashlib.sha256(mk.slug.encode()).hexdigest()[:16]))
            out.rebuilt += 1
        trades = (await s.execute(select(m.BotTrade).where(
            m.BotTrade.slug == mk.slug, m.BotTrade.mode == "paper", m.BotTrade.outcome == "VOID",
            m.BotTrade.exit_reason == "RESOLVED"))).scalars().all()
        for t in trades:
            t.outcome, t.pnl = paper_pnl(t, outcome)
            if t.closed_at is not None:
                out.trades.append((t.strategy_id, t.closed_at, t.pnl))


async def resettle(get_market: Callable[[str], Awaitable[UpDownMarket | None]], since: datetime, until: datetime,
                   windows: list[str], pause_s: float = 0.25) -> Repaired:
    """Look each affected window up at the venue (one request every `pause_s`) and put back its result."""
    void, missing, trades = await _candidates(since, until, windows)
    out = Repaired()
    for slug in sorted(void | missing | trades):
        try:
            mk = await get_market(slug)
        except Exception as exc:                 # one failed look-up must not stop the rest
            log.debug("re-settle look-up %s failed: %s", slug, exc)
            mk = None
        out.looked_up += 1
        outcome = mk.outcome() if mk is not None else None
        if mk is None or outcome is None:
            out.unresolved += 1
        else:
            await _apply(mk, outcome, slug in missing, set(windows), out)
        if pause_s:
            await asyncio.sleep(pause_s)
    if out.records or out.rebuilt or out.trades:
        log.info("re-settled %d voided records, rebuilt %d, %d paper trades (%d windows still unresolved)",
                 out.records, out.rebuilt, len(out.trades), out.unresolved)
    return out
