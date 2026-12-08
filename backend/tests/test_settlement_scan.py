"""Settlement can't be held up by a window the venue resolved oddly (DECISIONS D74).

Live, 2026-12-06/07: the venue resolved 151 Up/Down windows with a settlement price but no price to
beat. The Engine waited for ever for the missing value; the oldest of those windows pinned the start of
its settlement scan, the scan stopped at 10 pages of an ever-longer listing (the venue's new range and
above/below markets add ~450 rows an hour), and from 07:00 UTC on 7 Dec every 5 m / 15 m window fell past
page 10 and was voided after 2 hours — no graded calls, and paper positions closed at $0 or left open.
"""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal
from typing import Any

import pytest

from ticklock.engine import runner
from ticklock.engine.runner import Engine, MarketCall, MarketCtx, OpenPosition
from ticklock.settings import Settings
from ticklock.timeutil import now_ms, parse_iso_ms
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import UpDownMarket, parse_market, resolved_outcome
from ticklock.venue.rules import parse_rules

REC = json.loads((DEFAULT_DIR / "market_resolved_no_price_to_beat.json").read_text())


def _no_ptb() -> UpDownMarket:
    mk = parse_market(REC["no_price_to_beat"]["market"])
    assert mk is not None
    return mk


def _resolved_up() -> UpDownMarket:
    mk = parse_market(REC["resolved_up"]["market"])
    assert mk is not None
    return mk


# ------------------------------------------------------------------ the venue's own result


def test_a_window_resolved_without_a_price_to_beat_has_the_side_the_venue_paid() -> None:
    mk = _no_ptb()
    assert mk.price_to_beat is None and mk.settlement_price == Decimal("46388.84")
    assert mk.stamped_outcome() is None                 # what the Engine waited for, for ever
    assert mk.resolved_outcome == "DOWN" and mk.outcome() == "DOWN"   # outcomePrices ["0","1"]: No paid


def test_yes_is_up_and_agrees_with_settlement_vs_price_to_beat() -> None:
    mk = _resolved_up()
    assert mk.settlement_price is not None and mk.price_to_beat is not None
    assert mk.settlement_price >= mk.price_to_beat
    assert mk.resolved_outcome == "UP" == mk.stamped_outcome() == mk.outcome()


@pytest.mark.parametrize("change", [
    {"status": "MARKET_STATUS_CLOSED"},                       # not resolved yet
    {"outcomePrices": '["0.5","0.5"]'},                       # a split: never a guess
    {"outcomePrices": '["1","1"]'},
    {"outcomePrices": "not json"},
    {"outcomes": '["Up","Down"]'},                            # labels it doesn't know
    {"outcomePrices": None},
])
def test_anything_but_a_clean_resolution_gives_no_result(change: dict[str, Any]) -> None:
    raw = {**REC["no_price_to_beat"]["market"], **change}
    assert resolved_outcome(raw) is None
    mk = parse_market(raw)
    assert mk is not None and mk.outcome() is None


def test_the_side_that_paid_wins_a_disagreement() -> None:
    mk = dataclasses.replace(_resolved_up(), resolved_outcome="DOWN")
    assert mk.stamped_outcome() == "UP" and mk.outcome() == "DOWN"


# ------------------------------------------------------------------ the Engine's settlement pass


class FakeVenue:
    """Closed listing and single-market look-ups, recording what was asked."""

    def __init__(self, listing: list[UpDownMarket], by_slug: dict[str, UpDownMarket | None]) -> None:
        self.listing, self.by_slug = listing, by_slug
        self.scans: list[dict[str, Any]] = []
        self.lookups: list[str] = []
        self.last_list_truncated = False

    async def list_updown_markets(self, **kw: Any) -> list[UpDownMarket]:
        self.scans.append(kw)
        return list(self.listing)

    async def get_market(self, slug: str) -> UpDownMarket | None:
        self.lookups.append(slug)
        return self.by_slug.get(slug)

    async def close(self) -> None:
        return None


def _window(slug: str, end_ms: int, **kw: Any) -> UpDownMarket:
    """An ended 5 m window as the Engine tracked it while open (price to beat known, no settlement)."""
    return dataclasses.replace(_no_ptb(), slug=slug, window_start_ms=end_ms - 300_000, window_end_ms=end_ms,
                               status="MARKET_STATUS_OPEN", settlement_price=None, resolved_outcome=None,
                               price_to_beat=Decimal("46406.25"), **kw)


def _settled(mk: UpDownMarket, side: str | None, ptb: bool = True) -> UpDownMarket:
    return dataclasses.replace(mk, status="MARKET_STATUS_RESOLVED", settlement_price=Decimal("46388.84"),
                               price_to_beat=mk.price_to_beat if ptb else None, resolved_outcome=side)


@pytest.fixture
async def eng(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    e = Engine(Settings(VENUE_MODE="fixtures"))
    await e.client.close()
    graded: list[tuple[str, str | None]] = []

    async def grade(ctx: MarketCtx, outcome: str | None) -> None:
        ctx.graded = True
        graded.append((ctx.slug, outcome))

    monkeypatch.setattr(e, "_grade", grade)
    e.graded_log = graded  # type: ignore[attr-defined]
    yield e


def _track(e: Engine, *mks: UpDownMarket) -> None:
    e.markets = {mk.slug: MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug)) for mk in mks}


async def test_a_window_resolved_without_a_price_to_beat_is_graded_and_cannot_pin_the_scan(eng: Engine) -> None:
    at = now_ms()
    odd = _window("odd", at - 3 * 3600_000)            # the 22:50 window, hours later
    new = _window("new", at - 20_000)
    eng.client = FakeVenue([_settled(new, "UP")], {"odd": _settled(odd, "DOWN", ptb=False)})  # type: ignore[assignment]
    _track(eng, odd, new)
    await eng._settle_closed()
    assert sorted(eng.graded_log) == [("new", "UP"), ("odd", "DOWN")]      # type: ignore[attr-defined]
    scan = eng.client.scans[0]                                              # type: ignore[attr-defined]
    # the scan looks back at most 15 min (+1 min), whatever is pending, and only at resolved markets
    lo, hi = parse_iso_ms(scan["end_date_min"]), parse_iso_ms(scan["end_date_max"])
    assert lo is not None and hi is not None
    assert at - lo <= runner.SETTLE_SCAN_LOOKBACK_MS + 61_000
    assert 0 < hi - at <= 180_000


async def test_the_old_way_waited_for_ever_on_a_window_without_a_price_to_beat(eng: Engine) -> None:
    """Regression guard: found in the scan, no price to beat, hours old — graded, not left pending."""
    at = now_ms()
    odd = _window("odd", at - 5 * 3600_000)
    eng.client = FakeVenue([_settled(odd, "UP", ptb=False)], {})  # type: ignore[assignment]
    _track(eng, odd)
    await eng._settle_closed()
    assert eng.graded_log == [("odd", "UP")]                                # type: ignore[attr-defined]
    assert eng.markets["odd"].market.price_to_beat == Decimal("46406.25")   # the one seen while open is kept


async def test_a_window_the_scan_missed_is_looked_up_on_its_own(eng: Engine) -> None:
    at = now_ms()
    w = _window("w", at - 10 * 60_000)
    eng.client = FakeVenue([], {"w": _settled(w, "DOWN")})  # type: ignore[assignment]
    _track(eng, w)
    await eng._settle_closed()
    assert eng.client.lookups == ["w"]                                      # type: ignore[attr-defined]
    assert eng.graded_log == [("w", "DOWN")]                                # type: ignore[attr-defined]


async def test_a_just_ended_window_waits_for_the_scan_before_any_look_up(eng: Engine) -> None:
    at = now_ms()
    w = _window("w", at - 30_000)
    eng.client = FakeVenue([], {"w": _settled(w, "DOWN")})  # type: ignore[assignment]
    _track(eng, w)
    await eng._settle_closed()
    assert eng.client.lookups == [] and eng.graded_log == []                # type: ignore[attr-defined]


async def test_look_ups_are_bounded_per_pass_and_each_window_at_most_once_a_minute(eng: Engine) -> None:
    at = now_ms()
    ws = [_window(f"w{i}", at - 20 * 60_000) for i in range(20)]
    eng.client = FakeVenue([], {})  # type: ignore[assignment]
    _track(eng, *ws)
    await eng._settle_closed()
    first = list(eng.client.lookups)                                        # type: ignore[attr-defined]
    assert len(first) == runner.SETTLE_LOOKUPS_PER_PASS
    await eng._settle_closed()
    second = eng.client.lookups[len(first):]                                # type: ignore[attr-defined]
    assert len(second) == runner.SETTLE_LOOKUPS_PER_PASS and not set(first) & set(second)
    assert eng.graded_log == []                                             # type: ignore[attr-defined]


async def test_seen_or_not_a_window_without_a_result_after_two_hours_is_void(eng: Engine) -> None:
    at = now_ms()
    seen = _window("seen", at - 2 * 3600_000 - 60_000)
    unseen = _window("unseen", at - 2 * 3600_000 - 60_000)
    stuck = dataclasses.replace(seen, status="MARKET_STATUS_CLOSED")       # listed, never resolved
    eng.client = FakeVenue([stuck], {"seen": stuck})  # type: ignore[assignment]
    _track(eng, seen, unseen)
    await eng._settle_closed()
    assert sorted(eng.graded_log) == [("seen", None), ("unseen", None)]     # type: ignore[attr-defined]


async def test_nothing_is_voided_when_the_venue_cannot_be_reached(eng: Engine) -> None:
    from ticklock.venue.client import VenueError

    at = now_ms()
    w = _window("w", at - 3 * 3600_000)

    class Down(FakeVenue):
        async def list_updown_markets(self, **kw: Any) -> list[UpDownMarket]:
            raise VenueError("503")

    eng.client = Down([], {})  # type: ignore[assignment]
    _track(eng, w)
    await eng._settle_closed()
    assert eng.graded_log == []                                             # type: ignore[attr-defined]


async def test_a_position_restored_after_a_restart_is_closed_from_the_venue_result(
        eng: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    at = now_ms()
    gone = _settled(_window("gone", at - 6 * 3600_000), "DOWN", ptb=False)
    closed: list[tuple[str, str, Decimal]] = []

    async def close(pos: OpenPosition, exit_reason: str, result: str, pnl: Decimal, why: str) -> None:
        closed.append((pos.strategy_id, result, pnl))

    monkeypatch.setattr(eng, "_close", close)

    def pos(sid: str, side: str) -> OpenPosition:
        return OpenPosition(f"id-{sid}", sid, "research", "paper", "gone", "btc", "5m", side, Decimal(10),
                            Decimal("7.20"), Decimal("0.70"), Decimal("0.20"), "CALLED", 0.8, 0.05, 0, 0, "t", "h", 1)

    eng.positions = {("a", "gone"): pos("a", "DOWN"), ("b", "gone"): pos("b", "UP")}
    eng.markets = {}
    eng.client = FakeVenue([], {"gone": gone})  # type: ignore[assignment]
    await eng._settle_closed()
    assert sorted(closed) == [("a", "WIN", Decimal("2.80")), ("b", "LOSS", Decimal("-7.20"))]
    assert eng.positions == {}


async def test_a_restored_position_in_a_window_still_open_is_left_alone(
        eng: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    at = now_ms()
    live = _window("live", at + 60_000)
    monkeypatch.setattr(eng, "_close", lambda *a, **k: pytest.fail("closed an open window's position"))
    eng.positions = {("a", "live"): OpenPosition("i", "a", "research", "paper", "live", "btc", "5m", "UP",
                                                 Decimal(1), Decimal("0.5"), Decimal("0.5"), Decimal(0), "CALLED",
                                                 0.8, 0.05, 0, 0, "t", "h", 1)}
    eng.markets = {}
    eng.client = FakeVenue([], {"live": live})  # type: ignore[assignment]
    await eng._settle_closed()
    assert list(eng.positions) == [("a", "live")]


async def test_a_disagreement_between_the_payout_and_the_stamps_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    e = Engine(Settings(VENUE_MODE="fixtures"))
    await e.client.close()
    warned: list[str] = []

    async def emit(category: str, severity: str, summary: str, **kw: Any) -> None:
        if severity == "WARN":
            warned.append(summary)

    class Scope:
        async def __aenter__(self) -> Any:
            class S:
                def add(self, row: Any) -> None:
                    return None

                async def merge(self, row: Any) -> None:
                    return None
            return S()

        async def __aexit__(self, *a: Any) -> None:
            return None

    async def noop(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(runner.events, "emit", emit)
    monkeypatch.setattr(runner, "session_scope", lambda: Scope())
    monkeypatch.setattr(runner, "upsert_market", noop)
    monkeypatch.setattr(e, "_close_positions", noop)
    monkeypatch.setattr(e, "_feed_signal", noop)
    mk = dataclasses.replace(_resolved_up(), resolved_outcome="DOWN")
    ctx = MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug))
    await e._grade(ctx, mk.outcome())
    assert any("Venue paid DOWN" in w for w in warned)


async def test_re_paid_paper_trades_reach_the_books_loaded_at_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from ticklock.risk.engine import ClosedTrade
    from ticklock.signals import resettle as rs

    e = Engine(Settings(VENUE_MODE="fixtures"))
    await e.client.close()
    at = datetime(2026, 12, 7, 9, 7, tzinfo=UTC)
    book = e.paper_books["called_edge"] = runner.PaperBook(Decimal(1000), peak=Decimal(1000))
    book.closed = [ClosedTrade(at, Decimal(0)), ClosedTrade(at.replace(minute=9), Decimal("1.5"))]
    book.realized = Decimal("1.5")
    seen: dict[str, Any] = {}

    async def fake(get_market: Any, since: Any, until: Any, windows: list[str], pause_s: float = 0.25) -> Any:
        seen.update(since=since, until=until, windows=windows)
        return rs.Repaired(records=5, rebuilt=1, trades=[("called_edge", at, Decimal("-7.2"))])

    async def emit(*a: Any, **k: Any) -> None:
        seen["event"] = a[2]

    monkeypatch.setattr(rs, "resettle", fake)
    monkeypatch.setattr(runner, "RESETTLE_DELAY_S", 0.0)
    monkeypatch.setattr(runner.events, "emit", emit)
    start = now_ms()
    await e._resettle(start)
    assert [t.pnl for t in book.closed] == [Decimal("-7.2"), Decimal("1.5")]
    assert book.realized == Decimal("-5.7")
    assert seen["windows"] == list(e.runtime.record_windows)
    assert (start - seen["since"].timestamp() * 1000) == pytest.approx(runner.RESETTLE_LOOKBACK_MS, abs=1)
    assert "Re-settled 5 voided call record(s)" in seen["event"]
