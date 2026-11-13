"""Threshold sweep: honest statistics and no peeking at the holdout."""

from __future__ import annotations

from decimal import Decimal

from ticklock.research import sweep
from ticklock.research.backtest import SimTrade


def _trade(win: bool, price: str = "0.80") -> SimTrade:
    px = Decimal(price)
    qty = Decimal("6")
    fee = Decimal("0.05")
    pnl = (qty if win else Decimal(0)) - px * qty - fee
    return SimTrade("called_edge", "s", "btc", "15m", 0, "UP", "CALLED", 0.8, px, qty, fee, Decimal(0), pnl, win, "backfill")


def test_pooled_return_includes_fees_and_has_a_ci() -> None:
    trades = [_trade(True)] * 8 + [_trade(False)] * 2
    s = sweep.summarize(trades)
    staked = 10 * (0.80 * 6 + 0.05)
    expected = (8 * 6 - staked) / staked
    assert abs(s["return_per_dollar"] - expected) < 1e-9
    lo, hi = s["return_ci95"]
    assert lo <= s["return_per_dollar"] <= hi
    assert s["fees_usd"] > 0 and s["fees_and_slippage_included"]
    assert s["n"] == 10 and s["win_ci95"][0] < 0.8 < s["win_ci95"][1]


def test_empty_and_single_trade_have_unbounded_ci() -> None:
    assert sweep.summarize([])["return_ci95"] == [float("-inf"), float("inf")]
    lo, hi = sweep.summarize([_trade(True)])["return_ci95"]
    assert lo == float("-inf") and hi == float("inf")


def test_grid_respects_hard_floors() -> None:
    from ticklock import hard_rules
    from ticklock.config_schema import Thresholds
    for cfg in sweep.grid():
        th = cfg.thresholds(Thresholds())          # validators raise if a floor or ordering breaks
        assert th.min_edge >= hard_rules.MIN_EDGE_FLOOR
        assert th.called_exit <= th.called


def test_sweep_never_selects_below_min_trades() -> None:
    out = sweep.sweep([], workers=1, configs=sweep.grid()[:2])
    for b in out["best"].values():
        assert b["config"] is None
    assert out["kind"] == "backtest"
