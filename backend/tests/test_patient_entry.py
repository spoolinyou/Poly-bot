"""Patient (resting limit) entries in the backtester: fills only on a real dip, cancels safely,
and records the calls it missed so results can't hide adverse selection."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from ticklock.config_schema import Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.research import backtest
from ticklock.research.backtest import EntryPolicy, MarketData, MissedCall, Snapshot
from ticklock.signals.engine import Signal, State
from ticklock.strategies import by_id

D = Decimal


def _market(asks: list[str], outcome: str = "UP") -> MarketData:
    md = MarketData("m", "btc", "15m", 0, 900, 2, D("100"), outcome, D("0.0695"), "backfill")
    for i, a in enumerate(asks):
        t = 60 * (i + 1)
        md.snapshots.append(Snapshot(t, 100.0, D(a), D(a) - D("0.02")))
    md.a_hist = {s.t: 100.0 for s in md.snapshots}
    return md


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> list[tuple[State, str | None]]:
    """Signals per snapshot, in order; everything model-related is stubbed out."""
    seq: list[tuple[State, str | None]] = []
    it: dict[str, Any] = {"i": 0}
    monkeypatch.setattr(backtest, "sigma_from_hist", lambda *a, **k: 1.0)
    monkeypatch.setattr(backtest, "_raw_from_minutes", lambda *a, **k: 100.0)
    monkeypatch.setattr(backtest, "fair_value", lambda inp: type("FV", (), {"p_up": 0.8})())

    def fake_eval(call: Any, **kw: Any) -> Signal:
        st, side = seq[min(it["i"], len(seq) - 1)]
        it["i"] += 1
        return Signal("m", st, side, 0.8, 0.8, 0.05, D("0.80"), "", {})
    monkeypatch.setattr(backtest, "evaluate", fake_eval)
    monkeypatch.setattr(backtest, "apply", lambda *a, **k: True)
    return seq


def run(md: MarketData, pol: EntryPolicy) -> tuple[list[backtest.SimTrade], list[MissedCall]]:
    missed: list[MissedCall] = []
    spec = by_id("called_edge")
    assert spec
    th = Thresholds(max_spread=D("0.30"))
    return backtest.simulate_market(md, th, Calibrator.identity(), [spec], entry=pol, missed=missed), missed


def test_fills_at_the_limit_only_after_a_dip_through_it(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP")] * 6)
    md = _market(["0.80", "0.79", "0.78", "0.76", "0.75", "0.80"])
    trades, missed = run(md, EntryPolicy("patient", D("0.03"), D("0.99"), 600, 30, 1))
    assert len(trades) == 1 and not missed
    t = trades[0]
    assert t.price == D("0.77")                  # limit = 0.80 − 0.03, filled at the limit, never better
    assert t.t == 240                            # ask 0.76 ≤ 0.77 − 1 tick; 0.78 wasn't through it
    assert t.fee == 0 and t.pnl == t.contracts - t.price * t.contracts   # maker fill: no fee


def test_cancels_when_the_call_is_downgraded_and_records_the_miss(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP"), (State.LEAN, "UP"), (State.CALLED, "UP"), (State.CALLED, "UP")])
    md = _market(["0.80", "0.79", "0.60", "0.60"], outcome="UP")
    trades, missed = run(md, EntryPolicy("patient", D("0.03"), D("0.99"), 600, 30, 1))
    assert trades == []                          # the dip came after the call weakened: no entry
    assert [(m.reason, m.win) for m in missed] == [("downgraded", True)]


def test_cancels_on_a_flip(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP"), (State.CALLED, "DOWN"), (State.CALLED, "DOWN")])
    trades, missed = run(_market(["0.80", "0.50", "0.30"], outcome="DOWN"), EntryPolicy("patient", D("0.03")))
    assert all(t.side != "UP" for t in trades)
    assert missed and missed[0].reason == "flipped" and missed[0].win is False


def test_times_out(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP")] * 5)
    trades, missed = run(_market(["0.80", "0.80", "0.80", "0.70", "0.70"]), EntryPolicy("patient", D("0.03"), max_wait_s=120))
    assert trades == [] and missed[0].reason == "timeout"


def test_price_cap_only_buys_at_or_below_the_cap(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP")] * 4)
    trades, _ = run(_market(["0.90", "0.88", "0.84", "0.80"]), EntryPolicy("patient", D("0"), D("0.85"), 600))
    assert len(trades) == 1 and trades[0].price == D("0.85")


def test_take_mode_is_unchanged(script: list[tuple[State, str | None]]) -> None:
    script.extend([(State.CALLED, "UP")] * 3)
    trades, missed = run(_market(["0.80", "0.70", "0.70"]), EntryPolicy())
    assert len(trades) == 1 and not missed
    assert trades[0].price >= D("0.80")          # buys at the ask (plus backfill haircut), doesn't wait
