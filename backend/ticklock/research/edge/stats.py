"""Small statistics used by the edge research: a fast logistic fit with cluster-robust errors,
cluster-aware intervals for a mean and a share, and trade P&L per contract."""

from __future__ import annotations

import math

import numpy as np
from scipy import stats as st

from ticklock.research.stats import wilson

NAN = float("nan")


def logit(p: np.ndarray | float) -> np.ndarray:
    q = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    return np.log(q / (1 - q))


def sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def fit_logit(x: np.ndarray, y: np.ndarray, ridge: float = 1e-6, penal: np.ndarray | None = None,
              iters: int = 50, offset: np.ndarray | None = None) -> np.ndarray:
    """Logistic regression by Newton's method. `x` already holds the intercept column.
    `penal` (per-column L2 weights) overrides the tiny default ridge; `offset` is added to the
    linear predictor with a fixed coefficient of 1."""
    n, k = x.shape
    lam = np.full(k, ridge) if penal is None else penal
    off = np.zeros(n) if offset is None else offset
    b = np.zeros(k)
    for _ in range(iters):
        p = sigmoid(x @ b + off)
        w = np.maximum(p * (1 - p), 1e-9)
        g = x.T @ (y - p) - lam * b
        h = (x * w[:, None]).T @ x + np.diag(lam)
        try:
            step = np.linalg.solve(h, g)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(h, g, rcond=None)[0]
        b = b + step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return b


def cluster_cov(x: np.ndarray, y: np.ndarray, b: np.ndarray, groups: np.ndarray) -> np.ndarray:
    """Sandwich covariance of a logistic fit, clustered by `groups` (rows in one cluster are not
    independent: the four coins in one quarter-hour, the checkpoints of one market)."""
    p = sigmoid(x @ b)
    w = np.maximum(p * (1 - p), 1e-9)
    bread = np.linalg.pinv((x * w[:, None]).T @ x)
    score = x * (y - p)[:, None]
    _, inv = np.unique(groups, return_inverse=True)
    g = int(inv.max()) + 1
    sums = np.zeros((g, x.shape[1]))
    np.add.at(sums, inv, score)
    meat = sums.T @ sums
    adj = g / (g - 1) if g > 1 else 1.0
    return adj * bread @ meat @ bread


def coef_z(x: np.ndarray, y: np.ndarray, groups: np.ndarray, col: int = -1) -> tuple[float, float, float]:
    """(coefficient, cluster-robust z, two-sided p) of one column of a logistic fit."""
    if x.shape[0] < x.shape[1] + 20 or float(np.std(x[:, col])) == 0.0:
        return NAN, NAN, NAN
    b = fit_logit(x, y)
    v = cluster_cov(x, y, b, groups)[col, col]
    if not (v > 0):
        return float(b[col]), NAN, NAN
    z = float(b[col] / math.sqrt(v))
    g = int(np.unique(groups).shape[0])
    # few clusters: a t distribution, like every other interval here (the normal is too confident)
    return float(b[col]), z, float(2 * st.t.sf(abs(z), g - 1)) if g > 1 else NAN


def logloss(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    q = np.clip(p, 1e-6, 1 - 1e-6)
    return -(y * np.log(q) + (1 - y) * np.log(1 - q))


def cluster_mean(x: np.ndarray, groups: np.ndarray) -> tuple[float, float, float, float, float]:
    """(mean, CI low, CI high, standard error, one-sided p for mean > 0) with cluster-robust error."""
    n = x.shape[0]
    if n == 0:
        return NAN, NAN, NAN, NAN, 1.0
    mean = float(x.mean())
    _, inv = np.unique(groups, return_inverse=True)
    g = int(inv.max()) + 1
    if g < 3:
        return mean, NAN, NAN, NAN, 1.0
    sums = np.zeros(g)
    np.add.at(sums, inv, x - mean)
    se = math.sqrt(g / (g - 1) * float((sums ** 2).sum())) / n
    if se == 0:
        return mean, mean, mean, 0.0, 0.0 if mean > 0 else 1.0
    tc = float(st.t.ppf(0.975, g - 1))
    return mean, mean - tc * se, mean + tc * se, se, float(st.t.sf(mean / se, g - 1))


def share_ci(wins: np.ndarray, groups: np.ndarray) -> tuple[float, float, float]:
    """(share, low, high): Wilson interval on an effective sample size that shrinks when rows in a
    cluster move together."""
    n = wins.shape[0]
    if n == 0:
        return NAN, 0.0, 1.0
    p = float(wins.mean())
    _, _, _, se, _ = cluster_mean(wins.astype(float), groups)
    if not math.isfinite(se):
        return p, 0.0, 1.0          # under three clusters: nothing can be said about the spread
    iid = math.sqrt(p * (1 - p) / n) if 0 < p < 1 else 0.0
    deff = max(1.0, (se / iid) ** 2) if iid > 0 and math.isfinite(se) else 1.0
    n_eff = max(1.0, n / deff)
    lo, hi = wilson(round(p * n_eff), max(1, round(n_eff)))
    return p, lo, hi


def pnl_per_contract(win: np.ndarray, cost: np.ndarray, theta: float, slippage: float) -> np.ndarray:
    """Profit per $1 contract bought at `cost` + slippage, taker fee included, held to settlement."""
    paid = np.minimum(cost + slippage, 1.0)       # a 99c quote plus 1c slippage costs the full dollar
    return win.astype(float) - paid - theta * paid * (1 - paid)


def worst_streak(win: np.ndarray) -> int:
    worst = cur = 0
    for w in win:
        cur = 0 if w else cur + 1
        worst = max(worst, cur)
    return worst
