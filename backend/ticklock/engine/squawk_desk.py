"""SquawkBot inside the Engine (D67). Paper only: while hard_rules.LIVE_EXITS_ENABLED is off the Engine's
`_mode_for` never returns live for a SquawkBot strategy, and this desk refuses to act on a live mode.

On each tick the Engine hands the desk a market, its Conditions and CrackerBot's signal. The desk builds
the same observation the simulator builds (`squawk.observe`, aged book only), steps one `SquawkMarket` per
(strategy, market) and carries out the actions on the paper book: IOC buys after the entry jitter and a
re-check, IOC sells at once, resting dip buys and floor sells filled 1¢ through. Every order, fill, trade
and trigger is written like CrackerBot's, plus the exit state (`bot_trades.details`) so a restart can
re-place a resting floor sell. Hard rules: risk filters block entries only; halts send nothing and cancel a
resting floor sell (the position rides); breakers, exposure caps, open-position cap and the order-rate
limit (sells count too) apply.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ticklock import events, hard_rules
from ticklock.config_schema import SquawkStop
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.execution.patient import fast_move
from ticklock.risk.engine import OrderRateLimiter, Position, breakers_block, exposure_check
from ticklock.signals.engine import Conditions, Signal
from ticklock.squawk import (
    ZERO,
    Action,
    CancelEntry,
    CancelSell,
    Enter,
    ExitMachine,
    Obs,
    Record,
    RestSell,
    SellIOC,
    SquawkMarket,
    decision,
    exact_fee,
    fill_buy,
    fill_sell,
    held_pnl,
    observe,
    realized_pnl,
    size_entry,
)
from ticklock.squawk import (
    Position as SqPosition,
)
from ticklock.strategies import SQUAWK_SPECS, by_id
from ticklock.timeutil import now_ms
from ticklock.venue.fees import DEFAULT_TAKER_THETA

if TYPE_CHECKING:
    from ticklock.engine.runner import Engine, MarketCtx, OpenPosition

log = logging.getLogger("ticklock.engine.squawk")
SQUAWK_IDS = frozenset(s.id for s in SQUAWK_SPECS)
CONSERVATIVE_THETA = Decimal("0.095")


@dataclass
class Book4:
    """Order and trade ids the desk keeps for one (strategy, market)."""
    trade_of: dict[int, str] = field(default_factory=dict)     # id(position) → bot_trades.id
    entry_oid: str | None = None
    rest_qty: Decimal = ZERO
    floor_oid: str | None = None
    trace: str = ""
    decisions: list[tuple[int, str, str, str]] = field(default_factory=list)   # (ms, kind, side, price) for tests


class SquawkDesk:
    def __init__(self, eng: Engine) -> None:
        self.eng = eng
        self.markets: dict[tuple[str, str], SquawkMarket] = {}
        self.ids: dict[tuple[str, str], Book4] = {}
        self.rate = OrderRateLimiter()           # SquawkBot's paper orders (entries and sells) — hard rule limits
        self.rng = random.Random()

    # ------------------------------------------------------------------ helpers
    def _obs(self, ctx: MarketCtx, cond: Conditions, sig: Signal | None, at: int) -> Obs:
        eng, mk = self.eng, ctx.market
        aged = eng.spoof.aged(ctx.book, at) if ctx.book is not None else None
        halts = list(cond.halt_reasons)            # incl. the kill switch (risk.engine.halt_reasons)
        last = eng.history.last(mk.asset)
        fast = False
        if last is not None:
            series = {p.second: float(p.value) for p in eng.history.series(mk.asset, last.second - 6)}
            fast = fast_move(series, last.second, eng.vols[mk.asset].sigma(float(last.value)))
        return observe(at, max(0.0, (mk.window_end_ms - at) / 1000), aged, halts, list(cond.risk_reasons),
                       sig.call.value if sig is not None else None, sig.side if sig is not None else None, fast)

    def _theta(self, ctx: MarketCtx) -> Decimal:
        return ctx.market.fee_coefficient or DEFAULT_TAKER_THETA

    def open_count(self, sid: str) -> int:
        return sum(1 for (s, _), sm in self.markets.items() if s == sid and (sm.position is not None or sm.pending))

    def _can_open(self, sid: str, ctx: MarketCtx, at: int) -> bool:
        eng = self.eng
        prof = eng.runtime.squawk.profile(ctx.market.horizon)
        mode, _ = eng._mode_for(by_id(sid))      # type: ignore[arg-type]
        if mode != "paper":                      # hard rule: SquawkBot never trades live while exits are unverified
            return False
        if prof is None or not prof.enabled or ctx.market.asset not in prof.coins:
            return False
        if not (prof.cross_enabled if sid == "squawk_cross" else prof.dip_enabled):
            return False
        if ctx.market.status != "MARKET_STATUS_OPEN" or ctx.book is None:
            return False
        if self.open_count(sid) >= eng.runtime.squawk.max_open_positions:
            return False
        _, _, br = eng._account("paper", sid)
        if breakers_block(br, datetime.now(UTC), live=False):
            return False
        return self.rate.check(ctx.slug, at) is None

    # ------------------------------------------------------------------ the tick
    async def on_tick(self, ctx: MarketCtx, cond: Conditions, sig: Signal | None, at: int) -> None:
        eng, mk = self.eng, ctx.market
        prof = eng.runtime.squawk.profile(mk.horizon)
        if prof is None:
            return
        o: Obs | None = None
        for spec in SQUAWK_SPECS:
            key = (spec.id, ctx.slug)
            sm = self.markets.get(key)
            if sm is None:
                if not (prof.enabled and mk.asset in prof.coins and at >= mk.window_start_ms):
                    continue
                sm = self.markets[key] = SquawkMarket(spec.id, prof)
                self.ids[key] = Book4(trace=f"{spec.id[:6]}-{ctx.slug}"[:32])
            elif sm.position is None and sm.pending is None:
                sm.profile = prof                # entries follow the newest settings; an open exit keeps its own
            if o is None:
                o = self._obs(ctx, cond, sig, at)
            await self._fills(key, sm, ctx, o)
            acts = sm.step(o, can_open=self._can_open(spec.id, ctx, at),
                           can_sell=self.rate.check(ctx.slug, at) is None)
            await self._act(key, sm, ctx, o, acts)

    async def _fills(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, o: Obs) -> None:
        """Paper resting orders that the market traded through since the last tick."""
        ids = self.ids[key]
        if sm.pending is not None and sm.pending.order == "rest" and sm.resting_buy_fills(o):
            e, qty = sm.pending, ids.rest_qty
            pos = sm.entry_done(qty, e.limit, ZERO, o)
            if pos is not None:
                await self._opened(key, sm, ctx, pos, e, [(e.limit, qty)], maker=True)
        pos2 = sm.position
        if pos2 is not None and pos2.exit.phase == "RESTING_FLOOR" and pos2.exit.rest_fills(o):
            q = pos2.exit.rest_qty
            sm.floor_filled(q)
            await self._order_done(ids.floor_oid, "FILLED", q, pos2.exit.floor, ZERO, "maker", "floor sell filled")
            ids.floor_oid = None
            await self._exit_progress(key, sm, ctx, pos2, f"floor sell filled: {q} at {pos2.exit.floor:.2f}")

    async def _act(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, o: Obs, acts: list[Action],
                   log: bool = True) -> None:
        """Carry out actions. `log` keeps the decisions a step made (follow-ups of a fill are not decisions)."""
        ids = self.ids[key]
        if log:
            ids.decisions += [decision(o.at_ms, a, sm) for a in acts]
            del ids.decisions[:-200]
        for a in acts:
            if isinstance(a, Enter):
                await self._enter(key, sm, ctx, o, a)
            elif isinstance(a, CancelEntry):
                await self._order_done(ids.entry_oid, "CANCELED", ZERO, None, ZERO, "", a.reason)
                ids.entry_oid, ids.rest_qty = None, ZERO
                held = self.eng.positions.get(key)
                if held is not None and held.qty <= 0:
                    self.eng.positions.pop(key, None)      # the slot reserved for the resting buy
            elif isinstance(a, SellIOC):
                await self._sell(key, sm, ctx, o, a)
            elif isinstance(a, RestSell):
                await self._rest_floor(key, sm, ctx, o, a)
            elif isinstance(a, CancelSell):
                await self._order_done(ids.floor_oid, "CANCELED", ZERO, None, ZERO, "", a.reason)
                ids.floor_oid = None
                if sm.position is not None:
                    await self._exit_progress(key, sm, ctx, sm.position, a.reason)
            elif isinstance(a, Record):
                await self._record(key[0], ctx, a)

    # ------------------------------------------------------------------ entries
    async def _enter(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, o: Obs, e: Enter) -> None:
        eng, mk = self.eng, ctx.market
        sid = key[0]
        theta = self._theta(ctx)
        equity, _, _ = eng._account("paper", sid)
        sz = size_entry(eng.runtime.squawk, e.limit if e.order == "rest" else e.price, theta, equity,
                        o.quote.buy_levels(e.side), e.limit, mk.min_qty, resting=e.order == "rest")
        add_usd = (sz[0] * (e.limit + exact_fee(Decimal(1), e.limit, theta))) if sz else ZERO
        open_book = [Position(p.slug, p.asset, p.window_end_ms, p.cost) for p in eng.positions.values()
                     if p.mode == "paper" and p.strategy_id == sid]
        why_not = ("below the minimum size" if sz is None else
                   exposure_check(open_book, asset=mk.asset, add_usd=add_usd, balance=equity, limits=eng.runtime.limits))
        if why_not:
            sm.entry_done(ZERO, None, ZERO, o)
            return
        assert sz is not None
        qty = sz[0]
        ids = self.ids[key]
        oid = events.new_id()
        self.rate.record(ctx.slug, o.at_ms)
        eng.positions[key] = self._reserve(key, ctx, e, oid)
        if e.order == "rest":
            ids.entry_oid, ids.rest_qty = oid, qty
            await self._order_row(oid, ctx, sid, e.side, "BUY", e.limit, qty, "TIME_IN_FORCE_GOOD_TILL_DATE", "OPEN",
                                  f"{e.reason}; resting post-only at {e.limit:.2f} ({sz[1]})")
            await events.emit("ORDER", "INFO", f"PAPER [squawk] {by_id(sid).name}: waiting to buy {qty} {e.side} on "   # type: ignore[union-attr]
                              f"{ctx.slug} at ≤ {e.limit:.2f}", actor="bot", reason=e.reason, trace_id=ids.trace,
                              data={"strategy": sid, "limit": str(e.limit)})
            return
        await asyncio.sleep(self.rng.uniform(*hard_rules.ENTRY_JITTER_MS) / 1000)
        t2 = now_ms()
        o2 = self._obs(ctx, eng._conditions(ctx, t2), ctx.signal, t2)    # re-check on the book after the jitter
        if not sm.recheck(o2):
            sm.entry_done(ZERO, None, ZERO, o2)
            eng.positions.pop(key, None)
            return
        f = fill_buy(o2.quote, e.side, qty, e.limit, theta)
        await self._order_row(oid, ctx, sid, e.side, "BUY", e.limit, qty, "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
                              "FILLED" if f.qty >= qty else ("PARTIAL" if f.qty > 0 else "NOT_FILLED"),
                              f"{e.reason}; {sz[1]}", filled=f.qty, avg=f.avg, fee=f.fee, fills=list(f.fills))
        pos = sm.entry_done(f.qty, f.avg, f.fee, o2)
        if pos is None:
            eng.positions.pop(key, None)
            return
        await self._opened(key, sm, ctx, pos, e, list(f.fills), maker=False, oid=oid)

    def _reserve(self, key: tuple[str, str], ctx: MarketCtx, e: Enter, oid: str) -> OpenPosition:
        from ticklock.engine.runner import OpenPosition
        mk = ctx.market
        spec = by_id(key[0])
        assert spec is not None
        return OpenPosition(oid, key[0], self.eng.strategy_stage.get(key[0], "research"), "paper", mk.slug, mk.asset,
                            mk.horizon, e.side, ZERO, ZERO, ZERO, ZERO, "SQUAWK", 0.0, 0.0, mk.window_end_ms, now_ms(),
                            self.ids[key].trace, self.eng.runtime.config_hash(), spec.version)

    async def _opened(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, pos: SqPosition, e: Enter,
                      fills: list[tuple[Decimal, Decimal]], maker: bool, oid: str | None = None) -> None:
        eng, mk = self.eng, ctx.market
        ids = self.ids[key]
        oid = oid or ids.entry_oid or events.new_id()
        if maker:
            await self._order_done(ids.entry_oid, "FILLED", pos.qty, pos.avg, ZERO, "maker", "dip buy filled")
            ids.entry_oid, ids.rest_qty = None, ZERO
        ids.trade_of[id(pos)] = oid
        op = eng.positions.get(key) or self._reserve(key, ctx, e, oid)
        op.id, op.qty, op.cost, op.avg_price, op.fees = oid, pos.qty, pos.cost, pos.avg, pos.fee
        eng.positions[key] = op
        now = datetime.now(UTC)
        async with session_scope() as s:
            s.add(m.BotTrade(id=oid, mode="paper", slug=mk.slug, asset=mk.asset, horizon=mk.horizon, side=pos.side,
                             qty=pos.qty, avg_cost=pos.avg, fees=pos.fee, slippage=(pos.avg - pos.price_seen) * pos.qty,
                             state_at_entry="SQUAWK", confidence_at_entry=0, edge_at_entry=0, opened_at=now,
                             strategy_id=key[0], strategy_version=op.strategy_version,
                             config_hash=eng.runtime.config_hash(), trace_id=ids.trace, hour_utc=now.hour,
                             details=self._details(sm, pos)))
        await events.emit("TRADE", "INFO", f"PAPER [squawk] {by_id(key[0]).name}: bought {pos.qty} {pos.side} on "   # type: ignore[union-attr]
                          f"{mk.slug} @ {pos.avg:.2f} (${pos.cost:.2f}); stop below {pos.exit.trigger:.2f}, "
                          f"floor {pos.exit.floor:.2f}", actor="bot", reason=e.reason, trace_id=ids.trace,
                          data={"strategy": key[0], "fee": str(pos.fee), "maker": maker})

    # ------------------------------------------------------------------ exits
    async def _sell(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, o: Obs, a: SellIOC) -> None:
        pos = sm.position
        if pos is None:
            return
        self.rate.record(ctx.slug, o.at_ms)
        f = fill_sell(o.quote, pos.side, a.qty, a.limit, self._theta(ctx))
        oid = events.new_id()
        await self._order_row(oid, ctx, key[0], pos.side, "SELL", a.limit, a.qty, "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
                              "FILLED" if f.qty >= a.qty else ("PARTIAL" if f.qty > 0 else "NOT_FILLED"),
                              a.reason, filled=f.qty, avg=f.avg, fee=f.fee, fills=list(f.fills))
        follow = sm.exit_ioc_done(f.qty, f.avg, f.fee, a.kind, o)
        await self._exit_progress(key, sm, ctx, pos, f"{a.reason}: sold {f.qty} at {f.avg or 0:.2f}")
        await self._act(key, sm, ctx, o, follow, log=False)

    async def _rest_floor(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, o: Obs, a: RestSell) -> None:
        pos = sm.position
        if pos is None:
            return
        self.rate.record(ctx.slug, o.at_ms)
        oid = events.new_id()
        self.ids[key].floor_oid = oid
        await self._order_row(oid, ctx, key[0], pos.side, "SELL", a.limit, a.qty, "TIME_IN_FORCE_GOOD_TILL_DATE",
                              "OPEN", a.reason)
        await self._exit_progress(key, sm, ctx, pos, a.reason)

    async def _exit_progress(self, key: tuple[str, str], sm: SquawkMarket, ctx: MarketCtx, pos: SqPosition,
                             why: str) -> None:
        """Keep the trade's exit state current; close it once nothing is held."""
        eng = self.eng
        op = eng.positions.get(key)
        x = pos.exit
        if op is not None:
            op.qty = x.held
            op.cost = (pos.cost * x.held / pos.qty) if pos.qty > 0 else ZERO
        tid = self.ids[key].trade_of.get(id(pos))
        async with session_scope() as s:
            row = await s.get(m.BotTrade, tid) if tid else None
            if row is not None:
                row.details = self._details(sm, pos)
        if x.phase == "CLOSED" and op is not None:
            pnl = realized_pnl(x, pos.qty, pos.cost, None)          # nothing held: every contract was sold
            op.qty, op.cost = pos.qty, pos.cost                 # _close books the whole trade's P&L
            await eng._close(op, x.exit_type(None), "WIN" if pnl > 0 else "LOSS", pnl, why)
            await self._finish_row(tid, x, pos, None)
            eng.positions.pop(key, None)

    async def _finish_row(self, tid: str | None, x: ExitMachine, pos: SqPosition, outcome: str | None) -> None:
        sold = [(p, q) for p, q, _, _ in x.sold if q > 0]
        sq = sum((q for _, q in sold), ZERO)
        async with session_scope() as s:
            row = await s.get(m.BotTrade, tid) if tid else None
            if row is not None:
                row.exit_price = (sum((p * q for p, q in sold), ZERO) / sq) if sq > 0 else None
                if outcome is not None:
                    row.held_pnl = held_pnl(pos.side, pos.qty, pos.cost, outcome).quantize(Decimal("0.0001"))

    # ------------------------------------------------------------------ settlement, halts, restart
    async def on_settle(self, ctx: MarketCtx, outcome: str | None) -> None:
        """The window settled: positions still held ride into settlement; triggers are graded."""
        eng = self.eng
        o = observe(now_ms(), 0.0, None, [], [], None, None, False)
        for spec in SQUAWK_SPECS:
            key = (spec.id, ctx.slug)
            sm = self.markets.get(key)
            if sm is not None:
                pos = sm.position
                await self._act(key, sm, ctx, o, sm.settle(outcome or "", o))
                closed = [p for p in sm.closed if p is pos] if pos is not None else []
                for p in closed:
                    op = eng.positions.get(key)
                    tid = self.ids[key].trade_of.get(id(p))
                    x = p.exit
                    if op is not None:
                        pnl = realized_pnl(x, p.qty, p.cost, outcome)
                        op.qty, op.cost = p.qty, p.cost
                        result = "VOID" if outcome is None else ("WIN" if pnl > 0 else "LOSS")
                        await eng._close(op, x.exit_type(outcome), result, pnl, f"outcome {outcome or 'none'}")
                        await self._finish_row(tid, x, p, outcome)
                        eng.positions.pop(key, None)
                for p in sm.closed:
                    if p is not pos and outcome is not None:          # closed early: counterfactual now known
                        await self._finish_row(self.ids[key].trade_of.get(id(p)), p.exit, p, outcome)
                self.markets.pop(key, None)
                self.ids.pop(key, None)
        await self._grade(ctx, outcome)

    async def halt_all(self, reason: str) -> None:
        """Kill switch: every resting SquawkBot order is cancelled; positions ride to resolution (D70)."""
        for key, sm in list(self.markets.items()):
            ctx = self.eng.markets.get(key[1])
            if ctx is None:
                continue
            o = observe(now_ms(), max(0.0, (ctx.market.window_end_ms - now_ms()) / 1000), None, [reason], [],
                        None, None, False)
            acts: list[Action] = []
            if sm.pending is not None and sm.pending.order == "rest":
                acts.append(CancelEntry(f"halted: {reason}"))
                sm.pending = None
                sm.dip.phase, sm.dip.disarm_reason = "DISARMED", f"halted: {reason}"
            if sm.position is not None:
                acts += sm.position.exit.step(o)
            await self._act(key, sm, ctx, o, acts)

    async def restore(self, rows: list[m.BotTrade]) -> int:
        """After a restart: rebuild open SquawkBot positions from their saved exit state and re-place a paper
        floor sell that was resting (the build's rule; live has none while exits are unverified)."""
        n = 0
        for t in rows:
            d = t.details or {}
            if t.strategy_id not in SQUAWK_IDS or t.closed_at is not None or not d.get("stop"):
                continue
            prof = self.eng.runtime.squawk.profile(t.horizon)
            if prof is None:
                continue
            key = (t.strategy_id, t.slug)
            x = ExitMachine(t.side, t.avg_cost, Decimal(str(d.get("held", t.qty))), SquawkStop(**d["stop"]),
                            phase=str(d.get("phase", "HOLDING")), stop_kind=str(d.get("stop_kind", "")),
                            stop_fired=bool(d.get("stop_fired", False)),
                            sold=[(Decimal(str(p)), Decimal(str(q)), Decimal(str(f)), str(k)) for p, q, f, k in d.get("sold", [])])
            if x.phase == "STOPPING":
                x.phase = "HOLDING"                   # an IOC in flight when the Engine stopped never completed
            cost = t.qty * t.avg_cost + t.fees
            sm = SquawkMarket(t.strategy_id, prof, entries=1)
            sm.position = SqPosition(t.side, t.qty, t.avg_cost, t.fees, cost, int(t.opened_at.timestamp() * 1000),
                                     float(d.get("seconds_left", 0)), Decimal(str(d.get("price_seen", t.avg_cost))), x)
            if t.strategy_id == "squawk_dip":
                sm.dip.phase, sm.dip.side = "BOUGHT", t.side
            self.markets[key] = sm
            self.ids[key] = Book4(trade_of={id(sm.position): t.id}, trace=t.trace_id)
            op = self.eng.positions.get(key)
            if op is not None:
                op.qty, op.cost = x.held, cost * x.held / t.qty if t.qty > 0 else ZERO
            n += 1
            if x.phase == "RESTING_FLOOR":
                x.rest_qty = x.held
                oid = events.new_id()
                self.ids[key].floor_oid = oid
                async with session_scope() as s:
                    s.add(m.Order(id=oid, mode="paper", slug=t.slug, side=t.side, intent=_intent(t.side, "SELL"),
                                  limit_price=_yes(t.side, x.floor), qty=x.held, filled_qty=ZERO, avg_price=None,
                                  fee=ZERO, tif="TIME_IN_FORCE_GOOD_TILL_DATE", status="OPEN", venue_order_id=None,
                                  strategy_id=t.strategy_id, strategy_version=t.strategy_version,
                                  config_hash=self.eng.runtime.config_hash(), trace_id=t.trace_id,
                                  reason=f"floor sell re-placed after a restart at {x.floor:.2f}"))
        return n

    async def _grade(self, ctx: MarketCtx, outcome: str | None) -> None:
        from sqlalchemy import select
        theta = max(self._theta(ctx), CONSERVATIVE_THETA)
        async with session_scope() as s:
            rows = (await s.execute(select(m.SquawkTrigger).where(m.SquawkTrigger.slug == ctx.slug,
                                                                  m.SquawkTrigger.outcome.is_(None)))).scalars().all()
            for r in rows:
                r.outcome = outcome or "VOID"
                if outcome in ("UP", "DOWN"):
                    r.win = r.side == outcome
                    if r.price is not None:
                        r.ev_contract = ((Decimal(1) if r.win else ZERO) - r.price
                                         - exact_fee(Decimal(1), r.price, theta)).quantize(Decimal("0.0001"))

    # ------------------------------------------------------------------ rows
    async def _record(self, sid: str, ctx: MarketCtx, r: Record) -> None:
        mk = ctx.market
        async with session_scope() as s:
            s.add(m.SquawkTrigger(strategy_id=sid, slug=mk.slug, asset=mk.asset, horizon=mk.horizon, kind=r.kind,
                                  side=r.side, price=r.price, seconds_left=Decimal(str(round(r.seconds_left, 1))),
                                  reason=r.reason[:1000], config_hash=self.eng.runtime.config_hash()))

    async def _order_row(self, oid: str, ctx: MarketCtx, sid: str, side: str, action: str, limit: Decimal,
                         qty: Decimal, tif: str, status: str, reason: str, filled: Decimal = ZERO,
                         avg: Decimal | None = None, fee: Decimal = ZERO,
                         fills: list[tuple[Decimal, Decimal]] | None = None) -> None:
        spec = by_id(sid)
        assert spec is not None
        async with session_scope() as s:
            s.add(m.Order(id=oid, mode="paper", slug=ctx.slug, side=side, intent=_intent(side, action),
                          limit_price=_yes(side, limit), qty=qty, filled_qty=filled, avg_price=avg, fee=fee, tif=tif,
                          status=status, venue_order_id=None, strategy_id=sid, strategy_version=spec.version,
                          config_hash=self.eng.runtime.config_hash(), trace_id=self.ids[(sid, ctx.slug)].trace,
                          reason=reason[:1000]))
            await s.flush()
            for px, q in fills or []:
                s.add(m.Fill(order_id=oid, mode="paper", price=px, qty=q,
                             fee=(fee * q / filled).quantize(Decimal("0.0001")) if filled else ZERO, liquidity="taker"))

    async def _order_done(self, oid: str | None, status: str, qty: Decimal, price: Decimal | None, fee: Decimal,
                          liquidity: str, why: str) -> None:
        if oid is None:
            return
        async with session_scope() as s:
            row = await s.get(m.Order, oid)
            if row is None:
                return
            row.status = status
            row.reason = f"{row.reason or ''}; {status.lower()}: {why}"[:1000]
            if qty > 0 and price is not None:
                row.filled_qty, row.avg_price, row.fee = qty, price, fee
                await s.flush()
                s.add(m.Fill(order_id=oid, mode="paper", price=price, qty=qty, fee=fee, liquidity=liquidity))

    @staticmethod
    def _details(sm: SquawkMarket, pos: SqPosition) -> dict[str, Any]:
        x = pos.exit
        return {"mode": "threshold" if sm.strategy == "squawk_cross" else "dip", "entry_order": sm.profile.entry_order
                if sm.strategy == "squawk_dip" else "take", "seconds_left": round(pos.seconds_left, 1),
                "price_seen": str(pos.price_seen), "trigger": str(x.trigger), "floor": str(x.floor),
                "stop": x.cfg.model_dump(mode="json"), "phase": x.phase, "held": str(x.held),
                "rest_qty": str(x.rest_qty), "stop_fired": x.stop_fired, "stop_kind": x.stop_kind,
                "sold": [[str(p), str(q), str(f), k] for p, q, f, k in x.sold]}

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {"positions": [], "armed": []}
        for (sid, slug), sm in list(self.markets.items()):
            p = sm.position
            if p is not None:
                x = p.exit
                out["positions"].append({"strategy": sid, "slug": slug, "side": p.side, "qty": str(p.qty),
                                         "held": str(x.held), "avg": str(p.avg), "cost": str(p.cost),
                                         "trigger": str(x.trigger), "floor": str(x.floor), "phase": x.phase,
                                         "resting_sell": str(x.rest_qty) if x.phase == "RESTING_FLOOR" else None,
                                         "opened_ms": p.opened_ms})
            if sm.mode == "dip" and sm.dip.phase in ("ARMED", "RESTING"):
                out["armed"].append({"strategy": sid, "slug": slug, "side": sm.dip.side, "phase": sm.dip.phase,
                                     "armed_price": str(sm.dip.armed_price), "since_ms": sm.dip.armed_ms})
        return out


def _intent(side: str, action: str) -> str:
    if action == "BUY":
        return "ORDER_INTENT_BUY_LONG" if side == "UP" else "ORDER_INTENT_BUY_SHORT"
    return "ORDER_INTENT_SELL_LONG" if side == "UP" else "ORDER_INTENT_SELL_SHORT"   # paper record only (D68)


def _yes(side: str, limit: Decimal) -> Decimal:
    """Order rows keep the limit in YES terms, like CrackerBot's."""
    return limit if side == "UP" else Decimal(1) - limit
