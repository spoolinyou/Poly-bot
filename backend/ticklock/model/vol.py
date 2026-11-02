"""Volatility of the raw settlement index, estimated from the venue's own series.

The venue publishes A(s) = mean of the raw index B over [s−59, s]. Then
A(s) − A(s−1) = (B(s) − B(s−60)) / 60, so for a random walk with per-second
variance σ², Var(ΔA) = 60σ²/3600 = σ²/60, i.e. σ² = 60 · Var(ΔA).
This avoids microstructure noise in exchange mids.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class EwmaVar:
    half_life_s: float
    value: float | None = None
    n: int = 0

    def update(self, x2: float, dt_s: float = 1.0) -> None:
        alpha = 1 - 0.5 ** (dt_s / self.half_life_s)
        self.value = x2 if self.value is None else (1 - alpha) * self.value + alpha * x2
        self.n += 1


@dataclass
class IndexVol:
    """Per-second σ of the raw index (price units), blended across horizons."""

    fast: EwmaVar
    slow: EwmaVar
    floor_rel: float = 2e-6       # σ never below 0.0002% of price per second
    last_value: float | None = None
    last_second: int | None = None

    @classmethod
    def default(cls) -> IndexVol:
        return cls(EwmaVar(300.0), EwmaVar(3600.0))

    def update(self, second: int, value: float) -> None:
        if self.last_second is not None and self.last_value is not None:
            gap = second - self.last_second
            if 0 < gap <= 5:
                d = (value - self.last_value) / gap
                x2 = 60.0 * d * d
                self.fast.update(x2, gap)
                self.slow.update(x2, gap)
        self.last_second, self.last_value = second, value

    @property
    def ready(self) -> bool:
        return self.fast.n >= 120

    def sigma(self, price: float | None = None) -> float | None:
        if self.fast.value is None or self.slow.value is None:
            return None
        var = 0.5 * self.fast.value + 0.5 * self.slow.value
        # in a vol spike trust the fast estimate (never under-estimate risk)
        var = max(var, self.fast.value)
        s = math.sqrt(max(var, 0.0))
        ref = price if price is not None else self.last_value
        if ref:
            s = max(s, self.floor_rel * ref)
        return s

    def spike_ratio(self) -> float | None:
        """fast / slow volatility; > 2 signals a volatility spike."""
        if not self.fast.value or not self.slow.value:
            return None
        return math.sqrt(self.fast.value / self.slow.value)
