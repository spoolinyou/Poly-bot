"""Patient entries in the Engine: rules, live order shape, and the place → fill / cancel paths."""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from ticklock import hard_rules
from ticklock.config_schema import EntryCfg, RuntimeSettings
from ticklock.engine import runner as R
from ticklock.execution.brokers import Entry, LiveBroker
from ticklock.execution.patient import RestingOrder, cancel_reason, fast_move, limit_for, paper_fills
from ticklock.signals.engine import Conditions, MarketCall, Signal, State
from ticklock.venue.models import Book, Level

D = Decimal
NOW = 1_800_000_000_000


def order(**kw: Any) -> RestingOrder:
    base = dict(id="o1", strategy_id="called_edge", stage="research", mode="paper", slug="m", side="UP",
                limit=D("0.77"), contracts=D("6"), placed_ms=NOW, expires_ms=NOW + 180_000, trace_id="t",
                why="edge", state_at_call="CALLED", conf_at_call=0.8, edge_at_call=0.05, quote_at_call=D("0.80"))
    base.update(kw)
    return RestingOrder(**base)  # type: ignore[arg-type]


# ── rules ────────────────────────────────────────────────────────────────────
def test_limit_is_below_the_ask_capped_and_never_above_the_gate() -> None:
    cfg = EntryCfg(mode="patient", discount=D("0.03"))
    assert limit_for(D("0.80"), D("0.90"), cfg) == D("0.77")
    assert limit_for(D("0.80"), D("0.74"), cfg) == D("0.74")                  # gate binds
    assert limit_for(D("0.80"), D("0.90"), EntryCfg(mode="patient", discount=D("0"), price_cap=D("0.70"))) == D("0.70")
    assert limit_for(D("0.02"), D("0.90"), cfg) is None                       # below 1¢: no order
    assert limit_for(None, D("0.90"), cfg) is None


@pytest.mark.parametrize("state,side,risk,halted,fast,at,expect", [
    ("CALLED", "UP", False, False, False, NOW + 1000, None),
    ("LOCKED", "UP", False, False, False, NOW + 1000, None),
    ("LEAN", "UP", False, False, False, NOW + 1000, "call weakened"),
    ("CALLED", "DOWN", False, False, False, NOW + 1000, "call flipped"),
    ("CALLED", "UP", True, False, False, NOW + 1000, "risk condition"),
    ("CALLED", "UP", False, True, False, NOW + 1000, "halted"),
    ("CALLED", "UP", False, False, True, NOW + 1000, "fast move"),
    ("CALLED", "UP", False, False, False, NOW + 180_000, "waited too long"),
])
def test_cancel_reasons(state: str, side: str, risk: bool, halted: bool, fast: bool, at: int, expect: str | None) -> None:
    cfg = EntryCfg(mode="patient")
    got = cancel_reason(order(), now_ms=at, window_end_ms=NOW + 900_000, state=state, side=side, risk=risk,
                        halted=halted, fast=fast, cfg=cfg)
    assert got == expect


def test_cancels_near_the_close_even_with_a_tiny_setting() -> None:
    cfg = EntryCfg(mode="patient", min_seconds_left=hard_rules.RESTING_MIN_SECONDS_LEFT)
    got = cancel_reason(order(expires_ms=NOW + 10**7), now_ms=NOW, window_end_ms=NOW + 9_000, state="CALLED",
                        side="UP", risk=False, halted=False, fast=False, cfg=cfg)
    assert got == "window closing"


def test_paper_fill_needs_the_ask_through_the_limit() -> None:
    o = order()
    assert not paper_fills(o, D("0.77"), 1)        # touching isn't enough: others may be ahead in the queue
    assert paper_fills(o, D("0.76"), 1)
    assert not paper_fills(o, D("0.76"), 2)
    assert not paper_fills(o, D("0.77"), 0)        # 0 is raised to the hard-rule minimum
    assert not paper_fills(o, None, 1)


def test_fast_move_rule() -> None:
    calm = {s: 100.0 + 0.1 * (s % 2) for s in range(100, 106)}
    assert not fast_move(calm, 105, sigma_per_s=1.0)
    jump = {**calm, 105: 110.0}
    assert fast_move(jump, 105, sigma_per_s=1.0)   # 10 > 2σ√5 ≈ 4.5
    assert not fast_move(jump, 105, sigma_per_s=None)


def test_entry_settings_respect_hard_bounds() -> None:
    with pytest.raises(ValidationError):
        EntryCfg(max_wait_s=hard_rules.RESTING_MAX_WAIT_S + 1)
    with pytest.raises(ValidationError):
        EntryCfg(min_seconds_left=hard_rules.RESTING_MIN_SECONDS_LEFT - 1)
    with pytest.raises(ValidationError):
        EntryCfg(paper_through_ticks=0)
    with pytest.raises(ValidationError):
        EntryCfg(discount=D("0.025"))              # whole cents only
    assert RuntimeSettings().entry.mode == "take"  # ships switched to the original behaviour


# ── live broker: order shape ─────────────────────────────────────────────────
class FakeClient:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.canceled: list[str] = []
        self.state = {"state": "ORDER_STATE_NEW", "cumQuantity": 0}

    async def create_order(self, req: Any, min_qty: Decimal) -> dict[str, Any]:
        self.sent.append(req)
        return {"id": "v1"}

    async def get_order(self, oid: str) -> dict[str, Any]:
        return {"order": self.state}

    async def cancel_order(self, oid: str, slug: str) -> dict[str, Any]:
        self.canceled.append(oid)
        return {}


async def test_live_resting_orders_are_good_till_date_and_post_only() -> None:
    fc = FakeClient()
    lb = LiveBroker(fc)  # type: ignore[arg-type]
    ok = Entry("m", "UP", D("6"), D("0.77"), tif="TIME_IN_FORCE_GOOD_TILL_DATE", post_only=True, good_till_ms=NOW + 60_000)
    rep = await lb.place_resting(ok, D("1"))
    assert rep.status == "OPEN" and rep.venue_order_id == "v1"
    body = fc.sent[0].body()
    assert body["tif"] == "TIME_IN_FORCE_GOOD_TILL_DATE" and body["participateDontInitiate"] is True
    assert "goodTillTime" in body and body["price"]["value"] == "0.77"
    for bad in (Entry("m", "UP", D("6"), D("0.77")),                                      # IOC
                Entry("m", "UP", D("6"), D("0.77"), tif="TIME_IN_FORCE_GOOD_TILL_DATE", good_till_ms=NOW),  # not post-only
                Entry("m", "UP", D("6"), D("0.77"), tif="TIME_IN_FORCE_GOOD_TILL_CANCEL", post_only=True)):  # never expires
        assert (await lb.place_resting(bad, D("1"))).status == "REJECTED"
    assert len(fc.sent) == 1


# ── engine: place → fill, place → cancel ─────────────────────────────────────
class FakeSession:
    def __init__(self, store: dict[str, list[Any]]) -> None:
        self.store = store

    def add(self, obj: Any) -> None:
        self.store.setdefault(type(obj).__name__, []).append(obj)

    async def get(self, cls: Any, key: Any) -> Any:
        return next((o for o in self.store.get(cls.__name__, []) if getattr(o, "id", None) == key), None)

    async def flush(self) -> None:
        return None


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, list[Any]], list[str]]:
    store: dict[str, list[Any]] = {}
    emitted: list[str] = []

    @asynccontextmanager
    async def scope() -> Any:
        yield FakeSession(store)

    async def emit(kind: str, level: str, title: str, **kw: Any) -> None:
        emitted.append(title)

    monkeypatch.setattr(R, "session_scope", scope)
    monkeypatch.setattr(R.events, "emit", emit)
    monkeypatch.setattr(R, "now_ms", lambda: NOW)
    e = object.__new__(R.Engine)
    e.runtime = RuntimeSettings(entry=EntryCfg(mode="patient", discount=D("0.03")))
    e.resting, e.positions, e.markets = {}, {}, {}
    e.health = R.SystemHealth()
    e.history = R.IndexHistory()
    e.vols = R.defaultdict(R.IndexVol.default)
    e.live = LiveBroker(FakeClient())  # type: ignore[arg-type]
    e.client = type("C", (), {"enable_trading": lambda self, v: None})()
    e.rate = R.OrderRateLimiter()
    return e, store, emitted


def _ctx(ask: str, state: State = State.CALLED, side: str = "UP") -> Any:
    from ticklock.venue.models import UpDownMarket
    mk = UpDownMarket(slug="m", market_id="1", question="", rules_text="", asset="btc", asset_class="ASSET_CLASS_CRYPTO",
                      index_symbol="", horizon="15m", window_start_ms=NOW - 60_000, window_end_ms=NOW + 800_000,
                      price_to_beat=D("100"), settlement_price=None, price_decimals=2, status="", ep3_status="",
                      active=True, closed=False, fee_coefficient=D("0.0695"), tick_size=D("0.01"), min_qty=D("1"),
                      best_bid=None, best_ask=None, listed_ms=None, expires_ms=None)
    ctx = R.MarketCtx(mk, R.parse_rules(mk), MarketCall("m"))
    ctx.book = Book("m", [Level(D(ask) - D("0.02"), D("500"))], [Level(D(ask), D("500"))], "MARKET_STATE_OPEN", None, NOW)
    ctx.signal = Signal("m", state, side, 0.8, 0.8, 0.05, D(ask), "", {})
    return ctx


async def _place(e: Any, ctx: Any) -> tuple[str, str]:
    from ticklock.strategies import by_id
    spec = by_id("called_edge")
    assert spec
    e.markets["m"] = ctx
    key = (spec.id, "m")
    e.positions[key] = R.OpenPosition("o1", spec.id, "research", "paper", "m", "btc", "15m", "UP", D(0), D(0), D(0),
                                      D(0), "CALLED", 0.8, 0.05, NOW + 800_000, NOW, "t", "h", 1)
    dec = type("Dec", (), {"limit": D("0.82"), "max_price": D("0.82"), "contracts": D("6"), "explanation": "x"})()
    await e._place_resting(ctx, spec, "research", "paper", "edge", dec, ctx.signal, key, "o1", "t", D("0.80"), D("0.77"))
    return key


async def test_paper_place_then_fill_on_a_dip(engine: Any) -> None:
    e, store, emitted = engine
    ctx = _ctx("0.80")
    key = await _place(e, ctx)
    assert key in e.resting and store["Order"][0].status == "OPEN"
    assert store["Order"][0].limit_price == D("0.77")
    await e._manage_resting(ctx, Conditions(), NOW + 1000)          # ask still 0.80: keep waiting
    assert key in e.resting
    ctx.book = _ctx("0.76").book
    await e._manage_resting(ctx, Conditions(), NOW + 2000)
    assert key not in e.resting
    pos = e.positions[key]
    assert pos.qty == D("6") and pos.avg_price == D("0.77") and pos.fees == 0     # maker: no fee
    assert store["Order"][0].status == "FILLED" and store["Fill"][0].liquidity == "maker"
    assert store["BotTrade"][0].slippage < 0                         # paid less than the ask at the call
    assert any("saved" in t for t in emitted)


async def test_paper_cancel_when_the_call_weakens_frees_the_slot(engine: Any) -> None:
    e, store, _ = engine
    ctx = _ctx("0.80")
    key = await _place(e, ctx)
    ctx.signal = Signal("m", State.LEAN, "UP", 0.6, 0.6, 0.0, D("0.80"), "", {})
    ctx.book = _ctx("0.70").book                                     # a dip, but the call is gone
    await e._manage_resting(ctx, Conditions(), NOW + 1000)
    assert key not in e.resting and key not in e.positions
    assert store["Order"][0].status == "CANCELED" and "call weakened" in store["Order"][0].reason
    assert "BotTrade" not in store


async def test_kill_switch_state_cancels_resting(engine: Any) -> None:
    e, store, _ = engine
    ctx = _ctx("0.80")
    key = await _place(e, ctx)
    e.health.kill_switch = True
    await e._manage_resting(ctx, Conditions(), NOW + 1000)
    assert key not in e.resting and store["Order"][0].status == "CANCELED"
