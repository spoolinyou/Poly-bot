"""A call that reverses and never comes back is graded a loss (DECISIONS D36).

Before: the last called side was graded, so CALLED UP → FLIPPED DOWN → settles DOWN counted as a
WIN. Live ledger 2026-11-10 → 11-12: 319 flipped markets, 318 graded "right". The first call was
wrong in every one of them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from ticklock.config_schema import Thresholds
from ticklock.model.fairvalue import FairValue
from ticklock.research.calls_backfill import build_history_row
from ticklock.signals.engine import Conditions, MarketCall, State, apply, evaluate, resolve
from ticklock.signals.ledger import CallLedger
from ticklock.venue.models import Book, Level

TH = Thresholds()
THETA = Decimal("0.095")
CLEAR = Conditions()
RISK = Conditions(risk_reasons=["wide spread (9¢)"])


def _book() -> Book:
    return Book("m", [Level(Decimal("0.60"), Decimal(50))], [Level(Decimal("0.62"), Decimal(50))],
                "MARKET_STATE_OPEN", None, 0)


def _step(call: MarketCall, p_up: float, t: int, z: float = 1.0, cond: Conditions = CLEAR,
          led: CallLedger | None = None, frac: float = 0.5) -> State:
    fv = FairValue(p_up=p_up, mean_close=100.0, sd_close=1.0, open_value=100.0, open_source="stamped", z=z,
                   phase="running", seconds_left=120.0)
    sig = evaluate(call, now_ms=t, fv=fv, p_cal_up=p_up, book=_book(), theta=THETA, cond=cond, th=TH)
    apply(call, sig, t)
    if led is not None:
        led.observe(sig, frac, _book(), THETA)
    return sig.call


def test_one_flip_that_sticks_is_a_loss_even_when_the_new_side_wins() -> None:
    call = MarketCall("m")
    assert _step(call, 0.85, 1000) in (State.CALLED, State.NO_TRADE_NO_EDGE)
    assert _step(call, 0.15, 2000) == State.FLIPPED
    _step(call, 0.12, 3000)                                    # stays DOWN
    assert call.first_side == "UP" and call.called_side == "DOWN"
    assert resolve(call, "DOWN", 4000) == ("DOWN", "LOSS")     # was ("DOWN", "WIN") before D36
    assert call.reversed_call


def test_one_flip_that_sticks_is_a_loss_when_the_first_side_wins_too() -> None:
    call = MarketCall("m")
    _step(call, 0.85, 1000)
    _step(call, 0.15, 2000)
    assert resolve(call, "UP", 3000) == ("DOWN", "LOSS")       # it ended on the wrong side


def test_a_flip_that_flips_back_is_graded_on_its_side() -> None:
    for outcome, want in (("UP", "WIN"), ("DOWN", "LOSS")):
        call = MarketCall("m")
        _step(call, 0.85, 1000)
        assert _step(call, 0.15, 2000) == State.FLIPPED
        assert _step(call, 0.85, 3000) == State.FLIPPED        # back to UP
        assert call.first_side == call.called_side == "UP"
        assert resolve(call, outcome, 4000) == ("UP", want)
        assert not call.reversed_call


def test_three_flips_end_reversed_and_are_a_loss() -> None:
    call = MarketCall("m")
    for i, p in enumerate((0.85, 0.15, 0.85, 0.15)):
        _step(call, p, 1000 * (i + 1))
    assert call.first_side == "UP" and call.called_side == "DOWN"
    assert resolve(call, "DOWN", 9000) == ("DOWN", "LOSS")


def test_a_call_that_never_flips_is_graded_as_before() -> None:
    for p, outcome, want in ((0.85, "UP", "WIN"), (0.85, "DOWN", "LOSS"), (0.15, "DOWN", "WIN")):
        call = MarketCall("m")
        _step(call, p, 1000)
        _step(call, p, 2000)
        assert resolve(call, outcome, 3000)[1] == want and not call.reversed_call
    assert resolve(MarketCall("m"), "UP", 1000) == (None, "VOID")          # no call: still no call


def test_a_lock_on_the_other_side_without_a_flipped_state_is_a_reversal_too() -> None:
    """CALLED UP, then the model goes straight to LOCKED DOWN (confidence and distance both clear
    the lock bars in one step). No FLIPPED state is ever shown, but the call reversed."""
    call = MarketCall("m")
    _step(call, 0.85, 1000)
    assert _step(call, 0.01, 2000, z=-5.0) == State.LOCKED
    assert call.locked_side == "DOWN" and call.first_side == "UP"
    assert resolve(call, "DOWN", 3000) == ("DOWN", "LOSS")


def test_a_first_call_that_is_a_lock_stays_a_win() -> None:
    call = MarketCall("m")
    assert _step(call, 0.99, 1000, z=5.0) == State.LOCKED
    assert call.first_side == "UP"
    assert resolve(call, "UP", 2000) == ("UP", "WIN")


def test_the_rule_applies_while_trading_is_paused() -> None:
    call = MarketCall("m")
    _step(call, 0.85, 1000, cond=RISK)
    _step(call, 0.15, 2000, cond=RISK)
    assert call.first_side == "UP"
    assert resolve(call, "DOWN", 3000) == ("DOWN", "LOSS")


def test_the_ledger_marks_the_final_call_wrong_and_says_what_it_flipped_from() -> None:
    call, led = MarketCall("m"), CallLedger()
    _step(call, 0.85, 1000, led=led, frac=0.2)
    _step(call, 0.15, 2000, led=led, frac=0.6)
    side, result = resolve(call, "DOWN", 3000)
    row = led.row(outcome="DOWN", result=result, final_side=side, final_state="FLIPPED", final_conf=0.85,
                  first_side=call.first_side)
    final = row["reads"]["final"]
    assert row["result"] == "LOSS" and row["flips"] == 1
    assert final["side"] == "DOWN" and final["right"] is False and final["flipped_from"] == "UP"
    # the final read is the flip's own moment, not the first call's (that was the other side)
    assert final["frac"] == 0.6 and row["reads"]["called"]["frac"] == 0.2
    assert row["reads"]["called"]["side"] == "UP" and row["reads"]["called"]["right"] is False   # judged on its own side
    # a call that did not reverse carries no mark
    call2, led2 = MarketCall("m"), CallLedger()
    _step(call2, 0.85, 1000, led=led2, frac=0.2)
    s2, r2 = resolve(call2, "UP", 2000)
    f2 = led2.row(outcome="UP", result=r2, final_side=s2, final_state="CALLED", final_conf=0.85,
                  first_side=call2.first_side)["reads"]["final"]
    assert f2["right"] is True and "flipped_from" not in f2


def test_history_rebuilt_from_old_events_uses_the_new_rule() -> None:
    start = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    mk = SimpleNamespace(slug="m", asset="btc", horizon="15m", window_start=start,
                         window_end=start + timedelta(minutes=15), fee_coefficient=Decimal("0.0695"))
    evs = [(start + timedelta(minutes=3), "CALLED", "UP", 0.80, 0.70),
           (start + timedelta(minutes=9), "FLIPPED", "DOWN", 0.82, 0.75)]
    # the Engine of the time graded the last called side: DOWN, WIN
    row = build_history_row(mk, evs, ("DOWN", {"outcome": "DOWN", "result": "WIN"}), {"15m"})
    assert row["result"] == "LOSS" and row["final_side"] == "DOWN" and row["flips"] == 1
    assert row["reads"]["final"]["right"] is False and row["reads"]["final"]["flipped_from"] == "UP"
    # no reversal: unchanged
    row = build_history_row(mk, evs[:1], ("UP", {"outcome": "UP", "result": "WIN"}), {"15m"})
    assert row["result"] == "WIN" and "flipped_from" not in row["reads"]["final"]


def test_a_reversed_history_call_without_a_rebuildable_final_read_is_still_a_loss() -> None:
    start = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    mk = SimpleNamespace(slug="m", asset="btc", horizon="15m", window_start=start,
                         window_end=start + timedelta(minutes=15), fee_coefficient=Decimal("0.0695"))
    evs = [(start + timedelta(minutes=3), "CALLED", "UP", 0.80, 0.70)]
    # graded DOWN although no DOWN call event survives (so no final read can be built)
    row = build_history_row(mk, evs, ("DOWN", {"outcome": "DOWN", "result": "WIN"}), {"15m"})
    assert row["result"] == "LOSS"
