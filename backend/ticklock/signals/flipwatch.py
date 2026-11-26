"""Flip watch: how likely the call is to be on the wrong side at some point before the close, which way
it is heading, and how soon it reaches the line at the current pace (DECISIONS D41).

Chance: if the distance to the price to beat moves like a random walk with no drift, the chance of
touching the line before the close is twice the chance of finishing beyond it (the reflection
principle). The model already gives the chance of finishing beyond it (1 − confidence), so

    chance of a flip ≈ min(1, 2 × (1 − confidence)).

It is an estimate. The edge research (`dips` mode, "flip check") compares it with how often the called
side's price really fell to 50¢ or below after a call, by window length and confidence.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

LOOKBACK_S = 30          # the trend compares with the reading this long ago
MIN_LOOKBACK_S = 15      # … or at least this long ago
HIGH_CHANCE = 0.35
WATCH_CHANCE = 0.20
SOON_S = 60.0


def flip_chance(conf: float) -> float:
    return 1.0 if conf <= 0.5 else min(1.0, 2.0 * (1.0 - conf))


def flip_watch(hist: Sequence[tuple[float, float, float | None]], side: str | None,
               seconds_left: float) -> dict[str, Any] | None:
    """`hist`: (second, P(UP), z) readings, oldest first. `side`: the call's side (or None: the side the
    model leans to now). z is the distance from the price to beat in σ of the close (+ = above)."""
    if not hist:
        return None
    t_now, p_now, z_now = hist[-1]
    if not math.isfinite(p_now):
        return None
    side = side or ("UP" if p_now >= 0.5 else "DOWN")
    sgn = 1.0 if side == "UP" else -1.0
    conf = p_now if side == "UP" else 1.0 - p_now
    out: dict[str, Any] = {"side": side, "conf": round(conf, 4), "chance": round(flip_chance(conf), 4),
                           "trend_30s": None, "toward": None, "eta_s": None}
    past = next((h for h in reversed(hist) if t_now - h[0] >= LOOKBACK_S), None)
    if past is None and t_now - hist[0][0] >= MIN_LOOKBACK_S:
        past = hist[0]
    if past is not None:
        dt = t_now - past[0]
        conf_then = past[1] if side == "UP" else 1.0 - past[1]
        out["trend_30s"] = round(conf - conf_then, 4)
        if z_now is not None and past[2] is not None and math.isfinite(z_now) and math.isfinite(past[2]) and dt > 0:
            ahead, ahead_then = sgn * z_now, sgn * past[2]
            rate = (ahead_then - ahead) / dt                 # σ per second toward the line (> 0)
            out["toward"] = rate > 0
            if rate > 0 and ahead > 0:
                eta = ahead / rate
                out["eta_s"] = round(eta) if eta <= seconds_left else None
    behind = conf < 0.5
    soon = out["eta_s"] is not None and out["eta_s"] <= SOON_S
    out["level"] = ("behind" if behind else "high" if out["chance"] >= HIGH_CHANCE or soon
                    else "watch" if out["chance"] >= WATCH_CHANCE or out["toward"] else "low")
    return out
