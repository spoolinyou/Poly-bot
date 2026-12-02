"""Paper-fill audit (D64): re-pricing from recorded books, size limits and DOWN-side terms."""

from __future__ import annotations

import pytest

from ticklock.research.edge import paperaudit as pa

BIDS = [(0.60, 100.0), (0.58, 100.0)]
ASKS = [(0.62, 50.0), (0.64, 100.0)]


def _t(**k: object) -> dict:
    t = {"qty": 100.0, "theta": 0.0, "side": "UP", "market_outcome": "UP", "exit_reason": "RESOLVED",
         "pnl": 38.0, "avg_cost": 0.62}
    t.update(k)
    return t


def test_side_levels_for_up_and_down() -> None:
    assert pa.side_levels(BIDS, ASKS, "UP", True)[0] == (0.62, 50.0)
    assert pa.side_levels(BIDS, ASKS, "UP", False)[0] == (0.60, 100.0)
    down_buy = pa.side_levels(BIDS, ASKS, "DOWN", True)
    assert down_buy[0][0] == pytest.approx(0.40) and down_buy[1][0] == pytest.approx(0.42)
    assert pa.side_levels(BIDS, ASKS, "DOWN", False)[0][0] == pytest.approx(0.38)


def test_entry_walks_the_book_and_held_pnl() -> None:
    r = pa.reprice(_t(), (BIDS, ASKS), None)
    assert r is not None
    # 50 @ 0.62 + 50 @ 0.64 = 63.0 for 100; held and won: 100 − 63
    assert r["held"] == pytest.approx(0.37) and r["real"] == pytest.approx(0.37)
    assert r["entry_slip"] == pytest.approx(0.01)


def test_an_early_exit_only_sells_what_the_book_holds() -> None:
    exit_book = ([(0.80, 40.0)], [(0.82, 10.0)])
    r = pa.reprice(_t(exit_reason="EXIT_BETTER", market_outcome="DOWN", pnl=17.0), (BIDS, ASKS), exit_book)
    assert r is not None and r["thin_exit"]
    # bought 100 for 63; sold 40 @ 0.80 = 32; the other 60 held and lost
    assert r["real"] == pytest.approx((32 - 63) / 100)
    assert r["rec"] == pytest.approx(0.17)


def test_summary_has_cis() -> None:
    rows = [("s", "5m", pa.reprice(_t(), (BIDS, ASKS), None)), ("s", "5m", pa.reprice(_t(market_outcome="DOWN"), (BIDS, ASKS), None))]
    tab = pa.summarise([(a, b, r) for a, b, r in rows if r is not None])
    one = next(r for r in tab if r["window"] == "5m")
    assert one["checked"] == 2 and one["held"] == pytest.approx((0.37 - 0.63) / 2) and one["held_ci"] is not None
    assert "re-priced" in " ".join(pa.table_lines({"table": tab, "days": 1, "trades": 2, "unchecked": 0, "latency_s": 0.5}))
