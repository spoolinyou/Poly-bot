"""Probability calibration: raw model p → calibrated p (isotonic, fitted in research).

Stored as monotone (p_raw, p_cal) knots per horizon; applied by linear interpolation.
Until research has enough resolved windows the map is the identity.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Calibrator:
    knots: dict[str, list[tuple[float, float]]] = field(default_factory=dict)   # horizon -> knots ("*" = all)
    version: str | None = None

    @classmethod
    def identity(cls) -> Calibrator:
        return cls({}, None)

    @classmethod
    def from_points(cls, points: dict[str, Any], version: str | None = None) -> Calibrator:
        knots: dict[str, list[tuple[float, float]]] = {}
        for h, pts in points.items():
            clean = sorted((float(a), float(b)) for a, b in pts)
            # enforce monotonicity
            mono: list[tuple[float, float]] = []
            for a, b in clean:
                if mono and b < mono[-1][1]:
                    b = mono[-1][1]
                mono.append((a, b))
            if len(mono) >= 2:
                knots[h] = mono
        return cls(knots, version)

    def apply(self, p: float, horizon: str = "*") -> float:
        pts = self.knots.get(horizon) or self.knots.get("*")
        if not pts:
            return p
        xs = [a for a, _ in pts]
        if p <= xs[0]:
            return pts[0][1]
        if p >= xs[-1]:
            return pts[-1][1]
        i = bisect_left(xs, p)
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        if x1 == x0:
            return y1
        return y0 + (y1 - y0) * (p - x0) / (x1 - x0)
