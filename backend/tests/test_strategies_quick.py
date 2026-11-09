"""Early-value strategy, tunable strategy parameters, and the dashboard's quick backtest."""

from __future__ import annotations

from decimal import Decimal

from ticklock.config_schema import RuntimeSettings
from ticklock.model.calibration import Calibrator
from ticklock.research import backtest, quick
from ticklock.signals.engine import Signal, State
from ticklock.strategies import EntryContext, decide, may_enter, specs_for


def sig(state: State, side: str | None, conf: float, edge: float | None) -> Signal:
    return Signal("m", state, side, conf, conf if side == "UP" else 1 - conf, edge, Decimal("0.5"), "", {})


def ctx(s: Signal, seconds_left: float, window_s: int = 900) -> EntryContext:
    return EntryContext(s, "15m", seconds_left, window_s, False, None, None, None, None)


def test_early_value_enters_early_on_confidence_and_edge_only() -> None:
    spec = next(s for s in specs_for(RuntimeSettings()) if s.id == "early_edge")
    assert decide(spec, ctx(sig(State.LEAN, "UP", 0.70, 0.06), 700), 0.5) is not None      # 22% elapsed
    assert decide(spec, ctx(sig(State.LEAN, "UP", 0.70, 0.06), 300), 0.5) is None          # 67% elapsed: too late
    assert decide(spec, ctx(sig(State.LEAN, "UP", 0.60, 0.06), 700), 0.5) is None          # not sure enough
    assert decide(spec, ctx(sig(State.LEAN, "UP", 0.70, 0.01), 700), 0.5) is None          # edge too thin
    assert decide(spec, ctx(sig(State.NO_TRADE_RISK, "UP", 0.70, 0.06), 700), 0.5) is None  # risk blocks every strategy
    assert not may_enter(sig(State.HALTED, "UP", 0.9, 0.1))


def test_existing_strategies_still_need_called_or_locked() -> None:
    spec = next(s for s in specs_for(RuntimeSettings()) if s.id == "called_edge")
    assert decide(spec, ctx(sig(State.LEAN, "UP", 0.70, 0.06), 700), 0.5) is None
    assert decide(spec, ctx(sig(State.CALLED, "UP", 0.80, 0.06), 700), 0.5) is not None


def test_strategy_parameters_come_from_the_settings() -> None:
    rs = RuntimeSettings.model_validate({"strategy_params": {"early_edge_min_confidence": 0.8,
                                                             "late_window_max_frac_left": 0.2}})
    specs = {s.id: s for s in specs_for(rs)}
    assert specs["early_edge"].params["min_confidence"] == 0.8
    assert specs["late_window"].params["max_frac_left"] == 0.2


def drifting_market(slug: str, up: bool = True) -> backtest.MarketData:
    """15-minute market, backfill fidelity: the index drifts steadily, the market price sits at 50¢."""
    open_s = 1_800_000_000 - 1_800_000_000 % 60
    close_s = open_s + 900
    ptb = Decimal("100.00")
    step = 0.05 if up else -0.05
    a_hist: dict[int, float] = {}
    for k in range(-130, 16):                       # minute marks from 2 h before to the close
        t = open_s + k * 60 + 59
        drift = max(0, k) * step * 4
        a_hist[t] = 100.0 + drift + (0.02 if k % 2 else -0.02)
    snaps = [backtest.Snapshot(open_s + k * 60 + 59, a_hist[open_s + k * 60 + 59], Decimal("0.51"), Decimal("0.49"))
             for k in range(0, 15)]
    md = backtest.MarketData(slug, "btc", "15m", open_s, close_s, 2, ptb, "UP" if up else "DOWN", Decimal("0.0695"),
                             "backfill", snaps, a_hist)
    return md


def test_simulation_fills_the_ledger_and_early_value_trades_early() -> None:
    md = drifting_market("drift-up")
    rows: list[dict] = []
    trades = backtest.simulate_market(md, RuntimeSettings().thresholds, Calibrator.identity(),
                                      specs_for(RuntimeSettings()), None, None, rows)
    early = [t for t in trades if t.strategy == "early_edge"]
    assert early and early[0].side == "UP" and early[0].win
    assert (early[0].t - md.open_s) / 900 <= 0.5
    assert rows and rows[0]["reads"]["final"]["right"] is True and "cp50" in rows[0]["reads"]


def test_quick_compare_runs_both_settings_on_the_same_markets() -> None:
    markets = [drifting_market(f"m{i}", up=i % 2 == 0) for i in range(6)]
    cur = RuntimeSettings()
    cand = RuntimeSettings.model_validate({"strategy_params": {"early_edge_max_frac_elapsed": 0.05},
                                           "sizing": {"preset": "aggressive"}})
    out = quick.compare(markets, cur, cand, None, ["strategy_params.early_edge_max_frac_elapsed", "sizing.preset"])
    assert out["n_markets"] == 6 and out["current"]["markets"] == out["candidate"]["markets"] == 6
    assert out["current"]["strategies"]["early_edge"]["n"] > out["candidate"]["strategies"]["early_edge"]["n"]
    assert out["not_simulated"] == ["sizing.preset"]
    st = out["current"]["strategies"]["early_edge"]
    assert st["win_ci"] and st["ev"] is not None and "avg_entry_frac" in st
    assert any(t["type"] == "final" for t in out["current"]["calls"]["types"])


def test_sweep_picks_on_development_and_judges_on_holdout() -> None:
    markets = []
    for i in range(20):
        md = drifting_market(f"s{i}", up=i % 3 != 0)
        shift = i * 900
        md.open_s += shift
        md.close_s += shift
        md.a_hist = {t + shift: v for t, v in md.a_hist.items()}
        for s in md.snapshots:
            s.t += shift
        markets.append(md)
    out = quick.sweep(markets, RuntimeSettings(), None)
    assert out["n_trials"] == 18 and out["n_dev"] == 14 and out["n_holdout"] == 6
    assert all({"dev", "holdout", "fdr_pass", "deflated_sharpe_prob", "passes"} <= set(r) for r in out["rows"])
    # 6 holdout markets can never reach the 50-trade bar, so nothing may be recommended
    assert out["recommended"] is None and out["verdict"].startswith("No setting passed")
