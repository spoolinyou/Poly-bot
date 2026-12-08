"""SquawkBot in the Engine (paper): the same decisions as the simulator on the same book stream, the trade
and order rows it writes, settlement with the counterfactual, the kill switch and a restart."""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal as D
from typing import Any

import pytest

from ticklock.config_schema import RuntimeSettings
from ticklock.db import models as m
from ticklock.engine import runner as R
from ticklock.engine import squawk_desk as SD
from ticklock.research import squawk_sim as sim
from ticklock.risk.engine import halt_reasons, market_risk_reasons
from ticklock.settings import Settings
from ticklock.signals.engine import Conditions, MarketCall
from ticklock.strategies import CANDIDATES
from ticklock.venue.models import Book, Level, UpDownMarket

T = 1_800_000_000          # window open (s); 15-minute window


def deep(bid: str, ask: str, slug: str = "m") -> Book:
    return Book(slug, [Level(D(bid), D("100")), Level(D("0.40"), D("100"))],
                [Level(D(ask), D("100")), Level(D("0.97"), D("100"))], "MARKET_STATE_OPEN", None, 0)


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def scalars(self) -> FakeResult:
        return self

    def all(self) -> list[Any]:
        return self.rows


class FakeSession:
    def __init__(self, store: dict[str, list[Any]]) -> None:
        self.store = store

    def add(self, obj: Any) -> None:
        self.store.setdefault(type(obj).__name__, []).append(obj)

    async def get(self, cls: Any, key: Any) -> Any:
        return next((o for o in self.store.get(cls.__name__, []) if getattr(o, "id", None) == key), None)

    async def flush(self) -> None:
        return None

    async def execute(self, _q: Any) -> FakeResult:          # only the desk's "ungraded triggers" query
        return FakeResult([t for t in self.store.get("SquawkTrigger", []) if t.outcome is None])


@pytest.fixture
def eng(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, list[Any]], list[int]]:
    store: dict[str, list[Any]] = {}
    clock = [T * 1000]

    @asynccontextmanager
    async def scope() -> Any:
        yield FakeSession(store)

    async def emit(*a: Any, **k: Any) -> None:
        return None

    async def no_sleep(_s: float) -> None:
        return None
    for mod in (R, SD):
        monkeypatch.setattr(mod, "session_scope", scope)
        monkeypatch.setattr(mod, "now_ms", lambda: clock[0])
    monkeypatch.setattr(R.events, "emit", emit)
    monkeypatch.setattr(SD.asyncio, "sleep", no_sleep)
    e = R.Engine(Settings(VENUE_MODE="fixtures"))
    e.paper_books = {c.id: R.PaperBook(D("1000"), peak=D("1000")) for c in CANDIDATES}

    def conditions(ctx: Any, at: int) -> Conditions:     # what the simulator computes (no index feed here)
        c = Conditions()
        c.halt_reasons = halt_reasons(feeds=[], health=e.health, at_ms=at, rule_ok=True, book=ctx.book)
        c.risk_reasons = market_risk_reasons(th=e.runtime.thresholds, book=ctx.book,
                                             stable_depth=lambda: e.spoof.stable_depth(ctx.book, at), spike=None,
                                             crossings_5m=0, trades_10s=0, macro=[])
        return c
    e._conditions = conditions
    return e, store, clock


def market(slug: str = "m") -> UpDownMarket:
    return UpDownMarket(slug=slug, market_id="1", question="", rules_text="", asset="btc", asset_class="ASSET_CLASS_CRYPTO",
                        index_symbol="", horizon="15m", window_start_ms=T * 1000, window_end_ms=(T + 900) * 1000,
                        price_to_beat=D("100"), settlement_price=None, price_decimals=2, status="MARKET_STATUS_OPEN",
                        ep3_status="", active=True, closed=False, fee_coefficient=D("0.11"), tick_size=D("0.01"),
                        min_qty=D("0.01"), best_bid=None, best_ask=None, listed_ms=None, expires_ms=None)


async def drive(e: Any, clock: list[int], books: list[tuple[float, Book]], until_s: float) -> Any:
    """Feed books at their times and tick the desk every 250 ms, like the Engine's loop."""
    mk = market()
    ctx = R.MarketCtx(mk, R.parse_rules(mk), MarketCall("m"))
    e.markets["m"] = ctx
    bi = 0
    t = books[0][0] * 1000
    t -= t % 250
    while t < until_s * 1000:
        while bi < len(books) and books[bi][0] * 1000 <= t:
            ms, b = int(books[bi][0] * 1000), books[bi][1]
            await e._on_book(Book(b.slug, b.bids, b.asks, b.state, None, ms))
            bi += 1
        clock[0] = int(t)
        if (T + 900) * 1000 - t <= 301_000 and ctx.book is not None:
            await e.squawk.on_tick(ctx, e._conditions(ctx, int(t)), None, int(t))
        t += 250
    return ctx


STOP_PATH = [(T + 500, deep("0.83", "0.85")), (T + 700, deep("0.60", "0.62")), (T + 800, deep("0.67", "0.69"))]
DIP_PATH = [(T + 500, deep("0.79", "0.81")), (T + 700, deep("0.68", "0.70")), (T + 760, deep("0.58", "0.60"))]


@pytest.mark.parametrize(("strategy", "path"), [("squawk_cross", STOP_PATH), ("squawk_dip", DIP_PATH)])
async def test_engine_and_simulator_make_the_same_decisions(eng: Any, strategy: str, path: Any) -> None:
    e, _, clock = eng
    await drive(e, clock, path, T + 899)
    got = e.squawk.ids[(strategy, "m")].decisions
    tp = sim.Tape("m", "btc", "15m", T, T + 900, 100.0, "UP", D("0.11"))
    tp.books = [(int(s * 1000), b) for s, b in path]
    rs = RuntimeSettings()
    obs = sim.observations(tp, rs.thresholds, [], sim.reach(rs.squawk.m15, "15m"))
    want: list[Any] = []
    sim.simulate(tp, obs, strategy, rs.squawk.m15, rs, latency_ms=0, log=want)
    assert got and got == want


async def test_paper_stop_writes_orders_and_a_trade_then_settles_with_the_counterfactual(eng: Any) -> None:
    e, store, clock = eng
    ctx = await drive(e, clock, STOP_PATH, T + 899)
    trades = [t for t in store["BotTrade"] if t.strategy_id == "squawk_cross"]
    (t,) = trades
    assert t.mode == "paper" and t.side == "UP" and t.avg_cost == D("0.85") and t.qty == D("5.78")
    assert t.closed_at is not None and t.exit_reason == "STOP_FLOOR_FILLED"     # sold at the floor before the close
    assert t.pnl == (D("5.78") * D("0.65") - (D("0.85") * D("5.78") + D("0.08"))).quantize(D("0.0001"))
    assert t.exit_price == D("0.65") and t.details["phase"] == "CLOSED"
    orders = [o for o in store["Order"] if o.strategy_id == "squawk_cross"]
    assert [(o.intent, o.tif, o.status) for o in orders] == [
        ("ORDER_INTENT_BUY_LONG", "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL", "FILLED"),
        ("ORDER_INTENT_SELL_LONG", "TIME_IN_FORCE_GOOD_TILL_DATE", "FILLED")]
    assert orders[1].limit_price == D("0.65")                              # never below the floor
    assert e.paper_books["squawk_cross"].realized == t.pnl
    assert ("squawk_cross", "m") not in e.positions
    await e._close_positions(ctx, "UP")
    assert t.held_pnl == (D("5.78") - (D("0.85") * D("5.78") + D("0.08"))).quantize(D("0.0001"))


async def test_a_position_that_rides_settles_at_resolution(eng: Any) -> None:
    e, store, clock = eng
    ctx = await drive(e, clock, [(T + 500, deep("0.83", "0.85"))], T + 899)
    assert ("squawk_cross", "m") in e.positions
    await e._close_positions(ctx, "DOWN")
    (t,) = [t for t in store["BotTrade"] if t.strategy_id == "squawk_cross"]
    assert t.exit_reason == "RESOLVED_LOSS" and t.outcome == "LOSS"
    assert t.pnl == -(D("0.85") * D("5.78") + D("0.08")) and t.held_pnl == t.pnl
    assert ("squawk_cross", "m") not in e.positions


async def test_kill_switch_cancels_the_floor_sell_and_the_position_rides(eng: Any) -> None:
    e, store, clock = eng
    ctx = await drive(e, clock, STOP_PATH[:2], T + 720)                   # stopped, floor sell resting
    sm = e.squawk.markets[("squawk_cross", "m")]
    assert sm.position is not None and sm.position.exit.phase == "RESTING_FLOOR"
    await e.squawk.halt_all("kill switch")
    assert sm.position.exit.phase == "RIDING"
    floor = [o for o in store["Order"] if o.tif == "TIME_IN_FORCE_GOOD_TILL_DATE"][-1]
    assert floor.status == "CANCELED"
    await drive(e, clock, [(T + 800, deep("0.67", "0.69"))], T + 899)     # a recovery doesn't re-place it
    assert sm.position is not None and sm.position.exit.phase == "RIDING"
    await e._close_positions(ctx, "UP")
    (t,) = [t for t in store["BotTrade"] if t.strategy_id == "squawk_cross"]
    assert t.exit_reason == "STOP_FLOOR_UNFILLED"


async def test_blocked_trigger_is_recorded_and_graded(eng: Any) -> None:
    e, store, clock = eng
    wide = Book("m", [Level(D("0.70"), D("100"))], [Level(D("0.85"), D("100"))], "MARKET_STATE_OPEN", None, 0)
    ctx = await drive(e, clock, [(T + 500, wide)], T + 620)
    (r,) = [x for x in store["SquawkTrigger"] if x.strategy_id == "squawk_cross"]
    assert r.kind == "blocked" and "wide spread" in r.reason and r.outcome is None
    await e._close_positions(ctx, "UP")
    assert r.outcome == "UP" and r.win is True and r.ev_contract == (D(1) - D("0.85") - D("0.11") * D("0.85") * D("0.15")
                                                                    ).quantize(D("0.0001"))


async def test_restart_re_places_the_paper_floor_sell(eng: Any) -> None:
    e, store, _ = eng
    from datetime import UTC, datetime
    stop = RuntimeSettings().squawk.m15.cross_stop.model_dump(mode="json")
    row = m.BotTrade(id="t1", mode="paper", slug="m", asset="btc", horizon="15m", side="UP", qty=D("5.78"),
                     avg_cost=D("0.85"), fees=D("0.08"), slippage=D(0), state_at_entry="SQUAWK", confidence_at_entry=0,
                     edge_at_entry=0, opened_at=datetime.now(UTC), strategy_id="squawk_cross", strategy_version=1,
                     config_hash="x", trace_id="tr", hour_utc=1,
                     details={"stop": stop, "phase": "RESTING_FLOOR", "held": "5.78", "stop_fired": True,
                              "seconds_left": 298.0, "price_seen": "0.85", "sold": []})
    assert await e.squawk.restore([row]) == 1
    sm = e.squawk.markets[("squawk_cross", "m")]
    assert sm.position is not None and sm.position.exit.phase == "RESTING_FLOOR" and sm.position.exit.rest_qty == D("5.78")
    (o,) = store["Order"]
    assert o.status == "OPEN" and o.limit_price == D("0.65") and "re-placed after a restart" in o.reason
    assert not sm.may_enter_more()                                         # one entry per market still holds


async def test_restored_position_whose_window_ended_before_the_restart_settles_through_the_desk(eng: Any) -> None:
    """D74: a SquawkBot position restored after a restart, for a window the Engine no longer tracks, is closed
    from the venue's result by the desk (its row, exit reason and paper book), not left open."""
    import dataclasses
    from datetime import UTC, datetime
    e, store, clock = eng
    stop = RuntimeSettings().squawk.m15.cross_stop.model_dump(mode="json")
    row = m.BotTrade(id="t1", mode="paper", slug="m", asset="btc", horizon="15m", side="UP", qty=D("5.78"),
                     avg_cost=D("0.85"), fees=D("0.08"), slippage=D(0), state_at_entry="SQUAWK", confidence_at_entry=0,
                     edge_at_entry=0, opened_at=datetime.fromtimestamp(T + 500, UTC), strategy_id="squawk_cross",
                     strategy_version=1, config_hash="x", trace_id="tr", hour_utc=1,
                     details={"stop": stop, "phase": "HOLDING", "held": "5.78", "stop_fired": False,
                              "seconds_left": 298.0, "price_seen": "0.85", "sold": []})
    store["BotTrade"] = [row]
    key = ("squawk_cross", "m")
    e.positions[key] = R.OpenPosition("t1", "squawk_cross", "research", "paper", "m", "btc", "15m", "UP", D("5.78"),
                                      D("5.78") * D("0.85") + D("0.08"), D("0.85"), D("0.08"), "SQUAWK", 0.0, 0.0, 0,
                                      (T + 500) * 1000, "tr", "x", 1)
    assert await e.squawk.restore([row]) == 1
    resolved = dataclasses.replace(market(), status="MARKET_STATUS_RESOLVED", active=False, closed=True,
                                   settlement_price=D("101"), resolved_outcome="UP")

    class Venue:
        async def get_market(self, slug: str) -> UpDownMarket:
            return resolved
    e.client = Venue()
    clock[0] = (T + 900) * 1000 + 120_000
    assert "m" not in e.markets                                            # the window ended before the restart
    await e._settle_orphans([e.positions[key]], 8, clock[0])
    assert row.closed_at is not None and row.outcome == "WIN" and row.exit_reason == "RESOLVED_WIN"
    assert row.pnl == (D("5.78") - (D("0.85") * D("5.78") + D("0.08"))).quantize(D("0.0001"))
    assert key not in e.positions and key not in e.squawk.markets
    assert e.paper_books["squawk_cross"].realized == row.pnl
