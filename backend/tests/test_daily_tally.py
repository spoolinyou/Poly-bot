"""Today's tally of signal calls (DECISIONS D42): graded from the first called side; any flip is wrong."""

from __future__ import annotations

from typing import Any

from ticklock.research.calls import daily_tally, first_call


def _row(i: int, outcome: str | None, reads: dict[str, Any], flips: int = 0, final_side: str | None = None,
         horizon: str = "5m") -> dict[str, Any]:
    return {"slug": f"m{i}", "asset": "btc", "horizon": horizon, "window_end": f"2026-11-26T0{i}:00:00+00:00",
            "outcome": outcome, "flips": flips, "final_side": final_side, "reads": reads}


def _called(side: str, frac: float = 0.3) -> dict[str, Any]:
    return {"side": side, "conf": 0.8, "frac": frac}


def test_counts_first_calls_and_any_flip_is_not_a_win() -> None:
    rows = [  # newest first, as the API reads them
        _row(6, "UP", {"called": _called("UP")}, horizon="15m"),                     # right
        _row(5, "UP", {"called": _called("UP")}, flips=2, final_side="UP"),          # flipped and back: wrong
        _row(4, "DOWN", {"called": _called("UP")}, flips=1, final_side="DOWN"),      # flipped to the winner: wrong
        _row(3, "DOWN", {"called": _called("UP")}),                                  # wrong
        _row(2, "UP", {"lean": _called("UP")}),                                      # no CALLED signal: not counted
        _row(1, None, {"called": _called("UP")}),                                    # void: not counted
        _row(0, "DOWN", {"locked": _called("DOWN", 0.9)}),                           # a lock as the first call: right
    ]
    t = daily_tally(rows)
    assert (t["n"], t["right"], t["flipped"]) == (5, 2, 2) and t["accuracy"] == 0.4
    assert [c["slug"] for c in t["calls"]] == ["m0", "m3", "m4", "m5", "m6"]             # oldest first
    assert [c["win"] for c in t["calls"]] == [True, False, False, False, True]
    mk = {(x["asset"], x["horizon"]): (x["n"], x["right"]) for x in t["markets"]}
    assert mk == {("btc", "5m"): (4, 1), ("btc", "15m"): (1, 1)}
    h = {x["horizon"]: x for x in t["horizons"]}
    assert (h["5m"]["n"], h["5m"]["right"]) == (4, 1) and (h["15m"]["n"], h["15m"]["right"]) == (1, 1)


def test_the_first_call_is_the_earlier_of_called_and_locked() -> None:
    assert first_call({"called": _called("UP", 0.4), "locked": _called("DOWN", 0.2)})["side"] == "DOWN"
    assert first_call({"called": _called("UP", 0.4), "locked": _called("UP", 0.9)})["frac"] == 0.4
    assert first_call({"lean": _called("UP")}) is None


def test_a_reversal_marked_only_on_the_final_read_is_caught() -> None:
    t = daily_tally([_row(0, "UP", {"called": _called("UP"), "final": {"side": "UP", "flipped_from": "DOWN"}})])
    assert t["n"] == 1 and t["right"] == 0 and t["flipped"] == 1


def test_an_empty_day() -> None:
    t = daily_tally([])
    assert t["n"] == 0 and t["accuracy"] is None and t["calls"] == []
