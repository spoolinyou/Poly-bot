"""Anti-flip settings (D62): defaults keep the original calling; a flip bar and hold filter wobbles."""

from __future__ import annotations

from decimal import Decimal

from ticklock.config_schema import Thresholds
from ticklock.model.fairvalue import FairValue
from ticklock.signals.engine import Conditions, MarketCall, State, apply, evaluate
from ticklock.venue.models import Book, Level

THETA = Decimal("0.095")


def _book() -> Book:
    return Book("m", [Level(Decimal("0.60"), Decimal(50))], [Level(Decimal("0.62"), Decimal(50))],
                "MARKET_STATE_OPEN", None, 0)


def _run(th: Thresholds, path: list[float]) -> list[State]:
    """One P(Up) per second; returns the call each second."""
    call, out = MarketCall("m"), []
    for i, p in enumerate(path):
        fv = FairValue(p_up=p, mean_close=100.0, sd_close=1.0, open_value=100.0, open_source="stamped", z=1.0,
                       phase="running", seconds_left=120.0)
        sig = evaluate(call, now_ms=i * 1000, fv=fv, p_cal_up=p, book=_book(), theta=THETA, cond=Conditions(), th=th)
        apply(call, sig, i * 1000)
        out.append(sig.call)
    return out


CALLED = {State.CALLED, State.NO_TRADE_NO_EDGE}
WOBBLE = [0.85] * 5 + [0.20] * 3 + [0.85] * 5          # UP, then DOWN for 3 seconds, then UP again


def test_defaults_flip_at_once_as_before() -> None:
    states = _run(Thresholds(), WOBBLE)
    assert states[0] in CALLED and states[5] == State.FLIPPED and states[8] == State.FLIPPED


def test_a_short_wobble_does_not_flip_with_a_hold() -> None:
    states = _run(Thresholds(flip_hold_s=10), WOBBLE)
    assert states[0] in CALLED
    assert State.FLIPPED not in states                      # 3 s of DOWN never reached the 10 s hold
    assert all(s == State.LEAN for s in states[5:8])


def test_a_lasting_reversal_still_flips_after_the_hold() -> None:
    states = _run(Thresholds(flip_hold_s=5), [0.85] * 3 + [0.20] * 10)
    assert State.FLIPPED not in states[3:8] and states[8] == State.FLIPPED


def test_the_flip_bar_must_be_reached() -> None:
    th = Thresholds(flip_confidence=0.90)
    assert State.FLIPPED not in _run(th, [0.85] * 3 + [0.15] * 5)        # DOWN at 85%: below the 90% flip bar
    assert State.FLIPPED in _run(th, [0.85] * 3 + [0.05] * 5)            # DOWN at 95%: flips


def test_the_first_call_waits_for_its_hold() -> None:
    states = _run(Thresholds(call_hold_s=4), [0.85] * 8)
    assert states[:4] == [State.LEAN] * 4 and states[4] in CALLED
    assert _run(Thresholds(call_hold_s=4), [0.85, 0.85, 0.6, 0.85, 0.85, 0.85])[-1] == State.LEAN   # the dip restarted it


def test_a_flip_bar_below_the_call_bar_acts_as_the_call_bar() -> None:
    low = _run(Thresholds(flip_confidence=0.60), WOBBLE)
    assert low == _run(Thresholds(), WOBBLE)
