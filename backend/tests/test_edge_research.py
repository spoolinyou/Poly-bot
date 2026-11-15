"""Edge research: no feature can see the future, the arithmetic is right, and the pipeline finds a
planted inefficiency but not a phantom one."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
import pytest

from ticklock.research.edge import analysis, dataset, features, leakcheck, pipeline, selftest, synth
from ticklock.research.edge import config as cfg
from ticklock.research.edge.series import MarketData
from ticklock.research.edge.stats import cluster_mean, coef_z, pnl_per_contract, share_ci, worst_streak

T0 = 1_794_000_000 - (1_794_000_000 % 3600)


def _world(horizon: str = "5m", seed: int = 5) -> tuple[MarketData, Any, Any]:
    rng = np.random.default_rng(seed)
    n = cfg.LOOKBACK_S + 3600 + 1800
    eth, raw = synth.make_asset("eth", T0, n, rng, price=3500.0)
    btc, _ = synth.make_asset("btc", T0, n, rng)
    w = cfg.HORIZON_S[horizon]
    t_open = T0 + cfg.LOOKBACK_S + 1800
    t_open -= t_open % 3600
    t_open += 3600 - w                      # ends on the hour, so a longer sibling can end with it
    md = synth.make_market(eth, raw, horizon, t_open, rng)
    md.btc_price_to_beat = float(btc.index[t_open - T0 - 1])
    md.prior = [(t_open - w * k, 1 if k % 2 else -1) for k in range(6, 0, -1)] + [(t_open + w, 1)]
    if horizon != "1h":
        sib = synth.make_market(eth, raw, "1h", t_open + w - 3600, rng)
        md.sib_horizon, md.sib_price_to_beat = "1h", sib.price_to_beat
        md.sib_ts, md.sib_bid, md.sib_ask = sib.book_ts, sib.bid_px[:, 0].copy(), sib.ask_px[:, 0].copy()
    return md, eth, btc


def test_every_listed_feature_is_computed_and_nothing_else() -> None:
    md, eth, btc = _world()
    row = dataset.build_rows(md, eth, btc, (0.25,), (0,))[0]
    assert len(set(features.NAMES)) == len(features.NAMES)
    assert set(features.NAMES) <= set(row)
    assert {s.kind for s in features.SPECS} == {"dir", "state"}
    filled = [n for n in features.NAMES if math.isfinite(row[n])]
    assert len(filled) == len(features.NAMES), sorted(set(features.NAMES) - set(filled))


@pytest.mark.parametrize("horizon", ["5m", "15m", "1h"])
def test_no_feature_can_see_the_future(horizon: str) -> None:
    """Scramble every input that arrives after the decision second, flip the label: nothing may change."""
    md, eth, btc = _world(horizon)
    assert leakcheck.leaking_columns(md, eth, btc) == set()


def test_the_leak_check_catches_planted_leaks() -> None:
    """The check must be able to fail: a feature that peeks 30 s ahead, and one that reads the label."""
    md, eth, btc = _world()

    def peeks(m: MarketData, a: Any, b: Any, cps: tuple[float, ...], lags: tuple[int, ...]) -> list[dict[str, Any]]:
        rows = dataset.build_rows(m, a, b, cps, lags)
        for r in rows:
            r["pm_spread"] = m.view(r["t"] + 30).mid_at(0)          # the book 30 s later
            r["pos_z"] = float(a.comp[r["t"] - a.t0 + 20])          # spot 20 s later
            r["st_prev1"] = 1.0 if m.outcome == "UP" else -1.0      # the result itself
        return rows

    assert leakcheck.leaking_columns(md, eth, btc, build=peeks) == {"pm_spread", "pos_z", "st_prev1"}


def test_views_cut_every_series_at_the_decision_second() -> None:
    md, eth, _ = _world()
    t = md.t_open + 75
    av, mv = eth.view(t), md.view(t)
    # a spot sample is stamped with the second it was taken in, so the row stamped t may hold data
    # from after t: the newest visible row is the one stamped t − 1
    assert av.comp.shape[0] == cfg.LOOKBACK_S + 1 and av.comp[-1] == eth.comp[t - T0 - 1]
    assert av.buy[-1] == eth.buy[t - T0 - 1] and av.ex_mid[0, -1] == eth.ex_mid[0, t - T0 - 1]
    # the index tick stamped t arrives a fraction of a second into t+1: not visible at t, the one before is
    assert eth.index_avail[t - T0] > t and av.index_age[0] == 1
    assert av.index[-1] == eth.index[t - T0 - 1]
    # a tick stamped earlier that arrived late is hidden too
    eth.index_avail[t - T0 - 1] = t + 5.0
    late = eth.view(t)
    assert late.index_age[0] == 2 and late.index[-1] == eth.index[t - T0 - 2]
    assert (mv.book_ts <= t).all() and (mv.tr_ts <= t).all() and (mv.sib_ts <= t).all()
    assert (av.perp_t + 62 <= t).all()                      # a futures candle counts 2 s after it closes
    # the window that closes after t (appended to `prior` in the fixture) is not a known result yet
    assert len(mv.prior) == 6
    assert len(md.view(md.t_close + 1).prior) == 6 and len(md.view(md.t_close + 2).prior) == 7


def test_the_open_value_is_what_we_had_received_not_the_venues_later_stamp() -> None:
    md, eth, btc = _world()
    stamp = float(eth.index[md.t_open - T0 - 1])            # the tick the venue stamps as the price to beat
    assert features.observed_open(eth.view(md.t_open + 30), md.t_open) == stamp
    assert features.observed_open(eth.view(md.t_open), md.t_open) == stamp          # it arrived ~0.5 s before the open
    assert math.isnan(features.observed_open(eth.view(md.t_open - 1), md.t_open))   # not yet
    # the stamped value in the market record plays no part: change it and nothing moves
    before = dataset.build_rows(md, eth, btc, (0.25,), (0,))[0]
    md.price_to_beat, md.btc_price_to_beat, md.sib_price_to_beat = 1.0, 2.0, 3.0
    after = dataset.build_rows(md, eth, btc, (0.25,), (0,))[0]
    assert all(before[n] == after[n] for n in features.NAMES)
    # before the window opens there is no open value, so position features are empty, not guessed
    early = dataset.build_rows(md, eth, btc, (0.05,), (60,))[0]
    assert early["t"] < md.t_open
    for n in ("pos_z", "pos_z_index", "pos_crossings", "cu_lag_score", "cu_sibling_gap", "ll_btc_pos_z"):
        assert math.isnan(early[n]), n


def test_order_flow_imbalance_matches_a_hand_example() -> None:
    """Bid steps up 50c→51c with 50 behind it (+50); ask stays at 52c and shrinks 100→80 (+20)."""
    md, eth, _ = _world()
    t = md.t_open + 30
    nan = np.full(10, np.nan)
    md.book_ts = np.asarray([t - 3.0, t - 0.5])
    md.bid_px = np.vstack([np.r_[0.50, nan[1:]], np.r_[0.51, nan[1:]]])
    md.bid_qty = np.vstack([np.r_[100.0, nan[1:]], np.r_[50.0, nan[1:]]])
    md.ask_px = np.vstack([np.r_[0.52, nan[1:]], np.r_[0.52, nan[1:]]])
    md.ask_qty = np.vstack([np.r_[100.0, nan[1:]], np.r_[80.0, nan[1:]]])
    f = features.compute(features.Ctx(t, md.view(t), eth.view(t), None))
    depth = ((100 + 100) / 2 + (50 + 80) / 2) / 2
    assert f["pm_ofi_5s"] == pytest.approx(70.0 / depth)
    assert f["pm_ofi_1s"] == pytest.approx(70.0 / depth)       # the change happened 0.5 s ago
    assert f["pm_imb_l1"] == pytest.approx((50 - 80) / 130)
    assert f["pm_spread"] == pytest.approx(0.01)
    micro = (0.52 * 50 + 0.51 * 80) / 130
    assert f["pm_micro_minus_mid"] == pytest.approx(micro - 0.515)


def test_trade_flow_and_streak_features() -> None:
    md, eth, _ = _world()
    t = md.t_open + 60
    md.tr_ts = np.asarray([t - 50.0, t - 10.0, t - 2.0])
    md.tr_qty = np.asarray([10.0, 30.0, 20.0])
    md.tr_sign = np.asarray([-1.0, 1.0, -1.0])
    md.tr_px = np.asarray([0.5, 0.5, 0.5])
    f = features.compute(features.Ctx(t, md.view(t), eth.view(t), None))
    assert f["pmt_flow_5s"] == pytest.approx(-1.0)
    assert f["pmt_flow_15s"] == pytest.approx((30 - 20) / 50)
    assert f["pmt_flow_60s"] == pytest.approx((30 - 20 - 10) / 60)
    assert f["st_prev1"] == 1.0 and f["st_prev3"] == 1.0 and f["st_prev5"] == 1.0   # fixture alternates, newest +1


def test_distance_feature_has_the_sign_of_the_gap_to_the_price_to_beat() -> None:
    md, eth, _ = _world()
    t = md.t_open + 150
    k = md.t_open - T0 - 1                                  # the index tick that is the window's open value
    a_now = float(eth.view(t).index[-1])
    eth.index[k] = a_now * 1.01                             # opened 1% above where the index is now
    f_lo = features.compute(features.Ctx(t, md.view(t), eth.view(t), None))
    assert f_lo["pos_z_index"] < 0 and f_lo["pos_z"] < 0
    eth.index[k] = a_now * 0.99
    f_hi = features.compute(features.Ctx(t, md.view(t), eth.view(t), None))
    assert f_hi["pos_z_index"] > 0 and f_hi["pos_z"] > 0 and f_hi["pos_z_index"] > f_lo["pos_z_index"]


def test_pnl_includes_the_new_fee_tier_and_slippage() -> None:
    win = np.asarray([True, False])
    pnl = pnl_per_contract(win, np.asarray([0.60, 0.60]), cfg.THETA_TIER1, cfg.SLIPPAGE)
    fee = 0.095 * 0.61 * 0.39
    assert pnl[0] == pytest.approx(1 - 0.61 - fee) and pnl[1] == pytest.approx(-0.61 - fee)
    # "right 80% at 83c" loses money once fee and slippage are in
    w = np.asarray([True] * 80 + [False] * 20)
    assert pnl_per_contract(w, np.full(100, 0.83), cfg.THETA_TIER1, cfg.SLIPPAGE).mean() < 0
    assert worst_streak(np.asarray([True, False, False, True, False, False, False, True])) == 3


def test_rows_that_move_together_widen_the_interval() -> None:
    rng = np.random.default_rng(0)
    base = rng.random(200) < 0.6
    wins = np.repeat(base, 8)                              # each cluster of 8 is one real observation
    groups = np.repeat(np.arange(200), 8)
    _, lo_c, hi_c = share_ci(wins, groups)
    _, lo_i, hi_i = share_ci(wins, np.arange(wins.shape[0]))
    assert (hi_c - lo_c) > 2 * (hi_i - lo_i)
    _, lo, hi, _, p = cluster_mean(wins.astype(float) - 0.6, groups)
    assert lo < 0 < hi and 0.05 < p < 0.95


def test_split_is_in_time_order_with_a_gap() -> None:
    t_close = np.repeat(np.arange(0, 400) * 300, 4)
    sp = dataset.assign_split(t_close, 0.55, 0.15, 3600)
    assert set(sp) == {"train", "valid", "test", "gap"}
    assert t_close[sp == "train"].max() + 3600 <= t_close[sp == "valid"].min()
    assert t_close[sp == "valid"].max() + 3600 <= t_close[sp == "test"].min()
    assert 0.25 < (sp == "test").mean() < 0.31


def test_a_feature_is_judged_on_what_it_adds_beyond_the_price() -> None:
    """y depends on the price only: a feature that is just a noisy copy of the price adds nothing,
    while one carrying extra information does."""
    rng = np.random.default_rng(1)
    n = 6000
    lg = rng.normal(0, 1.2, n)
    extra = rng.normal(0, 1, n)
    y = (rng.random(n) < 1 / (1 + np.exp(-(lg + 0.4 * extra)))).astype(float)
    groups = np.arange(n) // 4
    base = np.column_stack([np.ones(n), lg, lg ** 3])
    _, z_copy, _ = coef_z(np.column_stack([base, lg + rng.normal(0, 1, n)]), y, groups)
    _, z_real, _ = coef_z(np.column_stack([base, extra]), y, groups)
    assert abs(z_copy) < 3 and z_real > 6


def _rule_frame() -> tuple[pd.DataFrame, np.ndarray]:
    rows = []
    p = []
    for i in range(40):
        for cp, prob in ((0.05, 0.55), (0.10, 0.72), (0.25, 0.9), (0.50, 0.95)):
            rows.append({"slug": f"m{i:02d}", "cp": cp, "t": i * 300 + cp * 300, "t_close": i * 300 + 300,
                         "cluster": i // 3, "asset": "btc", "horizon": "5m", "y_up": 1 if i % 5 else 0,
                         "bid": prob - 0.02, "ask": prob - 0.01, "x1_bid": prob - 0.02, "x1_ask": prob,
                         "bid_size": 500.0, "ask_size": 500.0, "pos_crossings": 0.0, "vol_ratio": 1.0})
            p.append(prob)
    return pd.DataFrame(rows), np.asarray(p)


def test_a_rule_calls_each_market_once_at_the_first_checkpoint_that_qualifies() -> None:
    te, p = _rule_frame()
    rules = analysis.judge_rules(analysis.rule_grid(te, p, "model"))
    by = {(r["bar"], r["max_price"], r["latest"], r["skip"]): r for r in rules}
    r = by[(0.70, None, 0.50, "none")]
    assert r["n"] == 40 and r["price"] == pytest.approx(0.71)          # first qualifying checkpoint is 10%
    assert r["right"] == pytest.approx(0.8) and r["worst_streak"] == 1
    assert by[(0.80, None, 0.10, "none")]["n"] == 0                     # 90% is only reached at 25%
    assert by[(0.80, None, 0.25, "none")]["price"] == pytest.approx(0.89)
    assert by[(0.70, 0.65, 0.50, "none")]["n"] == 0                     # never that cheap once it is 70% sure
    assert r["ev_fill_1s_later"] < r["ev"]                              # the ask was 1c higher a second later
    # right 80% at 71c is profitable here, but 40 calls is far under the gate
    assert r["unproven"] and not r["gate"]
    hi = by[(0.80, None, 0.50, "none")]
    assert hi["price"] == pytest.approx(0.89) and hi["verdict"] == "loses money"   # 80% right at 89c


@pytest.fixture(scope="module")
def worlds() -> dict[str, dict[str, Any]]:
    return {"efficient": pipeline.analyse(selftest.simulate(book_lag_s=0)),
            "stale": pipeline.analyse(selftest.simulate(book_lag_s=20))}


def test_pipeline_finds_no_edge_when_the_price_is_efficient(worlds: dict[str, dict[str, Any]]) -> None:
    rep = worlds["efficient"]
    assert rep["status"] == "ok"
    assert rep["combine"]["chosen"] == "M0 price only"
    assert not [r for r in rep["rules"] if r["gate"]]
    assert not [r for r in rep["rules"] if r["source"] == "price" and r["verdict"] == "profitable" and r["n"] >= 300]
    # classic indicators and streaks must not "survive" by chance in bulk
    surv = [r["feature"] for r in rep["screen"] if r["window"] == "all" and r["survives"]]
    assert sum(1 for s in surv if s.startswith(("ci_", "st_", "tm_"))) <= 2, surv


def test_pipeline_finds_a_planted_lag_and_ranks_lead_lag_features_first(worlds: dict[str, dict[str, Any]]) -> None:
    rep = worlds["stale"]
    scr = sorted([r for r in rep["screen"] if r["window"] == "all" and r.get("status") == "ok"],
                 key=lambda r: -r["gain"])
    top = [r["feature"] for r in scr[:6]]
    assert {"cu_lag_score", "ll_raw_minus_index_z"} & set(top), top
    assert rep["combine"]["chosen"] != "M0 price only"
    best = {m["model"]: m for m in rep["models_test"] if m["window"] == "all"}[rep["combine"]["chosen"]]
    assert best["gain_lo"] > 0                                   # beats the price out of sample
    cheap = [r for r in rep["rules"] if r["source"] == "model" and r["max_price"] == 0.65 and r["n"] >= 30]
    assert cheap and max(r["ev"] for r in cheap) > 0.05          # cheap, confident calls pay when a lag exists
    # the fixed look-ahead check and the report both run on this output
    from ticklock.research.edge import report
    text = report.render(rep)
    assert "## rank_all" in text and "FINAL SLICE" in text and all(len(s) < 20000 for s in text.split("## "))


async def test_the_nightly_rerun_reports_ok_failure_and_timeout_without_raising() -> None:
    import sys

    from ticklock.research.edge.schedule import run_edge_job
    ok = await run_edge_job((sys.executable, "-c", "print('EDGE RESEARCH — x'); print('EDGE_RUN_OK')"))
    assert ok["status"] == "ok" and "EDGE RESEARCH" in ok["summary"]
    bad = await run_edge_job((sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)"))
    assert bad["status"] == "failed" and "boom" in bad["summary"]
    # exit code 0 without the marker is not success (e.g. the job printed "not enough data" and stopped early)
    assert (await run_edge_job((sys.executable, "-c", "print('hello')")))["status"] == "failed"
    slow = await run_edge_job((sys.executable, "-c", "import time; time.sleep(30)"), timeout_s=0.5)
    assert slow["status"] == "timeout"
    assert (await run_edge_job(("/nonexistent/python",)))["status"] == "failed"
