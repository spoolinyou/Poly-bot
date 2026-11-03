"""Statistics for honest reporting (rule 8): every win rate comes with n and a 95% CI."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from scipy import stats as st


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion."""
    if n == 0:
        return (0.0, 1.0)
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    if not probs:
        return None
    return sum((p - o) ** 2 for p, o in zip(probs, outcomes, strict=True)) / len(probs)


def reliability(probs: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> list[dict[str, float]]:
    """Reliability (calibration) chart data: predicted vs observed per probability bin."""
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if (lo <= p < hi) or (b == bins - 1 and p == 1.0)]
        if not idx:
            continue
        n = len(idx)
        wins = sum(outcomes[i] for i in idx)
        lo_ci, hi_ci = wilson(wins, n)
        out.append({"bin_lo": lo, "bin_hi": hi, "predicted": sum(probs[i] for i in idx) / n,
                    "observed": wins / n, "n": n, "ci_lo": lo_ci, "ci_hi": hi_ci})
    return out


def mean_pvalue_positive(pnls: Sequence[float]) -> float:
    """One-sided t-test p-value for mean P&L > 0."""
    n = len(pnls)
    if n < 3:
        return 1.0
    mean = sum(pnls) / n
    var = sum((x - mean) ** 2 for x in pnls) / (n - 1)
    if var <= 0:
        return 0.0 if mean > 0 else 1.0
    t = mean / math.sqrt(var / n)
    return float(st.t.sf(t, n - 1))


def benjamini_hochberg(pvalues: dict[str, float], q: float = 0.10) -> dict[str, bool]:
    """FDR control across candidate strategies (multiple testing correction)."""
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    passed: dict[str, bool] = {k: False for k in pvalues}
    cutoff_rank = 0
    for rank, (_, p) in enumerate(items, start=1):
        if p <= q * rank / m:
            cutoff_rank = rank
    for rank, (k, _) in enumerate(items, start=1):
        passed[k] = rank <= cutoff_rank
    return passed


def sharpe(returns: Sequence[float]) -> float | None:
    n = len(returns)
    if n < 2:
        return None
    mu = sum(returns) / n
    sd = math.sqrt(sum((r - mu) ** 2 for r in returns) / (n - 1))
    return mu / sd if sd > 0 else None


def sortino(returns: Sequence[float]) -> float | None:
    n = len(returns)
    if n < 2:
        return None
    mu = sum(returns) / n
    downside = [min(0.0, r) ** 2 for r in returns]
    dd = math.sqrt(sum(downside) / n)
    return mu / dd if dd > 0 else None


def deflated_sharpe(sr: float, n_obs: int, n_trials: int, skew: float = 0.0, kurt: float = 3.0,
                    sr_var_across_trials: float | None = None) -> float:
    """Probability the true Sharpe > 0 after accounting for the number of strategies tried
    (Bailey & López de Prado, 2014). Returns a probability in [0, 1]."""
    if n_obs < 3:
        return 0.0
    emc = 0.5772156649
    var = sr_var_across_trials if sr_var_across_trials is not None else 1.0 / n_obs
    n_trials = max(1, n_trials)
    sr0 = math.sqrt(var) * ((1 - emc) * st.norm.ppf(1 - 1 / n_trials) + emc * st.norm.ppf(1 - 1 / (n_trials * math.e))) \
        if n_trials > 1 else 0.0
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr))
    return float(st.norm.cdf((sr - sr0) * math.sqrt(n_obs - 1) / denom))


def max_drawdown(pnls: Sequence[float], start: float = 0.0) -> float:
    peak, eq, mdd = start, start, 0.0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return mdd


@dataclass
class TradeStats:
    n: int
    wins: int
    win_rate: float | None
    win_ci: tuple[float, float]
    pnl: float
    avg_win: float | None
    avg_loss: float | None
    expectancy: float | None
    profit_factor: float | None
    max_drawdown: float
    sharpe: float | None
    sortino: float | None
    fees: float
    slippage: float
    p_value: float

    def as_dict(self) -> dict[str, object]:
        return {**self.__dict__, "win_ci": list(self.win_ci)}


def trade_stats(pnls: Sequence[float], fees: Sequence[float] = (), slippage: Sequence[float] = (),
                returns: Sequence[float] | None = None) -> TradeStats:
    n = len(pnls)
    wins = sum(1 for x in pnls if x > 0)
    w = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gross_win, gross_loss = sum(w), -sum(losses)
    rets = list(returns) if returns is not None else list(pnls)
    return TradeStats(
        n=n, wins=wins, win_rate=wins / n if n else None, win_ci=wilson(wins, n), pnl=sum(pnls),
        avg_win=sum(w) / len(w) if w else None, avg_loss=sum(losses) / len(losses) if losses else None,
        expectancy=sum(pnls) / n if n else None,
        profit_factor=(gross_win / gross_loss) if gross_loss > 0 else (math.inf if gross_win > 0 else None),
        max_drawdown=max_drawdown(pnls), sharpe=sharpe(rets), sortino=sortino(rets), fees=sum(fees),
        slippage=sum(slippage), p_value=mean_pvalue_positive(pnls),
    )
