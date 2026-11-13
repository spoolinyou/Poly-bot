"""The call and the trade gate are separate (DECISIONS D29–D31).

Live ledger, 2026-11-10 → 11-12: 2,843 of 3,764 settled markets ended "no call" although the
model was confident (and right) — a risk filter was on for ~99% of those windows, and the
NO-TRADE: RISK state swallowed the call. A risk filter must block trading, not the call.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ticklock import strategies
from ticklock.config_schema import RuntimeSettings, Thresholds
from ticklock.model.fairvalue import FairValue
from ticklock.risk.engine import SpoofFilter
from ticklock.signals.engine import CALL_STATES, Conditions, MarketCall, State, apply, evaluate, resolve
from ticklock.signals.ledger import CallLedger
from ticklock.strategies import CANDIDATES, EntryContext, decide, may_enter
from ticklock.venue.models import Book, Level

TH = Thresholds()
THETA = Decimal("0.0695")
RISK = Conditions(risk_reasons=["wide spread (9¢)", "chop at the strike (5 crossings in 5 min)"])
CLEAR = Conditions()


def fv(p_up: float, z: float = 1.0) -> FairValue:
    return FairValue(p_up=p_up, mean_close=100.0, sd_close=1.0, open_value=100.0, open_source="stamped", z=z,
                     phase="running", seconds_left=120.0)


def book(bid: str = "0.60", ask: str = "0.62", qty: str = "50") -> Book:
    return Book("m", [Level(Decimal(bid), Decimal(qty))], [Level(Decimal(ask), Decimal(qty))], "MARKET_STATE_OPEN",
                None, 0)


def step(call: MarketCall, p_up: float, cond: Conditions, t: int, z: float = 1.0, b: Book | None = None):  # type: ignore[no-untyped-def]
    sig = evaluate(call, now_ms=t, fv=fv(p_up, z), p_cal_up=p_up, book=b or book(), theta=THETA, cond=cond, th=TH)
    changed = apply(call, sig, t)
    return sig, changed


def test_a_blocked_market_still_makes_and_grades_its_call() -> None:
    call = MarketCall("m")
    sig, changed = step(call, 0.85, RISK, 1000)
    assert sig.state == State.NO_TRADE_RISK and sig.blocked            # trading is blocked …
    assert sig.call in (State.CALLED, State.NO_TRADE_NO_EDGE)          # … the call is still made
    assert sig.side == "UP" and sig.confidence == pytest.approx(0.85)
    assert "wide spread" in sig.reason and changed
    assert call.called_side == "UP"
    assert resolve(call, "UP", 2000) == ("UP", "WIN")                  # graded, not "no call"


def test_a_blocked_market_below_the_called_bar_stays_no_call() -> None:
    call = MarketCall("m")
    sig, _ = step(call, 0.60, RISK, 1000)
    assert sig.call == State.LEAN and call.called_side is None
    assert resolve(call, "UP", 2000) == (None, "VOID")


def test_no_strategy_may_enter_while_a_risk_filter_is_on() -> None:
    call = MarketCall("m")
    sig, _ = step(call, 0.99, RISK, 1000, z=4.0, b=book("0.80", "0.82"))
    assert sig.call == State.LOCKED and sig.state == State.NO_TRADE_RISK
    assert not may_enter(sig)
    for spec in CANDIDATES:
        ctx = EntryContext(signal=sig, horizon="5m", seconds_left=30, window_s=300, has_position=False,
                           spot_p_up=0.99, index_p_up=0.5, book_age_ms=5000, cross_window_gap=0.5)
        assert decide(spec, ctx, 0.5) is None, spec.id


def test_a_locked_call_is_not_tradeable_while_blocked_and_is_again_once_clear() -> None:
    """Before D29 a LOCKED market ignored the risk filters for the rest of its window."""
    call = MarketCall("m")
    b = book("0.80", "0.82")
    sig, _ = step(call, 0.99, CLEAR, 1000, z=4.0, b=b)
    assert sig.state == State.LOCKED and may_enter(sig)
    sig, _ = step(call, 0.99, RISK, 2000, z=4.0, b=b)
    assert sig.state == State.NO_TRADE_RISK and sig.call == State.LOCKED and not may_enter(sig)
    assert sig.side == "UP"                                            # the final call stands
    sig, _ = step(call, 0.99, CLEAR, 3000, z=4.0, b=b)
    assert sig.state == State.LOCKED and may_enter(sig)


def test_a_locked_market_waiting_for_data_is_blocked_too() -> None:
    call = MarketCall("m")
    step(call, 0.99, CLEAR, 1000, z=4.0, b=book("0.80", "0.82"))
    sig = evaluate(call, now_ms=2000, fv=None, p_cal_up=None, book=book(), theta=THETA, cond=RISK, th=TH)
    assert sig.state == State.NO_TRADE_RISK and sig.call == State.LOCKED and not may_enter(sig)
    sig = evaluate(call, now_ms=3000, fv=None, p_cal_up=None, book=book(), theta=THETA, cond=CLEAR, th=TH)
    assert sig.state == State.LOCKED


def test_a_final_call_going_at_risk_while_blocked_is_logged() -> None:
    call = MarketCall("m")
    step(call, 0.99, RISK, 1000, z=4.0)
    _, changed = step(call, 0.90, RISK, 2000, z=1.0)
    assert changed and call.call_state == State.LOCKED_AT_RISK
    _, changed = step(call, 0.90, RISK, 3000, z=1.0)
    assert not changed


def test_a_lock_made_while_blocked_is_sticky_and_graded() -> None:
    call = MarketCall("m")
    sig, changed = step(call, 0.99, RISK, 1000, z=4.0)
    assert sig.call == State.LOCKED and call.locked_side == "UP" and changed
    sig, _ = step(call, 0.40, RISK, 2000, z=0.2)                       # confidence collapses
    assert sig.call == State.LOCKED_AT_RISK and sig.side == "UP"
    assert resolve(call, "DOWN", 3000) == ("UP", "LOSS")               # a wrong final call counts as wrong


def test_a_flip_while_blocked_is_recorded_once_per_change() -> None:
    call = MarketCall("m")
    step(call, 0.85, RISK, 1000)
    sig, changed = step(call, 0.15, RISK, 2000)
    assert sig.call == State.FLIPPED and call.called_side == "DOWN" and changed
    _, changed = step(call, 0.15, RISK, 3000)
    assert not changed                                                 # same block, same call: not logged again
    assert [s for _, s, _ in call.history][-1] in {c.value for c in CALL_STATES}


def test_the_ledger_records_a_blocked_call_and_says_it_was_blocked() -> None:
    call, led = MarketCall("m"), CallLedger()
    sig, _ = step(call, 0.85, RISK, 1000)
    led.observe(sig, 0.05, book(), THETA)
    led.observe(sig, 0.30, book(), THETA)
    assert led.reads["called"]["side"] == "UP" and "wide spread" in led.reads["called"]["blocked"]
    assert led.reads["cp25"]["state"] in ("CALLED", "NO_TRADE_NO_EDGE") and led.reads["cp25"]["blocked"]
    sig, _ = step(call, 0.85, CLEAR, 2000)
    led.observe(sig, 0.55, book(), THETA)
    assert "blocked" not in led.reads["cp50"]                          # tradeable reads carry no block
    row = led.row(outcome="UP", result="WIN", final_side="UP", final_state=call.call_state.value, final_conf=0.85)
    assert row["reads"]["final"]["right"] is True and row["final_state"] != "NO_TRADE_RISK"


# ------------------------------------------------------------------ spoof gate (D30)
def _levels(side: str, n: int = 5, qty: str = "10") -> list[Level]:
    base = Decimal("0.50") if side == "bid" else Decimal("0.52")
    stepv = Decimal("-0.01") if side == "bid" else Decimal("0.01")
    return [Level(base + stepv * i, Decimal(qty)) for i in range(n)]


def test_a_requoting_book_with_stable_size_is_not_blocked_but_flicker_never_counts() -> None:
    """Levels that flicker are ignored for sizing (hard rule); the market is blocked only when the
    size that is left is too thin. The old rule (3 flickers a minute) was on ~68% of all window time."""
    sf = SpoofFilter()
    stable = Book("m", _levels("bid"), _levels("ask"), "MARKET_STATE_OPEN", None, 0)
    sf.observe(stable, 0)
    t = 2000
    for i in range(4):                                                 # four levels appear and vanish fast
        flash = Level(Decimal("0.51") + Decimal("0.001") * i, Decimal(9000))
        sf.observe(Book("m", [flash, *stable.bids], stable.asks, "MARKET_STATE_OPEN", None, t), t)
        sf.observe(stable, t + 300)
        t += 600
    assert sf.recently_spoofed("m", t) >= 3                            # the old rule would have blocked
    assert sf.stable_depth(stable, t) == Decimal(100)                  # … yet 100 contracts have rested
    flash = Level(Decimal("0.515"), Decimal(9000))
    with_flash = Book("m", [flash, *stable.bids], stable.asks, "MARKET_STATE_OPEN", None, t)
    sf.observe(with_flash, t)
    assert sf.stable_depth(with_flash, t + 100) < Decimal(9000)        # the flashing 9,000 is never counted


def test_a_level_pushed_down_the_book_has_not_vanished() -> None:
    sf = SpoofFilter()
    b = Book("m", _levels("bid"), _levels("ask"), "MARKET_STATE_OPEN", None, 0)
    sf.observe(b, 0)
    better = Level(Decimal("0.505"), Decimal(10))
    sf.observe(Book("m", [better, *b.bids], b.asks, "MARKET_STATE_OPEN", None, 400), 400)   # 0.46 is now 6th
    sf.observe(b, 800)                                                                      # … and 5th again
    assert ("bid", Decimal("0.46")) not in sf.flagged.get("m", {})
    assert sf.seen["m"][("bid", Decimal("0.46"))] == 0                 # it keeps its age
    assert ("bid", Decimal("0.505")) in sf.flagged["m"]                # the quote that came and went is flagged


def test_a_book_made_only_of_fresh_size_has_no_stable_depth() -> None:
    sf = SpoofFilter()
    b = Book("m", _levels("bid"), _levels("ask"), "MARKET_STATE_OPEN", None, 0)
    sf.observe(b, 0)
    assert sf.stable_depth(b, 500) == 0                                # nothing has rested 1.5 s yet
    assert sf.stable_depth(b, 1600) == Decimal(100)


# ------------------------------------------------------------------ exits (D31)
def test_paper_holds_to_settlement_by_default() -> None:
    assert RuntimeSettings().exit_policy == "hold"
    assert strategies.NO_ENTRY >= {State.NO_TRADE_RISK, State.HALTED}


# ------------------------------------------------------------------ announcements
async def test_a_call_is_announced_once_not_each_time_a_filter_toggles(monkeypatch: pytest.MonkeyPatch) -> None:
    """A LOCKED call made while trading is paused is announced; a filter switching on and off under
    a call that stands is not announced again (it would spam the feed all window long)."""
    import contextlib
    import dataclasses
    import json
    from typing import Any

    from ticklock.engine import runner
    from ticklock.settings import Settings
    from ticklock.venue.fixtures import DEFAULT_DIR
    from ticklock.venue.models import parse_market
    from ticklock.venue.rules import parse_rules

    class Session:
        def add(self, row: Any) -> None:
            rows.append(row)

    @contextlib.asynccontextmanager
    async def scope():  # type: ignore[no-untyped-def]
        yield Session()

    class Bus:
        async def publish(self, channel: str, payload: Any, key: str = "", ttl_s: int = 0) -> None:
            if channel == "signal":                                     # (the kept "signals" list is separate)
                published.append(payload)

    async def emit(kind: str, level: str, title: str, **kw: Any) -> None:
        emitted.append(title)

    rows: list[Any] = []
    published: list[dict[str, Any]] = []
    emitted: list[str] = []
    monkeypatch.setattr(runner, "session_scope", scope)
    monkeypatch.setattr(runner.events, "emit", emit)
    eng = runner.Engine(Settings(VENUE_MODE="fixtures"))
    eng.bus = Bus()  # type: ignore[assignment]
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    mk = next(x for x in (parse_market(r) for r in raw) if x)
    mk = dataclasses.replace(mk, horizon=eng.runtime.windows[0])
    ctx = runner.MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug))
    b = book("0.80", "0.82")
    halt = Conditions(halt_reasons=["index stale"])                    # a feed blip must not re-announce
    for t, cond in ((1000, RISK), (2000, CLEAR), (3000, RISK), (3500, halt), (4000, CLEAR)):
        prev, prev_call = ctx.call.state, ctx.call.call_state
        sig = evaluate(ctx.call, now_ms=t, fv=fv(0.99, 4.0), p_cal_up=0.99, book=b, theta=THETA, cond=cond, th=TH)
        if apply(ctx.call, sig, t):
            await eng._log_signal(ctx, sig, prev, prev_call)
    assert len(emitted) == 1 and "LOCKED UP" in emitted[0] and "trading paused" in emitted[0]
    assert len(published) == 1 and published[0]["state"] == "LOCKED" and published[0]["blocked"] is True
    assert len(rows) == 5                                              # every state change is still logged
    assert rows[0].state == "NO_TRADE_RISK" and rows[0].inputs["call"] == "LOCKED"
    await eng.client.close()


def test_called_favourite_enters_only_at_or_above_its_minimum_price_and_never_while_blocked() -> None:
    spec = next(s for s in CANDIDATES if s.id == "favorite")

    def intent(p_up: float, bid: str, ask: str, cond: Conditions):  # type: ignore[no-untyped-def]
        sig, _ = step(MarketCall("m"), p_up, cond, 1000, b=book(bid, ask))
        return decide(spec, EntryContext(sig, "5m", 60, 300, False, None, None, None, None), 0.5)

    assert intent(0.95, "0.86", "0.88", CLEAR) is not None        # called, costs 88¢
    assert intent(0.80, "0.68", "0.70", CLEAR) is None            # called, but only 70¢
    assert intent(0.95, "0.86", "0.88", RISK) is None             # blocked
