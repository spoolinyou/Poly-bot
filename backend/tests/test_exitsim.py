"""Buy-at-the-call, sell-early replay (D64): entry bar, exit rule, slippage and fees."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ticklock.research import exitsim as ex
from ticklock.research.backtest import MarketData
from ticklock.signals.engine import State


def _md(outcome: str = "UP") -> MarketData:
    return MarketData("s", "btc", "5m", 0, 300, 2, Decimal(100), outcome, Decimal("0.0695"), "recorded")


def _pt(state: State, side: str | None, edge: float | None, ask: float | None, bid: float | None, p_up: float) -> ex.Point:
    return (state.value, state, side, edge, ask, bid, p_up)


PATH = [
    _pt(State.LEAN, "UP", 0.01, 0.60, 0.58, 0.62),
    _pt(State.CALLED, "UP", 0.03, 0.70, 0.68, 0.78),      # entry here (edge 3¢ ≥ 2¢)
    _pt(State.CALLED, "UP", 0.01, 0.92, 0.90, 0.80),      # bid 90¢ vs hold 80%: sell if margin ≤ ~9¢
    _pt(State.LOCKED, "UP", 0.01, 0.99, 0.98, 0.99),
]


def _fee(p: float) -> float:
    return 0.0695 * p * (1 - p)


def test_entry_needs_the_edge_bar() -> None:
    assert ex.trade(PATH, _md(), 0.04, None) is None                # no decision has a 4¢ edge


def test_held_to_settlement() -> None:
    r = ex.trade(PATH, _md(), 0.02, None)
    assert r is not None and not r["early"] and r["price"] == pytest.approx(0.71)
    assert r["pnl"] == pytest.approx(1 - 0.71 - _fee(0.71))


def test_sold_early_when_the_bid_beats_the_model() -> None:
    r = ex.trade(PATH, _md("DOWN"), 0.02, 0.04)
    assert r is not None and r["early"]
    assert r["pnl"] == pytest.approx(0.89 - _fee(0.89) - 0.71 - _fee(0.71))


def test_other_side_quotes_give_this_sides_bid() -> None:
    path = [PATH[1], _pt(State.CALLED, "DOWN", 0.0, 0.30, 0.25, 0.10)]   # DOWN ask 30¢ → UP bid 70¢
    assert ex._bid_for(path, 1, "UP") == pytest.approx(0.70)


def test_summary_chooses_on_train_only() -> None:
    win = {"pnl": 0.05, "early": True, "price": 0.7, "right": True}
    lose = {"pnl": -0.05, "early": False, "price": 0.7, "right": False}
    rows = [("5m", t, [win if k == 0 else lose for k in range(len(ex.GRID))]) for t in range(200)]
    rep = ex.summarise(rows, split_s=150)
    assert rep["5m"]["chosen"] == [ex.GRID[0][0], ex.GRID[0][1]]
    assert rep["5m"]["table"][0]["test"]["n"] == 50
    assert "chosen on train" in "\n".join(ex.table_lines({"windows": rep, "days": 1, "markets": 200, "split": "x"}))
