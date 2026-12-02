"""Flip study (D62): the fast σ equals the backtester's, and variants replay the real calling logic."""

from __future__ import annotations

import random
from decimal import Decimal

import pytest

from ticklock.config_schema import Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.research import flipstudy
from ticklock.research.backtest import MarketData, Snapshot, sigma_from_hist


def _market(path: list[float], ptb: float = 100.0, outcome: str = "UP", horizon: str = "5m") -> MarketData:
    """A recorded-fidelity market: 30 min of history, then the window following `path`."""
    rng = random.Random(1)
    open_s = 1_794_000_000
    a: dict[int, float] = {}
    v = ptb
    for s in range(open_s - 1900, open_s):
        v += rng.gauss(0, 0.01)
        a[s] = v
    snaps = []
    for i, x in enumerate(path):
        t = open_s + i
        a[t] = x
        snaps.append(Snapshot(t, x, Decimal("0.55"), Decimal("0.53")))
    return MarketData("s", "btc", horizon, open_s, open_s + len(path) + 1, 2, Decimal(str(ptb)), outcome,
                      Decimal("0.0695"), "recorded", snaps, a)


def test_fast_sigma_equals_the_backtesters() -> None:
    rng = random.Random(3)
    a = {s: 100 + rng.gauss(0, 1) for s in range(0, 4000) if rng.random() > 0.05}
    sw = flipstudy.SigmaWindow(a, 0, 4000)
    for t in (500, 1900, 2500, 3999):
        ref = sigma_from_hist(a, t, "recorded")
        got = sw.sigma(t)
        assert (ref is None and got is None) or got == pytest.approx(ref, rel=1e-9)


def test_variants_replay_the_calling_logic() -> None:
    # well above the price to beat, a dip below it for ~20 s mid-window, then back up: UP wins
    path = [100.80] * 120 + [99.20] * 20 + [100.80] * 150
    md = _market(path)
    steps = flipstudy.prepare(md, Calibrator.identity(), Thresholds())
    assert steps
    cur = flipstudy.replay(md, steps, Thresholds())
    hold = flipstudy.replay(md, steps, Thresholds(flip_hold_s=60))
    assert cur is not None and hold is not None and cur["called"] and hold["called"]
    assert cur["flipped"] and not cur["win"]           # today: the dip flips the call → counted wrong
    assert not hold["flipped"] and hold["win"]          # a 60 s hold rides through it
    assert cur["right"] and hold["right"]                # the first call was UP either way


def test_summary_has_every_variant_with_intervals() -> None:
    md = _market([100.30] * 290)
    hz, rows = flipstudy._market((md, Thresholds().model_dump(), {}))
    rep = flipstudy.summarise([(hz, rows)])
    names = [r["variant"] for r in rep["5m"]]
    assert names == [n for n, _ in flipstudy.VARIANTS]
    assert all(r["markets"] == 1 for r in rep["5m"])
    assert "tally win" in " ".join(flipstudy.table_lines({"windows": rep, "days": 1, "markets": 1}))


def test_lowest_price_after_the_call_and_dip_buys() -> None:
    # UP called early at 55c ask; the ask later dips to 40c, then UP wins
    path = [100.80] * 290
    md = _market(path)
    for i, sn in enumerate(md.snapshots):
        ask = Decimal("0.40") if 150 <= i < 160 else Decimal("0.55")
        md.snapshots[i] = flipstudy.Snapshot(sn.t, sn.a_value, ask, ask - Decimal("0.02"))
    steps = flipstudy.prepare(md, Calibrator.identity(), Thresholds())
    r = flipstudy.replay(md, steps, Thresholds())
    assert r is not None and r["called"] and r["right"]
    assert r["price"] == pytest.approx(0.55) and r["low"] == pytest.approx(0.40)
    assert set(r["dips"]) == {"5", "10"}                          # 20c under (35c) never traded
    assert r["dips"]["10"] == pytest.approx(1 - 0.45 - 0.0695 * 0.45 * 0.55)
    s = flipstudy._lows([r])
    assert s["low"] == pytest.approx(0.40) and s["dip"]["5"]["filled"] == 1.0 and s["dip"]["20"]["filled"] == 0.0


def test_fixed_price_resting_buys() -> None:
    path = [100.80] * 290
    md = _market(path)
    for i, sn in enumerate(md.snapshots):
        ask = Decimal("0.62") if 150 <= i < 160 else Decimal("0.80")
        md.snapshots[i] = flipstudy.Snapshot(sn.t, sn.a_value, ask, ask - Decimal("0.02"))
    r = flipstudy.replay(md, flipstudy.prepare(md, Calibrator.identity(), Thresholds()), Thresholds())
    assert r is not None and r["price"] == pytest.approx(0.80)
    assert set(r["levels"]) == {"75", "70", "65"}                  # 80c isn't under the call price; 60c never traded
    s = flipstudy._lows([r])["level"]
    assert s["80"]["above"] == 0 and s["65"]["filled"] == 1.0 and s["60"]["filled"] == 0.0
    assert s["65"]["right_filled"] == 1.0 and s["65"]["win"] == 1.0
