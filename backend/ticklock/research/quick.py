"""Quick backtest from the dashboard: the live settings and a candidate side by side on the
same recent settled markets.

Uses the production calibration (no refit) and the same simulator as research, so a difference
between the two columns comes only from the settings. Both columns see the same markets, so a
difference that sits inside the confidence intervals is noise, not an improvement. Results are
labelled "backtest" and never mixed with paper or live (CLAUDE.md rule 8).
"""

from __future__ import annotations

import math
import time
from typing import Any

from ticklock.config_schema import RuntimeSettings
from ticklock.model.calibration import Calibrator
from ticklock.research import backtest, stats
from ticklock.research.calls import summarize
from ticklock.strategies import specs_for

# What the simulator reflects; everything else is listed as "not simulated" on the page.
SIMULATED = {"thresholds.lean", "thresholds.called", "thresholds.called_exit", "thresholds.locked_confidence",
             "thresholds.locked_sigma", "thresholds.min_edge", "thresholds.max_spread", "thresholds.called_size_fraction",
             "windows", "strategy_params"}
MAX_MARKETS = 2500


def strategy_stats(trades: list[backtest.SimTrade]) -> dict[str, Any]:
    n = len(trades)
    pnls = [float(t.pnl) for t in trades]
    wins = sum(1 for t in trades if t.win)
    out: dict[str, Any] = {"n": n, "wins": wins, "win_rate": wins / n if n else None,
                           "win_ci": list(stats.wilson(wins, n)) if n else None,
                           "pnl": round(sum(pnls), 4), "fees": round(sum(float(t.fee) for t in trades), 4),
                           "slippage": round(sum(float(t.slippage) for t in trades), 4),
                           "ev": sum(pnls) / n if n else None, "ev_ci": None,
                           "max_drawdown": round(stats.max_drawdown(pnls), 4) if pnls else 0.0,
                           "avg_price": sum(float(t.price) for t in trades) / n if n else None,
                           "avg_confidence": sum(t.p_entry for t in trades) / n if n else None,
                           "avg_entry_frac": None}
    if n >= 2:
        mean = out["ev"]
        sd = math.sqrt(sum((x - mean) ** 2 for x in pnls) / (n - 1))
        half = 1.96 * sd / math.sqrt(n)
        out["ev_ci"] = [mean - half, mean + half]
    return out


def run_side(markets: list[backtest.MarketData], settings: RuntimeSettings, cal: Calibrator) -> dict[str, Any]:
    th = settings.thresholds
    specs = specs_for(settings)
    sib = backtest.sibling_index(markets, th)
    by_slug = {md.slug: md for md in markets}
    trades: list[backtest.SimTrade] = []
    ledger: list[dict[str, Any]] = []
    for md in markets:
        if md.horizon not in settings.windows:
            continue
        trades += backtest.simulate_market(md, th, cal, specs, sib, None, ledger)
    per = {}
    for spec in specs:
        ts = [t for t in trades if t.strategy == spec.id]
        st = strategy_stats(ts)
        fr = [(t.t - by_slug[t.slug].open_s) / max(1, by_slug[t.slug].close_s - by_slug[t.slug].open_s) for t in ts]
        st["avg_entry_frac"] = sum(fr) / len(fr) if fr else None
        per[spec.id] = {"name": spec.name, "params": spec.params, **st}
    return {"strategies": per, "calls": summarize(ledger), "markets": len(ledger)}


def compare(markets: list[backtest.MarketData], current: RuntimeSettings, candidate: RuntimeSettings,
            calibration: dict[str, Any] | None, changed: list[str]) -> dict[str, Any]:
    t0 = time.monotonic()
    markets = sorted(markets, key=lambda x: x.close_s)[-MAX_MARKETS:]
    cal = Calibrator.from_points(calibration) if calibration else Calibrator.identity()
    out = {"current": run_side(markets, current, cal), "candidate": run_side(markets, candidate, cal)}
    span = [min(m.open_s for m in markets), max(m.close_s for m in markets)] if markets else None
    return {**out, "n_markets": len(markets),
            "fidelity": {"recorded": sum(1 for m in markets if m.fidelity == "recorded"),
                         "backfill": sum(1 for m in markets if m.fidelity == "backfill")},
            "span": span, "changed": changed,
            "not_simulated": [p for p in changed if p not in SIMULATED and not p.startswith("strategy_params")],
            "elapsed_s": round(time.monotonic() - t0, 1),
            "label": "backtest (same recent settled markets for both columns; production calibration, no refit)",
            "caveats": ["Each trade risks a fixed $5, so sizing presets and loss limits aren't reflected.",
                        "Differences inside the 95% intervals are noise.",
                        "Recorded markets use our book snapshots; others use the venue's 1-minute prices "
                        "with a latency haircut (no depth)."]}


SWEEP_GRID = {"max_frac_elapsed": (0.25, 0.5), "min_confidence": (0.6, 0.7, 0.8), "min_edge": (0.02, 0.04, 0.06)}
MIN_HOLDOUT_TRADES = 50


def sweep(markets: list[backtest.MarketData], current: RuntimeSettings, calibration: dict[str, Any] | None,
          dev_frac: float = 0.7) -> dict[str, Any]:
    """Try a grid of Early-value settings. Pick on the older markets (development), judge only on
    the newer ones (holdout), correct for trying many settings (BH-FDR and deflated Sharpe).
    A setting is recommended only if it still makes money on the holdout after those checks."""
    import itertools

    from ticklock.strategies import StrategySpec
    t0 = time.monotonic()
    ms = sorted(markets, key=lambda x: x.close_s)[-MAX_MARKETS:]
    cut = int(len(ms) * dev_frac)
    dev, hold = ms[:cut], ms[cut:]
    if dev and hold:
        hold = [m for m in hold if m.open_s >= dev[-1].close_s]          # no overlap with development
    cal = Calibrator.from_points(calibration) if calibration else Calibrator.identity()
    th = current.thresholds
    combos = [dict(zip(SWEEP_GRID, v, strict=True)) for v in itertools.product(*SWEEP_GRID.values())]
    specs = [StrategySpec(f"early_edge@{i}", "Early value", 1, "", c) for i, c in enumerate(combos)]

    def run(part: list[backtest.MarketData]) -> dict[str, list[backtest.SimTrade]]:
        sib = backtest.sibling_index(part, th)
        out: dict[str, list[backtest.SimTrade]] = {s.id: [] for s in specs}
        for md in part:
            if md.horizon in current.windows:
                for t in backtest.simulate_market(md, th, cal, specs, sib):
                    out[t.strategy].append(t)
        return out

    dev_t, hold_t = run(dev), run(hold)
    rows: list[dict[str, Any]] = []
    for s in specs:
        d, h = strategy_stats(dev_t[s.id]), strategy_stats(hold_t[s.id])
        hs = stats.trade_stats([float(t.pnl) for t in hold_t[s.id]], returns=[float(t.pnl) / 5 for t in hold_t[s.id]])
        rows.append({"id": s.id, "params": s.params, "dev": d, "holdout": h, "p_value": hs.p_value,
                     "sharpe": hs.sharpe})
    fdr = stats.benjamini_hochberg({r["id"]: r["p_value"] for r in rows}, q=0.10)
    sharpes = [r["sharpe"] for r in rows if r["sharpe"] is not None]
    var_sr = (sum((x - sum(sharpes) / len(sharpes)) ** 2 for x in sharpes) / max(1, len(sharpes) - 1)) \
        if len(sharpes) > 1 else None
    for r in rows:
        r["fdr_pass"] = fdr[r["id"]]
        r["deflated_sharpe_prob"] = stats.deflated_sharpe(r["sharpe"] or 0.0, r["holdout"]["n"], len(rows),
                                                          sr_var_across_trials=var_sr)
        r["passes"] = (r["holdout"]["n"] >= MIN_HOLDOUT_TRADES and (r["holdout"]["ev"] or 0) > 0
                       and r["fdr_pass"] and r["deflated_sharpe_prob"] >= 0.95)
    picked = max((r for r in rows if r["dev"]["n"] >= 30), key=lambda r: r["dev"]["ev"] or -1e9, default=None)
    passing = [r for r in rows if r["passes"]]
    best = max(passing, key=lambda r: r["holdout"]["ev"] or -1e9, default=None)
    return {"kind": "sweep", "rows": rows, "picked_on_dev": picked["id"] if picked else None,
            "recommended": best, "n_dev": len(dev), "n_holdout": len(hold), "n_trials": len(rows),
            "elapsed_s": round(time.monotonic() - t0, 1),
            "label": "backtest sweep: choose on older markets, judge on newer ones (holdout)",
            "verdict": (f"{len(passing)} setting(s) passed on the holdout after multiple-testing checks"
                        if passing else "No setting passed on the holdout after multiple-testing checks — "
                                        "keep the current settings and collect more data."),
            "caveats": [f"Needs ≥ {MIN_HOLDOUT_TRADES} holdout trades, positive EV after fees and slippage, "
                        "BH-FDR q=0.10 and deflated-Sharpe ≥ 95%.",
                        "A pass here is still a backtest: it goes to paper trading before any live use."]}
