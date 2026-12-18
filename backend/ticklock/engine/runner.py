"""TickLock Engine: discovery, feeds, recorder, signals, risk, execution, grading.

One asyncio process. Live trading needs the Live switch (admin + 2FA) AND a strategy
whose gates passed (or auto-promote on). Until then every order goes to the paper
broker on the same code path.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import random
import time
import traceback
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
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
    KEY_SIGNALS,
    LiveBus,
)
from ticklock.engine.recorder import Recorder
from ticklock.engine.seed import SEED_SLICE_S, SeedArrays
from ticklock.engine.seed import fetch_in_child as seed_fetch_in_child
from ticklock.engine.squawk_desk import SQUAWK_IDS, SquawkDesk
from ticklock.engine.stallwatch import StallWatch
from ticklock.eventsink import store_and_notify
from ticklock.execution.brokers import PROBE_METHOD, Entry, FillReport, LiveBroker, PaperBroker, stored_convention_ok
from ticklock.execution.patient import RestingOrder, cancel_reason, fast_move, limit_for, paper_fills
from ticklock.feeds.base import FeedMonitor
from ticklock.feeds.index import IndexFeed, IndexHistory
from ticklock.feeds.spot import SpotFeeds
from ticklock.feeds.venue import VenueMarketFeed
from ticklock.model.calibration import Calibrator
from ticklock.model.fairvalue import FairValue, FairValueInputs, fair_value
from ticklock.model.rawindex import RawIndexEstimator, raw_from_a
from ticklock.model.vol import IndexVol
from ticklock.research.edge import ensemble as ensemble_mod
from ticklock.research.edge import m1live
from ticklock.research.edge.livedata import LiveStore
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
    macro_active,
    market_risk_reasons,
)
from ticklock.risk.sizing import shrink, size_trade
from ticklock.settings import Settings, get_settings
from ticklock.signals.engine import (
    CALL_STATES,
    LABELS,
    Conditions,
    MarketCall,
    Signal,
    State,
    apply,
    evaluate,
    resolve,
)
from ticklock.signals.flipwatch import flip_watch
from ticklock.signals.ledger import CallLedger, merge_restored, reads_from_log, side_price
from ticklock.store import current_settings, get_control, set_control, upsert_market
from ticklock.strategies import (
    CANDIDATES,
    CRACKERBOT,
    EntryContext,
    StrategySpec,
    decide,
    live_block_reason,
    may_enter,
    specs_for,
)
from ticklock.timeutil import from_ms, now_ms, ntp_offset_ms
from ticklock.venue.auth import VenueSigner
from ticklock.venue.client import VenueError, make_client
from ticklock.venue.fees import DEFAULT_TAKER_THETA, MAKER_FEE
from ticklock.venue.models import Book, IndexPoint, Trade, UpDownMarket
from ticklock.venue.rules import RuleSpec, RuleStatus, parse_rules

log = logging.getLogger("ticklock.engine")

MARKET_OPEN = "MARKET_STATUS_OPEN"
UPCOMING_AHEAD_S = 180     # load the next window this long before it opens (D37)
ENSEMBLE_EVERY_S = 5.0
OWN_PROBABILITY = {"algo_ensemble", "research_edge", "research_edge_2c"}   # strategies trading on their own P(UP), held to settlement
CP_SLACK = 0.02               # a research checkpoint is read within 2% of the window after it (6 s on 5 min, D64)
RESEARCH_HORIZONS = ("5m",)   # the research model beats the price only there (D64)
RESEARCH_MAX_CP = 0.25        # the paper strategy only uses the early checkpoints
PERP_EVERY_S = 30.0          # Kraken perpetual candles for the futures algo
# Start-up order (D55): the feeds connect first; the 3 h seed starts after this, and the algos (and
# their perpetual candles) wait for it. On the 2-vCPU server everything at once stalled the loop.
SEED_DELAY_S = 20.0
ENSEMBLE_LATE_MS = 10_000    # a checkpoint read may come at most this long after the checkpoint
EDGE_SLIPPAGE = 0.01         # as in the research (edge config SLIPPAGE)     # how often the algorithm ensemble re-votes on each open market (D38)
# Settlement (D74): the scan of resolved markets looks back at most this far; a window it has not
# settled this long after its end is looked up on its own (a few a pass, each at most once a minute);
# with no result 2 hours after its end it is VOID.
SETTLE_SCAN_LOOKBACK_MS = 15 * 60_000
SETTLE_LOOKUP_AFTER_MS = 90_000
SETTLE_LOOKUPS_PER_PASS = 8
SETTLE_LOOKUP_EVERY_MS = 60_000
SETTLE_GIVE_UP_MS = 2 * 3600_000
RESETTLE_LOOKBACK_MS = 3 * 86_400_000   # once at start-up: re-settle windows voided in the last 3 days
RESETTLE_DELAY_S = 90.0                 # after the start-up load (D55)


def iso_z(ms: int) -> str:
    return from_ms(ms).strftime("%Y-%m-%dT%H:%M:%SZ")


def trace_for(slug: str) -> str:
    return hashlib.sha256(slug.encode()).hexdigest()[:16]


def _brief_read(r: dict[str, Any] | None, kind: str) -> dict[str, Any] | None:
    if not r:
        return None
    return {"type": kind, "side": r.get("side"), "conf": r.get("conf"), "frac": r.get("frac"), "price": r.get("price")}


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
    result: str | None = None         # WIN | LOSS | VOID once graded (shown as the slot's "last" call)
    ensemble: dict[str, Any] | None = None   # the algorithm ensemble's latest vote (D38)
    research: dict[str, Any] | None = None   # the research model's latest checkpoint read (D64)
    research_cps: set[float] = field(default_factory=set)   # checkpoints already read this window
    # one reading a second for the flip watch: (second, P(UP) of the call, z) — D41
    p_hist: deque[tuple[float, float, float | None]] = field(default_factory=lambda: deque(maxlen=90))
    e_hist: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=20))   # (s, ensemble P(UP))
    status_checked_ms: int = 0        # last direct status check while a pre-listed window opens
    settle_checked_ms: int = 0        # last direct settlement look-up of an ended window (D74)
    convention: str | None = None
    first_seen_ms: int = field(default_factory=now_ms)
    ledger: CallLedger = field(default_factory=CallLedger)
    announced: tuple[State, str | None] | None = None   # last call seen by _log_signal
    flicker: int = 0                  # top-of-book levels that appeared and vanished fast in the last minute
    stable_depth: float | None = None  # contracts near the touch once spoof-like size is ignored
    gauge_call: dict[str, Any] | None = None     # the first CALLED/LOCKED of this window (for the gauges)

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
        events.register_secret_values(*self.s.secret_values())
        if self.s.has_venue_keys:
            assert self.s.polymarket_key_id and self.s.polymarket_secret_key
            signer = VenueSigner(self.s.polymarket_key_id.get_secret_value(),
                                 self.s.polymarket_secret_key.get_secret_value())
        self.signer = signer
        self.client = make_client(self.s, signer)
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
        self.squawk = SquawkDesk(self)                             # SquawkBot (D67), paper only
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
        self._probe_candidate: str | None = None   # first of two matching answers
        self.started_ms = now_ms()
        self._hb_loop_t: float | None = None
        self.loop_lag_ms: float | None = None
        self.loop_lag_max_ms = 0.0
        self._lag_window_max_ms = 0.0     # worst lag since the last feed-health sample
        self.stallwatch = StallWatch(events.emit)   # what was running when the loop stalled
        self.seed_done = asyncio.Event()             # set once the live store is seeded (or seeding failed)
        self.discovery_ok_ms: int | None = None
        self.last_halt_logged: dict[str, str] = {}
        self.recent_signals: deque[dict[str, Any]] = deque(maxlen=40)   # the dashboard's signal feed
        self.unsettled = 0                                    # ended windows still without a result after 90 s
        self._orphan_checked: dict[str, int] = {}             # restored positions: last settlement look-up
        # Algorithm ensemble (D38): live inputs mirror what the recorder writes; the model comes from research.
        self.live_store = LiveStore()
        self.recorder.listener = self.live_store.on_rows
        self.ensemble_model: dict[str, Any] | None = None
        self.ensemble_model_mtime: float | None = None
        self.ensemble_status = "waiting for the first research run"
        self.ensemble_ms: float | None = None
        # The research model (D64): read at the research checkpoints for the paper strategy `research_edge`.
        self.m1_model: dict[str, Any] | None = None
        self.m1_mtime: float | None = None
        self.m1_status = "waiting for the first research run"
        self.research_counts: dict[str, int] = {"reads": 0, "bad_quote": 0}
        self._feed_alerted: dict[str, str] = {}
        self._tasks: list[asyncio.Task[Any]] = []
        self._stop = asyncio.Event()
        events.register_sink(self._event_sink)

    # ================================================================== lifecycle
    async def run(self) -> None:
        await self._load_state()
        await self._repair_call_records()
        # Fixtures mode is offline: no spot-exchange connections.
        exchanges = [] if self.s.venue_mode == "fixtures" else [e for e in self.runtime.spot_exchanges]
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
                 self._loop(self._refresh_opening, 1.0), self._loop(self._ensemble, ENSEMBLE_EVERY_S),
                 self._loop(self._fetch_perp, PERP_EVERY_S),
                 self._seed_live_store(),
                 self._loop(self._health_check, 30.0), self._loop(self._spot_second, 1.0),
                 self._loop(self._refresh_balance, 30.0), self._loop(self._feed_health, 10.0),
                 self._loop(self._reload_control, 5.0), self._loop(self._probe_convention, 60.0), self._commands(),
                 self.stallwatch.run(), self._resettle(now_ms())]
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
                # Where it failed, so a one-off can be diagnosed after the container is gone (redacted on write).
                frames = [f"{f.filename.rsplit('/ticklock/', 1)[-1]}:{f.lineno} {f.name}"
                          for f in traceback.extract_tb(exc.__traceback__)[-4:]]
                await events.emit("SYSTEM", "ERROR", f"Engine task {fn.__name__} failed",
                                  reason=f"{type(exc).__name__}: {exc}", data={"where": frames},
                                  fix="The task retries automatically.")
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0.01, every_s - elapsed))

    async def _event_sink(self, rec: events.EventRecord) -> None:
        await store_and_notify(rec, self.bus.publish)

    # ================================================================== state / control
    async def _load_state(self) -> None:
        discarded_convention = None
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
            squawk_open = [t for t in trades if t.closed_at is None and t.strategy_id in SQUAWK_IDS]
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
            if conv.get("value") == "changed":
                self.live.no_side_convention = "changed"
            elif stored_convention_ok(conv):
                self.live.no_side_convention = conv["value"]
                self._probe_at_ms = int(conv.get("at_ms") or 0)
            elif conv.get("value") in ("yes_terms", "no_terms"):
                # Answer from an older, non-discriminating probe: don't trust it (fail-safe).
                await set_control(s, "no_side_convention", {"value": "unknown", "at_ms": now_ms(),
                                                            "detail": {"discarded": conv}}, "bot")
                discarded_convention = conv.get("value")
        restored = await self.squawk.restore(squawk_open)
        if restored:
            await events.emit("TRADE", "INFO", f"SquawkBot: {restored} open paper position(s) restored after the restart",
                              fault=False, reason="resting floor sells re-placed where one was resting (paper)")
        if discarded_convention:
            await events.emit("ORDER", "WARN", "Stored NO-side order format discarded: it came from an older probe "
                              "that could not tell the two readings apart", data={"discarded": discarded_convention},
                              fault=False, fix="The Engine re-probes with post-only previews; live NO orders stay "
                                               "blocked until it confirms an answer twice.")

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
        """Learn how the venue reads a NO order's price with post-only order *previews* (validated
        by the venue, never placed — LiveBroker.probe_no_side_convention). Live NO orders stay
        blocked until the same conclusive answer comes back twice in a row (10 minutes apart).
        Re-checked daily; a changed answer blocks NO orders again."""
        if self.signer is None or self.live.no_side_convention == "changed":
            return                           # 'changed' waits for a human to clear the control
        now = now_ms()
        known = self.live.no_side_convention in ("yes_terms", "no_terms")
        if (known and now - self._probe_at_ms < 24 * 3600_000) or now - self._probe_tried_ms < 600_000:
            return
        ctx = next((c for c in self.markets.values()
                    if not c.graded and c.book is not None and c.book.best_bid is not None
                    and c.book.best_ask is not None and now - c.book.local_ms < 2000
                    and Decimal("0.15") <= c.book.best_bid <= Decimal("0.45")
                    and c.spec.status == RuleStatus.RECOGNIZED
                    and c.market.window_start_ms <= now < c.market.window_end_ms - 60_000), None)
        if ctx is None or ctx.book is None or ctx.book.best_bid is None or ctx.book.best_ask is None:
            return
        self._probe_tried_ms = now
        before = self.live.no_side_convention
        try:
            res = await self.live.probe_no_side_convention(ctx.slug, ctx.book.best_bid, ctx.book.best_ask)
        except Exception as exc:             # malformed venue answer: stay blocked, retry later
            res = {"result": "error", "detail": f"{type(exc).__name__}: {exc}"[:300]}
        result = str(res.get("result"))
        if result not in ("yes_terms", "no_terms"):
            self._probe_candidate = None
            if (res.get("control") or [None])[0] == "accepted":
                # Previews don't evaluate post-only crossing: retrying every 10 min can't help; try daily.
                self._probe_tried_ms = now + 24 * 3600_000 - 600_000
            await events.emit("ORDER", "WARN", f"NO-side order format probe inconclusive ({result})", data=res,
                              fault=False, fix="Retries every 10 minutes; live NO orders stay blocked meanwhile.")
            return
        if self._probe_candidate != result:
            self._probe_candidate = result   # needs the same answer once more before it counts
            await events.emit("ORDER", "INFO", f"NO-side order format probe says {result}; confirming in 10 min",
                              data=res, fault=False)
            return
        self._probe_candidate = None
        self._probe_at_ms = now
        if known and result != before:
            # The venue's reading changed: block NO orders and stop probing until a human looks.
            self.live.no_side_convention = "changed"
            await events.emit("RISK", "CRITICAL", "NO-side order format changed at the venue: live NO orders blocked",
                              data={"before": before, **res},
                              fix="Check the venue's order docs, then clear control 'no_side_convention'.")
            async with session_scope() as s:
                await set_control(s, "no_side_convention", {"value": "changed", "at_ms": now, "detail": res,
                                                            "before": before}, "bot")
            return
        self.live.no_side_convention = result
        async with session_scope() as s:
            await set_control(s, "no_side_convention", {"value": result, "at_ms": now, "detail": res,
                                                        "method": PROBE_METHOD}, "bot")
        if not known:
            await events.emit("ORDER", "INFO", f"NO-side order format confirmed by preview: {result}",
                              data=res, fault=False)

    async def _kill(self, by: str, reason: str) -> None:
        self.client.enable_trading(False)
        canceled = await self.live.cancel_all() if self.signer else 0
        for key, o in list(self.resting.items()):
            await self._end_resting(key, o, "CANCELED", "kill switch")
        await self.squawk.halt_all("kill switch")
        await events.emit("RISK", "CRITICAL", "Kill switch: all trading stopped and open orders canceled",
                          actor=by, reason=reason or "kill switch turned on",
                          fault=not by.startswith(("admin:", "user:")),     # a person's switch is a record (D75)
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
        # The next windows too, a few minutes before they open (D37): the call starts at the open
        # instead of whenever the next poll happens to see the market. They stay untradeable until
        # the venue reports them open (_maybe_trade).
        try:
            open_slugs = {mk.slug for mk in found}
            found += [mk for mk in await self.client.list_upcoming_updown(now_ms(), UPCOMING_AHEAD_S)
                      if mk.slug not in open_slugs]
        except VenueError as exc:
            log.warning("upcoming-window discovery failed: %s", exc)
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
                    await self._recover_call_state(ctx)
                    if spec.status is not RuleStatus.RECOGNIZED:
                        await events.emit("SYSTEM", "WARN", f"Rules text not recognized for {mk.slug}: NO-TRADE",
                                          reason=spec.reason, trace_id=trace_for(mk.slug),
                                          data={"template_id": spec.template_id},
                                          fix="Compare the new text with venue/rules.py; update the template "
                                              "only after reading the market's rules in full.")
                else:
                    # (the upcoming list only holds windows that have not started, so it can never
                    # overwrite a window the open-check has already seen open)
                    ctx.market, ctx.spec = mk, spec
                await upsert_market(s, mk, spec)
                active.append(mk.slug)
        assets = sorted({self.markets[sl].market.asset for sl in active})
        if assets:
            self.index_feed.set_assets(assets)
        self.venue_feed.set_markets(active)
        await self._settle_closed()

    async def _refresh_opening(self) -> None:
        """A pre-listed window that has opened is checked directly (≈ every 2 s) until the venue
        reports it open, instead of waiting up to 20 s for the next discovery poll."""
        at = now_ms()
        due = [c for c in list(self.markets.values())
               if not c.graded and c.market.status != MARKET_OPEN
               and c.market.window_start_ms - 3000 <= at < c.market.window_end_ms and at - c.status_checked_ms >= 2000]
        for ctx in due[:8]:
            ctx.status_checked_ms = at
            try:
                mk = await self.client.get_market(ctx.slug)
            except VenueError as exc:
                log.debug("status check %s failed: %s", ctx.slug, exc)
                continue
            if mk is not None:
                ctx.market = mk
                if mk.status == MARKET_OPEN:
                    log.info("%s open (%.1f s after its window started)", ctx.slug, (at - mk.window_start_ms) / 1000)

    def _load_ensemble_model(self) -> None:
        path = Path(self.s.data_dir) / "edge" / ensemble_mod.MODEL_FILE
        try:
            mtime = path.stat().st_mtime
        except OSError:
            if self.ensemble_model is not None or self.ensemble_model_mtime is not None:
                log.warning("ensemble model file removed: the algos stop voting")
            self.ensemble_model, self.ensemble_model_mtime = None, None
            self.ensemble_status = "waiting for the first research run (no model file)"
            return
        model = self.ensemble_model
        if model is not None and time.time() - float(model.get("trained_through") or 0) > ensemble_mod.MAX_MODEL_AGE_S:
            self.ensemble_model = None
            self.ensemble_status = "model is more than 4 days old (the nightly research run has not refreshed it)"
        if mtime == self.ensemble_model_mtime:
            return
        self.ensemble_model_mtime = mtime
        try:
            model = ensemble_mod.validate(json.loads(path.read_text()), time.time())
        except (OSError, ValueError) as exc:
            # a refused file stops the algos: they never keep voting on a model that has been replaced
            self.ensemble_model = None
            self.ensemble_status = f"model file refused: {str(exc)[:120]}"
            log.warning("ensemble model refused: %s", exc)
            return
        self.ensemble_model = model
        self.ensemble_status = "ok"
        log.info("ensemble model loaded (trained through %s, %s rows)", model.get("trained_through"), model.get("rows"))

    def _load_m1_model(self) -> None:
        path = Path(self.s.data_dir) / "edge" / m1live.MODEL_FILE
        try:
            mtime = path.stat().st_mtime
        except OSError:
            self.m1_model, self.m1_mtime = None, None
            self.m1_status = "waiting for the first research run (no model file)"
            return
        if self.m1_model is not None and time.time() - float(self.m1_model.get("trained_through") or 0) > m1live.MAX_AGE_S:
            self.m1_model, self.m1_status = None, "model is more than 4 days old"
            for c in self.markets.values():
                c.research = None
        if mtime == self.m1_mtime:
            return
        self.m1_mtime = mtime
        self.m1_model = None                 # a replaced file never leaves the old model trading
        try:
            self.m1_model = m1live.validate(json.loads(path.read_text()), time.time())
        except Exception as exc:             # any bad file is refused; the Engine carries on
            self.m1_status = f"model file refused: {str(exc)[:120]}"
            log.warning("research model refused: %s", exc)
            for c in self.markets.values():
                c.research = None
            return
        self.m1_status = "ok"
        log.info("research model loaded (trained through %s, %s rows)", self.m1_model.get("trained_through"),
                 self.m1_model.get("rows"))

    def _research_read(self, ctx: MarketCtx, f: dict[str, float], at: int) -> None:
        """At each early research checkpoint (5/10/25% of a 5-minute window, read within CP_SLACK of
        it), the research model's P(UP) from the same inputs and the mid of the spoof-filtered book,
        priced at that moment (D64). Reads only what the research could have read: a quote with
        0 < bid < ask < 1 that is under 120 s old; otherwise the checkpoint is retried until its slack ends."""
        model = self.m1_model
        if model is None or ctx.market.horizon not in RESEARCH_HORIZONS or ctx.book is None:
            return
        w = max(1, ctx.market.window_end_ms - ctx.market.window_start_ms)
        frac = (at - ctx.market.window_start_ms) / w
        cp = next((c for c in model["checkpoints"] if c <= RESEARCH_MAX_CP and c <= frac < c + CP_SLACK
                   and c not in ctx.research_cps), None)
        if cp is None:
            return
        book = self.spoof.aged(ctx.book, at)
        bid, ask = book.best_bid, book.best_ask
        if bid is None or ask is None or not (0 < bid < ask < 1) or at - book.local_ms > 120_000:
            self.research_counts["bad_quote"] += 1
            return
        ctx.research_cps.add(cp)
        mid = float(bid + ask) / 2
        p_up = m1live.predict(model, mid, cp, ctx.market.horizon, f)
        side = "UP" if p_up >= 0.5 else "DOWN"
        read = {"p_up": round(p_up, 4), "side": side, "conf": round(max(p_up, 1 - p_up), 4), "cp": cp,
                "frac": round(frac, 4), "mid": round(mid, 4), "at": at,
                "model": f"{model.get('code', '')[:8]}@{model.get('trained_through')}"}
        priced = self._price_vote(ctx, read, at)
        read["read_price"], read["read_edge"] = priced["price"], priced["edge"]
        ctx.research = read
        self.research_counts["reads"] += 1

    async def _seed_live_store(self) -> None:
        """Fill the ensemble's live inputs from the recording, so it doesn't need three hours after a
        restart before the slow indicators have history. Read-only. The database read runs in a child
        process (engine/seed.py: a worker thread here held the interpreter lock and stalled the loop,
        D55); its arrays become rows a minute at a time, yielding to the loop between slices.
        Until the store has three hours of data the algos' votes are shown as warming up and are
        neither graded nor traded."""
        try:
            await asyncio.sleep(SEED_DELAY_S)
            arrays, results = await self._seed_fetch()
            n_idx = n_spot = 0
            for arr in arrays:
                for lo in range(0, arr.n, SEED_SLICE_S):
                    idx, spot = arr.rows(lo, min(arr.n, lo + SEED_SLICE_S))
                    self.live_store.on_rows("index", idx)
                    self.live_store.on_rows("spot", spot)
                    n_idx, n_spot = n_idx + len(idx), n_spot + len(spot)
                    await asyncio.sleep(0)
            for a, hz, tc, outcome in results:
                self.live_store.result(a, hz, tc, outcome)
            log.info("ensemble inputs seeded from the recording (%d index, %d spot rows)", n_idx, n_spot)
        except Exception:
            log.exception("seeding the ensemble's inputs failed (the algos warm up over three hours)")
        finally:
            self.seed_done.set()

    async def _seed_fetch(self) -> tuple[list[SeedArrays], list[tuple[str, str, int, str]]]:
        return await seed_fetch_in_child(self.s.database_url, now_ms() // 1000)

    def _sibling_of(self, ctx: MarketCtx) -> tuple[str, str, int] | None:
        mk = ctx.market
        best = None
        for c in list(self.markets.values()):
            if (c is not ctx and c.market.asset == mk.asset and c.market.window_end_ms == mk.window_end_ms
                    and c.market.window_s > mk.window_s and (best is None or c.market.window_s < best.market.window_s)):
                best = c
        return (best.slug, best.market.horizon, best.market.window_start_ms // 1000) if best else None

    async def _fetch_perp(self) -> None:
        """Kraken perpetual 1-minute candles for the futures algo (public, no key), the same source and
        function the research uses. Off the event loop; a failure only leaves that algo without inputs."""
        if self.ensemble_model is None or not self.seed_done.is_set():
            return
        from ticklock.research.edge.loader import fetch_perp
        now = now_ms() // 1000
        for a in ("btc", "eth", "sol", "xrp"):
            t, c, note = await asyncio.to_thread(fetch_perp, a, now - 2 * 3600, now, 10.0)
            if t.shape[0]:
                self.live_store.set_perp(a, t, c)
            elif not note.startswith("ok"):
                log.info("perpetual candles for %s: %s", a, note)

    def _provisional_results(self, at: int) -> None:
        """A window's result as the Engine reads it from the settlement index, 2 s after the close: the
        research counts a result from then on, and the venue's settlement can take much longer. The
        venue's own result replaces it at grading."""
        for c in list(self.markets.values()):
            mk = c.market
            end = mk.window_end_ms // 1000
            if (mk.horizon not in ensemble_mod.HORIZONS or mk.price_to_beat is None or at < mk.window_end_ms + 2000
                    or self.live_store.has_result(mk.asset, mk.horizon, end)):
                continue
            a = self.live_store.index_at(mk.asset, end - 1)          # settles on A(T − 1)
            if a is not None:
                self.live_store.result(mk.asset, mk.horizon, end, "UP" if a >= float(mk.price_to_beat) else "DOWN")

    def _price_vote(self, ctx: MarketCtx, vote: dict[str, Any], at: int) -> dict[str, Any]:
        """The price to buy the vote's side now, from the book with young size removed (the same book
        orders are sized on), and the edge after the fee and 1¢ slippage, as the research counts it."""
        theta = ctx.market.fee_coefficient or DEFAULT_TAKER_THETA
        book = self.spoof.aged(ctx.book, at) if ctx.book is not None else None
        price = side_price(book, vote["side"]) if book is not None else None
        edge = None
        if price is not None:
            paid = min(float(price) + EDGE_SLIPPAGE, 1.0)
            edge = round(vote["conf"] - paid - float(theta) * paid * (1 - paid), 4)
        return {**vote, "price": float(price) if price is not None else None, "edge": edge}

    async def _ensemble(self) -> None:
        self._load_ensemble_model()
        self._load_m1_model()
        model = self.ensemble_model
        if model is None and self.m1_model is None:
            return
        if not self.seed_done.is_set():
            # no votes until the last 3 h are loaded: they'd be "warming up" anyway, and each round
            # would recompute the whole composite while seeding changes it (D55)
            if model is not None:
                self.ensemble_status = "loading the last 3 h of recorded data"
            return
        if model is not None and self.ensemble_status == "loading the last 3 h of recorded data":
            self.ensemble_status = "ok"
        at = now_ms()
        t = at // 1000
        self._provisional_results(at)
        live = [c for c in list(self.markets.values())
                if not c.graded and c.market.window_start_ms <= at < c.market.window_end_ms
                and c.market.horizon in ensemble_mod.HORIZONS]
        if not live:
            return
        mds = [self.live_store.market_data(c.slug, c.market.asset, c.market.horizon, c.market.window_start_ms // 1000,
                                           c.market.window_end_ms // 1000, self._sibling_of(c)) for c in live]
        store = self.live_store
        assets = {c.market.asset for c in live} | {"btc"}

        def compute() -> tuple[dict[str, dict[str, float]], dict[str, float]]:
            return store.features_for(mds, t), {a: store.coverage(a, t) for a in assets}

        started = time.perf_counter()
        # The features are heavy (3 h of indicators per coin): computed off the event loop.
        feats, cov = await asyncio.to_thread(compute)
        self.ensemble_ms = round((time.perf_counter() - started) * 1000, 1)
        warm_ok = {a: cov.get(a, 0.0) >= ensemble_mod.MIN_COVERAGE for a in assets}
        for ctx in live:
            f = feats.get(ctx.slug)
            if f is not None and warm_ok.get(ctx.market.asset) and warm_ok.get("btc"):
                try:
                    self._research_read(ctx, f, at)
                except Exception:                   # a research read must never stop the algos or the Engine
                    log.exception("research model read failed")
        if model is None:
            return
        model_id = f"{model.get('code', '')[:8]}@{model.get('trained_through')}"
        for ctx in live:
            f = feats.get(ctx.slug)
            if f is None:
                continue
            try:
                vote = ensemble_mod.apply(model, f, ctx.market.horizon)
            except ensemble_mod.InvalidModel as exc:
                self.ensemble_model, self.ensemble_status = None, f"model refused while voting: {exc}"
                log.warning("ensemble model refused while voting: %s", exc)
                return
            warm = min(cov.get(ctx.market.asset, 0.0), cov.get("btc", 0.0))
            if warm < ensemble_mod.MIN_COVERAGE:
                vote["usable"] = False
                vote["why_not"] = f"warming up: {warm:.0%} of the last 3 h of spot data held"
            elif not vote["usable"]:
                vote["why_not"] = f"only {vote['voting']} of {len(ensemble_mod.ALGOS)} algos have enough inputs"
            ctx.e_hist.append((at / 1000, vote["p_up"]))
            then = next((h for h in ctx.e_hist if at / 1000 - h[0] >= 25), None)
            if then is not None:
                d = vote["p_up"] - then[1]
                vote["trend_30s"] = round(d if vote["side"] == "UP" else -d, 4)
            vote = self._price_vote(ctx, {**vote, "at": at, "trained_through": model.get("trained_through"),
                                          "model": model_id}, at)
            ctx.ensemble = vote
            if not vote["usable"]:
                continue                     # shown on the card with the reason; never graded or traded
            w = max(1, ctx.market.window_end_ms - ctx.market.window_start_ms)
            ctx.ledger.observe_ensemble(vote, (at - ctx.market.window_start_ms) / w, ctx.book,
                                        ctx.market.fee_coefficient or DEFAULT_TAKER_THETA,
                                        self.runtime.thresholds.called, self.runtime.thresholds.lean,
                                        late=ENSEMBLE_LATE_MS / w)

    async def _settle_closed(self) -> None:
        """Pick up official settlements for markets we tracked, then grade calls and close trades.

        D74: one scan of recently resolved markets (bounded look-back, resolved ones only), then a
        direct look-up of each window the scan missed, a few per pass. Before, the scan started at the
        oldest ungraded window and stopped after 10 pages; 151 windows the venue resolved without a
        price to beat (2026-12-06/07) were never graded, pinned the scan's start, and from then on
        every newer 5 m / 15 m window fell past page 10 and was voided after 2 hours."""
        at = now_ms()
        pending = [c for c in self.markets.values() if not c.graded and c.market.window_end_ms < at - 5000]
        orphans = [p for p in self.positions.values() if p.slug not in self.markets and p.qty > 0]
        self.unsettled = sum(1 for c in pending if at - c.market.window_end_ms > SETTLE_LOOKUP_AFTER_MS)
        if not pending and not orphans:
            return
        found: dict[str, UpDownMarket] = {}
        if pending:
            lo = max(min(c.market.window_end_ms for c in pending), at - SETTLE_SCAN_LOOKBACK_MS) - 60_000
            # endDate is ~10 s after the window end once resolved, 30 min after it while pre-listed: the
            # upper bound leaves out the thousands of pre-listed windows.
            try:
                closed = await self.client.list_updown_markets(closed=True, end_date_min=iso_z(lo),
                                                               end_date_max=iso_z(at + 120_000), max_pages=10)
            except VenueError as exc:
                log.warning("settlement scan failed: %s", exc)
                return
            if getattr(self.client, "last_list_truncated", False):
                log.warning("settlement scan stopped at 10 pages; windows it missed are looked up one by one")
            found = {mk.slug: mk for mk in closed}
        # Graded from the scan; what it missed is looked up directly, the longest-unchecked first.
        missed: list[MarketCtx] = []
        for ctx in pending:
            mk = found.get(ctx.slug)
            if mk is not None:
                self._take_settlement(ctx, mk)
            if ctx.market.outcome() is not None:
                await self._grade(ctx, ctx.market.outcome())
            elif at - ctx.market.window_end_ms >= SETTLE_LOOKUP_AFTER_MS:
                missed.append(ctx)
        budget = SETTLE_LOOKUPS_PER_PASS
        missed.sort(key=lambda c: c.settle_checked_ms)
        for ctx in missed:
            if budget > 0 and at - ctx.settle_checked_ms >= SETTLE_LOOKUP_EVERY_MS:
                budget -= 1
                ctx.settle_checked_ms = at
                try:
                    mk2 = await self.client.get_market(ctx.slug)
                except VenueError as exc:
                    log.debug("settlement look-up %s failed: %s", ctx.slug, exc)
                    mk2 = None
                if mk2 is not None:
                    self._take_settlement(ctx, mk2)
                    if ctx.market.outcome() is not None:
                        await self._grade(ctx, ctx.market.outcome())
                        continue
            # Seen or not, a window with no result 2 hours after its end is VOID: it must never wait
            # for ever and hold up the others.
            if at - ctx.market.window_end_ms > SETTLE_GIVE_UP_MS:
                await self._grade(ctx, None)
        await self._settle_orphans(orphans, budget, at)

    @staticmethod
    def _take_settlement(ctx: MarketCtx, mk: UpDownMarket) -> None:
        """The venue's view of a closed window, keeping the price to beat it published while the window
        was open if the closed listing no longer carries one."""
        if mk.price_to_beat is None and ctx.market.price_to_beat is not None:
            mk = dataclasses.replace(mk, price_to_beat=ctx.market.price_to_beat)
        ctx.market = mk

    async def _settle_orphans(self, orphans: list[OpenPosition], budget: int, at: int) -> None:
        """Positions restored at start-up whose window the Engine no longer tracks (it ended before the
        restart) are closed from the venue's result, a few per pass. Before D74 they stayed open."""
        for pos in sorted(orphans, key=lambda p: self._orphan_checked.get(p.slug, 0)):
            if budget <= 0:
                return
            if at - self._orphan_checked.get(pos.slug, 0) < SETTLE_LOOKUP_EVERY_MS:
                continue
            budget -= 1
            self._orphan_checked[pos.slug] = at
            try:
                mk = await self.client.get_market(pos.slug)
            except VenueError as exc:
                log.debug("settlement look-up %s failed: %s", pos.slug, exc)
                continue
            if mk is None or mk.window_end_ms > at - 5000:
                continue                     # still open: discovery will pick the window up
            outcome = mk.outcome()
            if outcome is None and at - mk.window_end_ms <= SETTLE_GIVE_UP_MS:
                continue
            if any((sid, pos.slug) in self.squawk.markets for sid in SQUAWK_IDS):
                # SquawkBot's positions settle through its desk (partial exits, floor sells, its rows)
                try:
                    await self.squawk.on_settle(MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug)), outcome)
                except Exception:
                    log.exception("SquawkBot settlement of restored %s failed", pos.slug)
                    continue
            for key, p in list(self.positions.items()):
                if p.slug != pos.slug or key in self.squawk.markets:
                    continue
                if outcome is None:
                    await self._close(p, "RESOLVED", "VOID", Decimal(0), "market voided / no settlement")
                else:
                    win = p.side == outcome
                    await self._close(p, "RESOLVED", "WIN" if win else "LOSS",
                                      (p.qty if win else Decimal(0)) - p.cost, f"outcome {outcome}")
                self.positions.pop(key, None)
            self._orphan_checked.pop(pos.slug, None)

    async def _grade(self, ctx: MarketCtx, outcome: str | None) -> None:
        ctx.graded = True
        final_state = ctx.call.call_state.value        # the call, also when trading was blocked at the end
        final_conf = ctx.signal.confidence if ctx.signal is not None else None
        side, result = resolve(ctx.call, outcome, now_ms())
        ctx.result = result
        if outcome is not None:
            self.live_store.result(ctx.market.asset, ctx.market.horizon, ctx.market.window_end_ms // 1000, outcome)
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
        stamped = mk.stamped_outcome()
        if mk.resolved_outcome and stamped and mk.resolved_outcome != stamped:
            await events.emit("SYSTEM", "WARN", f"Venue paid {mk.resolved_outcome} on {mk.slug} but settlement vs "
                              f"price to beat says {stamped}", trace_id=trace_for(mk.slug),
                              reason=f"settlement {mk.settlement_price}, price to beat {mk.price_to_beat}; graded "
                                     f"{mk.resolved_outcome} (the side that paid)",
                              fix="Check docs/market-mechanics.md §2 and the market's rules: the outcome rule may "
                                  "have changed.")
        async with session_scope() as s:
            await upsert_market(s, mk, ctx.spec, convention_check=conv)
            first = ctx.call.first_side
            note = f"; the call reversed from {first} and never came back" if ctx.call.reversed_call else ""
            s.add(m.SignalEvent(slug=mk.slug, state=State.RESOLVED.value, prev_state=None, side=side,
                                reason=f"{result} (outcome {outcome or 'none'}{note})",
                                inputs={"outcome": outcome, "result": result, "first_side": first,
                                        "history": ctx.call.history[-30:]},
                                trace_id=trace_for(mk.slug)))
            row = ctx.ledger.row(outcome=outcome, result=result, final_side=side, final_state=final_state,
                                 final_conf=final_conf, first_side=first)
            await s.merge(m.CallRecord(slug=mk.slug, asset=mk.asset, horizon=mk.horizon,
                                       window_start=from_ms(mk.window_start_ms), window_end=from_ms(mk.window_end_ms),
                                       source="live", traded_window=mk.horizon in self.runtime.windows, **row))
        if side and mk.horizon in self.runtime.windows:
            await self._feed_signal({"slug": mk.slug, "state": State.RESOLVED.value, "label": LABELS[State.RESOLVED],
                                     "side": side, "confidence": None, "asset": mk.asset, "horizon": mk.horizon,
                                     "reason": f"outcome {outcome or 'void'}", "blocked": None, "result": result,
                                     "outcome": outcome, "reversed": ctx.call.reversed_call,
                                     # for today's tally: any flip at all means the call is not a win (D42)
                                     "flipped": bool(ctx.ledger.flips) or ctx.call.reversed_call,
                                     "first_side": ctx.call.first_side})
            await events.emit("SIGNAL", "INFO", f"{mk.slug}: call {side} → {result}", actor="bot",
                              reason=(f"The call reversed from {ctx.call.first_side} to {side} and never came back: "
                                      "graded a loss whatever the outcome."
                                      if ctx.call.reversed_call and result == "LOSS" else ""),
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
        book = ctx.book

        def stable() -> Decimal:
            assert book is not None
            depth = self.spoof.stable_depth(book, at)
            ctx.stable_depth = float(depth)
            return depth
        cond.risk_reasons += market_risk_reasons(
            th=self.runtime.thresholds, book=book, stable_depth=stable, spike=self.vols[mk.asset].spike_ratio(),
            crossings_5m=sum(1 for t in ctx.crossings if at - t <= 300_000),
            trades_10s=sum(1 for t in ctx.trade_times if at - t <= 10_000),
            macro=macro_active(self.runtime.macro_events, at))
        ctx.flicker = self.spoof.recently_spoofed(mk.slug, at)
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

    def _gate_counts(self) -> dict[str, int]:
        """How many open markets each trade gate is holding right now (for the health check)."""
        at = now_ms()
        live = [c for c in list(self.markets.values())
                if not c.graded and c.market.window_start_ms <= at <= c.market.window_end_ms]
        sigs = [c.signal for c in live if c.signal is not None]
        return {"open_markets": len(live),
                "blocked_markets": sum(1 for s in sigs if s.blocked),
                "blocked_spoof": sum(1 for s in sigs if s.blocked and "spoof-like" in s.reason),
                "blocked_calls": sum(1 for s in sigs if s.blocked and s.call in CALL_STATES),
                "flicker3_markets": sum(1 for c in live if c.flicker >= 3)}   # what the old rule blocked

    def _forget_market(self, slug: str) -> None:
        """Drop all per-market state once a graded market's window ended over an hour ago, so memory
        and per-message work stay bounded however long the Engine runs."""
        self.markets.pop(slug, None)
        self.spoof.forget(slug)
        self.recorder.forget(slug)
        self.live_store.forget(slug)
        self.last_halt_logged.pop(slug, None)

    async def _tick(self) -> None:
        at = now_ms()
        for ctx in list(self.markets.values()):
            mk = ctx.market
            if ctx.graded:
                if at - mk.window_end_ms > 3600_000:
                    self._forget_market(ctx.slug)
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
            if p_cal is not None and fv is not None and at >= mk.window_start_ms and (
                    not ctx.p_hist or at // 1000 > ctx.p_hist[-1][0]):
                ctx.p_hist.append((float(at // 1000), float(p_cal), fv.z))
            theta = mk.fee_coefficient or DEFAULT_TAKER_THETA
            cond = self._conditions(ctx, at)
            sig = evaluate(ctx.call, now_ms=at, fv=fv, p_cal_up=p_cal, book=ctx.book, theta=theta,
                           cond=cond, th=self.runtime.thresholds)
            prev, prev_call = ctx.call.state, ctx.call.call_state
            changed = apply(ctx.call, sig, at)
            ctx.signal = sig
            if at >= mk.window_start_ms:
                ctx.ledger.observe(sig, (at - mk.window_start_ms) / max(1, mk.window_end_ms - mk.window_start_ms),
                                   ctx.book, theta)
            if changed:
                await self._log_signal(ctx, sig, prev, prev_call)
            if ctx.gauge_call is None and sig.state in (State.CALLED, State.LOCKED) and sig.side:
                ctx.gauge_call = {"ts": at, "state": sig.state.value, "side": sig.side,
                                  "confidence": sig.confidence, "z": fv.z if fv else None}
            if any(k[1] == ctx.slug for k in self.resting):
                await self._manage_resting(ctx, cond, at)
            if mk.horizon in ("5m", "15m", "1h"):
                await self.squawk.on_tick(ctx, cond, sig, at)      # SquawkBot: its own profiles per window
            if mk.horizon in self.runtime.windows:
                await self._maybe_trade(ctx, sig, at)
                await self._maybe_exit(ctx, at)

    async def _repair_call_records(self) -> None:
        """Records of the last two days written by an Engine that joined the window late get their real
        first call back from the signal log (signals/repair.py). Idempotent; never stops the start."""
        from ticklock.signals.repair import repair_late_records
        try:
            async with session_scope() as s:
                n = await repair_late_records(s, from_ms(now_ms() - 2 * 86_400_000))
            if n:
                await events.emit("SYSTEM", "INFO", f"Repaired {n} call record(s) written after a late start",
                                  fault=False, data={"repaired": n},
                                  reason="their first call is now the window's real first call, from the signal log")
        except Exception as exc:
            log.warning("call record repair skipped: %s", exc)

    async def _resettle(self, started_ms: int) -> None:
        """Once after start-up: windows of the last 3 days that were voided or never graded while the
        settlement scan was stuck get the venue's result back (signals/resettle.py, D74). Runs in the
        background after the start-up load (D55), one venue look-up every 0.25 s; never stops the Engine."""
        from ticklock.signals.resettle import resettle
        await asyncio.sleep(RESETTLE_DELAY_S)
        try:
            out = await resettle(self.client.get_market, from_ms(started_ms - RESETTLE_LOOKBACK_MS),
                                 from_ms(started_ms - 60_000), list(self.runtime.record_windows))
        except Exception as exc:
            log.warning("re-settling skipped: %s", exc)
            return
        for sid, closed_at, pnl in out.trades:          # the paper books were loaded with these at $0
            book = self.paper_books.get(sid)
            if book is None:
                continue
            t = next((c for c in book.closed if c.closed_at == closed_at and c.pnl == 0), None)
            if t is not None:
                t.pnl = pnl
                book.realized += pnl
        if out.records or out.rebuilt or out.trades:
            await events.emit("SYSTEM", "INFO", f"Re-settled {out.records} voided call record(s), rebuilt "
                              f"{out.rebuilt}, re-paid {len(out.trades)} paper trade(s)", fault=False,
                              reason="windows voided or never graded while the settlement scan was stuck (D74); "
                                     f"{out.unresolved} still have no result at the venue",
                              data={"records": out.records, "rebuilt": out.rebuilt, "trades": len(out.trades),
                                    "unresolved": out.unresolved, "looked_up": out.looked_up})

    async def _recover_call_state(self, ctx: MarketCtx) -> None:
        """After a restart, a window already under way gets back what was called in it before: the
        gauge's first call, and the call ledger's first lean / called / locked, flips and first side,
        so it is graded from its real first call (today's tally, D36). Only grading memory: the live
        signal logic is untouched. Own session: a failed read must neither stop discovery nor abort
        the discovery transaction."""
        try:
            async with session_scope() as s:
                ctx.gauge_call = await self._gauge_call_from_db(s, ctx.slug)
                mk = ctx.market
                if now_ms() <= mk.window_start_ms:
                    return
                rows = (await s.execute(select(m.SignalEvent).where(m.SignalEvent.slug == ctx.slug)
                                        .order_by(m.SignalEvent.ts).limit(2000))).scalars().all()
            if not rows:
                return
            self._restore_ledger(ctx, [(int(r.ts.timestamp() * 1000), (r.inputs or {}).get("call") or r.state, r.side,
                                        float(r.confidence) if r.confidence is not None else None,
                                        float(r.market_price) if r.market_price is not None else None) for r in rows])
        except Exception as exc:
            log.warning("call state for %s not recovered: %s", ctx.slug, exc)

    @staticmethod
    def _restore_ledger(ctx: MarketCtx, events: list[tuple[int, str, str | None, float | None, float | None]]) -> None:
        mk = ctx.market
        reads, flips, first_side, last_call = reads_from_log(events, mk.window_start_ms, mk.window_end_ms,
                                                             mk.fee_coefficient or DEFAULT_TAKER_THETA)
        ctx.ledger.reads = merge_restored(ctx.ledger.reads, reads)
        ctx.ledger.flips += flips
        if ctx.ledger.last_call is None:
            ctx.ledger.last_call = last_call
        if ctx.call.first_side is None:
            ctx.call.first_side = first_side
        if reads:
            log.info("%s: restored %s from the signal log (first side %s, %d flips)", ctx.slug,
                     "/".join(sorted(reads)), first_side, flips)

    @staticmethod
    async def _gauge_call_from_db(s: Any, slug: str) -> dict[str, Any] | None:
        """After a restart, recover the window's first call from the signal log."""
        row = (await s.execute(select(m.SignalEvent).where(
            m.SignalEvent.slug == slug, m.SignalEvent.state.in_(["CALLED", "LOCKED"]))
            .order_by(m.SignalEvent.ts).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return {"ts": int(row.ts.timestamp() * 1000), "state": row.state, "side": row.side,
                "confidence": float(row.confidence) if row.confidence is not None else None,
                "z": (row.inputs or {}).get("z")}

    async def _log_signal(self, ctx: MarketCtx, sig: Signal, prev: State, prev_call: State | None = None) -> None:
        async with session_scope() as s:
            s.add(m.SignalEvent(slug=ctx.slug, state=sig.state.value, prev_state=prev.value, side=sig.side,
                                confidence=sig.confidence, edge=sig.edge, fair_up=sig.p_up,
                                market_price=float(sig.price) if sig.price is not None else None,
                                reason=sig.reason[:2000],
                                inputs={**sig.inputs, "call": sig.call.value} if sig.blocked else sig.inputs,
                                trace_id=trace_for(ctx.slug)))
        # Announce a call when the call itself changes — also while a risk filter pauses trading —
        # and not again each time a filter switches on or off under a call that stands.
        call = sig.call
        if call in CALL_STATES or call == State.LEAN:
            was, ctx.announced = ctx.announced, (call, sig.side)   # survives HALT blips and filter toggles
        else:
            was = ctx.announced
        in_bot = ctx.market.horizon in self.runtime.windows
        why = f"{sig.call_reason} (trading paused: {sig.reason})" if sig.blocked else sig.reason
        if call in (State.LOCKED, State.FLIPPED, State.LOCKED_AT_RISK) and (call, sig.side) != was and in_bot:
            paused = " — trading paused" if sig.blocked else ""
            await events.emit("SIGNAL", "INFO", f"{ctx.slug}: {LABELS[call]} {sig.side or ''} "
                              f"({(sig.confidence or 0):.1%}){paused}", actor="bot", reason=why,
                              trace_id=trace_for(ctx.slug), data={"edge": sig.edge, "blocked": sig.blocked})
        # The dashboard's feed also gets each market's calls as they are made (first CALLED, a side
        # change), so a new window's call rolls in by itself (D37).
        feed = call in (State.LOCKED, State.FLIPPED, State.LOCKED_AT_RISK) or (
            call in (State.CALLED, State.NO_TRADE_NO_EDGE) and (was is None or was[0] not in CALL_STATES
                                                              or was[1] != sig.side))
        if feed and (call, sig.side) != was and in_bot:
            await self._feed_signal({"slug": ctx.slug, "state": call.value, "label": LABELS[call],
                                     "side": sig.side, "confidence": sig.confidence,
                                     "asset": ctx.market.asset, "horizon": ctx.market.horizon,
                                     "reason": why, "blocked": sig.blocked})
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
        if live_block_reason(spec.id):
            return "paper", stage          # hard rule: this strategy can't trade live (LIVE_EXITS_ENABLED off)
        if stage == "live" and self.live_enabled and self.signer is not None and not self.health.kill_switch:
            return "live", stage
        return "paper", stage

    async def _maybe_trade(self, ctx: MarketCtx, sig: Signal, at: int) -> None:
        if not may_enter(sig) or sig.side is None or ctx.book is None or ctx.fv is None:
            return
        if ctx.market.status != MARKET_OPEN:
            return                        # pre-listed window the venue has not opened yet (D37)
        th = self.runtime.thresholds
        mk = ctx.market
        theta = mk.fee_coefficient or DEFAULT_TAKER_THETA
        for spec in specs_for(self.runtime):
            if spec.bot != CRACKERBOT:
                continue                  # SquawkBot trades from its own path (_squawk)
            key = (spec.id, mk.slug)
            ectx = EntryContext(sig, mk.horizon, ctx.fv.seconds_left, mk.window_s, key in self.positions,
                                ctx.p_spot, ctx.p_index_only,
                                float(at - ctx.book_changed_ms) if ctx.book_changed_ms else None,
                                self._cross_window_gap(ctx, sig.side),
                                self._price_vote(ctx, ctx.ensemble, at) if ctx.ensemble else None, at,
                                self._price_vote(ctx, ctx.research, at) if ctx.research else None)
            intent = decide(spec, ectx, th.called_size_fraction)
            if intent is None:
                continue
            # A strategy trading on its own probability (the algorithm ensemble) sizes and enters on that
            # probability and side; every other strategy on the model's signal.
            s_use = sig if intent.p_up is None else dataclasses.replace(
                sig, side=intent.side, p_up=intent.p_up, confidence=intent.confidence, edge=intent.edge,
                price=Decimal(str(intent.price)) if intent.price is not None else sig.price, state=State.CALLED)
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
            p_market = float(s_use.price) if s_use.price is not None else None
            p_side_market = p_market
            p_up_shrunk = shrink(s_use.p_up or 0.5,
                                 (p_side_market if s_use.side == "UP" else (1 - p_side_market))
                                 if p_side_market is not None else None, th.calibration_shrink)
            sz = self.runtime.sizing
            aged = self.spoof.aged(ctx.book, at)     # hard rule: only size that has rested counts
            decision = size_trade(side=s_use.side or "UP", book=aged,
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
            await self._enter(ctx, spec, stage, mode, intent.reason, decision, s_use, theta)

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
        if spec.id in OWN_PROBABILITY:
            # re-check after the jitter: the whole decision again, on the vote and book as they are now
            again = None
            vote = ctx.ensemble if spec.id == "algo_ensemble" else ctx.research
            if ctx.signal is not None and ctx.fv is not None and vote is not None:
                t2 = now_ms()
                priced = self._price_vote(ctx, vote, t2)
                again = decide(spec, EntryContext(ctx.signal, mk.horizon, ctx.fv.seconds_left, mk.window_s, False,
                                                  None, None, None, None,
                                                  priced if spec.id == "algo_ensemble" else None, t2,
                                                  priced if spec.id.startswith("research_edge") else None),
                               self.runtime.thresholds.called_size_fraction)
            still_ok = ctx.signal is not None and may_enter(ctx.signal) and again is not None
            same_side = again is not None and again.side == sig.side
        else:
            still_ok = ctx.signal is not None and (
                may_enter(ctx.signal) if spec.id.startswith("early_edge")
                else ctx.signal.state in (State.CALLED, State.LOCKED))
            same_side = ctx.signal is not None and ctx.signal.side == sig.side
        if book is None or ctx.signal is None or not still_ok or not same_side:
            self.positions.pop(key, None)
            return
        limit = decision.limit
        cfg = self.runtime.entry
        if cfg.mode == "patient" and not spec.id.startswith("research_edge"):   # its read holds only at the checkpoint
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
            if pos.strategy_id in OWN_PROBABILITY:
                continue    # judged on the model's view it would be sold against its own; held to settlement
            if pos.strategy_id in SQUAWK_IDS:
                continue    # SquawkBot has its own exits (stop, floor, take-profit)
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
        await self.squawk.on_settle(ctx, outcome)            # partial exits, floor sells, triggers graded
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
        self.recorder.engine_health(self._lag_window_max_ms, at)
        self._lag_window_max_ms = 0.0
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
        # Event-loop lag: how late this 1 s task runs. A starved loop delays feeds and cancels,
        # so it is published with the heartbeat and read by '5 · Health check'.
        loop_t = asyncio.get_running_loop().time()
        if self._hb_loop_t is not None:
            lag = max(0.0, (loop_t - self._hb_loop_t - 1.0) * 1000)
            self.loop_lag_ms = lag if self.loop_lag_ms is None else 0.9 * self.loop_lag_ms + 0.1 * lag
            self.loop_lag_max_ms = max(self.loop_lag_max_ms, lag)
            self._lag_window_max_ms = max(self._lag_window_max_ms, lag)
        self._hb_loop_t = loop_t
        await self.bus.heartbeat(now_ms(), {"mode": "live" if self.live_enabled else "paper",
                                            "kill": self.health.kill_switch, "markets": len(self.markets),
                                            # ended windows still without a result after 90 s; restored
                                            # positions whose window is no longer tracked (D74)
                                            "unsettled": self.unsettled,
                                            "orphan_positions": sum(1 for p in self.positions.values()
                                                                    if p.slug not in self.markets),
                                            "recorder_rows": self.recorder.rows_written,
                                            "recorder_errors": self.recorder.write_errors,
                                            "loop_lag_ms": round(self.loop_lag_ms or 0.0, 1),
                                            "loop_lag_max_ms": round(self.loop_lag_max_ms, 1),
                                            "stalls": self.stallwatch.stalls,
                                            "spoof_state": self.spoof.size(),
                                            "ensemble": self.ensemble_status, "ensemble_ms": self.ensemble_ms,
                                            "research_model": self.m1_status, "research_reads": dict(self.research_counts),
                                            **self._gate_counts(),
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
        live = self.raw[mk.asset].latest() if mk.asset in self.raw else None
        live_now = (str(round(live[1], mk.price_decimals if mk.price_decimals is not None else 2))
                    if live is not None and live[1] > 0 else None)
        live_age = (at - (live[0] + 1) * 1000) if live is not None else None
        return {
            "slug": mk.slug, "asset": mk.asset, "horizon": mk.horizon, "index": mk.index_symbol,
            "window_start_ms": mk.window_start_ms, "window_end_ms": mk.window_end_ms,
            "seconds_left": max(0.0, (mk.window_end_ms - at) / 1000),
            "price_to_beat": str(mk.price_to_beat) if mk.price_to_beat is not None else
            (str(fv.open_value) if fv and fv.open_value is not None else None),
            "ptb_source": fv.open_source if fv else None,
            # the venue's 1 s value: the rolling 60 s average that settles the market (lags in a move)
            "index_value": str(last.value) if last else None,
            "index_age_ms": (at - (last.second + 1) * 1000) if last else None,
            # the live index price, estimated from the constituent exchanges (model/rawindex.py)
            "live_value": live_now,
            "live_age_ms": live_age,
            # how likely the call is to be behind before the close, and which way it is heading (D41)
            "flip": flip_watch(list(ctx.p_hist), sig.side if sig and sig.side else None,
                               max(0.0, (mk.window_end_ms - at) / 1000))
            if ctx.p_hist and at < mk.window_end_ms else None,
            "state": sig.state.value if sig else State.WATCHING.value,
            "label": LABELS[sig.state] if sig else "WATCHING",
            # the model's call while a risk filter blocks trading (same as state otherwise)
            "call_state": sig.call.value if sig else State.WATCHING.value,
            "call_label": LABELS[sig.call] if sig else "WATCHING",
            "blocked": sig.reason if sig and sig.blocked else None,
            "side": sig.side if sig else None, "confidence": sig.confidence if sig else None,
            "p_up": sig.p_up if sig else None, "edge": sig.edge if sig else None,
            "reason": sig.reason if sig else "", "z": fv.z if fv else None,
            "bid": str(ctx.book.best_bid) if ctx.book and ctx.book.best_bid is not None else None,
            "ask": str(ctx.book.best_ask) if ctx.book and ctx.book.best_ask is not None else None,
            "size": size_hint, "traded": mk.horizon in self.runtime.windows,
            "rule": ctx.spec.status.value, "settled": ctx.graded,
            # when the bot first committed, and its early read (call ledger)
            "first_call": _brief_read(ctx.ledger.reads.get("locked") or ctx.ledger.reads.get("called")
                                      or ctx.ledger.reads.get("lean"),
                                      "locked" if "locked" in ctx.ledger.reads else
                                      "called" if "called" in ctx.ledger.reads else "lean"),
            "early_read": _brief_read(ctx.ledger.reads.get("cp25") or ctx.ledger.reads.get("cp10"), "early"),
            # the algorithm ensemble's vote, if it is fresh (D38)
            "ensemble": ctx.ensemble if ctx.ensemble and at - ctx.ensemble["at"] <= 3 * ENSEMBLE_EVERY_S * 1000
            and mk.window_start_ms <= at < mk.window_end_ms else None,
            "ensemble_status": self.ensemble_status,
            "gauge_call": ctx.gauge_call,
        }

    async def _feed_signal(self, item: dict[str, Any]) -> None:
        """One entry of the dashboard's signal feed: pushed live and kept (newest 40) for a page load."""
        item = {**item, "at": now_ms()}
        self.recent_signals.appendleft(item)
        await self.bus.publish("signal", item)
        await self.bus.publish("signals", list(self.recent_signals), key=KEY_SIGNALS, ttl_s=6 * 3600)

    def _slot_rows(self, at: int) -> list[dict[str, Any]]:
        """One row per coin and window length (D37). It shows the window that is open now; between
        windows the next one ("opens in …"), or the one that just ended while its successor is not
        known yet. `previous` is how the last finished window of the slot ended."""
        slots: dict[tuple[str, str], list[MarketCtx]] = defaultdict(list)
        for c in list(self.markets.values()):
            slots[(c.market.asset, c.market.horizon)].append(c)
        rows = []
        for group in slots.values():
            group.sort(key=lambda c: c.market.window_start_ms)
            cur = next((c for c in group if c.market.window_start_ms <= at < c.market.window_end_ms), None)
            if cur is None:
                cur = next((c for c in group if c.market.window_start_ms > at), None)
            if cur is None:
                cur = next((c for c in reversed(group)
                            if c.market.window_end_ms <= at < c.market.window_end_ms + 60_000), None)
            if cur is None:
                continue
            row = self._market_row(cur, at)
            prev = next((c for c in reversed(group)
                         if c is not cur and c.market.window_end_ms <= min(at, cur.market.window_start_ms)), None)
            row["previous"] = None if prev is None else {
                "slug": prev.slug, "window_end_ms": prev.market.window_end_ms,
                "side": prev.call.side if prev.graded else (prev.call.locked_side or prev.call.called_side),
                "call": prev.call.call_state.value, "result": prev.result if prev.graded else None,
                "outcome": prev.market.outcome() if prev.graded else None, "reversed": prev.call.reversed_call}
            rows.append(row)
        return rows

    def _series_points(self, at: int) -> dict[str, list[Any]]:
        """One chart point per open market: [ms, model P(Up), market mid, algos' P(Up)]. The algos' value is
        there only while their vote is fresh and usable (board tile graphs, D47)."""
        pts: dict[str, list[Any]] = {}
        for c in list(self.markets.values()):
            if c.graded or c.fv is None or c.fv.p_up is None:
                continue
            bid = c.book.best_bid if c.book else None
            ask = c.book.best_ask if c.book else None
            mid = float((bid + ask) / 2) if bid is not None and ask is not None else None
            ens = c.ensemble if c.ensemble and at - c.ensemble["at"] <= 3 * ENSEMBLE_EVERY_S * 1000 else None
            algo = round(float(ens["p_up"]), 5) if ens and ens.get("usable") and ens.get("p_up") is not None else None
            pts[c.slug] = [at, round(c.fv.p_up, 5), mid, algo]
        return pts

    async def _publish(self) -> None:
        at = now_ms()
        rows = self._slot_rows(at)
        rows.sort(key=lambda r: (r["asset"] != "btc", r["asset"], r["window_end_ms"] - r["window_start_ms"]))
        th = self.runtime.thresholds
        gauge = {"lean": th.lean, "called": th.called, "locked_confidence": th.locked_confidence,
                 "locked_sigma": th.locked_sigma}
        await self.bus.publish("grid", {"ts": at, "markets": rows, "thresholds": gauge}, key=KEY_GRID)
        # Snapshot: discovery can add markets while this loop awaits the bus.
        for c in list(self.markets.values()):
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
            await self.bus.append_series(self._series_points(at))

    def _bot_snapshot(self, at: int) -> dict[str, Any]:
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        books = {}
        for sid, b in list(self.paper_books.items()):
            _, _, br = self._account("paper", sid)
            books[sid] = {"equity": str(b.equity), "realized": str(b.realized),
                          "today": str(sum((t.pnl for t in b.closed if t.closed_at >= day_start), Decimal(0))),
                          "breakers": br.reasons, "size_multiplier": str(br.size_multiplier),
                          "stage": self.strategy_stage.get(sid, "research"),
                          "bot": next((c.bot for c in CANDIDATES if c.id == sid), CRACKERBOT)}
        exposure: dict[str, dict[str, str]] = {"paper": {}, "live": {}}
        for p in list(self.positions.values()):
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
                           "opened_ms": p.opened_ms} for p in list(self.positions.values()) if p.qty > 0],
            "resting": [{"id": o.id, "strategy": o.strategy_id, "mode": o.mode, "slug": o.slug, "side": o.side,
                         "limit": str(o.limit), "ask_at_call": str(o.quote_at_call), "contracts": str(o.contracts),
                         "placed_ms": o.placed_ms, "expires_ms": o.expires_ms} for o in list(self.resting.values())],
            "exposure": exposure, "settings_version": self.settings_version,
            "squawk": self.squawk.snapshot(),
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

