"""The honest P&L figure (CLAUDE.md rule 8), one function for every surface: the SquawkBot simulator,
the nightly gate, the Performance API and the /squawk page.

Every number comes with its sample size and a 95% interval; P&L is after fees and slippage. The caller
labels the source (BACKTEST / PAPER / LIVE) and the slice (in-sample / holdout) — this module never
mixes rows from different sources, it only summarises the rows it is given.

A row is a dict with: pnl, fee, slippage, qty, price (average entry, side terms), at_s (entry time, for
clock-hour clusters), and optionally theta, held_pnl (the same position held to resolution) and
exit_type (RESOLVED_WIN, STOP_FILLED, …).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np

from ticklock.research import stats as rs
from ticklock.research.edge.stats import cluster_mean

STOP_TYPES = ("STOP_FILLED", "STOP_FLOOR_FILLED", "STOP_FLOOR_UNFILLED")


def _ci(x: np.ndarray, groups: np.ndarray) -> dict[str, Any]:
    mean, lo, hi, _, p = cluster_mean(x, groups)
    f = (lambda v: None if not math.isfinite(v) else v)   # noqa: E731
    return {"mean": f(mean), "ci": [f(lo), f(hi)] if math.isfinite(lo) else None, "p_value": p}


def honest_pnl(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"n": 0, "net_pnl": 0.0, "wins": 0, "win_rate": None, "win_ci": None, "ev_trade": None,
                "ev_trade_ci": None, "ev_contract": None, "ev_contract_ci": None, "fees": 0.0, "slippage": 0.0,
                "max_drawdown": 0.0, "profit_factor": None, "avg_price": None, "break_even": None,
                "stops": {"n": 0, "net_vs_hold": 0.0, "saved": 0.0, "cost": 0.0}, "exit_types": {},
                "clusters": 0, "p_value": 1.0, "sharpe": None}
    rows = sorted(rows, key=lambda r: r["at_s"])
    pnl = np.asarray([float(r["pnl"]) for r in rows])
    qty = np.asarray([max(float(r["qty"]), 1e-9) for r in rows])
    groups = np.asarray([int(r["at_s"]) // 3600 for r in rows])
    wins = int((pnl > 0).sum())
    ev_t = _ci(pnl, groups)
    ev_c = _ci(pnl / qty, groups)
    gross_win, gross_loss = float(pnl[pnl > 0].sum()), float(-pnl[pnl <= 0].sum())
    price = sum(float(r["price"]) * float(r["qty"]) for r in rows) / float(qty.sum())
    theta = sum(float(r.get("theta") or 0) for r in rows) / n
    slip_c = sum(float(r.get("slippage") or 0) for r in rows) / float(qty.sum())
    # A $1 contract bought at p (+ fee + slippage) and held breaks even when it wins this often.
    break_even = min(1.0, price + theta * price * (1 - price) + slip_c)
    stops = [r for r in rows if r.get("exit_type") in STOP_TYPES and r.get("held_pnl") is not None]
    diff = [float(r["pnl"]) - float(r["held_pnl"]) for r in stops]
    saved = sum(d for d, r in zip(diff, stops, strict=True) if float(r["held_pnl"]) < 0)
    cost = sum(-d for d, r in zip(diff, stops, strict=True) if float(r["held_pnl"]) > 0)
    return {
        "n": n, "net_pnl": float(pnl.sum()), "wins": wins, "win_rate": wins / n, "win_ci": list(rs.wilson(wins, n)),
        "ev_trade": ev_t["mean"], "ev_trade_ci": ev_t["ci"], "ev_contract": ev_c["mean"], "ev_contract_ci": ev_c["ci"],
        "p_value": ev_t["p_value"], "clusters": int(np.unique(groups).shape[0]),
        "fees": sum(float(r.get("fee") or 0) for r in rows), "slippage": sum(float(r.get("slippage") or 0) for r in rows),
        "max_drawdown": rs.max_drawdown(pnl.tolist()),
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "avg_price": price, "break_even": break_even, "sharpe": rs.sharpe(pnl.tolist()),
        "stops": {"n": len(stops), "net_vs_hold": sum(diff), "saved": saved, "cost": cost},
        "exit_types": dict(Counter(str(r.get("exit_type") or "RESOLVED") for r in rows)),
    }


def equity_curve(rows: Sequence[dict[str, Any]], key: str = "pnl") -> list[list[float]]:
    """[[ms, cumulative P&L], …] in time order (closed time if present, else entry time)."""
    cum = 0.0
    out = []
    for r in sorted(rows, key=lambda r: r.get("closed_s") or r["at_s"]):
        cum += float(r[key])
        out.append([int((r.get("closed_s") or r["at_s"]) * 1000), round(cum, 4)])
    return out


def breakdown(rows: Sequence[dict[str, Any]], keys: Sequence[str]) -> list[dict[str, Any]]:
    """One line per combination of `keys` (e.g. mode × window × coin), each with n, P&L, win rate and CI."""
    buckets: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for r in rows:
        buckets.setdefault(tuple(str(r.get(k)) for k in keys), []).append(r)
    out = []
    for k, rs_ in sorted(buckets.items()):
        pnls = [float(r["pnl"]) for r in rs_]
        w = sum(1 for x in pnls if x > 0)
        out.append({**dict(zip(keys, k, strict=True)), "n": len(pnls), "pnl": sum(pnls), "wins": w,
                    "win_rate": w / len(pnls), "win_ci": list(rs.wilson(w, len(pnls))), "ev": sum(pnls) / len(pnls)})
    return out
