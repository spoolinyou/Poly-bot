"""Reconstructing the raw RTI between the venue's 1 s prints.

The venue's series A(s) is the 60 s mean of the raw index B, so it lags B by about
30 s in a trend. TickLock estimates B from the median mid of constituent spot
exchanges plus a basis b, fitted so that the 60 s mean of B̂ tracks A:

    b ← EWMA[ A(s) − mean(composite over [s−59, s]) ]
    B̂(s) = composite(s) + b

The tracking error (A − mean60(B̂)) is reported as a feed-quality metric and widens
the model's variance. Without spot data, B̂(t) ≈ A(t) + 29.5 · slope(A).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field


def raw_from_a(a_series: dict[int, float], t: int, lookback: int = 20) -> float | None:
    """Slope-corrected estimate of B(t) from A alone (least-squares slope over `lookback` s)."""
    xs = [s for s in range(t - lookback + 1, t + 1) if s in a_series]
    if len(xs) < 5:
        return a_series.get(t)
    ys = [a_series[s] for s in xs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den if den else 0.0
    return a_series[t] + 29.5 * slope if t in a_series else None


@dataclass
class RawIndexEstimator:
    basis_half_life_s: float = 120.0
    composite: dict[int, float] = field(default_factory=dict)     # second -> median spot mid
    basis: float | None = None
    err_var: float | None = None
    _order: deque[int] = field(default_factory=lambda: deque(maxlen=7200))

    def add_composite(self, second: int, mid: float) -> None:
        if second not in self.composite:
            self._order.append(second)
            if len(self._order) == self._order.maxlen:
                old = self._order[0]
                self.composite.pop(old, None)
        self.composite[second] = mid

    def mean60(self, second: int) -> float | None:
        vals = [self.composite[s] for s in range(second - 59, second + 1) if s in self.composite]
        if len(vals) < 50:
            return None
        return sum(vals) / len(vals)

    def update_basis(self, second: int, a_value: float) -> None:
        m = self.mean60(second)
        if m is None:
            return
        resid = a_value - m
        alpha = 1 - 0.5 ** (1 / self.basis_half_life_s)
        if self.basis is None:
            self.basis = resid
        else:
            err = resid - self.basis
            self.err_var = err * err if self.err_var is None else (1 - alpha) * self.err_var + alpha * err * err
            self.basis = (1 - alpha) * self.basis + alpha * resid

    def raw(self, second: int) -> float | None:
        if self.basis is None or second not in self.composite:
            return None
        return self.composite[second] + self.basis

    def latest(self) -> tuple[int, float] | None:
        """(second, B̂) for the newest second with spot data, or None before the basis is fitted."""
        if self.basis is None or not self._order:
            return None
        s = self._order[-1]
        return (s, self.composite[s] + self.basis) if s in self.composite else None

    def raw_past(self, start: int, end: int) -> dict[int, float]:
        if self.basis is None:
            return {}
        return {s: self.composite[s] + self.basis for s in range(start, end + 1) if s in self.composite}

    @property
    def tracking_error(self) -> float | None:
        """1-σ error of mean60(B̂) vs A, in price units (∼ error of a single B̂ × √60 bound)."""
        return math.sqrt(self.err_var) if self.err_var is not None else None
