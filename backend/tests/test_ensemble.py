"""The algorithm ensemble (DECISIONS D38): live features equal research features, the algos and
the combiner fit and judge honestly, and the Engine only applies a model file it can trust."""

from __future__ import annotations

import copy
import json
import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from ticklock.research.edge import config as cfg
from ticklock.research.edge import dataset, ensemble, features, livedata, pipeline, selftest, synth
from ticklock.research.edge.series import AssetData, MarketData

T0 = 1_794_000_000 - (1_794_000_000 % 3600)


def _as_recorded(a: AssetData) -> AssetData:
    """What the research loader reads back: an exchange with no mid has no spread either."""
    spr = np.where(np.isfinite(a.ex_mid), a.ex_spread, np.nan)
    return AssetData(a.asset, a.t0, a.index, np.round(a.index_avail, 3), a.ex_mid, spr, a.buy, a.sell)


def _book_rows(md: MarketData) -> list[dict[str, Any]]:
    rows = []
    for i in range(md.book_ts.shape[0]):
        rows.append({"slug": md.slug, "ts": datetime.fromtimestamp(float(md.book_ts[i]), UTC),
                     "bids": [[repr(float(p)), repr(float(q))] for p, q in zip(md.bid_px[i], md.bid_qty[i], strict=True)],
                     "asks": [[repr(float(p)), repr(float(q))] for p, q in zip(md.ask_px[i], md.ask_qty[i], strict=True)]})
    return rows


def _trade_rows(md: MarketData) -> list[dict[str, Any]]:
    return [{"slug": md.slug, "ts": datetime.fromtimestamp(float(md.tr_ts[i]), UTC), "price": float(md.tr_px[i]),
             "qty": float(md.tr_qty[i]), "taker_side": "ORDER_SIDE_BUY" if md.tr_sign[i] > 0 else "ORDER_SIDE_SELL"}
            for i in range(md.tr_ts.shape[0])]


def test_live_features_equal_the_features_the_algos_were_fitted_on() -> None:
    rng = np.random.default_rng(21)
    n = livedata.SPAN_S + 1800
    eth_raw, eth_b = synth.make_asset("eth", T0, n, rng, price=3500.0)
    btc_raw, _ = synth.make_asset("btc", T0, n, rng)
    eth, btc = _as_recorded(eth_raw), _as_recorded(btc_raw)
    t_open = T0 + livedata.SPAN_S + 300
    t_open -= t_open % 900
    md = synth.make_market(eth_raw, eth_b, "5m", t_open, rng)
    md.prior = [(t_open - 300 * k, 1 if k % 2 else -1) for k in range(4, -1, -1)]   # the last one ends at the open
    rows = {a.asset: livedata.seed_rows_from_asset(a) for a in (eth, btc)}
    books, trades = _book_rows(md), _trade_rows(md)
    for frac in (0.05, 0.25, 0.5):
        t = t_open + round(frac * 300)
        # feed the live store what the recorder would have handed it by second t, in time order
        store = livedata.LiveStore()
        for idx, spot in rows.values():
            store.on_rows("index", [r for r in idx if r["ts"].timestamp() <= t + 1])
            store.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t])
        store.on_rows("book", [r for r in books if r["ts"].timestamp() <= t + 1])
        store.on_rows("trade", [r for r in trades if r["ts"].timestamp() <= t + 1])
        for tc, o in md.prior:
            store.result("eth", "5m", tc, "UP" if o > 0 else "DOWN")
        want = dataset.build_rows(md, eth, btc, (frac,), (0,))[0]
        live_md = store.market_data(md.slug, "eth", "5m", t_open, t_open + 300)
        got = store.features_for([live_md], t)[md.slug]
        bad = [k for k in features.NAMES if not (
            (math.isnan(want[k]) and math.isnan(got[k])) or math.isclose(want[k], got[k], rel_tol=1e-6, abs_tol=1e-8))]
        assert bad == [], {k: (want[k], got[k]) for k in bad[:8]}


@pytest.fixture(scope="module")
def worlds() -> dict[str, Any]:
    eff, stale = selftest.simulate(book_lag_s=0), selftest.simulate(book_lag_s=20)
    return {"efficient": (eff, ensemble.evaluate(eff)), "stale": (stale, ensemble.evaluate(stale))}


def test_in_an_efficient_market_the_algos_do_not_beat_the_price(worlds: dict[str, Any]) -> None:
    _, ev = worlds["efficient"]
    assert ev["status"] == "ok" and len(ev["algos"]) == len(ensemble.ALGOS)
    e = ev["ensemble"]
    assert e["gain_lo"] < 0 < e["gain_hi"] or e["gain_hi"] < 0          # never "clearly better than the price"
    assert all(r["verdict"] != "profitable" or r["unproven"] for r in ev["rules"] if r["n"])


def test_when_the_price_is_stale_the_momentum_algo_and_the_ensemble_see_it(worlds: dict[str, Any]) -> None:
    _, ev = worlds["stale"]
    by = {a["algo"]: a for a in ev["algos"]}
    assert by["momentum"]["gain_vs_price"] > by["streak"]["gain_vs_price"]
    assert ev["ensemble"]["gain_lo"] > 0                                # beats the price out of sample
    assert ev["ensemble"]["right"] > ev["price"]["right"]


def test_the_model_file_round_trips_and_applies(worlds: dict[str, Any]) -> None:
    df, ev = worlds["stale"]
    model = ensemble.validate(json.loads(json.dumps(ensemble.fit_model(df, T0, ev))))
    rows = df[(df["lag"] == 0) & (df["cp"] == 0.25)]
    row = rows[rows["st_prev5"].notna()].iloc[-1]                     # a market with earlier windows to count
    feats = {k: float(row[k]) for k in features.NAMES}
    out = ensemble.apply(model, feats, "5m")
    assert out["side"] in ("UP", "DOWN") and 0.5 <= out["conf"] <= 1
    assert len(out["algos"]) == len(ensemble.ALGOS)
    assert out["voting"] >= ensemble.MIN_VOTING and out["usable"] is True
    assert out["agree"] <= out["voting"]
    # an algo with no inputs has no view (its vote is its baseline, and it is not counted as voting)
    blank = ensemble.apply(model, {k: (math.nan if k.startswith("st_") else v) for k, v in feats.items()}, "5m")
    streak = next(a for a in blank["algos"] if a["name"] == "streak")
    assert streak["inputs"] == 0 and blank["voting"] == out["voting"] - 1
    # a horizon the model has no fit for falls back to the pooled one
    assert ensemble.apply(model, feats, "1h")["side"] in ("UP", "DOWN")
    # each algo's pull: shares add to 1, the side holding most of the pull is the side of the vote
    assert sum(a["share"] for a in out["algos"]) == pytest.approx(1.0, abs=1e-3)
    assert out["weight_side"] >= 0.5 and out["pulling_up"] + out["pulling_down"] <= len(ensemble.ALGOS)
    assert all(a["toward"] in ("UP", "DOWN", None) for a in out["algos"])
    # with too few algos holding enough inputs the vote is shown but not usable
    thin = ensemble.apply(model, {k: (v if k.startswith("st_") else math.nan) for k, v in feats.items()}, "5m")
    assert thin["voting"] <= 2 and thin["usable"] is False


def test_an_old_model_is_refused() -> None:
    df = selftest.simulate(hours=30.0, book_lag_s=0)
    m = json.loads(json.dumps(ensemble.fit_model(df, T0)))
    ensemble.validate(m, T0 + 3600)
    with pytest.raises(ensemble.InvalidModel, match="4 days"):
        ensemble.validate(m, T0 + ensemble.MAX_MODEL_AGE_S + 1)


def test_a_second_that_changes_while_a_vote_computes_is_not_cached_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(9)
    raw, _ = synth.make_asset("eth", T0, livedata.SPAN_S + 60, rng, price=3500.0)
    _idx, spot = livedata.seed_rows_from_asset(_as_recorded(raw))
    t = T0 + livedata.SPAN_S
    store = livedata.LiveStore()
    store.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t])
    late_second = t - 1000                                  # older than the always-recomputed tail
    late = [{**r, "bid": r["bid"] * 2, "ask": r["ask"] * 2} for r in spot
            if r["ts"].timestamp() == late_second and r["bid"] is not None]
    real = livedata.composite

    def composite_with_a_late_row(ex_mid: np.ndarray) -> np.ndarray:
        store.on_rows("spot", late)                       # arrives on the event loop mid-computation
        return real(ex_mid)
    monkeypatch.setattr(livedata, "composite", composite_with_a_late_row)
    store.asset_data("eth", t)
    monkeypatch.setattr(livedata, "composite", real)
    ring = store.assets["eth"]
    i = late_second % livedata.SPAN_S
    assert ring.c_sec[i] != late_second                     # not cached with the value from before the row
    fresh = livedata.LiveStore()
    fresh.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t])
    fresh.on_rows("spot", late)
    k = late_second - (t - livedata.SPAN_S + 600)
    assert store.asset_data("eth", t).comp[k] == pytest.approx(fresh.asset_data("eth", t).comp[k])


def test_the_first_index_tick_of_a_second_wins_as_in_the_database() -> None:
    store = livedata.LiveStore()
    ts = datetime.fromtimestamp(T0, UTC)
    store.on_rows("index", [{"asset": "btc", "ts": ts, "value": 1.0, "received_ms": T0 * 1000 + 100},
                            {"asset": "btc", "ts": ts, "value": 2.0, "received_ms": T0 * 1000 + 900}])
    assert store.index_at("btc", T0) == 1.0


def test_no_streak_rather_than_a_shifted_one_when_the_last_window_is_not_known() -> None:
    rng = np.random.default_rng(4)
    raw, b = synth.make_asset("btc", T0, livedata.SPAN_S + 900, rng)
    t_open = T0 + livedata.SPAN_S - (T0 + livedata.SPAN_S) % 300
    md = synth.make_market(raw, b, "5m", t_open, rng)
    idx, spot = livedata.seed_rows_from_asset(_as_recorded(raw))
    store = livedata.LiveStore()
    store.on_rows("index", idx)
    store.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t_open + 30])
    for k in range(5, 0, -1):                               # results up to the window before last
        store.result("btc", "5m", t_open - 300 * k, "UP")
    f = store.features_for([store.market_data(md.slug, "btc", "5m", t_open, t_open + 300)], t_open + 30)[md.slug]
    assert math.isnan(f["st_prev1"]) and math.isnan(f["st_prev5"])
    store.result("btc", "5m", t_open, "DOWN")
    f = store.features_for([store.market_data(md.slug, "btc", "5m", t_open, t_open + 300)], t_open + 30)[md.slug]
    assert f["st_prev1"] == -1.0
    store.result("btc", "5m", t_open, "UP")                 # the venue's settlement replaces a provisional one
    f = store.features_for([store.market_data(md.slug, "btc", "5m", t_open, t_open + 300)], t_open + 30)[md.slug]
    assert f["st_prev1"] == 1.0


@pytest.mark.parametrize("breakit", [
    lambda m: m.update(version=99),
    lambda m: m["algos"].pop(),
    lambda m: m["algos"][0]["features"].append("not_a_feature"),
    lambda m: m["algos"][1]["params"]["*"]["coef"].__setitem__(0, float("nan")),
    lambda m: m["algos"][2]["params"]["*"]["sd"].__setitem__(0, 0.0),
    lambda m: m["stack"]["*"]["coef"].pop(),
    lambda m: m["stack"].update(weird={"intercept": 0, "coef": [0] * len(ensemble.ALGOS)}),
    lambda m: m.update(stack="x"),
    lambda m: m.update(code="0" * 16),                                   # fitted by other code
    lambda m: m.update(feature_version="0"),
    lambda m: m["algos"][2]["params"]["*"]["sd"].__setitem__(0, 1e-300),   # would overflow to NaN
    lambda m: m["algos"][3]["params"]["*"]["coef"].__setitem__(0, 1e6),
    lambda m: m["stack"]["*"].update(intercept=1e6),
])
def test_a_damaged_or_foreign_model_file_is_refused(worlds: dict[str, Any], breakit: Any) -> None:
    df, _ = worlds["efficient"]
    good = json.loads(json.dumps(ensemble.fit_model(df, T0)))
    ensemble.validate(copy.deepcopy(good))
    bad = copy.deepcopy(good)
    breakit(bad)
    with pytest.raises(ensemble.InvalidModel):
        ensemble.validate(bad)


def test_the_research_job_writes_the_model_and_the_report_section(tmp_path: Any, worlds: dict[str, Any]) -> None:
    df, _ = worlds["stale"]
    rep = pipeline.analyse(df)
    path = pipeline.save_ensemble(tmp_path, df, rep)
    assert path is not None and path.exists()
    ensemble.validate(json.loads(path.read_text()))
    from ticklock.research.edge import report
    assert "Algorithm ensemble" in "\n".join(report.section(rep, "algos"))
    assert cfg.FEATURE_VERSION == json.loads(path.read_text())["feature_version"]


def test_the_live_stores_cached_composite_equals_a_fresh_one() -> None:
    """The store caches the spot composite per second and redoes only the newest seconds; voting
    every few seconds must give the same numbers as building everything from scratch."""
    rng = np.random.default_rng(5)
    n = livedata.SPAN_S + 1200
    raw, _ = synth.make_asset("eth", T0, n, rng, price=3500.0)
    idx, spot = livedata.seed_rows_from_asset(_as_recorded(raw))
    t1 = T0 + livedata.SPAN_S
    store = livedata.LiveStore()
    fed = 0
    spot.sort(key=lambda r: r["ts"])
    for t in range(t1, t1 + 900, 5):                       # one vote every 5 s, rows arriving as they would
        new = [r for r in spot[fed:] if r["ts"].timestamp() <= t]
        fed += len(new)
        store.on_rows("spot", new)
        store.on_rows("index", [r for r in idx if t - 5 < r["ts"].timestamp() <= t + 1])
        warm = store.asset_data("eth", t)
    fresh = livedata.LiveStore()
    fresh.on_rows("spot", spot[:fed])
    cold = fresh.asset_data("eth", t)
    view = slice(-cfg.LOOKBACK_S - 2, None)                # the part the features read
    assert np.allclose(warm.comp[view], cold.comp[view], equal_nan=True, rtol=0, atol=1e-9)
    assert np.allclose(warm.spread[view], cold.spread[view], equal_nan=True)


def test_the_live_store_keeps_only_the_book_history_the_features_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A long window's books are trimmed to the last few minutes (4 snapshots a second would pile up
    for a day otherwise) and the features come out the same as with everything kept."""
    rng = np.random.default_rng(8)
    n = livedata.SPAN_S + 3600
    raw, b = synth.make_asset("btc", T0, n, rng)
    rec = _as_recorded(raw)
    t_open = T0 + livedata.SPAN_S - (T0 + livedata.SPAN_S) % 3600
    md = synth.make_market(raw, b, "1h", t_open, rng)
    t = t_open + 3240
    books = [r for r in _book_rows(md) if r["ts"].timestamp() <= t + 1]
    dense = []                                    # four snapshots a second, as the recorder may send
    for r in books:
        for k in range(4):
            dense.append({**r, "ts": datetime.fromtimestamp(r["ts"].timestamp() + k * 0.25, UTC)})
    dense = sorted((r for r in dense if r["ts"].timestamp() <= t + 1), key=lambda r: r["ts"])
    trades = [r for r in _trade_rows(md) if r["ts"].timestamp() <= t + 1]
    idx, spot = livedata.seed_rows_from_asset(rec)

    def run() -> tuple[dict[str, float], int]:
        st = livedata.LiveStore()
        st.on_rows("index", [r for r in idx if r["ts"].timestamp() <= t + 1])
        st.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t])
        st.on_rows("book", dense)
        st.on_rows("trade", trades)
        return st.features_for([st.market_data(md.slug, "btc", "1h", t_open, t_open + 3600)], t)[md.slug], len(st.books[md.slug].ts)

    trimmed, kept = run()
    newest = dense[-1]["ts"].timestamp()
    recent = sum(1 for r in dense if r["ts"].timestamp() > newest - livedata.BOOK_KEEP_S)
    assert len(dense) > 10_000 and recent <= kept <= recent + 65
    monkeypatch.setattr(livedata, "BOOK_KEEP_S", 10**9)
    full, kept_all = run()
    assert kept_all == len(dense)
    bad = [k for k in features.NAMES if not ((math.isnan(full[k]) and math.isnan(trimmed[k])) or math.isclose(full[k], trimmed[k], rel_tol=1e-9, abs_tol=1e-12))]
    assert bad == []


def test_the_futures_inputs_live_equal_research_once_the_engine_has_the_candles() -> None:
    rng = np.random.default_rng(31)
    n = livedata.SPAN_S + 900
    raw, b = synth.make_asset("btc", T0, n, rng)
    rec = _as_recorded(raw)
    t = T0 + livedata.SPAN_S + 600
    t_open = t - 150 - (t - 150) % 300
    md = synth.make_market(raw, b, "5m", t_open, rng)
    perp_t = np.arange(T0, t - 61, 60, dtype=np.int64)
    perp_c = np.asarray([float(raw.ex_mid[0, int(pt - T0 + 59)]) * 1.0004 for pt in perp_t]) + rng.normal(0, 2, perp_t.shape[0])
    rec.perp_t, rec.perp_close = perp_t, perp_c
    want = dataset.build_rows(md, rec, None, ((t - t_open) / 300,), (0,))[0]
    idx, spot = livedata.seed_rows_from_asset(rec)
    store = livedata.LiveStore()
    store.on_rows("index", [r for r in idx if r["ts"].timestamp() <= t + 1])
    store.on_rows("spot", [r for r in spot if r["ts"].timestamp() <= t])
    store.on_rows("book", [r for r in _book_rows(md) if r["ts"].timestamp() <= t + 1])
    store.set_perp("btc", perp_t, perp_c)
    got = store.features_for([store.market_data(md.slug, "btc", "5m", t_open, t_open + 300)], t)[md.slug]
    assert math.isfinite(want["dv_basis_dev"]) and got["dv_basis_dev"] == pytest.approx(want["dv_basis_dev"], rel=1e-6)
    for k in ("dv_perp_lead", "htf_ret_1h", "htf_ret_2h", "pm_mid_ret_open", "pm_range_pos", "pm_mid_dev_120s"):
        assert (math.isnan(want[k]) and math.isnan(got[k])) or got[k] == pytest.approx(want[k], rel=1e-6, abs=1e-9), k


def test_the_combiner_never_turns_an_algos_call_around() -> None:
    """Owner, 2026-11-27: "13/13 agree DOWN, so why is there green on the bar?" — the free combiner
    gave correlated algos negative weights. Weights are now ≥ 0; a useless algo gets 0."""
    rng = np.random.default_rng(5)
    n = 4000
    truth = rng.normal(0, 1, n)
    y = (rng.random(n) < 1 / (1 + np.exp(-truth))).astype(float)
    err = rng.normal(0, 1.0, n)
    good = truth + err                                # an algo with a big error
    shadow = err + rng.normal(0, 0.2, n)              # an algo that mostly reads that same error
    noise = rng.normal(0, 1, n)
    design = np.column_stack([np.ones(n), good, good + rng.normal(0, 0.1, n), shadow, noise])
    pen = np.concatenate([[1e-6], np.full(4, ensemble.RIDGE)])
    from ticklock.research.edge.stats import fit_logit
    assert float(np.min(fit_logit(design, y, penal=pen)[1:])) < 0          # free fit: some weight is negative
    b = ensemble.fit_nonneg(design, y, pen)
    assert float(np.min(b[1:])) >= 0 and b[1] + b[2] > 0.5                 # none negative; the signal is kept


def test_a_model_with_a_negative_combiner_weight_is_refused(worlds: dict[str, Any]) -> None:
    df, ev = worlds["stale"]
    model = json.loads(json.dumps(ensemble.fit_model(df, T0, ev)))
    assert all(min(p["coef"]) >= 0 for p in model["stack"].values())          # what the research now writes
    ensemble.validate(copy.deepcopy(model))
    st = next(iter(model["stack"].values()))
    st["coef"][0] = -0.2
    with pytest.raises(ensemble.InvalidModel, match="negative"):
        ensemble.validate(model, None)
