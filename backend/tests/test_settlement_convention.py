"""The venue's 1 s index value at T−1 equals every stamped price (recorded 2026-11-02)."""

from __future__ import annotations

from decimal import Decimal

from ticklock.venue.models import parse_index_series


def test_stamp_equals_index_value_at_t_minus_1(venue_fixture):
    cases = venue_fixture("settlement_windows.json")["cases"]
    assert len(cases) >= 12
    for case in cases:
        pts = parse_index_series({"series": [case["series"]]})
        by_s = {p.second: p.value for pts_ in pts.values() for p in pts_}
        assert by_s[case["T"] - 1] == Decimal(case["stamp"]), case["slug"]
