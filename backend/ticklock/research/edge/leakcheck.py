"""Proof that no feature can see the future.

For each decision second t of a market, every input stamped (or received) after t is replaced
with garbage, the label is flipped, and the features are recomputed. Any column that changes
could see the future. Used by tests/test_edge_no_lookahead.py and run on real markets by the job.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from typing import Any

import numpy as np

from ticklock.research.edge import dataset, features
from ticklock.research.edge.config import CHECKPOINTS, LAGS
from ticklock.research.edge.series import AssetData, MarketData


def scramble_asset(a: AssetData, t: int, rng: np.random.Generator) -> AssetData:
    """A copy of `a` in which everything that arrived after second t is garbage."""
    i = t - a.t0                                       # the row stamped t is not complete at t
    idx, avail = a.index.copy(), a.index_avail.copy()
    late = ~(avail <= t)
    idx[late] = rng.normal(1.0, 0.5, int(late.sum())) * np.nanmean(a.index)
    ex, sp, buy, sell = a.ex_mid.copy(), a.ex_spread.copy(), a.buy.copy(), a.sell.copy()
    if 0 <= i < a.n:
        m = a.n - i
        ex[:, i:] = rng.normal(1.0, 0.5, (ex.shape[0], m)) * np.nanmean(a.ex_mid)
        sp[:, i:] = rng.random((sp.shape[0], m))
        buy[i:], sell[i:] = rng.gamma(2.0, 50.0, m), rng.gamma(2.0, 50.0, m)
    pc = a.perp_close.copy()
    lp = a.perp_t + 62 > t
    pc[lp] = rng.normal(1.0, 0.5, int(lp.sum())) * (np.nanmean(a.index) if a.n else 1.0)
    return AssetData(a.asset, a.t0, idx, avail, ex, sp, buy, sell, a.perp_t.copy(), pc)


def scramble_market(md: MarketData, t: int, rng: np.random.Generator) -> MarketData:
    out = copy.deepcopy(md)
    kb = out.book_ts > t
    n = int(kb.sum())
    if n:
        out.bid_px[kb] = rng.uniform(0.01, 0.4, (n, out.bid_px.shape[1]))
        out.ask_px[kb] = rng.uniform(0.6, 0.99, (n, out.ask_px.shape[1]))
        out.bid_qty[kb] = rng.gamma(2.0, 999.0, (n, out.bid_qty.shape[1]))
        out.ask_qty[kb] = rng.gamma(2.0, 999.0, (n, out.ask_qty.shape[1]))
    kt = out.tr_ts > t
    out.tr_qty[kt] = rng.gamma(2.0, 999.0, int(kt.sum()))
    out.tr_sign[kt] = -out.tr_sign[kt]
    ks = out.sib_ts > t
    out.sib_bid[ks] = 0.01
    out.sib_ask[ks] = 0.02
    out.prior = [(tc, o if tc + 2 <= t else -o) for tc, o in out.prior]
    out.outcome = "DOWN" if md.outcome == "UP" else "UP"
    return out


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return (math.isnan(a) and math.isnan(b)) or a == b
    return bool(a == b)


def leaking_columns(md: MarketData, asset: AssetData, btc: AssetData | None, seed: int = 0,
                    build: Callable[..., list[dict[str, Any]]] = dataset.build_rows,
                    checkpoints: tuple[float, ...] = CHECKPOINTS, lags: tuple[int, ...] = LAGS) -> set[str]:
    """Columns (features and quote) whose value changed when only the future changed."""
    rng = np.random.default_rng(seed)
    cols = [*dataset.QUOTE, *features.NAMES]
    bad: set[str] = set()
    for cp in checkpoints:
        for lag in lags:
            base = build(md, asset, btc, (cp,), (lag,))
            if not base:
                continue
            t = int(base[0]["t"])
            alt = build(scramble_market(md, t, rng), scramble_asset(asset, t, rng),
                        scramble_asset(btc, t, rng) if btc is not None else None, (cp,), (lag,))
            for c in cols:
                if not _same(base[0][c], alt[0][c]):
                    bad.add(c)
    return bad
