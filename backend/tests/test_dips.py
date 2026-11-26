"""After a call: how often the called side gets cheaper before the close (research/edge/dips.py)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ticklock.research.edge import dips

T = 1_794_000_000


def _book(ask: dict[int, float], bid_gap: float = 0.02, t_open: int = T, n: int = 300) -> dict[str, np.ndarray]:
    """One quote a second; `ask` sets the UP ask from that second on (a step path)."""
    sec = np.arange(t_open, t_open + n, dtype=float)
    a = np.full(n, np.nan)
    for s, v in sorted(ask.items()):
        a[s:] = v
    b = a - bid_gap
    return {"sec": sec, "lo_ask": a.copy(), "hi_bid": b.copy(), "bid": b, "ask": a}


def _m(outcome: str = "UP") -> dict:
    return {"slug": "btc-5m", "asset": "btc", "horizon": "5m", "t_open": T, "t_close": T + 300, "outcome": outcome,
            "theta": 0.095}


def test_the_lowest_price_after_the_call_and_when_it_happened() -> None:
    book = _book({0: 0.60, 150: 0.80, 200: 0.55, 210: 0.95})
    reads = {"cp50": {"side": "UP", "conf": 0.8, "frac": 0.5, "price": 0.80}}
    rows = {r["kind"]: r for r in dips.calls_for_market(_m(), reads, book)}
    r = rows["cp50"]
    assert r["entry"] == 0.80 and r["low"] == pytest.approx(0.55) and r["low_frac"] == pytest.approx(200 / 300)
    assert r["right"] is True
    # the price baseline at 50% follows the favourite at that second, bought at its ask
    assert rows["px50"]["side"] == "UP" and rows["px50"]["entry"] == pytest.approx(0.80)


def test_a_down_call_is_priced_from_the_bid() -> None:
    book = _book({0: 0.30, 200: 0.60, 220: 0.10})          # UP bid 0.58 at 200 → DOWN costs 0.42
    reads = {"cp50": {"side": "DOWN", "conf": 0.7, "frac": 0.5, "price": 0.72}}
    r = next(x for x in dips.calls_for_market(_m("DOWN"), reads, book) if x["kind"] == "cp50")
    assert r["low"] == pytest.approx(1 - 0.58) and r["right"] is True


def test_the_calls_own_second_and_the_last_seconds_do_not_count() -> None:
    book = _book({0: 0.80, 150: 0.50, 151: 0.80, 298: 0.20})
    reads = {"cp50": {"side": "UP", "conf": 0.8, "frac": 0.5, "price": 0.80}}
    r = next(x for x in dips.calls_for_market(_m(), reads, book) if x["kind"] == "cp50")
    assert r["low"] == pytest.approx(0.80)                   # 50¢ was in the call's second, 20¢ in the last 3 s


def test_reads_without_a_price_take_the_book_and_unknown_reads_are_skipped() -> None:
    book = _book({0: 0.70})
    reads = {"cp75": {"side": "UP", "conf": 0.8, "frac": 0.75}, "cp90": {"side": None, "frac": 0.9, "conf": 0.5},
             "junk": {"side": "UP", "conf": 0.9, "frac": 0.1}}
    kinds = {r["kind"]: r for r in dips.calls_for_market(_m(), reads, book)}
    assert kinds["cp75"]["entry"] == pytest.approx(0.70) and "cp90" not in kinds and "junk" not in kinds
    assert dips.calls_for_market(_m(), reads, {"sec": np.zeros(0)}) == []


def _world() -> pd.DataFrame:
    """800 calls at 80¢: 640 right that never get 5¢ cheaper, 160 wrong that collapse to 10¢."""
    rows = []
    for i in range(800):
        right = i % 5 != 0
        rows.append({"slug": f"m{i}", "asset": "btc", "horizon": "5m", "kind": "cp50", "side": "UP", "conf": 0.8,
                     "frac": 0.5, "entry": 0.80, "low": 0.78 if right else 0.10, "low_frac": 0.9, "right": right,
                     "t_close": T + 600 * i, "theta": 0.095})
    return pd.DataFrame(rows)


def test_dips_on_losing_calls_are_reported_as_what_they_are() -> None:
    rep = dips.summarise(_world())
    g = next(x for x in rep["groups"] if x["kind"] == "cp50" and x["min_conf"] == 0.75)
    assert g["n"] == 800 and g["right"][0] == pytest.approx(0.8)
    d5 = g["dips"][0]
    assert d5["all"][0] == pytest.approx(0.2) and d5["of_right"][0] == 0 and d5["of_wrong"][0] == 1
    assert d5["right_if_hit"][0] == 0                       # every dip was a loser
    lv = next(x for x in g["levels"] if x["level"] == 0.5)
    assert lv["all"][0] == pytest.approx(0.2) and lv["right_if_hit"][0] == 0
    lim = next(x for x in g["limits"] if x["under"] == 0.05 and not x["strict"])
    assert lim["fill"][0] == pytest.approx(0.2) and lim["ev_fill_maker"][0] == pytest.approx(-0.75)
    assert g["ev_now"][0] == pytest.approx(0.8 - 0.81 - 0.095 * 0.81 * 0.19, abs=1e-4)
    assert g["low_median"]["right"] == pytest.approx(0.78) and g["low_median"]["wrong"] == pytest.approx(0.10)
    assert not [x for x in rep["groups"] if x["min_conf"] == 0.9]          # nobody was 90% sure
    text = "\n".join(dips.report_lines(rep))
    assert "right if it dipped 0%" in text and "2 of 2 groups" in text


def test_a_cheaper_entry_on_calls_that_still_win_shows_up_as_profit() -> None:
    df = _world()
    df.loc[df["right"], "low"] = 0.70                       # winners now dip 10¢ too
    g = next(x for x in dips.summarise(df)["groups"] if x["min_conf"] == 0.75)
    lim = next(x for x in g["limits"] if x["under"] == 0.10 and not x["strict"])
    assert lim["fill"][0] == pytest.approx(1.0) and lim["right_if_filled"][0] == pytest.approx(0.8)
    assert lim["ev_fill_maker"][0] == pytest.approx(0.8 - 0.70)
    strict = next(x for x in g["limits"] if x["under"] == 0.10 and x["strict"])
    assert strict["fill"][0] == pytest.approx(0.2)          # 70¢ touched but not traded through 69¢


def test_an_empty_table_reports_nothing_without_failing() -> None:
    rep = dips.summarise(pd.DataFrame())
    assert rep["groups"] == [] and "0 of 0 groups" in "\n".join(dips.report_lines(rep))


def test_the_flip_check_sets_the_estimate_beside_what_happened() -> None:
    rows = []
    for i in range(400):                                   # 85% sure: estimate 30%; really fell to 50c in 25%
        rows.append({"slug": f"m{i}", "asset": "btc", "horizon": "5m", "kind": "cp50", "side": "UP", "conf": 0.85,
                     "frac": 0.5, "entry": 0.85, "low": 0.40 if i % 4 == 0 else 0.80, "low_frac": 0.7,
                     "right": i % 4 != 0, "t_close": T + 600 * i, "theta": 0.095})
    fc = dips.summarise(pd.DataFrame(rows))["flip_check"]
    r = next(x for x in fc if x["kind"] == "cp50")
    assert r["n"] == 400 and r["predicted"] == pytest.approx(0.30) and r["observed"][0] == pytest.approx(0.25)
    text = "\n".join(dips.flip_lines({"flip_check": fc}))
    assert "5m | Model at 50% | 80–90% | 400 | 30% | 25%" in text
