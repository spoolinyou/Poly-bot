"""TickLock Engine: discovery, feeds, recorder, signals, risk, execution, grading.

One asyncio process. Live trading needs the Live switch (admin + 2FA) AND a strategy
whose gates passed (or auto-promote on). Until then every order goes to the paper
broker on the same code path.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import random
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from ticklock import events, hard_rules
from ticklock.config_schema import RuntimeSettings
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.engine.live import (
    CMD_CHANNEL,
    KEY_BOT,
    KEY_FEEDS,
    KEY_GRID,
    KEY_MARKET,
    LiveBus,
)
from ticklock.engine.recorder import Recorder
from ticklock.eventsink import store_and_notify
from ticklock.execution.brokers import Entry, FillReport, LiveBroker, PaperBroker
from ticklock.execution.patient import RestingOrder, cancel_reason, fast_move, limit_for, paper_fills
from ticklock.feeds.base import FeedMonitor
from ticklock.feeds.index import IndexFeed, IndexHistory
from ticklock.feeds.spot import SpotFeeds
from ticklock.feeds.venue import VenueMarketFeed
from ticklock.model.calibration import Calibrator
from ticklock.model.fairvalue import FairValue, FairValueInputs, fair_value
from ticklock.model.rawindex import RawIndexEstimator, raw_from_a
from ticklock.model.vol import IndexVol
from ticklock.risk.engine import (
    BreakerState,
    ClosedTrade,
    OrderRateLimiter,
    Position,
    SpoofFilter,
    SystemHealth,
    breakers_block,
    evaluate_breakers,
    exposure_check,
    halt_reasons,
)
from ticklock.risk.sizing import shrink, size_trade
from ticklock.settings import Settings, get_settings
from ticklock.signals.engine import LABELS, Conditions, MarketCall, Signal, State, apply, evaluate, resolve
from ticklock.store import current_settings, get_control, set_control, upsert_market
from ticklock.strategies import CANDIDATES, EntryContext, StrategySpec, decide
from ticklock.timeutil import from_ms, now_ms, ntp_offset_ms
from ticklock.venue.auth import VenueSigner
from ticklock.venue.client import VenueClient, VenueError
from ticklock.venue.fees import DEFAULT_TAKER_THETA, MAKER_FEE
from ticklock.venue.models import Book, IndexPoint, Trade, UpDownMarket
from ticklock.venue.rules import RuleSpec, RuleStatus, parse_rules

log = logging.getLogger("ticklock.engine")


def trace_for(slug: str) -> str:
    return hashlib.sha256(slug.encode()).hexdigest()[:16]


@dataclass
class MarketCtx:
    market: UpDownMarket
    spec: RuleSpec
    call: MarketCall
    book: Book | None = None
    book_changed_ms: int | None = None
    fv: FairValue | None = None
    p_index_only: float | None = None
    p_spot: float | None = None
    signal: Signal | None = None
    crossings: deque[int] = field(default_factory=lambda: deque(maxlen=50))
    last_sign: int = 0
    recent_trades: deque[Trade] = field(default_factory=lambda: deque(maxlen=40))
    trade_times: deque[int] = field(default_factory=lambda: deque(maxlen=400))
    graded: bool = False
    convention: str | None = None
    first_seen_ms: int = field(default_factory=now_ms)
    first_call: dict[str, Any] | None = None     # the first CALLED/LOCKED of this window (for the gauges)

    @property
    def slug(self) -> str:
        return self.market.slug


@dataclass
class OpenPosition:
    id: str
    strategy_id: str
    stage: str
    mode: str
    slug: str
    asset: str
    horizon: str
    side: str
    qty: Decimal
    cost: Decimal              # total paid incl. fees
    avg_price: Decimal         # side terms, ex fee
    fees: Decimal
    state_at_entry: str
    conf_at_entry: float
    edge_at_entry: float
    window_end_ms: int
    opened_ms: int
    trace_id: str
    config_hash: str
    strategy_version: int


@dataclass
class PaperBook:
    """Simulated account per strategy (independent equity, caps and breakers)."""

    start_equity: Decimal
    realized: Decimal = Decimal(0)
    peak: Decimal = Decimal(0)
    closed: list[ClosedTrade] = field(default_factory=list)
    weekly_latched: bool = False
    drawdown_latched: bool = False

    @property
    def equity(self) -> Decimal:
        return self.start_equity + self.realized


class Engine:
    TICK_MS = 250

    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        signer = None
        if self.s.has_venue_keys:
            assert self.s.polymarket_key_id and self.s.polymarket_secret_key
            signer = VenueSigner(self.s.polymarket_key_id.get_secret_value(),
                                 self.s.polymarket_secret_key.get_secret_value())
            events.register_secret_values(self.s.polymarket_key_id.get_secret_value(),
                                          self.s.polymarket_secret_key.get_secret_value())
        self.signer = signer
        self.client = VenueClient(self.s.venue_gateway_base, self.s.venue_api_base, signer)
        self.history = IndexHistory()
        self.vols: dict[str, IndexVol] = defaultdict(IndexVol.default)
        self.raw: dict[str, RawIndexEstimator] = defaultdict(RawIndexEstimator)
        self.index_feed = IndexFeed(self.client, ["btc", "eth", "sol", "xrp"], on_point=self._on_index,
                                    history=self.history)
        self.venue_feed = VenueMarketFeed(self.client, signer, on_book=self._on_book, on_trade=self._on_trade)
        self.spot: SpotFeeds | None = None
        self.recorder = Recorder()
        self.bus = LiveBus(self.s.redis_url)
        self.markets: dict[str, MarketCtx] = {}
        self.runtime = RuntimeSettings()
        self.settings_version = 0
        self.health = SystemHealth()
        self.paper = PaperBroker()
        self.live = LiveBroker(self.client)
        self.rate = OrderRateLimiter()
        self.spoof = SpoofFilter()
        self.calibrator = Calibrator.identity()
        self.positions: dict[tuple[str, str], OpenPosition] = {}
        self.resting: dict[tuple[str, str], RestingOrder] = {}     # patient entries waiting to fill
        self.paper_books: dict[str, PaperBook] = {}
        self.strategy_stage: dict[str, str] = {c.id: "research" for c in CANDIDATES}
        self.live_enabled = False
        self.live_balance: dict[str, Decimal] | None = None
        self.paper_start = Decimal(str(self.s.paper_bankroll_usd))
        self.live_closed: list[ClosedTrade] = []
        self.live_peak = Decimal(0)
        self.live_weekly_latched = False
        self.live_drawdown_latched = False
        self._latches_saved: dict[str, Any] = {}
        self._breaker_reset_applied = 0
        self._last_series_sec = 0
        self._probe_at_ms = 0          # last conclusive NO-side probe
        self._probe_tried_ms = 0       # last attempt (at most one per 10 minutes)
        self.started_ms = now_ms()
        self.discovery_ok_ms: int | None = None
        self.last_halt_logged: dict[str, str] = {}
        self._feed_alerted: dict[str, str] = {}
        self._tasks: list[asyncio.Task[Any]] = []
        self._stop = asyncio.Event()
        events.register_sink(self._event_sink)

    # ================================================================== lifecycle
    async def run(self) -> None:
        await self._load_state()
        exchanges = [e for e in self.runtime.spot_exchanges]
        self.spot = SpotFeeds(exchanges, ["btc", "eth", "sol", "xrp"])
        await events.emit("SYSTEM", "INFO", f"{self.s.engine_name} starting in paper mode"
                          + (" (live switch ON)" if self.live_enabled else ""),
                          reason=f"commit {self.s.git_commit}; venue keys {'present' if self.signer else 'absent'}",
                          data={"settings_version": self.settings_version})
        if self.signer is not None:
            # Entries only ever buy; anything still open from a previous run is unknown to us now.
            leftover = await self.live.cancel_all()
            if leftover:
                await events.emit("ORDER", "WARN", f"Canceled {leftover} open order(s) left from a previous run",
                                  reason="the Engine restarted while resting entries were open")
        await self._discover()
        coros = [self.index_feed.run(), self.venue_feed.run(), self.spot.run(), self.recorder.run(),
                 self._loop(self._tick, self.TICK_MS / 1000), self._loop(self._publish, 0.5),
                 self._loop(self._discover, 20.0), self._loop(self._heartbeat, 1.0),
                 self._loop(self._health_check, 30.0), self._loop(self._spot_second, 1.0),
                 self._loop(self._refresh_balance, 30.0), self._loop(self._feed_health, 10.0),
                 self._loop(self._reload_control, 5.0), self._loop(self._probe_convention, 60.0), self._commands()]
        self._tasks = [asyncio.create_task(c) for c in coros]
        await self._stop.wait()
        for t in self._tasks:
            t.cancel()
        await self.recorder.flush()

    def stop(self) -> None:
        self._stop.set()

    async def _loop(self, fn: Any, every_s: float) -> None:
        while not self._stop.is_set():
            started = asyncio.get_running_loop().time()
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("%s failed", fn.__name__)
                await events.emit("SYSTEM", "ERROR", f"Engine task {fn.__name__} failed",
                                  reason=f"{type(exc).__name__}: {exc}", fix="The task retries automatically.")
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0.01, every_s - elapsed))

    async def _event_sink(self, rec: events.EventRecord) -> None:
        await store_and_notify(rec, self.bus.publish)

    # ================================================================== state / control
    async def _load_state(self) -> None:
        async with session_scope() as s:
            self.runtime, self.settings_version = await current_settings(s)
            ctl = await get_control(s, "live_switch", {"enabled": False})
            self.live_enabled = bool(ctl.get("enabled"))
            kill = await get_control(s, "kill_switch", {"on": False})
            self.health.kill_switch = bool(kill.get("on"))
            cal = await get_control(s, "calibration", {})
            if cal.get("points"):
                self.calibrator = Calibrator.from_points(cal["points"])
            br = await get_control(s, "breakers", {})
            stages = await get_control(s, "strategy_stages", {})
            for sid, st in stages.items():
                if sid in self.strategy_stage:
                    self.strategy_stage[sid] = st
            rows = (await s.execute(select(m.Strategy))).scalars().all()
            known = {r.id for r in rows}
            for spec in CANDIDATES:
                if spec.id not in known:
                    s.add(m.Strategy(id=spec.id, name=spec.name, version=spec.version, description=spec.description,
                                     params=spec.params, status="research",
                                     status_reason="New candidate: collecting data (paper, research stage)."))
            # restore paper books from closed paper trades
            trades = (await s.execute(select(m.BotTrade).where(m.BotTrade.mode == "paper"))).scalars().all()
            for spec in CANDIDATES:
                self.paper_books[spec.id] = PaperBook(self.paper_start, peak=self.paper_start)
            for t in trades:
                book = self.paper_books.get(t.strategy_id)
                if book is None:
                    continue
                if t.closed_at is not None and t.pnl is not None:
                    book.realized += t.pnl
                    book.closed.append(ClosedTrade(t.closed_at, t.pnl))
                    book.peak = max(book.peak, book.equity)
                elif t.closed_at is None:
                    self.positions[(t.strategy_id, t.slug)] = OpenPosition(
                        t.id, t.strategy_id, "research", "paper", t.slug, t.asset, t.horizon, t.side, t.qty,
                        t.qty * t.avg_cost + t.fees, t.avg_cost, t.fees, t.state_at_entry,
                        float(t.confidence_at_entry), float(t.edge_at_entry), 0, int(t.opened_at.timestamp() * 1000),
                        t.trace_id, t.config_hash, t.strategy_version)
            for sid, b in br.get("paper", {}).items():
                if sid in self.paper_books:
                    self.paper_books[sid].weekly_latched = bool(b.get("weekly"))
                    self.paper_books[sid].drawdown_latched = bool(b.get("drawdown"))
            live_br = br.get("live", {})
            self.live_weekly_latched = bool(live_br.get("weekly"))
            self.live_drawdown_latched = bool(live_br.get("drawdown"))
            self._latches_saved = br
            reset = await get_control(s, "breakers_reset", {})
            self._breaker_reset_applied = int(reset.get("at_ms") or 0)
            conv = await get_control(s, "no_side_convention", {})
            if conv.get("value") in ("yes_terms", "no_terms"):
                self.live.no_side_convention = conv["value"]
                self._probe_at_ms = int(conv.get("at_ms") or 0)

    async def _reload_control(self) -> None:
        async with session_scope() as s:
            runtime, ver = await current_settings(s)
            ctl = await get_control(s, "live_switch", {"enabled": False})
            kill = await get_control(s, "kill_switch", {"on": False})
            stages = await get_control(s, "strategy_stages", {})
            cal = await get_control(s, "calibration", {})
            reset = await get_control(s, "breakers_reset", {})
        await self._apply_breaker_reset(reset)
        if ver != self.settings_version:
            self.runtime, self.settings_version = runtime, ver
            await events.emit("ADMIN", "INFO", f"Engine loaded settings version {ver}",
                              data={"config_hash": runtime.config_hash()})
        if bool(kill.get("on")) != self.health.kill_switch:
            self.health.kill_switch = bool(kill.get("on"))
            if self.health.kill_switch:
                await self._kill(kill.get("by", "dashboard"), kill.get("reason", ""))
            else:
                await events.emit("RISK", "WARN", "Kill switch off: trading restarted", actor=kill.get("by", "dashboard"),
                                  reason=kill.get("reason", ""), fault=False)
        self.live_enabled = bool(ctl.get("enabled"))
        for sid, st in stages.items():
            if sid in self.strategy_stage:
                self.strategy_stage[sid] = st
        if cal.get("points") and cal.get("version") != getattr(self.calibrator, "version", None):
            self.calibrator = Calibrator.from_points(cal["points"], version=cal.get("version"))

    async def _probe_convention(self) -> None:
        """Learn how the venue reads a NO order's price with an order *preview* (validated by the
        venue, never placed — LiveBroker.probe_no_side_convention). Live NO orders stay blocked
        until this is known. Re-checked daily; a changed answer blocks NO orders again."""
        if self.signer is None:
            return
        now = now_ms()
        known = self.live.no_side_convention in ("yes_terms", "no_terms")
        if (known and now - self._probe_at_ms < 24 * 3600_000) or now - self._probe_tried_ms < 600_000:
            return
        ctx = next((c for c in self.markets.values()
                    if not c.graded and c.book is not None and c.book.best_bid is not None
                    and c.book.best_bid >= Decimal("0.25") and c.spec.status == RuleStatus.RECOGNIZED
                    and c.market.window_start_ms <= now < c.market.window_end_ms - 60_000), None)
        if ctx is None or ctx.book is None or ctx.book.best_bid is None:
            return
        self._probe_tried_ms = now
        before = self.live.no_side_convention
        res = await self.live.probe_no_side_convention(ctx.slug, ctx.book.best_bid)
        result = str(res.get("result"))
        if result not in ("yes_terms", "no_terms"):
            await events.emit("ORDER", "WARN", f"NO-side order format probe inconclusive ({result})", data=res,
                              fault=False, fix="Retries every 10 minutes; live NO orders stay blocked meanwhile.")
            return
        self._probe_at_ms = now
        if known and result != before:
            # The venue's reading changed: block NO orders until a human looks.
            self.live.no_side_convention = "unknown"
            await events.emit("RISK", "CRITICAL", "NO-side order format changed at the venue: live NO orders blocked",
                              data={"before": before, **res},
                              fix="Check the venue's order docs, then clear control 'no_side_convention'.")
            async with session_scope() as s:
                await set_control(s, "no_side_convention", {"value": "unknown", "at_ms": now, "detail": res}, "bot")
            return
        async with session_scope() as s:
            await set_control(s, "no_side_convention", {"value": result, "at_ms": now, "detail": res}, "bot")
        if not known:
            await events.emit("ORDER", "INFO", f"NO-side order format confirmed by preview: {result}",
                              data=res, fault=False)

    async def _kill(self, by: str, reason: str) -> None:
        self.client.enable_trading(False)
        canceled = await self.live.cancel_all() if self.signer else 0
        for key, o in list(self.resting.items()):
            await self._end_resting(key, o, "CANCELED", "kill switch")
        await events.emit("RISK", "CRITICAL", "Kill switch: all trading stopped and open orders canceled",
                          actor=by, reason=reason or "kill switch turned on",
                          data={"canceled_orders": canceled},
                          fix="Find the cause in the logs, then restart trading from Bot → Kill switch (admin + 2FA).",
                          next_actions=["Check the event that triggered the kill switch", "Confirm no open orders remain"])

    async def _commands(self) -> None:
        """Fast path for dashboard commands (the DB poll in _reload_control is the source of truth)."""
        while not self._stop.is_set():
            try:
                pubsub = self.bus.redis.pubsub()
                await pubsub.subscribe(CMD_CHANNEL)
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    await self._reload_control()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("command listener error: %s", exc)
                await asyncio.sleep(3)

    # ================================================================== discovery
    async def _discover(self) -> None:
        try:
            found = await self.client.list_updown_markets()
        except VenueError as exc:
            log.warning("discovery failed: %s", exc)
            return
        self.discovery_ok_ms = now_ms()
        record = set(self.runtime.record_windows)
        coins = self.runtime.coins
        active: list[str] = []
        async with session_scope() as s:
            for mk in found:
                if mk.horizon not in record or mk.asset_class != "ASSET_CLASS_CRYPTO":
                    continue
                if coins != "all" and mk.asset not in coins:
                    continue
                spec = parse_rules(mk)
                ctx = self.markets.get(mk.slug)
                if ctx is None:
                    ctx = MarketCtx(mk, spec, MarketCall(mk.slug))
                    self.markets[mk.slug] = ctx
                    ctx.first_call = await self._first_call_from_db(s, mk.slug)
                    if spec.status is not RuleStatus.RECOGNIZED:
                        await events.emit("SYSTEM", "WARN", f"Rules text not recognized for {mk.slug}: NO-TRADE",
                                          reason=spec.reason, trace_id=trace_for(mk.slug),
                                          data={"template_id": spec.template_id},
                                          fix="Compare the new text with venue/rules.py; update the template "
                                              "only after reading the market's rules in full.")
                else:
                    ctx.market, ctx.spec = mk, spec
                await upsert_market(s, mk, spec)
                active.append(mk.slug)
        assets = sorted({self.markets[sl].market.asset for sl in active})
        if assets:
            self.index_feed.set_assets(assets)
        self.venue_feed.set_markets(active)
        await self._settle_closed()

    async def _settle_closed(self) -> None:
        """Pick up official settlements for markets we tracked, then grade calls and close trades."""
        pending = [c for c in self.markets.values() if not c.graded and c.market.window_end_ms < now_ms() - 5000]
        if not pending:
            return
        since = from_ms(min(c.market.window_end_ms for c in pending) - 60_000).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            closed = await self.client.list_updown_markets(closed=True, end_date_min=since, max_pages=10)
        except VenueError as exc:
            log.warning("settlement scan failed: %s", exc)
            return
        by_slug = {mk.slug: mk for mk in closed}
        for ctx in pending:
            mk = by_slug.get(ctx.slug)
            if mk is None:
                # Very old and never seen as closed: give up after 2 hours (VOID).
                if now_ms() - ctx.market.window_end_ms > 2 * 3600_000:
                    await self._grade(ctx, None)
                continue
            ctx.market = mk
            if mk.settlement_price is not None and mk.price_to_beat is not None:
                await self._grade(ctx, mk.outcome())

    async def _grade(self, ctx: MarketCtx, outcome: str | None) -> None:
        ctx.graded = True
        side, result = resolve(ctx.call, outcome, now_ms())
        # Self-check of the settlement convention against our own index recording.
        mk = ctx.market
        conv = "n/a"
        if mk.settlement_price is not None:
            ours = self.history.at(mk.asset, mk.window_end_ms // 1000 - 1)
            if ours is not None:
                conv = "match" if ours == mk.settlement_price else "mismatch"
                if conv == "mismatch":
                    await events.emit("SYSTEM", "WARN", f"Settlement value differs from the recorded index for {mk.slug}",
                                      reason=f"venue {mk.settlement_price} vs recorded A(T−1) {ours}",
                                      trace_id=trace_for(mk.slug),
                                      fix="Check docs/market-mechanics.md §2; the window convention may have changed.")
        ctx.convention = conv
        async with session_scope() as s:
            await upsert_market(s, mk, ctx.spec, convention_check=conv)
            s.add(m.SignalEvent(slug=mk.slug, state=State.RESOLVED.value, prev_state=None, side=side,
                                reason=f"{result} (outcome {outcome or 'none'})",
                                inputs={"outcome": outcome, "result": result, "history": ctx.call.history[-30:]},
                                trace_id=trace_for(mk.slug)))
        if side and mk.horizon in self.runtime.windows:
            await events.emit("SIGNAL", "INFO", f"{mk.slug}: call {side} → {result}", actor="bot",
                              trace_id=trace_for(mk.slug), data={"outcome": outcome})
        await self._close_positions(ctx, outcome)

    # ================================================================== feed callbacks
    async def _on_index(self, p: IndexPoint, received_ms: int) -> None:
        self.recorder.index(p, received_ms)
        self.vols[p.asset].update(p.second, float(p.value))
        est = self.raw[p.asset]
        est.update_basis(p.second, float(p.value))

    async def _on_book(self, book: Book) -> None:
        self.recorder.book(book)
        ctx = self.markets.get(book.slug)
        if ctx is None:
            return
        prev = ctx.book
        if prev is None or prev.best_bid != book.best_bid or prev.best_ask != book.best_ask:
            ctx.book_changed_ms = book.local_ms
        ctx.book = book
        self.spoof.observe(book, book.local_ms)

    async def _on_trade(self, trade: Trade) -> None:
        self.recorder.trade(trade)
        ctx = self.markets.get(trade.slug)
        if ctx:
            ctx.recent_trades.append(trade)
            ctx.trade_times.append(trade.local_ms)

    async def _spot_second(self) -> None:
        if not self.spot:
            return
        sec_ms = (now_ms() // 1000) * 1000
        for asset in ("btc", "eth", "sol", "xrp"):
            mid, n = self.spot.state.composite(asset)
            if mid is not None and n >= 2:
                self.raw[asset].add_composite(sec_ms // 1000, float(mid))
        self.recorder.spot_second(self.spot.state, sec_ms)

    # ================================================================== per-market evaluation
    def _required_feeds(self, asset: str) -> list[FeedMonitor]:
        feeds = [self.index_feed.monitors.get(asset) or FeedMonitor(f"index:{asset}", 1000)]
        feeds.append(self.venue_feed.monitor)
        return feeds

    def _conditions(self, ctx: MarketCtx, at: int) -> Conditions:
        mk = ctx.market
        self.health.api_errors_recent = self.client.stats.error_count(hard_rules.API_ERROR_SPIKE[1])
        cond = Conditions()
        cond.halt_reasons = halt_reasons(feeds=self._required_feeds(mk.asset), health=self.health, at_ms=at,
                                         rule_ok=ctx.spec.tradeable, rule_reason=ctx.spec.reason, book=ctx.book)
        th = self.runtime.thresholds
        vol = self.vols[mk.asset]
        spike = vol.spike_ratio()
        if spike is not None and spike >= th.vol_spike_ratio:
            cond.risk_reasons.append(f"volatility spike ({spike:.1f}× normal)")
        if ctx.book is not None:
            spread = ctx.book.spread
            if spread is None:
                cond.risk_reasons.append("one-sided book")
            elif spread > th.max_spread:
                cond.risk_reasons.append(f"wide spread ({spread * 100:.0f}¢)")
            depth = ctx.book.depth("bid", 5) + ctx.book.depth("ask", 5)
            if depth < th.min_book_depth:
                cond.risk_reasons.append(f"thin book ({depth:.0f} contracts)")
        else:
            cond.risk_reasons.append("no order book yet")
        recent = sum(1 for t in ctx.crossings if at - t <= 300_000)
        if recent >= th.chop_crossings:
            cond.risk_reasons.append(f"chop at the strike ({recent} crossings in 5 min)")
        burst = sum(1 for t in ctx.trade_times if at - t <= 10_000)
        if burst >= 60:
            cond.risk_reasons.append(f"abnormal activity ({burst} trades in 10 s)")
        for ev in self.runtime.macro_events:
            try:
                t = int(datetime.fromisoformat(ev.at_utc.replace("Z", "+00:00")).timestamp() * 1000)
            except ValueError:
                continue
            if t - ev.before_min * 60_000 <= at <= t + ev.after_min * 60_000:
                cond.risk_reasons.append(f"macro event: {ev.name}")
        if self.spoof.recently_spoofed(mk.slug) >= 3:
            cond.risk_reasons.append("spoof-like liquidity")
        return cond

    def _fair(self, ctx: MarketCtx, at: int, use_spot: bool = True) -> FairValue | None:
        mk = ctx.market
        vol = self.vols[mk.asset]
        last = self.history.last(mk.asset)
        if last is None:
            return None
        a_series = {p.second: float(p.value) for p in self.history.series(mk.asset, last.second - 180)}
        if (mk.window_start_ms // 1000 - 1) not in a_series:
            v = self.history.at(mk.asset, mk.window_start_ms // 1000 - 1)
            if v is not None:
                a_series[mk.window_start_ms // 1000 - 1] = float(v)
        sigma = vol.sigma(float(last.value))
        if sigma is None or not vol.ready:
            return None   # WATCHING until the volatility estimate has ≥ 2 minutes of data
        est = self.raw[mk.asset]
        raw_now = est.raw(last.second) if use_spot else None
        raw_past = est.raw_past(last.second - 60, last.second) if use_spot else {}
        err = est.tracking_error or 0.0
        if raw_now is None:
            raw_now = raw_from_a(a_series, last.second)
            err = max(err, sigma * 3)
        inp = FairValueInputs(now_s=at / 1000, open_s=mk.window_start_ms // 1000, close_s=mk.window_end_ms // 1000,
                              decimals=mk.price_decimals, price_to_beat=mk.price_to_beat, a_series=a_series,
                              raw_now=raw_now, raw_past=raw_past, sigma=sigma, est_error=err)
        return fair_value(inp)

    async def _tick(self) -> None:
        at = now_ms()
        for ctx in list(self.markets.values()):
            mk = ctx.market
            if ctx.graded:
                if at - mk.window_end_ms > 3600_000:
                    self.markets.pop(ctx.slug, None)
                continue
            if at < mk.window_start_ms - 120_000 or at > mk.window_end_ms + 1000:
                continue
            fv = self._fair(ctx, at)
            ctx.fv = fv
            if fv is not None and fv.z is not None:
                sign = 1 if fv.z >= 0 else -1
                if ctx.last_sign and sign != ctx.last_sign:
                    ctx.crossings.append(at)
                ctx.last_sign = sign
            fv_idx = self._fair(ctx, at, use_spot=False)
            ctx.p_index_only = fv_idx.p_up if fv_idx else None
            ctx.p_spot = fv.p_up if fv else None
            p_cal = self.calibrator.apply(fv.p_up, mk.horizon) if fv else None
            theta = mk.fee_coefficient or DEFAULT_TAKER_THETA
            cond = self._conditions(ctx, at)
            sig = evaluate(ctx.call, now_ms=at, fv=fv, p_cal_up=p_cal, book=ctx.book, theta=theta,
                           cond=cond, th=self.runtime.thresholds)
            prev = ctx.call.state
            changed = apply(ctx.call, sig, at)
            ctx.signal = sig
            if changed:
                await self._log_signal(ctx, sig, prev)
            if ctx.first_call is None and sig.state in (State.CALLED, State.LOCKED) and sig.side:
                ctx.first_call = {"ts": at, "state": sig.state.value, "side": sig.side,
                                  "confidence": sig.confidence, "z": fv.z if fv else None}
            if any(k[1] == ctx.slug for k in self.resting):
                await self._manage_resting(ctx, cond, at)
            if mk.horizon in self.runtime.windows:
                await self._maybe_trade(ctx, sig, at)
                await self._maybe_exit(ctx, at)

    @staticmethod
    async def _first_call_from_db(s: Any, slug: str) -> dict[str, Any] | None:
        """After a restart, recover the window's first call from the signal log."""
        row = (await s.execute(select(m.SignalEvent).where(
            m.SignalEvent.slug == slug, m.SignalEvent.state.in_(["CALLED", "LOCKED"]))
            .order_by(m.SignalEvent.ts).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return {"ts": int(row.ts.timestamp() * 1000), "state": row.state, "side": row.side,
                "confidence": float(row.confidence) if row.confidence is not None else None,
                "z": (row.inputs or {}).get("z")}

    async def _log_signal(self, ctx: MarketCtx, sig: Signal, prev: State) -> None:
        async with session_scope() as s:
            s.add(m.SignalEvent(slug=ctx.slug, state=sig.state.value, prev_state=prev.value, side=sig.side,
                                confidence=sig.confidence, edge=sig.edge, fair_up=sig.p_up,
                                market_price=float(sig.price) if sig.price is not None else None,
                                reason=sig.reason[:2000], inputs=sig.inputs, trace_id=trace_for(ctx.slug)))
        if sig.state in (State.LOCKED, State.FLIPPED, State.LOCKED_AT_RISK) and ctx.market.horizon in self.runtime.windows:
            await events.emit("SIGNAL", "INFO", f"{ctx.slug}: {LABELS[sig.state]} {sig.side or ''} "
                              f"({(sig.confidence or 0):.1%})", actor="bot", reason=sig.reason,
                              trace_id=trace_for(ctx.slug), data={"edge": sig.edge})
            await self.bus.publish("signal", {"slug": ctx.slug, "state": sig.state.value, "label": LABELS[sig.state],
                                              "side": sig.side, "confidence": sig.confidence,
                                              "asset": ctx.market.asset, "horizon": ctx.market.horizon,
                                              "reason": sig.reason})
        if sig.state == State.HALTED and self.last_halt_logged.get(ctx.slug) != sig.reason \
                and now_ms() - self.started_ms > 30_000:
            self.last_halt_logged[ctx.slug] = sig.reason
            await events.emit("RISK", "WARN", f"{ctx.slug}: HALTED", reason=sig.reason, trace_id=trace_for(ctx.slug),
                              fix="Usually clears by itself when the feed or venue recovers; check Feeds on the "
                                  "Bot page.")

    # ================================================================== trading
    def _account(self, mode: str, sid: str) -> tuple[Decimal, Decimal, BreakerState]:
        lim = self.runtime.limits
        now = datetime.now(UTC)
        if mode == "paper":
            book = self.paper_books[sid]
            st = evaluate_breakers(book.closed, now=now, balance=book.equity, peak_balance=max(book.peak, book.equity),
                                   limits=lim, latched_weekly=book.weekly_latched, latched_drawdown=book.drawdown_latched)
            book.weekly_latched, book.drawdown_latched = st.weekly_latched, st.drawdown_latched
            return book.equity, book.equity, st
        bal = self.live_balance or {}
        equity = bal.get("equity", Decimal(0))
        self.live_peak = max(self.live_peak, equity)
        st = evaluate_breakers(self.live_closed, now=now, balance=equity, peak_balance=self.live_peak, limits=lim,
                               latched_weekly=self.live_weekly_latched, latched_drawdown=self.live_drawdown_latched)
        self.live_weekly_latched, self.live_drawdown_latched = st.weekly_latched, st.drawdown_latched
        return equity, bal.get("buying_power", Decimal(0)), st

    def _latches(self) -> dict[str, Any]:
        return {"paper": {sid: {"weekly": b.weekly_latched, "drawdown": b.drawdown_latched}
                          for sid, b in self.paper_books.items() if b.weekly_latched or b.drawdown_latched},
                "live": {"weekly": self.live_weekly_latched, "drawdown": self.live_drawdown_latched}}

    async def _save_latches(self) -> None:
        """Latched breakers survive restarts: only a deliberate reset clears them."""
        cur = self._latches()
        if cur != self._latches_saved:
            async with session_scope() as s:
                await set_control(s, "breakers", cur, "bot")
            self._latches_saved = cur

    async def _apply_breaker_reset(self, reset: dict[str, Any]) -> None:
        at = int(reset.get("at_ms") or 0)
        if at <= self._breaker_reset_applied:
            return
        self._breaker_reset_applied = at
        for b in self.paper_books.values():
            b.weekly_latched = b.drawdown_latched = False
            b.peak = b.equity           # drawdown is measured from here on
        self.live_weekly_latched = self.live_drawdown_latched = False
        if self.live_balance:
            self.live_peak = self.live_balance.get("equity", self.live_peak)
        await self._save_latches()
        await events.emit("RISK", "WARN", "Breakers reset", actor=str(reset.get("by") or "dashboard"),
                          reason=str(reset.get("reason") or ""), fault=False,
                          fix="Daily-loss pauses still clear at the next UTC day.")

    def _mode_for(self, spec: StrategySpec) -> tuple[str, str]:
        stage = self.strategy_stage.get(spec.id, "research")
        if stage == "live" and self.live_enabled and self.signer is not None and not self.health.kill_switch:
            return "live", stage
        return "paper", stage

    async def _maybe_trade(self, ctx: MarketCtx, sig: Signal, at: int) -> None:
        if sig.state not in (State.CALLED, State.LOCKED) or sig.side is None or ctx.book is None or ctx.fv is None:
            return
        th = self.runtime.thresholds
        mk = ctx.market
        theta = mk.fee_coefficient or DEFAULT_TAKER_THETA
        for spec in CANDIDATES:
            key = (spec.id, mk.slug)
            ectx = EntryContext(sig, mk.horizon, ctx.fv.seconds_left, mk.window_s, key in self.positions,
                                ctx.p_spot, ctx.p_index_only,
                                float(at - ctx.book_changed_ms) if ctx.book_changed_ms else None,
                                self._cross_window_gap(ctx, sig.side))
            intent = decide(spec, ectx, th.called_size_fraction)
            if intent is None:
                continue
            mode, stage = self._mode_for(spec)
            equity, buying_power, br = self._account(mode, spec.id)
            if mode == "live" and br.drawdown_latched:
                # Hard rule: past the max drawdown the account goes paper-only (until a deliberate reset)
                mode = "paper"
                equity, buying_power, br = self._account(mode, spec.id)
            block = breakers_block(br, datetime.now(UTC), live=(mode == "live"))
            await self._save_latches()
            if block:
                continue
            p_market = float(sig.price) if sig.price is not None else None
            p_side_market = p_market
            p_up_shrunk = shrink(sig.p_up or 0.5,
                                 (p_side_market if sig.side == "UP" else (1 - p_side_market))
                                 if p_side_market is not None else None, th.calibration_shrink)
            sz = self.runtime.sizing
            aged = self.spoof.aged(ctx.book, at)
            decision = size_trade(side=sig.side, book=aged if (aged.asks or aged.bids) else ctx.book,
                                  balance=equity, p_cal=p_up_shrunk, theta=theta,
                                  risk_fraction=sz.risk_fraction(), kelly_fraction=sz.kelly_fraction(),
                                  size_multiplier=br.size_multiplier * Decimal(str(intent.size_scale)),
                                  min_edge=th.min_edge, preset_name=sz.preset, min_qty=mk.min_qty)
            if decision is None:
                continue
            if mode == "live" and decision.usd > buying_power:
                continue
            open_for_book = [Position(p.slug, p.asset, p.window_end_ms, p.cost) for p in self.positions.values()
                             if p.mode == mode and (mode == "live" or p.strategy_id == spec.id)]
            reason = exposure_check(open_for_book, asset=mk.asset, add_usd=decision.usd, balance=equity,
                                    limits=self.runtime.limits)
            if reason:
                continue
            if mode == "live":
                rl = self.rate.check(mk.slug, at)
                if rl:
                    continue
            await self._enter(ctx, spec, stage, mode, intent.reason, decision, sig, theta)

    def _cross_window_gap(self, ctx: MarketCtx, side: str) -> float | None:
        """Price gap vs sibling windows that end at the same instant (same close value)."""
        mk = ctx.market
        if ctx.book is None:
            return None
        sibs = [c for c in self.markets.values() if c is not ctx and c.market.asset == mk.asset
                and c.market.window_end_ms == mk.window_end_ms and c.fv is not None and c.book is not None]
        if not sibs or ctx.fv is None:
            return None
        gaps = []
        for c in sibs:
            if c.book is None or c.book.mid is None or ctx.book.mid is None or c.fv is None:
                continue
            # Model-implied difference between the two windows vs the market's difference.
            model_diff = ctx.fv.p_up - c.fv.p_up
            market_diff = float(ctx.book.mid - c.book.mid)
            gap = model_diff - market_diff
            gaps.append(gap if side == "UP" else -gap)
        return max(gaps) if gaps else None

    async def _enter(self, ctx: MarketCtx, spec: StrategySpec, stage: str, mode: str, why: str,
                     decision: Any, sig: Signal, theta: Decimal) -> None:
        mk = ctx.market
        trace = trace_for(mk.slug)
        oid = events.new_id()
        key = (spec.id, mk.slug)
        # Reserve the slot so the next tick doesn't double-enter during the jitter.
        self.positions[key] = OpenPosition(oid, spec.id, stage, mode, mk.slug, mk.asset, mk.horizon, sig.side or "",
                                           Decimal(0), Decimal(0), Decimal(0), Decimal(0), sig.state.value,
                                           sig.confidence or 0.0, sig.edge or 0.0, mk.window_end_ms, now_ms(), trace,
                                           self.runtime.config_hash(), spec.version)
        await asyncio.sleep(random.uniform(*hard_rules.ENTRY_JITTER_MS) / 1000)
        book = ctx.book
        if book is None or ctx.signal is None or ctx.signal.state not in (State.CALLED, State.LOCKED) \
                or ctx.signal.side != sig.side:
            self.positions.pop(key, None)
            return
        limit = decision.limit
        cfg = self.runtime.entry
        if cfg.mode == "patient":
            quote = self._side_ask(book, sig.side or "UP")
            target = limit_for(quote, decision.limit, cfg)   # side terms (max_price is YES terms)
            if target is None or quote is None:
                self.positions.pop(key, None)
                return
            if quote > target:      # not at our price yet: rest a limit order and wait for the market
                await self._place_resting(ctx, spec, stage, mode, why, decision, sig, key, oid, trace, quote, target)
                return
            limit = min(limit, target)   # already at or below the target: buy now, no higher than it
        broker = self.live if mode == "live" else self.paper
        if mode == "live":
            self.client.enable_trading(True)
            self.rate.record(mk.slug, now_ms())
        entry = Entry(mk.slug, sig.side or "UP", decision.contracts, limit)
        report = await broker.submit(entry, book, theta, mk.min_qty)
        if mode == "live":
            self.client.enable_trading(False)
        async with session_scope() as s:
            s.add(m.Order(id=oid, mode=mode, slug=mk.slug, side=entry.side,
                          intent="ORDER_INTENT_BUY_LONG" if entry.side == "UP" else "ORDER_INTENT_BUY_SHORT",
                          limit_price=decision.max_price, qty=decision.contracts, filled_qty=report.filled_qty,
                          avg_price=report.avg_price, fee=report.fee, tif=entry.tif, status=report.status,
                          venue_order_id=report.venue_order_id, strategy_id=spec.id, strategy_version=spec.version,
                          config_hash=self.runtime.config_hash(), trace_id=trace,
                          reason=f"{why}; {decision.explanation}; {report.detail}"[:1000]))
            await s.flush()   # the order row must exist before its fills (FK)
            if report.filled_qty > 0:
                for px, q in report.fills:
                    s.add(m.Fill(order_id=oid, mode=mode, price=px, qty=q,
                                 fee=(report.fee * q / report.filled_qty).quantize(Decimal("0.0001")),
                                 liquidity="taker"))
        if report.filled_qty <= 0:
            self.positions.pop(key, None)
            if report.status == "REJECTED":
                await events.emit("ORDER", "WARN", f"{mode.upper()} order rejected on {mk.slug}",
                                  reason=report.detail, trace_id=trace)
            return
        avg = report.avg_price or decision.limit
        cost = avg * report.filled_qty + report.fee
        slippage = (avg - (sig.price or avg)) * report.filled_qty
        pos = self.positions[key]
        pos.qty, pos.cost, pos.avg_price, pos.fees = report.filled_qty, cost, avg, report.fee
        async with session_scope() as s:
            s.add(m.BotTrade(id=oid, mode=mode, slug=mk.slug, asset=mk.asset, horizon=mk.horizon, side=entry.side,
                             qty=report.filled_qty, avg_cost=avg, fees=report.fee, slippage=slippage,
                             state_at_entry=sig.state.value, confidence_at_entry=sig.confidence or 0,
                             edge_at_entry=sig.edge or 0, opened_at=datetime.now(UTC), strategy_id=spec.id,
                             strategy_version=spec.version, config_hash=self.runtime.config_hash(), trace_id=trace,
                             hour_utc=datetime.now(UTC).hour))
        await events.emit("TRADE", "INFO",
                          f"{mode.upper()} [{stage}] {spec.name}: bought {report.filled_qty} {entry.side} on {mk.slug} "
                          f"@ {avg:.2f} (${cost:.2f})", actor="bot", reason=f"{why}. {decision.explanation}",
                          trace_id=trace, data={"strategy": spec.id, "stage": stage, "edge": sig.edge,
                                                "confidence": sig.confidence, "fee": str(report.fee)})

    # ================================================================== patient entries
    @staticmethod
    def _side_ask(book: Book | None, side: str) -> Decimal | None:
        if book is None:
            return None
        if side == "UP":
            return book.best_ask
        return (Decimal(1) - book.best_bid) if book.best_bid is not None else None

    async def _place_resting(self, ctx: MarketCtx, spec: StrategySpec, stage: str, mode: str, why: str, decision: Any,
                             sig: Signal, key: tuple[str, str], oid: str, trace: str, quote: Decimal,
                             target: Decimal) -> None:
        mk = ctx.market
        cfg = self.runtime.entry
        now = now_ms()
        expires = min(now + cfg.max_wait_s * 1000, mk.window_end_ms - cfg.min_seconds_left * 1000)
        if expires <= now:
            self.positions.pop(key, None)
            return
        o = RestingOrder(oid, spec.id, stage, mode, mk.slug, sig.side or "UP", target, decision.contracts, now,
                         expires, trace, why, sig.state.value, sig.confidence or 0.0, sig.edge or 0.0, quote)
        o.extra = {"explanation": decision.explanation, "name": spec.name, "version": spec.version,
                   "theta": str(mk.fee_coefficient or DEFAULT_TAKER_THETA)}
        status = "OPEN"
        detail = ""
        if mode == "live":
            entry = Entry(mk.slug, o.side, o.contracts, target, tif="TIME_IN_FORCE_GOOD_TILL_DATE", post_only=True,
                          good_till_ms=expires)
            self.client.enable_trading(True)
            self.rate.record(mk.slug, now)
            try:
                rep = await self.live.place_resting(entry, mk.min_qty)
            finally:
                self.client.enable_trading(False)
            status, detail, o.venue_order_id = rep.status, rep.detail, rep.venue_order_id
        async with session_scope() as s:
            s.add(m.Order(id=oid, mode=mode, slug=mk.slug, side=o.side,
                          intent="ORDER_INTENT_BUY_LONG" if o.side == "UP" else "ORDER_INTENT_BUY_SHORT",
                          limit_price=target if o.side == "UP" else Decimal(1) - target,   # YES terms, like IOC rows
                          qty=o.contracts, filled_qty=Decimal(0), avg_price=None, fee=Decimal(0),
                          tif="TIME_IN_FORCE_GOOD_TILL_DATE", status=status, venue_order_id=o.venue_order_id,
                          strategy_id=spec.id, strategy_version=spec.version, config_hash=self.runtime.config_hash(),
                          trace_id=trace, reason=f"{why}; resting at {target} (ask {quote}); {detail}"[:1000]))
        if status != "OPEN":
            self.positions.pop(key, None)
            await events.emit("ORDER", "WARN", f"{mode.upper()} resting order rejected on {mk.slug}",
                              reason=detail, trace_id=trace)
            return
        self.resting[key] = o
        await events.emit("ORDER", "INFO",
                          f"{mode.upper()} [{stage}] {spec.name}: waiting to buy {o.side} on {mk.slug} at ≤ {target:.2f} "
                          f"(ask {quote:.2f}) until {datetime.fromtimestamp(expires / 1000, UTC):%H:%M:%S} UTC",
                          actor="bot", reason=why, trace_id=trace,
                          data={"strategy": spec.id, "limit": str(target), "ask": str(quote)})

    async def _manage_resting(self, ctx: MarketCtx, cond: Conditions, at: int) -> None:
        cfg = self.runtime.entry
        sig = ctx.signal
        mk = ctx.market
        last = self.history.last(mk.asset)
        fast = False
        if last is not None:
            series = {p.second: float(p.value) for p in self.history.series(mk.asset, last.second - 6)}
            fast = fast_move(series, last.second, self.vols[mk.asset].sigma(float(last.value)))
        for key, o in list(self.resting.items()):
            if o.slug != ctx.slug:
                continue
            why = cancel_reason(o, now_ms=at, window_end_ms=mk.window_end_ms,
                                state=sig.state.value if sig else None, side=sig.side if sig else None,
                                risk=bool(cond.risk_reasons), halted=bool(cond.halt_reasons) or self.health.kill_switch,
                                fast=fast, cfg=cfg)
            if o.mode == "paper":
                if why is not None:
                    await self._end_resting(key, o, "CANCELED", why)
                elif paper_fills(o, self._side_ask(ctx.book, o.side), cfg.paper_through_ticks):
                    fee = MAKER_FEE   # standard maker fills pay no fee (docs.polymarket.us/fees, 2026-11-25)
                    await self._fill_resting(key, o, FillReport(o.contracts, o.limit, fee, [(o.limit, o.contracts)]))
                continue
            # live
            if o.venue_order_id is None:
                await self._end_resting(key, o, "CANCELED", "no venue order id")
                continue
            if why is not None:
                await self.live.cancel(o.venue_order_id, o.slug)
                rep = await self.live.poll(o.side, o.venue_order_id)
                if rep.filled_qty > 0:
                    await self._fill_resting(key, o, rep, ended=f"partly filled, then canceled: {why}")
                else:
                    await self._end_resting(key, o, "CANCELED", why)
                continue
            if at - o.last_poll_ms < 1000:
                continue
            o.last_poll_ms = at
            rep = await self.live.poll(o.side, o.venue_order_id)
            if rep.status == "OPEN" and rep.filled_qty < o.contracts:
                continue
            if rep.filled_qty > 0:
                await self._fill_resting(key, o, rep)
            elif rep.status != "UNKNOWN":
                await self._end_resting(key, o, rep.status.replace("ORDER_STATE_", ""), "venue closed the order")

    async def _end_resting(self, key: tuple[str, str], o: RestingOrder, status: str, why: str) -> None:
        self.resting.pop(key, None)
        pos = self.positions.get(key)
        if pos is not None and pos.qty <= 0:
            self.positions.pop(key, None)
        async with session_scope() as s:
            row = await s.get(m.Order, o.id)
            if row is not None:
                row.status = status
                row.reason = f"{row.reason or ''}; {status.lower()}: {why}"[:1000]
        await events.emit("ORDER", "INFO", f"{o.mode.upper()} resting {o.side} on {o.slug} at {o.limit:.2f}: {why}",
                          actor="bot", reason=why, trace_id=o.trace_id, data={"strategy": o.strategy_id})

    async def _fill_resting(self, key: tuple[str, str], o: RestingOrder, rep: FillReport, ended: str = "") -> None:
        self.resting.pop(key, None)
        qty = rep.filled_qty
        avg = rep.avg_price or o.limit
        cost = avg * qty + rep.fee
        async with session_scope() as s:
            row = await s.get(m.Order, o.id)
            if row is not None:
                row.status = "FILLED" if qty >= o.contracts else "PARTIAL"
                row.filled_qty, row.avg_price, row.fee = qty, avg, rep.fee
                if ended:
                    row.reason = f"{row.reason or ''}; {ended}"[:1000]
            for px, q in rep.fills or [(avg, qty)]:
                s.add(m.Fill(order_id=o.id, mode=o.mode, price=px, qty=q,
                             fee=(rep.fee * q / qty).quantize(Decimal("0.0001")) if qty else Decimal(0),
                             liquidity="maker"))
            s.add(m.BotTrade(id=o.id, mode=o.mode, slug=o.slug, asset=self.markets[o.slug].market.asset
                             if o.slug in self.markets else "", horizon=self.markets[o.slug].market.horizon
                             if o.slug in self.markets else "", side=o.side, qty=qty, avg_cost=avg, fees=rep.fee,
                             slippage=(avg - o.quote_at_call) * qty, state_at_entry=o.state_at_call,
                             confidence_at_entry=o.conf_at_call, edge_at_entry=o.edge_at_call,
                             opened_at=datetime.now(UTC), strategy_id=o.strategy_id,
                             strategy_version=int(o.extra.get("version", 1)), config_hash=self.runtime.config_hash(),
                             trace_id=o.trace_id, hour_utc=datetime.now(UTC).hour))
        pos = self.positions.get(key)
        if pos is not None:
            pos.qty, pos.cost, pos.avg_price, pos.fees = qty, cost, avg, rep.fee
        saved = (o.quote_at_call - avg) * qty
        await events.emit("TRADE", "INFO",
                          f"{o.mode.upper()} [{o.stage}] {o.extra.get('name', o.strategy_id)}: bought {qty} {o.side} on "
                          f"{o.slug} @ {avg:.2f} (${cost:.2f}) — waited for the price; "
                          f"{'saved' if saved >= 0 else 'paid'} ${abs(saved):.2f} vs the ask at the call",
                          actor="bot", reason=f"{o.why}. {o.extra.get('explanation', '')}", trace_id=o.trace_id,
                          data={"strategy": o.strategy_id, "stage": o.stage, "limit": str(o.limit), "fee": str(rep.fee),
                                "ask_at_call": str(o.quote_at_call)})

    async def _maybe_exit(self, ctx: MarketCtx, at: int) -> None:
        if self.runtime.exit_policy != "exit_if_better" or ctx.book is None or ctx.fv is None:
            return
        p_up = self.calibrator.apply(ctx.fv.p_up, ctx.market.horizon)
        for key, pos in list(self.positions.items()):
            if pos.slug != ctx.slug or pos.qty <= 0 or pos.mode != "paper":
                continue    # live exits are left to resolution until exit fills are verified live
            hold = p_up if pos.side == "UP" else 1 - p_up
            bid = ctx.book.best_bid if pos.side == "UP" else (Decimal(1) - ctx.book.best_ask
                                                               if ctx.book.best_ask is not None else None)
            if bid is None:
                continue
            theta = ctx.market.fee_coefficient or DEFAULT_TAKER_THETA
            exit_value = float(bid) - float(theta * bid * (1 - bid))
            if exit_value - hold >= float(self.runtime.exit_margin):
                proceeds = (bid - theta * bid * (1 - bid)) * pos.qty
                pnl = proceeds - pos.cost
                await self._close(pos, "EXIT_BETTER", "WIN" if pnl > 0 else "LOSS", pnl,
                                  f"sold at {bid:.2f}: exit value {exit_value:.3f} beat hold {hold:.3f}")
                self.positions.pop(key, None)

    async def _close_positions(self, ctx: MarketCtx, outcome: str | None) -> None:
        for key, o in list(self.resting.items()):
            if o.slug == ctx.slug:
                await self._end_resting(key, o, "EXPIRED", "window settled")
        for key, pos in list(self.positions.items()):
            if pos.slug != ctx.slug:
                continue
            if pos.qty <= 0:            # a slot reserved for an entry that never filled
                self.positions.pop(key, None)
                continue
            if outcome is None:
                await self._close(pos, "RESOLVED", "VOID", Decimal(0), "market voided / no settlement")
            else:
                win = pos.side == outcome
                payout = pos.qty if win else Decimal(0)
                await self._close(pos, "RESOLVED", "WIN" if win else "LOSS", payout - pos.cost, f"outcome {outcome}")
            self.positions.pop(key, None)

    async def _close(self, pos: OpenPosition, exit_reason: str, result: str, pnl: Decimal, why: str) -> None:
        now = datetime.now(UTC)
        async with session_scope() as s:
            row = await s.get(m.BotTrade, pos.id)
            if row is not None:
                row.closed_at, row.exit_reason, row.outcome, row.pnl = now, exit_reason, result, pnl.quantize(Decimal("0.0001"))
        if pos.mode == "paper":
            book = self.paper_books[pos.strategy_id]
            book.realized += pnl
            book.peak = max(book.peak, book.equity)
            book.closed.append(ClosedTrade(now, pnl))
        else:
            self.live_closed.append(ClosedTrade(now, pnl))
        await events.emit("TRADE", "INFO" if pnl >= 0 else "WARN",
                          f"{pos.mode.upper()} [{pos.stage}] {pos.strategy_id} {pos.side} on {pos.slug}: {result} "
                          f"{'+' if pnl >= 0 else '−'}${abs(pnl):.2f}", actor="bot", reason=why, fault=False,
                          trace_id=pos.trace_id, data={"strategy": pos.strategy_id, "exit": exit_reason})

    # ================================================================== periodic
    async def _refresh_balance(self) -> None:
        if not self.signer:
            return
        try:
            data = await self.client.balances()
        except VenueError as exc:
            log.warning("balance refresh failed: %s", exc)
            return
        usd: dict[str, Any] = next((b for b in data.get("balances") or []
                                    if (b.get("currency") or "").upper() == "USD"), {})
        cash = Decimal(str(usd.get("currentBalance") or 0))
        assets = Decimal(str(usd.get("assetNotional") or 0))
        self.live_balance = {"cash": cash, "equity": cash + assets,
                             "buying_power": Decimal(str(usd.get("buyingPower") or 0))}

    async def _health_check(self) -> None:
        drift = await ntp_offset_ms()
        self.health.clock_drift_ms = drift
        if drift is not None and abs(drift) > hard_rules.MAX_CLOCK_DRIFT_MS:
            await events.emit("SYSTEM", "ERROR", f"Clock drift {drift:.0f} ms: trading halted",
                              fix="Run '5 · Health check'; the server's chrony service should correct it.")

    async def _feed_health(self) -> None:
        at = now_ms()
        monitors = list(self.index_feed.monitors.values()) + [self.venue_feed.monitor] + \
            (list(self.spot.monitors.values()) if self.spot else [])
        self.recorder.feed_health(monitors, at)
        if at - self.started_ms < 30_000:
            return   # startup grace: feeds are still connecting
        for mon in monitors:
            st = mon.status(at)
            prev = self._feed_alerted.get(mon.name)
            if prev != st and (prev is not None or st != "ok"):
                self._feed_alerted[mon.name] = st
                if st == "ok":
                    await events.emit("FEED", "INFO", f"Feed {mon.name} recovered", fault=False)
                elif mon.required:
                    await events.emit("FEED", "ERROR", f"Required feed {mon.name} is {st}: affected markets HALTED",
                                      data=mon.snapshot(at),
                                      fix="Wait a minute; if it stays down run '5 · Health check'.")
                else:
                    await events.emit("FEED", "WARN", f"Optional feed {mon.name} is {st}", data=mon.snapshot(at))

    async def _heartbeat(self) -> None:
        await self.bus.heartbeat(now_ms(), {"mode": "live" if self.live_enabled else "paper",
                                            "kill": self.health.kill_switch, "markets": len(self.markets),
                                            "recorder_rows": self.recorder.rows_written,
                                            "recorder_errors": self.recorder.write_errors,
                                            "started_ms": self.started_ms, "commit": self.s.git_commit})

    # ================================================================== publishing
    def _market_row(self, ctx: MarketCtx, at: int) -> dict[str, Any]:
        mk, sig, fv = ctx.market, ctx.signal, ctx.fv
        last = self.history.last(mk.asset)
        size_hint = None
        if sig and sig.side and ctx.book is not None and sig.state in (State.CALLED, State.LOCKED):
            sz = self.runtime.sizing
            equity = self.paper_start
            if self.live_balance:
                equity = self.live_balance.get("equity", equity) or equity
            d = size_trade(side=sig.side, book=ctx.book, balance=equity, p_cal=sig.p_up or 0.5,
                           theta=mk.fee_coefficient or DEFAULT_TAKER_THETA, risk_fraction=sz.risk_fraction(),
                           kelly_fraction=sz.kelly_fraction(),
                           size_multiplier=Decimal(1) if sig.state == State.LOCKED else
                           Decimal(str(self.runtime.thresholds.called_size_fraction)),
                           min_edge=self.runtime.thresholds.min_edge, preset_name=sz.preset, min_qty=mk.min_qty)
            if d:
                size_hint = {"usd": str(d.usd), "contracts": str(d.contracts), "why": d.explanation}
        return {
            "slug": mk.slug, "asset": mk.asset, "horizon": mk.horizon, "index": mk.index_symbol,
            "window_start_ms": mk.window_start_ms, "window_end_ms": mk.window_end_ms,
            "seconds_left": max(0.0, (mk.window_end_ms - at) / 1000),
            "price_to_beat": str(mk.price_to_beat) if mk.price_to_beat is not None else
            (str(fv.open_value) if fv and fv.open_value is not None else None),
            "ptb_source": fv.open_source if fv else None,
            "index_value": str(last.value) if last else None,
            "index_age_ms": (at - (last.second + 1) * 1000) if last else None,
            "state": sig.state.value if sig else State.WATCHING.value,
            "label": LABELS[sig.state] if sig else "WATCHING",
            "side": sig.side if sig else None, "confidence": sig.confidence if sig else None,
            "p_up": sig.p_up if sig else None, "edge": sig.edge if sig else None,
            "reason": sig.reason if sig else "", "z": fv.z if fv else None,
            "bid": str(ctx.book.best_bid) if ctx.book and ctx.book.best_bid is not None else None,
            "ask": str(ctx.book.best_ask) if ctx.book and ctx.book.best_ask is not None else None,
            "size": size_hint, "traded": mk.horizon in self.runtime.windows,
            "rule": ctx.spec.status.value, "settled": ctx.graded, "first_call": ctx.first_call,
        }

    async def _publish(self) -> None:
        at = now_ms()
        rows = [self._market_row(c, at) for c in self.markets.values()
                if not c.graded and c.market.window_start_ms - 120_000 <= at <= c.market.window_end_ms + 5000]
        rows.sort(key=lambda r: (r["asset"] != "btc", r["asset"], r["window_end_ms"] - r["window_start_ms"]))
        th = self.runtime.thresholds
        gauge = {"lean": th.lean, "called": th.called, "locked_confidence": th.locked_confidence,
                 "locked_sigma": th.locked_sigma}
        await self.bus.publish("grid", {"ts": at, "markets": rows, "thresholds": gauge}, key=KEY_GRID)
        for c in self.markets.values():
            if c.graded or c.book is None:
                continue
            detail = {"slug": c.slug, "ts": at,
                      "bids": [[str(lv.price), str(lv.qty)] for lv in c.book.bids[:15]],
                      "asks": [[str(lv.price), str(lv.qty)] for lv in c.book.asks[:15]],
                      "trades": [{"t": t.local_ms, "p": str(t.price), "q": str(t.qty), "s": t.taker_side}
                                 for t in list(c.recent_trades)[-25:]],
                      "fair_up": c.fv.p_up if c.fv else None, "mean_close": c.fv.mean_close if c.fv else None,
                      "sd_close": c.fv.sd_close if c.fv else None, "phase": c.fv.phase if c.fv else None}
            await self.bus.publish("market", detail, key=KEY_MARKET.format(slug=c.slug), ttl_s=30)
        feeds = [mon.snapshot(at) for mon in list(self.index_feed.monitors.values()) + [self.venue_feed.monitor]
                 + (list(self.spot.monitors.values()) if self.spot else [])]
        await self.bus.publish("feeds", {"ts": at, "feeds": feeds, "clock_drift_ms": self.health.clock_drift_ms,
                                         "api_errors_60s": self.health.api_errors_recent,
                                         "venue_latency_ms": self.client.stats.last_latency_ms,
                                         "ws_mode": self.venue_feed.mode,
                                         "heartbeat_ms": self.venue_feed.heartbeat_interval_ms}, key=KEY_FEEDS)
        if int(at / 500) % 2 == 0:
            await self.bus.publish("bot", self._bot_snapshot(at), key=KEY_BOT)
        sec = at // 1000
        if sec != self._last_series_sec:
            self._last_series_sec = sec
            pts: dict[str, list[Any]] = {}
            for c in self.markets.values():
                if c.graded or c.fv is None or c.fv.p_up is None:
                    continue
                bid = c.book.best_bid if c.book else None
                ask = c.book.best_ask if c.book else None
                mid = float((bid + ask) / 2) if bid is not None and ask is not None else None
                pts[c.slug] = [at, round(c.fv.p_up, 5), mid]
            await self.bus.append_series(pts)

    def _bot_snapshot(self, at: int) -> dict[str, Any]:
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        books = {}
        for sid, b in self.paper_books.items():
            _, _, br = self._account("paper", sid)
            books[sid] = {"equity": str(b.equity), "realized": str(b.realized),
                          "today": str(sum((t.pnl for t in b.closed if t.closed_at >= day_start), Decimal(0))),
                          "breakers": br.reasons, "size_multiplier": str(br.size_multiplier),
                          "stage": self.strategy_stage.get(sid, "research")}
        exposure: dict[str, dict[str, str]] = {"paper": {}, "live": {}}
        for p in self.positions.values():
            bucket: dict[str, str] = exposure[p.mode]
            bucket[p.asset] = str(Decimal(bucket.get(p.asset, "0")) + p.cost)
        live_st = None
        if self.live_balance:
            _, _, br = self._account("live", "")
            live_st = {"balance": {k: str(v) for k, v in self.live_balance.items()}, "breakers": br.reasons}
        return {
            "ts": at, "live_enabled": self.live_enabled, "kill_switch": self.health.kill_switch,
            "venue_keys": self.signer is not None, "paper_books": books, "live": live_st,
            "positions": [{"id": p.id, "strategy": p.strategy_id, "stage": p.stage, "mode": p.mode, "slug": p.slug,
                           "side": p.side, "qty": str(p.qty), "cost": str(p.cost), "avg": str(p.avg_price),
                           "opened_ms": p.opened_ms} for p in self.positions.values() if p.qty > 0],
            "resting": [{"id": o.id, "strategy": o.strategy_id, "mode": o.mode, "slug": o.slug, "side": o.side,
                         "limit": str(o.limit), "ask_at_call": str(o.quote_at_call), "contracts": str(o.contracts),
                         "placed_ms": o.placed_ms, "expires_ms": o.expires_ms} for o in self.resting.values()],
            "exposure": exposure, "settings_version": self.settings_version,
            "config_hash": self.runtime.config_hash(), "no_side_convention": self.live.no_side_convention,
        }


async def main() -> None:
    events.configure_logging()
    eng = Engine()
    loop = asyncio.get_running_loop()
    import signal as _signal
    for sig_ in (_signal.SIGTERM, _signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig_, eng.stop)
    await eng.run()


if __name__ == "__main__":
    asyncio.run(main())

