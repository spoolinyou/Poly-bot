"""The Engine's spot-reconstructed raw index, rebuilt from the recording for the nightly replay (D76).

Live (engine/runner.py, model/rawindex.py): every second the median mid of the spot exchanges that quoted
within the last 3 s (at least two of them) goes into the asset's RawIndexEstimator, and every index print
A(s) updates its basis b ← EWMA(A(s) − mean of the composite over [s−59, s]), half-life 120 s, when at least
50 of those 60 seconds have a composite. B̂(t) = composite(t) + b, and its tracking error widens the model's
variance. `feed_lag` trades the gap between that spot fair value and the index-only one, so the replay
needs B̂ at each decision: the same arithmetic runs here once per asset over the recorded span.

The recorder wrote every exchange's quote once a second (if under 5 s old) to `spot_ticks`, so the
composite of each second is recomputed in SQL from those rows, keeping only quotes under 3 s old.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from sqlalchemy import text

if TYPE_CHECKING:
    from ticklock.research.backtest import MarketData

HALF_LIFE_S = 120.0          # RawIndexEstimator.basis_half_life_s
MIN_IN_60 = 50               # RawIndexEstimator.mean60
MAX_QUOTE_AGE_MS = 3000      # SpotState.composite
MIN_EXCHANGES = 2            # engine: `n >= 2`
WARMUP_S = 50 * 60           # the basis settles within minutes; 40 min of index history is loaded anyway
CHUNK_S = 86400

COMPOSITE_SQL = text(
    "SELECT floor(extract(epoch FROM ts))::bigint AS s, "
    "       percentile_cont(0.5) WITHIN GROUP (ORDER BY mid) AS mid "
    "FROM (SELECT ts, CASE WHEN bid > 0 AND ask > 0 AND ask >= bid THEN ((bid + ask) / 2)::float8 "
    "                      ELSE last::float8 END AS mid "
    "      FROM spot_ticks "
    "      WHERE symbol = :a AND ts >= :lo AND ts < :hi "
    "        AND received_ms >= floor(extract(epoch FROM ts) * 1000)::bigint - :max_age) q "
    "WHERE mid IS NOT NULL AND mid > 0 "
    "GROUP BY 1 HAVING count(*) >= :min_n")
INDEX_SQL = text("SELECT floor(extract(epoch FROM ts))::bigint AS s, value::float8 FROM index_ticks "
                 "WHERE asset = :a AND ts >= :lo AND ts < :hi")


@dataclass(frozen=True)
class SpotRead:
    """What `_fair(use_spot=True)` reads from the estimator at one decision second."""
    raw_now: float
    err: float                       # tracking error (0 until the basis has been updated twice)
    raw_past: dict[int, float]       # B̂ over [t−59, t] at today's basis; only the final minute uses it


def basis_path(comp: np.ndarray, a: np.ndarray, half_life_s: float = HALF_LIFE_S) -> tuple[np.ndarray, np.ndarray]:
    """For each second (NaN = no composite / no index print that second): the basis and the tracking error
    the estimator holds after that second's index print, carried forward; NaN before its first update."""
    n = comp.shape[0]
    fin = np.isfinite(comp)
    cs = np.concatenate([[0.0], np.cumsum(np.where(fin, comp, 0.0))])
    cn = np.concatenate([[0], np.cumsum(fin)])
    i = np.arange(n)
    lo = np.maximum(i - 59, 0)
    n60 = cn[i + 1] - cn[lo]
    mean60 = (cs[i + 1] - cs[lo]) / np.maximum(n60, 1)
    ok = np.isfinite(a) & (n60 >= MIN_IN_60)
    pos = np.flatnonzero(ok)
    resid = (a[pos] - mean60[pos]).tolist()
    alpha = 1 - 0.5 ** (1 / half_life_s)
    bvals, evals = [], []
    b: float | None = None
    ev: float | None = None
    for r in resid:
        if b is None:
            b = r
        else:
            e = r - b
            ev = e * e if ev is None else (1 - alpha) * ev + alpha * e * e
            b = (1 - alpha) * b + alpha * r
        bvals.append(b)
        evals.append(math.sqrt(ev) if ev is not None else math.nan)
    basis = np.full(n, np.nan)
    err = np.full(n, np.nan)
    basis[pos], err[pos] = bvals, evals
    return _ffill(basis), _ffill(err)


def _ffill(x: np.ndarray) -> np.ndarray:
    idx = np.where(np.isfinite(x), np.arange(x.shape[0]), -1)
    np.maximum.accumulate(idx, out=idx)
    out = np.where(idx >= 0, x[np.maximum(idx, 0)], np.nan)
    return out


def read_at(comp: np.ndarray, basis: np.ndarray, err: np.ndarray, t0: int, t: int, close_s: int) -> SpotRead | None:
    """`RawIndexEstimator.raw(t)`, `.raw_past(t − 60, t)` and `.tracking_error`, or None when the Engine
    would have fallen back to the index alone (no composite that second, or no basis yet)."""
    k = t - t0
    if k < 0 or k >= comp.shape[0] or not (math.isfinite(comp[k]) and math.isfinite(basis[k])):
        return None
    b = float(basis[k])
    past: dict[int, float] = {}
    if t >= close_s - 60:                       # fairvalue only reads B̂ of the seconds leaving C's window
        for j in range(max(k - 60, 0), k + 1):
            if math.isfinite(comp[j]):
                past[t0 + j] = float(comp[j]) + b
    e = float(err[k])
    return SpotRead(float(comp[k]) + b, e if math.isfinite(e) else 0.0, past)


async def attach(s: Any, markets: list[MarketData]) -> dict[str, int]:
    """Give every decision snapshot of the recorded markets the Engine's spot read for that second.
    Reads the recording one asset and one day at a time; nothing is kept but the reads."""
    from datetime import UTC, datetime
    by_asset: dict[str, list[MarketData]] = defaultdict(list)
    for md in markets:
        if md.fidelity == "recorded" and md.snapshots:
            by_asset[md.asset].append(md)
    counts = {"snapshots": 0, "with_spot": 0}
    for asset, mds in by_asset.items():
        t0 = min(md.open_s for md in mds) - WARMUP_S
        t1 = max(md.close_s for md in mds) + 1
        comp = np.full(t1 - t0, np.nan)
        a = np.full(t1 - t0, np.nan)
        for lo in range(t0, t1, CHUNK_S):
            hi = min(lo + CHUNK_S, t1)
            args = {"a": asset, "lo": datetime.fromtimestamp(lo, UTC), "hi": datetime.fromtimestamp(hi, UTC)}
            for sec, mid in (await s.execute(COMPOSITE_SQL, {**args, "max_age": MAX_QUOTE_AGE_MS,
                                                              "min_n": MIN_EXCHANGES})).all():
                comp[int(sec) - t0] = float(mid)
            for sec, v in (await s.execute(INDEX_SQL, args)).all():
                a[int(sec) - t0] = float(v)
        basis, err = basis_path(comp, a)
        del a
        for md in mds:
            for snap in md.snapshots:
                snap.spot = read_at(comp, basis, err, t0, snap.t, md.close_s)
                counts["snapshots"] += 1
                counts["with_spot"] += snap.spot is not None
    return counts
