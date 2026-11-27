"""Flip watch (DECISIONS D41)."""

from __future__ import annotations

import pytest

from ticklock.signals.flipwatch import flip_chance, flip_watch


def test_the_chance_is_twice_the_chance_of_finishing_on_the_other_side() -> None:
    assert flip_chance(0.9) == pytest.approx(0.2)
    assert flip_chance(0.6) == pytest.approx(0.8)
    assert flip_chance(0.5) == 1.0 and flip_chance(0.3) == 1.0


def test_a_call_drifting_toward_the_line_says_how_soon_it_gets_there() -> None:
    # UP call; z falls from 1.6 to 1.0 over 30 s -> 0.02 sigma a second -> 50 s to the line
    hist = [(float(t), 0.95 - 0.004 * t, 1.6 - 0.02 * t) for t in range(31)]
    f = flip_watch(hist, "UP", seconds_left=120)
    assert f is not None and f["toward"] is True and f["eta_s"] == 50
    assert f["trend_30s"] == pytest.approx(-0.12) and f["level"] == "high"      # within 60 s


def test_a_call_moving_away_is_low_and_a_flip_past_the_close_has_no_eta() -> None:
    away = [(float(t), 0.90 + 0.002 * t, 1.2 + 0.01 * t) for t in range(31)]
    f = flip_watch(away, "UP", seconds_left=200)
    assert f is not None and f["toward"] is False and f["eta_s"] is None and f["level"] == "low"
    slow = [(float(t), 0.92, 2.0 - 0.001 * t) for t in range(31)]               # 1 970 s away, 100 s left
    g = flip_watch(slow, "UP", seconds_left=100)
    assert g is not None and g["toward"] is True and g["eta_s"] is None and g["level"] == "watch"


def test_a_down_call_counts_distance_the_other_way_and_behind_is_behind() -> None:
    hist = [(float(t), 0.10 + 0.004 * t, -1.6 + 0.02 * t) for t in range(31)]  # DOWN call losing ground
    f = flip_watch(hist, "DOWN", seconds_left=300)
    assert f is not None and f["conf"] == pytest.approx(0.78) and f["toward"] is True and f["eta_s"] == 50
    behind = flip_watch([(0.0, 0.55, 0.2)], "DOWN", seconds_left=100)
    assert behind is not None and behind["level"] == "behind" and behind["chance"] == 1.0


def test_too_little_history_gives_a_chance_but_no_trend() -> None:
    f = flip_watch([(0.0, 0.8, 1.0), (5.0, 0.8, 1.0)], None, seconds_left=100)
    assert f is not None and f["side"] == "UP" and f["trend_30s"] is None and f["toward"] is None
    assert flip_watch([], "UP", 100) is None
