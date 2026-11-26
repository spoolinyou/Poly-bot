"""Phase 1 — the dataset: one row per market per checkpoint (and per lag for the decay test).

A row holds every feature as of the decision second, the cost of each side at that moment, and —
kept in separate `y_`/`x1_` columns that no feature can read — the result and the quote one
second later. Only `build_rows` touches both sides.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ticklock.research.edge import features
from ticklock.research.edge.config import CHECKPOINTS, LAGS
from ticklock.research.edge.series import NAN, AssetData, MarketData

META = ["slug", "asset", "horizon", "t_open", "t_close", "cp", "lag", "t"]
QUOTE = ["bid", "ask", "bid_size", "ask_size", "mid"]
LABEL = ["y_up", "x1_bid", "x1_ask", "y_theta_listed"]
COLUMNS = META + QUOTE + list(features.NAMES) + LABEL


def build_rows(md: MarketData, asset: AssetData, btc: AssetData | None,
               checkpoints: tuple[float, ...] = CHECKPOINTS, lags: tuple[int, ...] = LAGS) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    w = md.window_s
    for cp in checkpoints:
        t_cp = md.t_open + round(cp * w)
        for lag in lags:
            t = t_cp - lag
            if t <= md.t_open - 60:
                continue
            mv = md.view(t)
            ctx = features.Ctx(t, mv, asset.view(t), btc.view(t) if btc is not None else None)
            f = features.compute(ctx)
            q = mv.quote()
            row: dict[str, Any] = {"slug": md.slug, "asset": md.asset, "horizon": md.horizon, "t_open": md.t_open,
                                   "t_close": md.t_close, "cp": cp, "lag": lag, "t": t}
            if q:
                row.update({"bid": q[0], "ask": q[1], "bid_size": q[2], "ask_size": q[3], "mid": (q[0] + q[1]) / 2})
            else:
                row.update(dict.fromkeys(QUOTE, NAN))
            row.update(f)
            # ---- label side: nothing below may feed a feature
            row["y_up"] = 1 if md.outcome == "UP" else 0
            q1 = md.view(t + 1).quote()
            row["x1_bid"], row["x1_ask"] = (q1[0], q1[1]) if q1 else (NAN, NAN)
            row["y_theta_listed"] = md.theta
            rows.append(row)
    return rows


def fee(price: np.ndarray | float, theta: float) -> Any:
    return theta * price * (1 - price)


def assign_split(t_close: np.ndarray, train_frac: float, valid_frac: float, gap_s: int) -> np.ndarray:
    """'train' / 'valid' / 'test' / 'gap' by window end, oldest first. Boundaries are quantiles of
    the distinct end times; markets ending within `gap_s` after a boundary are dropped ('gap') so
    no window overlaps two slices."""
    ends = np.unique(t_close)
    out = np.full(t_close.shape[0], "train", dtype=object)
    if ends.shape[0] < 10:
        return out
    b1 = ends[min(math.floor(train_frac * ends.shape[0]), ends.shape[0] - 1)]
    b2 = ends[min(math.floor((train_frac + valid_frac) * ends.shape[0]), ends.shape[0] - 1)]
    out[t_close >= b1] = "valid"
    out[t_close >= b2] = "test"
    out[(t_close >= b1) & (t_close < b1 + gap_s)] = "gap"
    out[(t_close >= b2) & (t_close < b2 + gap_s)] = "gap"
    return out
