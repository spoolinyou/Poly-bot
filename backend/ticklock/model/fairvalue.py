"""Fair value of an Up/Down window: P(close statistic ≥ price to beat).

Settlement (rules template, verified): Up iff C ≥ O, where O and C are the
60-sample averages of the raw RTI over the minute before the window's open and
close, rounded to `decimals` (ties settle Up). The venue's 1 s series A(s) is the
rolling average itself, so O = A(T0−1) and C = A(T1−1).

Model (raw index B as a driftless random walk with per-second σ):

* t ≥ T1−1            C is known.
* T1−60 ≤ t < T1−1    m = T1−1−t future seconds remain in C's window:
                      C = A(t) + (Σ future B − Σ dropped B) / 60
                      E[C] = A(t) + (m·B̂(t) − Σ dropped B̂) / 60
                      Var[C] = σ²·m(m+1)(2m+1) / (6·3600) + estimation error
* t < T1−60           C is the mean of 60 future seconds starting d0 = T1−60−t from now:
                      E[C] = B̂(t),  Var[C] = σ²·(d0 + 19.503) + ε²

B̂ is the raw-index estimate (spot composite + basis, or a slope-corrected A).
Tails: Student-t with ν degrees of freedom, scaled to the model variance.
Everything here is the uncalibrated baseline; research fits calibration on top.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from scipy import stats

# (1/3600) · Σ_{k,l=0}^{59} min(k, l)
_AVG_WINDOW_TERM = (59 * 60 * 119) / 6 / 3600   # 19.5028


@dataclass(frozen=True)
class FairValueInputs:
    now_s: float                       # current time, seconds (float)
    open_s: int                        # T0 (window start), unix seconds
    close_s: int                       # T1 (window end), unix seconds
    decimals: int
    price_to_beat: Decimal | None      # stamped O (None until the venue stamps it)
    a_series: dict[int, float]         # venue 1 s values A(s) by second (recent)
    raw_now: float | None              # B̂(t): current raw index estimate
    raw_past: dict[int, float]         # B̂(s) for recent seconds (for the dropped part)
    sigma: float                       # per-second σ of B, price units
    est_error: float = 0.0             # 1-σ error of B̂ (price units)
    tail_nu: float = 5.0


@dataclass
class FairValue:
    p_up: float
    mean_close: float | None
    sd_close: float | None
    open_value: float | None
    open_source: str                   # stamped | observed | unknown
    z: float | None                    # (E[C] − O) / sd
    phase: str                         # pre_open | open_unknown | running | final_minute | settled
    seconds_left: float
    inputs: dict[str, Any] = field(default_factory=dict)

    @property
    def side(self) -> str:
        return "UP" if self.p_up >= 0.5 else "DOWN"

    @property
    def confidence(self) -> float:
        return max(self.p_up, 1 - self.p_up)


def _t_cdf(x: float, nu: float) -> float:
    """CDF of a unit-variance Student-t (variance-matched scaling)."""
    if nu > 200:
        return float(stats.norm.cdf(x))
    scale = math.sqrt((nu - 2) / nu)
    return float(stats.t.cdf(x / scale, nu))


def latest_second(a_series: dict[int, float]) -> int | None:
    return max(a_series) if a_series else None


def fair_value(inp: FairValueInputs) -> FairValue:
    t_obs = latest_second(inp.a_series)
    seconds_left = inp.close_s - inp.now_s
    half_tick = 0.5 * 10 ** (-inp.decimals)

    # ---- the open value O
    if inp.price_to_beat is not None:
        o_val, o_src = float(inp.price_to_beat), "stamped"
    elif t_obs is not None and t_obs >= inp.open_s - 1 and (inp.open_s - 1) in inp.a_series:
        o_val, o_src = inp.a_series[inp.open_s - 1], "observed"
    else:
        o_val, o_src = None, "unknown"

    base = {"t_obs": t_obs, "sigma": inp.sigma, "raw_now": inp.raw_now, "o_src": o_src}

    if o_val is None:
        # Before the open minute completes, Up vs Down is a coin flip plus the tie rule.
        return FairValue(0.5, None, None, None, o_src, None,
                         "pre_open" if inp.now_s < inp.open_s else "open_unknown", seconds_left, base)

    threshold = o_val - half_tick           # round(C) ≥ O  ⇔  C ≥ O − half tick (ties → Up)

    # ---- the close value C
    if t_obs is not None and t_obs >= inp.close_s - 1 and (inp.close_s - 1) in inp.a_series:
        c = inp.a_series[inp.close_s - 1]
        p = 1.0 if c >= threshold else 0.0
        return FairValue(p, c, 0.0, o_val, o_src, None, "settled", seconds_left, base)

    sigma = max(inp.sigma, 1e-12)
    if t_obs is None:
        return FairValue(0.5, None, None, o_val, o_src, None, "running", seconds_left,
                         {**base, "why": "no index data"})
    raw_now = inp.raw_now if inp.raw_now is not None else inp.a_series[t_obs]

    if t_obs >= inp.close_s - 60:
        m = inp.close_s - 1 - t_obs                               # future seconds in C's window
        dropped = range(t_obs - 59, t_obs - 59 + m)              # seconds leaving the window
        # Without a spot reconstruction, B(s) ≈ A(s + 30) (the 60 s mean centred on s).
        dropped_vals = [inp.raw_past.get(s, inp.a_series.get(min(s + 30, t_obs), raw_now)) for s in dropped]
        mean_c = inp.a_series[t_obs] + (m * raw_now - sum(dropped_vals)) / 60.0
        var_c = sigma ** 2 * m * (m + 1) * (2 * m + 1) / (6 * 3600) \
            + (m * m + m) * inp.est_error ** 2 / 3600
        phase = "final_minute"
    else:
        d0 = inp.close_s - 60 - t_obs
        mean_c = raw_now
        var_c = sigma ** 2 * (d0 + _AVG_WINDOW_TERM) + inp.est_error ** 2
        phase = "running"

    sd = math.sqrt(max(var_c, 1e-18))
    z = (mean_c - threshold) / sd
    p_up = _t_cdf(z, inp.tail_nu)
    p_up = min(max(p_up, 1e-6), 1 - 1e-6)
    return FairValue(p_up, mean_c, sd, o_val, o_src, z, phase, seconds_left,
                     {**base, "mean_close": mean_c, "sd_close": sd, "threshold": threshold})
