"""SquawkBot simulator on hand-built tapes: fills, fees to the cent, exits, records, and the sweep's
shortcut (entries once, exits replayed per stop setting) matching a full run. Pure: no database."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from ticklock.config_schema import RuntimeSettings, SquawkProfile
from ticklock.research import squawk_sim as sim
from ticklock.venue.models import Book, Level

T = 1_800_000_000          # window opens (s); a 15-minute market closes at T + 900


def bk(bid: str, ask: str, bq: str = "100", aq: str = "100") -> Book:
    return Book("m", [Level(D(bid), D(bq))], [Level(D(ask), D(aq))], "MARKET_STATE_OPEN", None, 0)


def deep(bid: str, ask: str) -> Book:
    """A book whose best levels move while deeper levels rest (so the rested depth never drops to zero)."""
    return Book("m", [Level(D(bid), D("100")), Level(D("0.40"), D("100"))],
                [Level(D(ask), D("100")), Level(D("0.97"), D("100"))], "MARKET_STATE_OPEN", None, 0)


def tape(books: list[tuple[float, Book]], outcome: str = "UP", theta: str = "0.11") -> sim.Tape:
    t = sim.Tape("m", "btc", "15m", T, T + 900, 100.0, outcome, D(theta))
    t.books = [(int(s * 1000), b) for s, b in books]
    return t


def run(tp: sim.Tape, strategy: str = "squawk_cross", settings: RuntimeSettings | None = None,
        **prof: object) -> tuple[list[dict], list[dict]]:
    rs = settings or RuntimeSettings()
    p = rs.squawk.m15.model_copy(update=prof) if prof else rs.squawk.m15
    far = sim.reach(p, "15m")
    obs = sim.observations(tp, rs.thresholds, [], far)
    opened, recs, _ = sim.simulate(tp, obs, strategy, p, rs)
    return ([sim.trade_row(tp, strategy, f, "holdout") for f in opened],
            [sim.record_row(tp, strategy, r, at, "holdout") for r, at in recs])


def test_threshold_entry_held_to_a_win_fees_to_the_cent() -> None:
    rows, recs = run(tape([(T + 500, bk("0.83", "0.85"))]))
    assert recs == []
    (r,) = rows
    # condition true from 300.0 s left (T+600), held 1.5 s → decided at T+601.5; filled after latency + jitter
    assert r["side"] == "UP" and r["price"] == 0.85 and r["seconds_left"] < 298.5
    # $5 / (0.85 + 0.11·0.85·0.15 = 0.864025) = 5.786 → 5.78 contracts; fee 0.11·5.78·0.1275 = 0.0810645 → $0.08
    assert r["qty"] == 5.78 and r["fee"] == 0.08
    assert r["fee_t095"] == 0.07                       # 0.095·5.78·0.1275 = 0.0700088 → $0.07
    assert r["pnl"] == pytest.approx(5.78 - (0.85 * 5.78 + 0.08))      # +0.787
    assert r["pnl_t095"] == pytest.approx(5.78 - (0.85 * 5.78 + 0.07))
    assert r["pnl_worst"] == r["pnl"] and r["held_pnl"] == r["pnl"]
    assert r["exit_type"] == "RESOLVED_WIN" and r["slippage"] == 0.0


def test_gap_below_the_floor_rests_and_fills_at_the_floor_when_the_bid_recovers() -> None:
    rows, _ = run(tape([(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.60", "0.62")),
                        (T + 800, bk("0.67", "0.69"))]))
    (r,) = rows
    # trigger 0.70, floor 0.65; the 60¢ bid ages at T+701.5, holds 1.5 s → rest at 65¢; the 67¢ bid (≥ 66¢) fills it
    assert r["exit_type"] == "STOP_FLOOR_FILLED" and r["exit_price"] == 0.65
    assert r["pnl"] == pytest.approx(5.78 * 0.65 - (0.85 * 5.78 + 0.08))          # −1.236, no exit fee (maker)
    assert r["held_pnl"] == pytest.approx(5.78 - (0.85 * 5.78 + 0.08))            # the stop cost a winner
    assert r["trigger"] == 0.70 and r["floor"] == 0.65


def test_ioc_stop_takes_20pct_of_the_bid_and_the_rest_fills_at_the_floor() -> None:
    rows, _ = run(tape([(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.68", "0.70", bq="10"))], outcome="DOWN"))
    (r,) = rows
    # IOC at ≥ max(0.65, 0.68 − 0.02) = 0.66, 20% of 10 = 2.00 @ 0.68, fee 0.11·2·0.68·0.32 = 0.0479 → $0.05;
    # 3.78 rest at the floor 0.65 and fill (bid 0.68 ≥ 0.66)
    assert r["exit_type"] == "STOP_FILLED"
    assert r["fee"] == pytest.approx(0.08 + 0.05)
    assert r["pnl"] == pytest.approx(2 * 0.68 - 0.05 + 3.78 * 0.65 - (0.85 * 5.78 + 0.08))
    assert r["held_pnl"] == pytest.approx(-(0.85 * 5.78 + 0.08))                  # the stop saved a loser
    assert r["exit_price"] == pytest.approx((2 * 0.68 + 3.78 * 0.65) / 5.78)


def test_an_unfilled_floor_rides_to_resolution() -> None:
    rows, _ = run(tape([(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.55", "0.57"))], outcome="DOWN"))
    (r,) = rows
    assert r["exit_type"] == "STOP_FLOOR_UNFILLED" and r["exit_price"] is None
    assert r["pnl"] == pytest.approx(r["held_pnl"])


def test_a_wide_spread_blocks_the_entry_and_the_trigger_is_graded() -> None:
    rows, recs = run(tape([(T + 500, bk("0.70", "0.85"))], outcome="UP"))
    assert rows == []
    (b,) = recs
    assert b["kind"] == "blocked" and "wide spread" in b["reason"] and b["win"] is True
    # graded at the trigger price with the conservative fee: 1 − 0.85 − 0.11·0.85·0.15
    assert b["ev_contract"] == pytest.approx(1 - 0.85 - 0.11 * 0.85 * 0.15)


def test_dip_take_and_armed_unfilled() -> None:
    rows, _ = run(tape([(T + 650, bk("0.79", "0.81")), (T + 700, bk("0.68", "0.70"))], outcome="DOWN"),
                  "squawk_dip")
    (r,) = rows
    # $5 / (0.70 + 0.11·0.70·0.30 = 0.7231) = 6.914 → 6.91; fee 0.11·6.91·0.21 = 0.159621 → $0.16
    assert r["price"] == 0.70 and r["qty"] == 6.91 and r["fee"] >= 0.16
    _, recs = run(tape([(T + 650, bk("0.79", "0.81"))], outcome="UP"), "squawk_dip")
    assert [x["kind"] for x in recs] == ["armed_unfilled"] and recs[0]["reason"] == "market closing" and recs[0]["win"]


def test_dip_rest_fills_only_one_cent_through_with_no_fee() -> None:
    rows, _ = run(tape([(T + 650, deep("0.79", "0.81")), (T + 700, deep("0.68", "0.70")),
                        (T + 720, deep("0.67", "0.69"))]), "squawk_dip", entry_order="rest")
    (r,) = rows
    assert r["maker_entry"] and r["price"] == 0.70 and r["fee"] == 0.0 and r["at_s"] >= T + 721.5
    # the same book move without resting depth behind it trips the spoof gate and cancels the resting buy (D46)
    rows, recs = run(tape([(T + 650, bk("0.79", "0.81")), (T + 700, bk("0.68", "0.70")), (T + 720, bk("0.67", "0.69"))]),
                     "squawk_dip", entry_order="rest")
    assert rows == [] and "spoof-like" in recs[0]["reason"]


@pytest.mark.parametrize("books", [
    [(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.60", "0.62")), (T + 800, bk("0.67", "0.69"))],
    [(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.68", "0.70", bq="10"))],
    [(T + 500, bk("0.83", "0.85")), (T + 700, bk("0.55", "0.57"))],
])
def test_the_sweep_shortcut_matches_a_full_run(books: list[tuple[float, Book]]) -> None:
    rs = RuntimeSettings()
    tp = tape(books, outcome="DOWN")
    p = rs.squawk.m15
    obs = sim.observations(tp, rs.thresholds, [], sim.reach(p, "15m"))
    full, _, _ = sim.simulate(tp, obs, "squawk_cross", p, rs)
    grid = sim.Grid()
    exits = grid.exits(p.cross_stop)
    entry_only = p.model_copy(update={"cross_stop": exits[0][1]})
    opened, _, _ = sim.simulate(tp, obs, "squawk_cross", entry_only, rs, track_exits=False)
    (f,) = opened
    replayed = sim.replay_exit(f, obs, p.cross_stop, tp.theta, sim.LATENCY_MS)
    a, b = sim.trade_row(tp, "squawk_cross", full[0], "x"), sim.trade_row(tp, "squawk_cross", replayed, "x")
    assert {k: a[k] for k in ("pnl", "exit_type", "exit_price", "fee", "closed_s")} == \
           {k: b[k] for k in ("pnl", "exit_type", "exit_price", "fee", "closed_s")}


def test_split_is_oldest_70pct_with_a_one_hour_gap() -> None:
    ms = [{"slug": f"s{i}", "t_open": T + i * 900, "t_close": T + (i + 1) * 900} for i in range(100)]
    splits, info = sim.split_of(ms)
    assert info["in_sample"] == 70 and info["holdout"] == 26 and info["gap_dropped"] == 4
    assert max(m["t_close"] for m in ms if splits.get(m["slug"]) == "in_sample") <= \
        min(m["t_open"] for m in ms if splits.get(m["slug"]) == "holdout") - 3600


def test_report_labels_headline_conservative_and_never_uses_the_holdout_in_the_sweep() -> None:
    rows, _ = run(tape([(T + 500, bk("0.83", "0.85"))]))
    ins = [{**rows[0], "split": "in_sample", "at_s": rows[0]["at_s"] - 86400 * k} for k in range(1, 40)]
    rep = sim.build_report({"trades": rows + ins, "records": [],
                            "sweep": {"squawk_cross | a | b": ins}}, RuntimeSettings())
    st = rep["strategies"]["squawk_cross"]
    assert st["holdout"]["headline_basis"] == "worst" and st["holdout"]["headline"]["n"] == 1
    assert st["in_sample"]["headline"]["n"] == 39
    assert rep["sweep"]["slice"] == "in_sample" and rep["sweep"]["rows"][0]["n"] == 39
    assert "picked" in rep["sweep"]
    assert "SquawkBot BACKTEST" in sim.text_report({**rep, "config_hash": "x", "sim_version": "1",
                                                    "range": ["2026-11-09T00:00", "2026-11-30T00:00"]})


def test_profiles_scale_and_reach() -> None:
    rs = RuntimeSettings()
    assert sim.reach(rs.squawk.m15, "15m") == 300 and sim.reach(rs.squawk.h1, "1h") == 1200
    assert sim.reach(rs.squawk.m15.model_copy(update={"touch_max_seconds_left": 900}), "15m") == 900
    assert sim.enabled_strategies(SquawkProfile(dip_enabled=False)) == ["squawk_cross"]


def test_backfill_entries_only_with_the_haircut() -> None:
    from ticklock.research.backtest import MarketData, Snapshot
    md = MarketData("b", "btc", "15m", T, T + 900, 2, D("70000"), "UP", D("0.095"), "backfill")
    md.snapshots = [Snapshot(T + 540, 0.0, D("0.78"), D("0.76")), Snapshot(T + 600, 0.0, D("0.82"), D("0.80")),
                    Snapshot(T + 660, 0.0, D("0.84"), D("0.82"))]
    r = sim.backfill_entry(md, RuntimeSettings().squawk.m15, "squawk_cross")
    assert r is not None
    # first point inside the window at ≥ 80¢: T+600 at 82¢; fill at the worse of 82/84 + 1¢ = 85¢
    assert r["at_s"] == T + 600 and r["price"] == 0.85 and r["exit_type"] == "RESOLVED_WIN"
    assert sim.BACKFILL_LABEL.startswith("BACKFILL — stops not simulated")
