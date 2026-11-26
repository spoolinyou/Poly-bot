"""Synthetic markets with the recorder's shapes — for tests and for the job's self-check.

The simulated market is efficient by construction: the Polymarket mid is the true probability
plus noise, so nothing should beat the price on it. `planted_edge` adds a signal the price
ignores, to prove the pipeline can find one when it exists.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.special import ndtr

from ticklock.research.edge.config import AVG_WINDOW_TERM, HORIZON_S
from ticklock.research.edge.series import AssetData, MarketData


def make_asset(asset: str, t0: int, n: int, rng: np.random.Generator, price: float = 70000.0,
               sigma_rel: float = 2e-4, drift_signal: np.ndarray | None = None) -> tuple[AssetData, np.ndarray]:
    """Returns (AssetData, raw index B). `drift_signal[s]` (optional) is added to the return at s+1…"""
    r = rng.normal(0, sigma_rel, n)
    if drift_signal is not None:
        r = r + drift_signal
    b = price * np.exp(np.cumsum(r))
    cs = np.cumsum(np.insert(b, 0, 0.0))
    a = np.full(n, np.nan)
    a[59:] = (cs[60:] - cs[:-60]) / 60.0
    avail = t0 + np.arange(n) + rng.uniform(0.1, 0.7, n)
    ex = np.vstack([b * (1 + off) + rng.normal(0, price * 2e-5, n) for off in (0.0, 1e-4, -1e-4, 2e-4, -5e-5)])
    ex[3, rng.random(n) < 0.2] = np.nan                       # a quiet exchange
    spread = np.abs(rng.normal(1e-4, 2e-5, (5, n)))
    vol = rng.gamma(2.0, 1.0, n)
    tilt = np.clip(0.5 + 2000.0 * np.diff(np.log(b), prepend=math.log(b[0])), 0.05, 0.95)
    buy, sell = vol * tilt, vol * (1 - tilt)
    k = n // 60
    perp_t = t0 + 60 * np.arange(k)
    perp_close = b[np.minimum(60 * np.arange(1, k + 1), n - 1)] * (1 + rng.normal(2e-4, 5e-5, k))
    return AssetData(asset, t0, a, avail, ex, spread, buy, sell, perp_t.astype(np.int64), perp_close), b


def make_market(asset: AssetData, raw: np.ndarray, horizon: str, t_open: int, rng: np.random.Generator,
                sigma_rel: float = 2e-4, book_lag_s: int = 0, noise: float = 0.02) -> MarketData:
    """One Up/Down window. The book mid tracks the true probability each ~0.5 s. With `book_lag_s`
    the book prices off the spot of that many seconds ago — a planted, findable inefficiency."""
    w = HORIZON_S[horizon]
    t_close = t_open + w
    i_open, i_close = t_open - asset.t0, t_close - asset.t0
    o = float(asset.index[i_open - 1])
    c = float(asset.index[i_close - 1])
    outcome = "UP" if c >= o else "DOWN"
    ts = np.sort(rng.uniform(t_open - 60, t_close, int(w * 2 + 120)))
    sec = np.clip(ts.astype(int) - asset.t0, 0, raw.shape[0] - 1)
    d0 = np.maximum(t_close - 60 - ts, 0)
    sd = raw[sec] * sigma_rel * np.sqrt(d0 + AVG_WINDOW_TERM)
    p = ndtr((raw[np.maximum(sec - book_lag_s, 0)] - o) / sd)
    mid = np.clip(np.round(p + rng.normal(0, noise, ts.shape[0]), 2), 0.03, 0.97)
    m = ts.shape[0]
    half = rng.integers(1, 3, m) * 0.005
    bid, ask = np.round(mid - half, 2), np.round(mid + half + 0.005, 2)
    lv = np.arange(10) * 0.01
    bid_px = np.maximum(bid[:, None] - lv[None, :], 0.01)
    ask_px = np.minimum(ask[:, None] + lv[None, :], 0.99)
    bid_qty = rng.gamma(2.0, 150.0, (m, 10))
    ask_qty = rng.gamma(2.0, 150.0, (m, 10))
    nt = max(5, int(w / 4))
    tr_ts = np.sort(rng.uniform(t_open - 30, t_close, nt))
    tr_sign = rng.choice([-1.0, 1.0], nt)
    return MarketData(f"{asset.asset}-updown-{horizon}-{t_open}", asset.asset, horizon, t_open, t_close, o, outcome,
                      0.095, ts, bid_px, bid_qty, ask_px, ask_qty, tr_ts,
                      np.clip(rng.normal(0.5, 0.1, nt), 0.02, 0.98), rng.gamma(2.0, 20.0, nt), tr_sign)
