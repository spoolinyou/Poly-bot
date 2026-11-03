"""Fair-value model: settled windows, limits, monotonicity and the final minute."""

from __future__ import annotations

from decimal import Decimal

from ticklock.model.fairvalue import FairValueInputs, fair_value
from ticklock.model.vol import IndexVol
from ticklock.venue.models import parse_index_series


def _inputs(**kw):
    base = dict(now_s=1000.0, open_s=900, close_s=1800, decimals=2, price_to_beat=Decimal("100.00"),
                a_series={999: 100.0}, raw_now=100.0, raw_past={}, sigma=0.05)
    base.update(kw)
    return FairValueInputs(**base)


def test_at_the_money_is_a_coin_flip_with_tie_to_up():
    fv = fair_value(_inputs())
    assert 0.5 <= fv.p_up < 0.52 and fv.phase == "running"


def test_monotonic_in_distance_and_time():
    ps = [fair_value(_inputs(raw_now=100.0 + d, a_series={999: 100.0 + d})).p_up for d in (-0.5, -0.1, 0, 0.1, 0.5)]
    assert ps == sorted(ps)
    near = fair_value(_inputs(now_s=1700.0, a_series={1699: 100.3}, raw_now=100.3)).p_up
    far = fair_value(_inputs(now_s=1000.0, a_series={999: 100.3}, raw_now=100.3)).p_up
    assert near > far > 0.5


def test_settled_window_is_certain():
    a = {1799: 100.004}
    assert fair_value(_inputs(now_s=1800.5, a_series=a)).p_up == 1.0      # 100.004 rounds to 100.00 ≥ PTB
    assert fair_value(_inputs(now_s=1800.5, a_series={1799: 99.99})).p_up == 0.0


def test_final_minute_uses_the_locked_in_part():
    # 50 of 60 close samples already in: A(t)=101 with a flat raw path → almost surely Up
    a = {s: 101.0 for s in range(1680, 1790)}
    fv = fair_value(_inputs(now_s=1790.2, a_series=a, raw_now=101.0, raw_past={s: 101.0 for s in range(1700, 1790)}))
    assert fv.phase == "final_minute" and fv.p_up > 0.999


def test_unknown_open_is_undecided():
    fv = fair_value(_inputs(now_s=850.0, price_to_beat=None, a_series={849: 100.0}))
    assert fv.p_up == 0.5 and fv.phase == "pre_open"
    observed = fair_value(_inputs(now_s=902.0, price_to_beat=None, a_series={899: 100.0, 901: 100.2}))
    assert observed.open_source == "observed" and observed.p_up > 0.5


def test_model_agrees_with_recorded_settlements(venue_fixture):
    """At T−1 the model must reproduce the stamped outcome exactly."""
    cases = venue_fixture("settlement_windows.json")["cases"]
    closes = [c for c in cases if c["which"] == "close"]
    opens = {c["slug"]: c for c in cases if c["which"] == "open"}
    checked = 0
    for c in closes:
        o = opens.get(c["slug"])
        if not o:
            continue
        pts = parse_index_series({"series": [c["series"]]})
        a = {p.second: float(p.value) for v in pts.values() for p in v}
        fv = fair_value(_inputs(now_s=c["T"] + 0.5, open_s=o["T"], close_s=c["T"], decimals=c["priceDecimals"],
                                price_to_beat=Decimal(o["stamp"]), a_series=a, raw_now=None))
        expected = 1.0 if Decimal(c["stamp"]) >= Decimal(o["stamp"]) else 0.0
        assert fv.p_up == expected, c["slug"]
        checked += 1
    assert checked >= 4


def test_vol_estimator_recovers_sigma():
    import random
    random.seed(7)
    sigma = 0.8
    raw = [100.0]
    for _ in range(4000):
        raw.append(raw[-1] + random.gauss(0, sigma))
    vol = IndexVol.default()
    for s in range(60, len(raw)):
        a = sum(raw[s - 59:s + 1]) / 60
        vol.update(s, a)
    est = vol.sigma()
    assert est is not None and 0.6 < est < 1.05
