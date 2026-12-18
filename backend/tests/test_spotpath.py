"""feed_lag in the nightly replay (DECISIONS D76): the Engine's spot-reconstructed raw index rebuilt
from the recording, second for second, and the replay giving feed_lag the inputs the Engine gives it."""

from __future__ import annotations

import math
from decimal import Decimal

import numpy as np
import pytest

from ticklock.config_schema import RuntimeSettings
from ticklock.model.calibration import Calibrator
from ticklock.model.rawindex import RawIndexEstimator
from ticklock.research import backtest, spotpath
from ticklock.research.spotpath import SpotRead
from ticklock.strategies import specs_for
from ticklock.venue.models import Book, Level


def _series(n: int = 1800, seed: int = 4) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    b = 70_000 + np.cumsum(rng.normal(0, 3, n))
    comp = b + rng.normal(0, 1, n) - 12.0                               # spot sits $12 under the index
    comp[rng.random(n) < 0.08] = np.nan                                 # seconds without two fresh quotes
    comp[600:640] = np.nan                                              # an outage: the basis must hold
    a = np.convolve(b, np.ones(60) / 60, mode="full")[:n]               # A = 60 s mean of B
    a[:59] = np.nan
    a[rng.random(n) < 0.05] = np.nan                                    # missed index prints
    return comp, a


def test_basis_path_is_the_engines_estimator_second_for_second() -> None:
    comp, a = _series()
    basis, err = spotpath.basis_path(comp, a)
    est = RawIndexEstimator()
    for s in range(comp.shape[0]):
        if math.isfinite(comp[s]):
            est.add_composite(s, float(comp[s]))                         # the second's composite comes first
        if math.isfinite(a[s]):
            est.update_basis(s, float(a[s]))
        if est.basis is None:
            assert math.isnan(basis[s])
        else:
            assert basis[s] == pytest.approx(est.basis, abs=1e-6)
            if est.tracking_error is None:
                assert math.isnan(err[s])
            else:
                assert err[s] == pytest.approx(est.tracking_error, rel=1e-6)
        if est.basis is not None and s % 97 == 0:
            r = spotpath.read_at(comp, basis, err, 0, s, close_s=s + 30)
            if est.raw(s) is None:
                assert r is None
            else:
                assert r is not None and r.raw_now == pytest.approx(est.raw(s))
                assert r.err == pytest.approx(est.tracking_error or 0.0)
                want = est.raw_past(s - 60, s)
                assert r.raw_past.keys() == want.keys()
                assert all(r.raw_past[k] == pytest.approx(v) for k, v in want.items())
    assert 11.0 < float(np.nanmean(basis[900:])) < 13.0                  # it learned the $12 gap


def test_read_at_only_fills_the_final_minute_and_is_none_without_data() -> None:
    comp, a = _series()
    basis, err = spotpath.basis_path(comp, a)
    t = 1200 if math.isfinite(comp[1200]) else 1201
    early = spotpath.read_at(comp, basis, err, 0, t, close_s=t + 300)
    late = spotpath.read_at(comp, basis, err, 0, t, close_s=t + 30)
    assert early is not None and early.raw_past == {} and late is not None and len(late.raw_past) > 50
    gap = int(np.flatnonzero(~np.isfinite(comp[1000:]))[0]) + 1000
    assert spotpath.read_at(comp, basis, err, 0, gap, close_s=gap + 30) is None      # no composite that second
    assert spotpath.read_at(comp, basis, err, 0, 5, close_s=300) is None             # no basis yet
    assert spotpath.read_at(comp, basis, err, 10_000, 5, close_s=300) is None        # outside the span


# --------------------------------------------------------------------------- the replay

def _book(bid: str, ask: str, ms: int) -> Book:
    return Book("fl", [Level(Decimal(bid), Decimal(500))], [Level(Decimal(ask), Decimal(500))], "OPEN", None, ms)


def _market(spot_gap: float, age_ms: float, up: bool = True) -> backtest.MarketData:
    """Recorded 5-minute market. The index A has run $40 above the price to beat for minutes, so the
    index-only signal is LOCKED UP. With `spot_gap`, spot says the raw index is that far from A."""
    open_s = 1_800_000_000 - 1_800_000_000 % 300
    close_s = open_s + 300
    sign = 1 if up else -1
    a_hist = {t: 100_000.0 + sign * (0.0 if t < open_s else min(40.0, (t - open_s) * 0.5))
              + (0.3 if t % 2 else -0.3) for t in range(open_s - 2400, close_s)}
    snaps = []
    for t in range(open_s + 150, close_s - 20, 5):
        bid, ask = ("0.80", "0.82") if up else ("0.18", "0.20")
        raw = a_hist[t] + sign * spot_gap
        snaps.append(backtest.Snapshot(t, a_hist[t], Decimal(ask), Decimal(bid), _book(bid, ask, t * 1000),
                                       spot=SpotRead(raw, 1.0, {}), book_age_ms=age_ms))
    return backtest.MarketData("fl", "btc", "5m", open_s, close_s, 2, Decimal("100000.00"), "UP" if up else "DOWN",
                               Decimal("0.095"), "recorded", snaps, a_hist)


def _feed_lag(md: backtest.MarketData) -> list[backtest.SimTrade]:
    rt = RuntimeSettings()
    specs = [s for s in specs_for(rt) if s.id == "feed_lag"]
    return backtest.simulate_market(md, rt.thresholds, Calibrator.identity(), specs)


def test_feed_lag_trades_when_spot_leads_and_the_book_has_not_moved() -> None:
    md = _market(spot_gap=-35.0, age_ms=900)            # spot says the raw index already fell back: no lead UP
    assert _feed_lag(md) == []
    md = _market(spot_gap=60.0, age_ms=900)
    fv_gap = backtest.feed_lag_inputs(md, md.snapshots[0], type("F", (), {"p_up": 0.5})(), dict(md.a_hist),
                                      None, 1.0)
    assert fv_gap[0] is not None and fv_gap[1] is not None
    trades = _feed_lag(md)
    assert len(trades) == 1 and trades[0].side == "UP" and trades[0].fidelity == "recorded"
    assert _feed_lag(_market(spot_gap=60.0, age_ms=100)) == []      # the book just moved: not stale
    down = _feed_lag(_market(spot_gap=60.0, age_ms=900, up=False))
    assert len(down) == 1 and down[0].side == "DOWN"


def test_without_a_spot_read_feed_lag_never_trades() -> None:
    md = _market(spot_gap=60.0, age_ms=900)
    for s in md.snapshots:
        s.spot = None
    assert _feed_lag(md) == []
    assert backtest.feed_lag_inputs(md, md.snapshots[0], None, {}, None, 1.0) == (None, None)
