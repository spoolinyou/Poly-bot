"""SquawkBot rules (ticklock.squawk): entries, dip arming, exits. Pure: no network, no database."""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ticklock import squawk as sq
from ticklock.config_schema import SquawkParams, SquawkProfile, SquawkStop
from ticklock.risk.engine import SpoofFilter
from ticklock.venue.models import Book, Level

T0 = 1_800_000_000_000


def book(bid: str | None, ask: str | None, qty: str = "100", slug: str = "m") -> Book:
    bids = [Level(D(bid), D(qty))] if bid else []
    asks = [Level(D(ask), D(qty))] if ask else []
    return Book(slug, bids, asks, "MARKET_STATE_OPEN", None, 0)


def obs(at: int, left: float, bid: str | None, ask: str | None, qty: str = "100", **kw: Any) -> sq.Obs:
    return sq.Obs(T0 + at, left, sq.quote_of(book(bid, ask, qty)), **kw)


def up_buy(at: int, left: float, price: str, **kw: Any) -> sq.Obs:
    """An observation where UP costs `price` (ask) and the bid sits 1¢ below."""
    return obs(at, left, str(D(price) - D("0.01")), price, **kw)


def run(m: sq.SquawkMarket, steps: list[sq.Obs]) -> list[sq.Action]:
    out: list[sq.Action] = []
    for o in steps:
        out += m.step(o)
    return out


def cross(**kw: Any) -> sq.SquawkMarket:
    return sq.SquawkMarket("squawk_cross", SquawkProfile(enabled=True, **kw))


def dip(**kw: Any) -> sq.SquawkMarket:
    return sq.SquawkMarket("squawk_dip", SquawkProfile(enabled=True, **kw))


def enters(actions: list[sq.Action]) -> list[sq.Enter]:
    return [a for a in actions if isinstance(a, sq.Enter)]


# ================================================================== threshold entries
@pytest.mark.parametrize(("price", "expect"), [("0.79", False), ("0.80", True), ("0.90", True), ("0.91", False)])
def test_threshold_price_bounds(price: str, expect: bool) -> None:
    m = cross()
    acts = run(m, [up_buy(0, 200, price), up_buy(1500, 198.5, price)])
    assert bool(enters(acts)) is expect


@pytest.mark.parametrize(("left", "expect"), [(301, False), (300, True), (15, True), (14, False)])
def test_threshold_time_bounds(left: float, expect: bool) -> None:
    m = cross()
    acts = run(m, [up_buy(0, left, "0.85"), up_buy(1500, left, "0.85")])
    assert bool(enters(acts)) is expect


def test_threshold_must_hold_for_confirm_ms_and_a_break_restarts_the_clock() -> None:
    m = cross()
    assert not enters(run(m, [up_buy(0, 250, "0.82"), up_buy(1499, 249, "0.82")]))
    assert not enters(run(m, [up_buy(1600, 248, "0.79")]))             # broke: clock restarts
    assert not enters(run(m, [up_buy(1700, 248, "0.83"), up_buy(3000, 247, "0.83")]))
    e = enters(run(m, [up_buy(3200, 246, "0.84")]))
    assert e and e[0].side == "UP" and e[0].order == "take"
    assert e[0].limit == D("0.86")                                     # price + 2 ticks, under the 90¢ cap


def test_threshold_buys_down_at_one_minus_bid_and_caps_the_limit_at_the_max_price() -> None:
    m = cross()
    acts = run(m, [obs(0, 100, "0.12", "0.14"), obs(1500, 98, "0.12", "0.14")])   # DOWN costs 1 − 0.12 = 0.88
    e = enters(acts)
    assert e and e[0].side == "DOWN" and e[0].price == D("0.88") and e[0].limit == D("0.90")


def test_only_aged_depth_counts_for_the_trigger() -> None:
    sf = SpoofFilter()
    p = SquawkProfile(enabled=True)
    m = sq.SquawkMarket("squawk_cross", p)
    # the 85¢ ask appears at t=0: it has not rested 1.5 s, so the aged book has no ask → no UP price
    b = book("0.84", "0.85")
    sf.observe(b, T0)
    q = sq.quote_of(sf.aged(b, T0 + 1000))
    assert q.up_buy is None
    assert not enters(m.step(sq.Obs(T0 + 1000, 200, q)))
    # rested: now it counts, and the confirm clock starts from here
    q2 = sq.quote_of(sf.aged(b, T0 + 1600))
    assert q2.up_buy == D("0.85")
    assert not enters(m.step(sq.Obs(T0 + 1600, 199, q2)))
    assert enters(m.step(sq.Obs(T0 + 3100, 198, sq.quote_of(sf.aged(b, T0 + 3100)))))


def test_require_model_agree() -> None:
    steps = [up_buy(0, 200, "0.85"), up_buy(1500, 199, "0.85")]
    assert enters(run(cross(), steps))                                  # off by default
    for call, side, expect in [("CALLED", "UP", True), ("LOCKED", "UP", True), ("LEAN", "UP", False),
                               ("CALLED", "DOWN", False), (None, None, False)]:
        m = cross(require_model_agree=True)
        acts = run(m, [sq.Obs(o.at_ms, o.seconds_left, o.quote, model_call=call, model_side=side) for o in steps])
        assert bool(enters(acts)) is expect, (call, side)


@pytest.mark.parametrize("block", [{"risk": "wide spread (8¢)"}, {"halted": "index:btc stale"}])
def test_risk_filter_or_halt_blocks_the_entry_but_the_trigger_is_recorded_once(block: dict[str, str]) -> None:
    m = cross()
    acts = run(m, [up_buy(0, 200, "0.85", **block), up_buy(1500, 199, "0.85", **block),
                   up_buy(2000, 198, "0.85", **block)])
    assert not enters(acts)
    recs = [a for a in acts if isinstance(a, sq.Record)]
    assert len(recs) == 1 and recs[0].kind == "blocked" and recs[0].side == "UP" and recs[0].price == D("0.85")
    assert enters(m.step(up_buy(2500, 197, "0.85")))                    # filter cleared, condition still held


def test_one_entry_per_market_and_no_reentry_after_a_stop_by_default() -> None:
    m = cross()
    e = enters(run(m, [up_buy(0, 200, "0.85"), up_buy(1500, 199, "0.85")]))
    assert e
    m.entry_done(D("5"), D("0.85"), D("0.08"), up_buy(1800, 199, "0.85"))
    assert not enters(run(m, [up_buy(2000, 198, "0.85"), up_buy(4000, 196, "0.85")]))   # position open
    assert not m.may_enter_more()


def test_an_unfilled_ioc_needs_the_full_confirm_again() -> None:
    m = cross()
    assert enters(run(m, [up_buy(0, 200, "0.85"), up_buy(1500, 199, "0.85")]))
    m.entry_done(D(0), None, D(0), up_buy(1800, 199, "0.85"))
    assert not enters(m.step(up_buy(2000, 198, "0.85")))
    assert enters(m.step(up_buy(3500, 197, "0.85")))


def test_recheck_after_the_jitter_sees_the_book_as_it_is_then() -> None:
    m = cross()
    run(m, [up_buy(0, 200, "0.85"), up_buy(1500, 199, "0.85")])
    assert m.recheck(up_buy(1800, 199, "0.86"))
    assert not m.recheck(up_buy(1800, 199, "0.92"))                     # above the max price now
    assert not m.recheck(up_buy(1800, 199, "0.86", risk="chop"))


# ================================================================== dip entries
def test_dip_touch_then_dip_then_buy() -> None:
    m = dip()
    acts = run(m, [up_buy(0, 290, "0.80"), up_buy(5000, 280, "0.75"), up_buy(9000, 270, "0.70")])
    e = enters(acts)
    assert m.dip.phase == "ARMED" and e and e[0].side == "UP" and e[0].order == "take" and e[0].limit == D("0.70")


def test_dip_without_a_touch_never_buys() -> None:
    m = dip()
    assert not enters(run(m, [up_buy(0, 290, "0.79"), up_buy(5000, 280, "0.70"), up_buy(9000, 270, "0.65")]))
    assert m.dip.phase == "IDLE"


def test_a_touch_outside_the_touch_window_does_not_arm() -> None:
    m = dip()
    assert not enters(run(m, [up_buy(0, 400, "0.82"), up_buy(5000, 290, "0.70")]))
    assert m.dip.phase == "IDLE"


def test_dip_disarms_below_the_disarm_price_and_is_reported() -> None:
    m = dip()
    acts = run(m, [up_buy(0, 290, "0.81"), up_buy(5000, 280, "0.59"), up_buy(9000, 270, "0.70")])
    assert not enters(acts)
    assert m.dip.phase == "DISARMED"
    rec = [a for a in acts if isinstance(a, sq.Record)]
    assert rec and rec[0].kind == "armed_unfilled" and "disarm" in rec[0].reason


def test_dip_disarms_after_the_arm_timeout() -> None:
    m = dip(arm_timeout_s=10)
    assert not enters(run(m, [up_buy(0, 290, "0.81"), up_buy(10_000, 280, "0.70")]))
    assert m.dip.disarm_reason == "arm timeout"


def test_dip_rest_places_a_resting_buy_that_fills_one_cent_through() -> None:
    m = dip(entry_order="rest")
    e = enters(run(m, [up_buy(0, 290, "0.82")]))
    assert e and e[0].order == "rest" and e[0].limit == D("0.70")       # placed once armed in the buy window
    assert not m.resting_buy_fills(up_buy(1000, 289, "0.70"))           # touching the limit isn't enough
    assert m.resting_buy_fills(up_buy(2000, 288, "0.69"))
    pos = m.entry_done(D("5"), D("0.70"), D(0), up_buy(2000, 288, "0.69"))
    assert pos is not None and pos.exit.floor == D("0.50") and pos.exit.trigger == D("0.55")


def test_dip_rest_is_cancelled_on_a_fast_move_or_risk_filter() -> None:
    for kw in ({"fast_move": True}, {"risk": "thin book"}):
        m = dip(entry_order="rest")
        run(m, [up_buy(0, 290, "0.82")])
        acts = m.step(up_buy(1000, 289, "0.78", **kw))
        assert any(isinstance(a, sq.CancelEntry) for a in acts) and m.pending is None


def test_a_dip_still_armed_at_settlement_is_recorded() -> None:
    m = dip()
    run(m, [up_buy(0, 290, "0.82")])
    acts = m.settle("UP", up_buy(300_000, 0, "0.99"))
    assert [a.kind for a in acts if isinstance(a, sq.Record)] == ["armed_unfilled"]


# ================================================================== exits
def held(entry: str = "0.80", qty: str = "10", **cfg: Any) -> sq.ExitMachine:
    return sq.ExitMachine("UP", D(entry), D(qty), SquawkStop(**cfg))


def sell_at(at: int, left: float, bid: str, qty: str = "100", **kw: Any) -> sq.Obs:
    return obs(at, left, bid, str(min(D(bid) + D("0.02"), D("0.99"))), qty, **kw)


def test_offset_and_absolute_triggers_and_the_floor() -> None:
    assert held().trigger == D("0.65") and held().floor == D("0.60")
    assert held(stop_basis="absolute", stop_price=D("0.70")).trigger == D("0.70")


def test_stop_fires_only_strictly_below_the_trigger_after_the_confirm_time() -> None:
    x = held()
    assert x.step(sell_at(0, 200, "0.65")) == [] and x.step(sell_at(2000, 198, "0.65")) == []   # at trigger: no
    assert x.step(sell_at(2100, 198, "0.64")) == []
    assert x.step(sell_at(3500, 196, "0.64")) == []                     # 1.4 s below
    acts = x.step(sell_at(3600, 196, "0.64"))                           # 1.5 s below → stop
    assert len(acts) == 1 and isinstance(acts[0], sq.SellIOC)
    ioc = acts[0]
    assert ioc.kind == "STOP" and ioc.limit == D("0.62") and ioc.qty == D("10")


def test_a_brief_spoof_dip_does_not_stop_out() -> None:
    x = held()
    for at, bid in [(0, "0.60"), (1000, "0.61"), (1200, "0.70"), (1400, "0.62"), (2500, "0.75")]:
        assert x.step(sell_at(at, 200, bid)) == []
    assert x.phase == "HOLDING"


def test_ioc_takes_at_most_20pct_of_depth_and_the_rest_rests_at_the_floor() -> None:
    x = held(qty="50")
    x.step(sell_at(0, 200, "0.63", qty="100"))
    (ioc,) = x.step(sell_at(1500, 198, "0.63", qty="100"))
    assert isinstance(ioc, sq.SellIOC) and ioc.qty == D("20")          # 20% of 100 at ≥ 61¢
    (rest,) = x.ioc_done(D("12"), D("0.63"), D("0.10"), "STOP", sell_at(1800, 198, "0.63"))
    assert isinstance(rest, sq.RestSell) and rest.qty == D("38") and rest.limit == D("0.60")
    assert x.held == D("38") and x.phase == "RESTING_FLOOR"
    assert not x.rest_fills(sell_at(2000, 197, "0.60")) and x.rest_fills(sell_at(2100, 197, "0.61"))
    x.rest_done(D("38"))
    assert x.phase == "CLOSED" and x.exit_type("UP") == sq.STOP_FILLED


def test_a_gap_below_the_floor_rests_at_the_floor_and_an_unfilled_floor_rides_to_resolution() -> None:
    x = held()
    x.step(sell_at(0, 200, "0.55"))
    (rest,) = x.step(sell_at(1500, 198, "0.55"))
    assert isinstance(rest, sq.RestSell) and rest.limit == D("0.60") and "gapped" in rest.reason
    assert x.step(sell_at(5000, 100, "0.58")) == []                     # still under: waits
    (cancel,) = x.step(sell_at(9000, 10, "0.50"))                       # close − stop_rest_until_s
    assert isinstance(cancel, sq.CancelSell) and x.phase == "RIDING" and x.held == D("10")
    assert x.exit_type("DOWN") == sq.STOP_FLOOR_UNFILLED


def test_a_floor_fill_is_labelled_and_sells_at_the_floor_with_no_fee() -> None:
    x = held()
    x.step(sell_at(0, 200, "0.55"))
    x.step(sell_at(1500, 198, "0.55"))
    assert x.rest_fills(sell_at(3000, 150, "0.61"))
    x.rest_done(D("10"))
    assert x.exit_type("UP") == sq.STOP_FLOOR_FILLED and x.sold == [(D("0.60"), D("10"), D(0), "FLOOR")]


def test_take_profit_sells_and_is_off_by_default() -> None:
    assert held().step(sell_at(0, 100, "0.98")) == []
    x = held(take_profit_enabled=True)
    (ioc,) = x.step(sell_at(0, 100, "0.97"))
    assert isinstance(ioc, sq.SellIOC) and ioc.kind == "TAKE_PROFIT" and ioc.limit == D("0.95")
    x.ioc_done(D("10"), D("0.97"), D("0.03"), "TAKE_PROFIT", sell_at(0, 100, "0.97"))
    assert x.exit_type("UP") == sq.TAKE_PROFIT


def test_risk_filters_never_block_an_exit_but_a_halt_sends_nothing() -> None:
    x = held()
    x.step(sell_at(0, 200, "0.63", risk="wide spread"))
    assert isinstance(x.step(sell_at(1500, 198, "0.63", risk="wide spread"))[0], sq.SellIOC)
    y = held()
    y.step(sell_at(0, 200, "0.63", halted="venue feed stale"))
    assert y.step(sell_at(1500, 198, "0.63", halted="venue feed stale")) == []
    assert y.step(sell_at(1600, 198, "0.63")) == []                    # halted time doesn't count…
    assert isinstance(y.step(sell_at(3100, 196, "0.63"))[0], sq.SellIOC)          # …a full confirm after it clears


def test_a_halt_cancels_the_resting_floor_sell_and_the_position_rides() -> None:
    x = held()
    x.step(sell_at(0, 200, "0.55"))
    x.step(sell_at(1500, 198, "0.55"))
    (cancel,) = x.step(sell_at(2000, 197, "0.56", halted="kill switch is on"))
    assert isinstance(cancel, sq.CancelSell) and x.phase == "RIDING"
    assert x.step(sell_at(5000, 150, "0.70")) == []                     # no second floor sell after a halt


def test_down_position_sells_at_one_minus_the_ask() -> None:
    x = sq.ExitMachine("DOWN", D("0.80"), D("10"), SquawkStop())
    # DOWN sell price = 1 − best ask: ask 0.37 → 0.63 < trigger 0.65
    x.step(obs(0, 200, "0.35", "0.37"))
    (ioc,) = x.step(obs(1500, 198, "0.35", "0.37"))
    assert isinstance(ioc, sq.SellIOC) and ioc.price == D("0.63") and ioc.limit == D("0.61")


@settings(max_examples=300, deadline=None)
@given(st.lists(st.tuples(st.integers(1, 99), st.integers(1, 400), st.integers(0, 3)), min_size=1, max_size=60),
       st.sampled_from(["UP", "DOWN"]), st.integers(60, 95), st.integers(1, 200))
def test_exits_never_sell_more_than_held_below_the_floor_or_on_the_other_side(
        path: list[tuple[int, int, int]], side: str, entry_c: int, qty: int) -> None:
    entry = D(entry_c) / 100
    x = sq.ExitMachine(side, entry, D(qty), SquawkStop(take_profit_enabled=True))
    floor = x.floor
    left = 600.0
    at = 0
    for price_c, depth, fill_kind in path:
        at += 700
        left -= 0.7
        p = D(price_c) / 100
        o = (obs(at, left, str(p), str(min(p + D("0.02"), D("0.99"))), str(depth)) if side == "UP"
             else obs(at, left, str(max(D(1) - p - D("0.02"), D("0.01"))), str(D(1) - p), str(depth)))
        acts = x.step(o)
        for a in acts:
            if isinstance(a, sq.SellIOC):
                assert a.qty <= x.held and a.limit >= floor
                filled = a.qty * fill_kind / 3
                acts += x.ioc_done(filled.quantize(D("0.01")), a.limit, D(0), a.kind, o)
            if isinstance(a, sq.RestSell):
                assert a.qty <= x.held and a.limit == floor
                assert sq.exit_order_problem(order_qty=a.qty, order_limit=a.limit, order_side=side,
                                             held_qty=x.held, held_side=side, floor=floor) is None
        if x.rest_fills(o):
            x.rest_done(x.rest_qty)
        assert x.held >= 0
    assert all(px >= floor for px, *_ in x.sold)
    assert sum((q for _, q, _, _ in x.sold), D(0)) + x.held == D(qty)


# ================================================================== D68: resting exit sells (hard rule)
@pytest.mark.hard_rule
def test_resting_exit_sell_limits() -> None:
    ok = {"order_qty": D("10"), "order_limit": D("0.60"), "order_side": "UP", "held_qty": D("10"),
          "held_side": "UP", "floor": D("0.60")}
    assert sq.exit_order_problem(**ok) is None
    assert sq.exit_order_problem(**{**ok, "order_qty": D("10.01")}) == "more than the position holds"
    assert sq.exit_order_problem(**{**ok, "order_limit": D("0.59")}) == "below the floor"
    assert sq.exit_order_problem(**{**ok, "order_side": "DOWN"}) == "would open or flip a position"
    assert sq.exit_order_problem(**{**ok, "held_qty": D(0)}) == "would open or flip a position"


@pytest.mark.hard_rule
def test_a_resting_exit_sell_that_breaks_a_limit_is_cancelled_at_once() -> None:
    x = held()
    x.step(sell_at(0, 200, "0.55"))
    x.step(sell_at(1500, 198, "0.55"))
    x.rest_qty = D("11")                       # e.g. a bug or a partial fill not reported: more than held
    (cancel,) = x.step(sell_at(2000, 197, "0.56"))
    assert isinstance(cancel, sq.CancelSell) and "more than" in cancel.reason and x.phase == "RIDING"


# ================================================================== fees and sizing
def test_taker_fee_rounds_each_fill_and_never_exceeds_the_rounded_total() -> None:
    # one fill: 0.11 × 6.11 × 0.80 × 0.20 = 0.107536 → $0.11
    assert sq.taker_fee([(D("0.80"), D("6.11"))], D("0.11")) == D("0.11")
    # three fills of 0.0695 × 1 × 0.5 × 0.5 = 0.017375 each → 0.02 × 3 = 0.06, capped at round(0.052125) = 0.05
    assert sq.taker_fee([(D("0.50"), D("1"))] * 3, D("0.0695")) == D("0.05")
    # banker's rounding: 0.125 → 0.12
    assert sq.taker_fee([(D("0.50"), D("5"))], D("0.1")) == D("0.12")


def test_size_entry_fixed_usd_risk_cap_and_depth_cap() -> None:
    p = SquawkParams()
    levels = [Level(D("0.80"), D("100"))]
    # $5 / (0.80 + 0.11 × 0.8 × 0.2 = 0.8176) = 6.1154 → 6.11 contracts
    assert sq.size_entry(p, D("0.80"), D("0.11"), D("1000"), levels, D("0.82")) == (D("6.11"), "size setting")
    # 3% of a $100 bankroll = $3 → 3.66 contracts
    assert sq.size_entry(p, D("0.80"), D("0.11"), D("100"), levels, D("0.82")) == (D("3.66"), "3% risk cap")
    # only 20 contracts rested → at most 4
    assert sq.size_entry(p, D("0.80"), D("0.11"), D("1000"), [Level(D("0.80"), D("20"))], D("0.82")) == \
        (D("4.00"), "20% of rested depth")
    assert sq.size_entry(p, D("0.80"), D("0.11"), D("1000"), [], D("0.82")) is None


def test_held_and_realized_pnl() -> None:
    x = held(qty="10")
    x.sold.append((D("0.63"), D("4"), D("0.10"), "STOP"))
    x.held = D("6")
    cost = D("0.80") * 10 + D("0.18")
    assert sq.held_pnl("UP", D("10"), cost, "UP") == D("10") - cost
    assert sq.realized_pnl(x, D("10"), cost, "DOWN") == D("0.63") * 4 - D("0.10") - cost
    assert sq.realized_pnl(x, D("10"), cost, "UP") == D("0.63") * 4 - D("0.10") + 6 - cost
