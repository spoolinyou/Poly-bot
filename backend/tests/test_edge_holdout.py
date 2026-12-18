"""Holdout trades for the research-model and ensemble strategies (DECISIONS D76): the live entry rules
applied to the edge research's untouched newest slice, and a nightly gate that reads them only when
they are fresh and written for the rule the Engine runs."""

from __future__ import annotations

import json
import math
import time
from typing import Any

import numpy as np
import pandas as pd
import pytest

from ticklock.config_schema import RuntimeSettings
from ticklock.research.edge import config as cfg
from ticklock.research.edge import ensemble, holdout, pipeline, selftest
from ticklock.research.edge.stats import pnl_per_contract
from ticklock.strategies import by_id, specs_for


def _frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    base = {"asset": "btc", "horizon": "5m", "t_open": 2_000, "t_close": 2_300, "lag": 0, "y_theta_listed": 0.095}
    out = []
    for r in rows:
        d = {**base, **r}
        d.setdefault("t", d["t_open"] + round(d["cp"] * (d["t_close"] - d["t_open"])))
        out.append(d)
    return pd.DataFrame(out)


def test_frozen_rules_are_the_rules_the_engine_runs() -> None:
    """A changed entry rule must move its freeze date: trades from before the change judge another rule."""
    specs = {s.id: s for s in specs_for(RuntimeSettings())}
    for sid in holdout.STRATEGIES:
        assert by_id(sid) is not None
        assert holdout._norm(specs[sid].params) == holdout._norm(holdout.FROZEN[sid][1]), sid
        assert holdout.frozen_s(sid) > 1_793_000_000                    # after the research that chose it


def test_research_rule_takes_the_first_checkpoint_that_clears_its_bar() -> None:
    te = _frame([
        # market a: 5 % read has no quote, 10 % edge too small, 25 % clears → one trade at 25 %
        {"slug": "a", "cp": 0.05, "bid": np.nan, "ask": np.nan, "y_up": 1},
        {"slug": "a", "cp": 0.10, "bid": 0.58, "ask": 0.60, "y_up": 1},
        {"slug": "a", "cp": 0.25, "bid": 0.50, "ask": 0.52, "y_up": 1},
        {"slug": "a", "cp": 0.50, "bid": 0.30, "ask": 0.32, "y_up": 1},        # past max_frac_elapsed
        # market b: DOWN read clears at 5 % (pays 1 − bid); loses
        {"slug": "b", "cp": 0.05, "bid": 0.55, "ask": 0.57, "y_up": 1},
        {"slug": "b", "cp": 0.10, "bid": 0.60, "ask": 0.62, "y_up": 1},
        # market c: a 15-minute window is not traded
        {"slug": "c", "cp": 0.05, "bid": 0.40, "ask": 0.42, "y_up": 1, "horizon": "15m", "t_close": 2_900},
        # market d: opened before the freeze date
        {"slug": "d", "cp": 0.05, "bid": 0.40, "ask": 0.42, "y_up": 1, "t_open": 500, "t_close": 800},
    ])
    p = np.asarray([0.9, 0.62, 0.62, 0.99, 0.25, 0.25, 0.9, 0.9])
    params = holdout.FROZEN["research_edge"][1]
    trades = holdout.research_trades(te, p, params, since_s=1_000)
    assert [(t["slug"], t["cp"], t["side"], t["win"]) for t in trades] == [("b", 0.05, "DOWN", False),
                                                                           ("a", 0.25, "UP", True)]
    a = trades[1]
    paid = 0.52 + cfg.SLIPPAGE
    assert a["price"] == 0.52 and a["edge"] == pytest.approx(0.62 - paid - 0.095 * paid * (1 - paid), abs=1e-4)
    assert trades[0]["price"] == pytest.approx(0.45)
    # at 10 % market a's edge is 0.62 − 0.61 − fee < 4¢: the 2¢ rule doesn't take it either
    assert holdout.research_trades(te, p, holdout.FROZEN["research_edge_2c"][1], 1_000)[1]["cp"] == 0.25


def test_the_markets_own_fee_prices_the_read() -> None:
    te = _frame([{"slug": "a", "cp": 0.05, "bid": 0.50, "ask": 0.52, "y_up": 1, "y_theta_listed": 0.30}])
    rule = holdout.FROZEN["research_edge_2c"][1]
    assert holdout.research_trades(te, np.asarray([0.60]), rule, 0) == []         # 6¢ − 0.3·fee < 2¢
    te["y_theta_listed"] = np.nan                                                  # unknown → tier-1 fee
    t = holdout.research_trades(te, np.asarray([0.60]), rule, 0)
    assert len(t) == 1 and t[0]["theta"] == cfg.THETA_TIER1


def _fitted(hours: float = 30.0) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    df = selftest.simulate(hours=hours, book_lag_s=20)
    d = df[df["lag"] == 0].reset_index(drop=True)
    return d, ensemble.fit_algos(d), ensemble.fit_stack(d)[0]


def test_vectorised_votes_equal_the_engines_apply() -> None:
    d, algos, stack = _fitted()
    rows = d.sample(80, random_state=1).reset_index(drop=True)
    # knock inputs out so some algos lose their vote
    rows.loc[::3, list(ensemble.ALGOS[0].features)] = np.nan
    rows.loc[::4, list(ensemble.ALGOS[3].features[:15])] = np.nan
    lg = ensemble.algo_logits(algos, rows)
    hz = rows["horizon"].to_numpy()
    p = ensemble.combine(stack, lg, hz)
    coefs = np.vstack([np.asarray((stack.get(str(h)) or stack["*"])["coef"]) for h in hz])
    v = holdout.ensemble_votes([a.features for a in ensemble.ALGOS], rows, lg, coefs, p, ensemble.MIN_INPUT_SHARE)
    model = {"algos": [{"params": algos[a.name]} for a in ensemble.ALGOS], "stack": stack}
    names = [f for a in ensemble.ALGOS for f in a.features]
    for i in range(len(rows)):
        live = ensemble.apply(model, {f: float(rows[f].iat[i]) for f in names}, str(hz[i]))
        assert live["p_up"] == pytest.approx(p[i], abs=1e-4)
        assert (live["agree"], live["voting"]) == (v["agree"][i], v["voting"][i])
        assert live["weight_side"] == pytest.approx(v["weight_side"][i], abs=1e-4)
    assert v["voting"].min() < len(ensemble.ALGOS)                    # the knock-outs were felt


def test_ensemble_rule_applies_every_bar() -> None:
    te = _frame([{"slug": s, "cp": 0.10, "bid": 0.60, "ask": 0.62, "y_up": 1} for s in "abcdefg"]
                + [{"slug": "h", "cp": 0.75, "bid": 0.60, "ask": 0.62, "y_up": 1}])
    p = np.asarray([0.80, 0.80, 0.80, 0.70, 0.80, 0.80, 0.66, 0.80])
    votes = {"agree": np.asarray([8, 5, 8, 8, 8, 8, 8, 8]), "voting": np.asarray([10, 10, 6, 10, 10, 10, 10, 10]),
             "weight_side": np.asarray([0.9, 0.9, 0.9, 0.9, 0.6, 0.9, 0.9, 0.9])}
    te.loc[te["slug"] == "f", ["bid", "ask"]] = [0.75, 0.77]                     # 80 % sure at 77¢: no edge
    params = holdout.FROZEN["algo_ensemble"][1]
    trades = holdout.ensemble_trades(te, p, votes, params, ensemble.MIN_VOTING, 0)
    # b: 5 agree; c: 6 voting; d: 70 % sure; e: 60 % pull; f: no edge; g: 66 %; h: past half-way
    assert [t["slug"] for t in trades] == ["a"]
    assert trades[0]["agree"] == 8 and trades[0]["voting"] == 10


def _doc(tmp_path, trades: list[dict[str, Any]] | None = None, **over: Any) -> Any:  # type: ignore[no-untyped-def]
    t = {"slug": "a", "asset": "btc", "horizon": "5m", "t_open": 1, "t_close": 2, "t": 1, "cp": 0.05,
         "side": "UP", "conf": 0.7, "price": 0.6, "theta": 0.095, "edge": 0.05, "win": True}
    per = {sid: (trades if trades is not None else [t]) for sid in holdout.STRATEGIES}
    doc = holdout.document(per, 1, 2)
    doc.update(over)
    holdout.save(tmp_path, doc)
    return tmp_path / holdout.FILE


def test_the_gate_reads_only_a_fresh_file_for_the_rule_the_engine_runs(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sid, params = "research_edge", holdout.FROZEN["research_edge"][1]
    with pytest.raises(holdout.Unusable, match="no edge research holdout"):
        holdout.load(tmp_path / holdout.FILE, sid, params)
    path = _doc(tmp_path)
    assert len(holdout.load(path, sid, params)["trades"]) == 1
    with pytest.raises(holdout.Unusable, match="days old"):
        holdout.load(path, sid, params, now_s=time.time() + holdout.MAX_AGE_S + 60)
    with pytest.raises(holdout.Unusable, match="different rule"):
        holdout.load(path, sid, {**params, "min_edge": 0.03})
    with pytest.raises(holdout.Unusable, match="another version"):
        holdout.load(_doc(tmp_path, version=holdout.VERSION + 1), sid, params)
    for bad in ({"price": 1.0}, {"price": float("nan")}, {"side": "YES"}, {"win": 1}, {"theta": -0.1}):
        t = {"slug": "a", "side": "UP", "price": 0.6, "theta": 0.095, "win": True, **bad}
        with pytest.raises(holdout.Unusable, match="malformed"):
            holdout.load(_doc(tmp_path, [t]), sid, params)
    doc = json.loads(path.read_text())
    doc["strategies"][sid]["why_none"] = "research model: not enough rows"
    path.write_text(json.dumps(doc))
    with pytest.raises(holdout.Unusable, match="not enough rows"):
        holdout.load(path, sid, params)


def test_dollars_are_the_researchs_per_contract_pnl() -> None:
    for win, price, theta in ((True, 0.6, 0.095), (False, 0.6, 0.095), (True, 0.995, 0.2), (False, 0.12, 0.0)):
        pnl, fee, slip = holdout.dollars({"win": win, "price": price, "theta": theta}, 5.0)
        paid = min(price + cfg.SLIPPAGE, 1.0)
        qty = 5.0 / (paid + theta * paid * (1 - paid))
        per = float(pnl_per_contract(np.asarray([win]), np.asarray([price]), theta, cfg.SLIPPAGE)[0])
        assert pnl == pytest.approx(qty * per) and fee == pytest.approx(qty * theta * paid * (1 - paid))
        assert slip == pytest.approx(qty * (paid - price)) and qty * paid + fee == pytest.approx(5.0)


def test_nightly_summaries_come_from_the_file_or_are_empty_with_the_reason(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from ticklock.research import nightly
    from ticklock.settings import get_settings
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        rt = RuntimeSettings()
        out, info = nightly.edge_holdout(rt)
        assert set(out) == set(holdout.STRATEGIES)
        assert all(v["n"] == 0 and v["p_value"] == 1.0 and "no edge research holdout" in v["unusable"]
                   for v in out.values())
        win = {"slug": "a", "side": "UP", "price": 0.6, "theta": 0.095, "win": True}
        lose = {**win, "win": False}
        _doc(tmp_path / "edge", [win] * 7 + [lose] * 3)
        out, info = nightly.edge_holdout(rt)
        s = out["algo_ensemble"]
        assert s["n"] == 10 and s["wins"] == 7 and s["unusable"] is None and info["algo_ensemble"]["n"] == 10
        usd = 5.0 * float(rt.thresholds.called_size_fraction)
        assert s["pnl"] == pytest.approx(7 * holdout.dollars(win, usd)[0] + 3 * holdout.dollars(lose, usd)[0])
        assert s["label"] == "backtest" and s["source"].startswith("edge research holdout")
    finally:
        get_settings.cache_clear()


@pytest.fixture(scope="module")
def built() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(report, file with the freeze dates lifted, file with the real freeze dates) for one simulated run."""
    df = selftest.simulate(hours=60.0, book_lag_s=20)
    hold: dict[str, Any] = {}
    rep = pipeline.analyse(df, None, hold)
    real = holdout.build(df, hold.get("m1"), hold.get("why", ""))
    saved = dict(holdout.FROZEN)
    try:   # the simulated days are older than the freeze dates: lift them to see the trades
        for k, (_, p) in saved.items():
            holdout.FROZEN[k] = ("1970-01-01T00:00:00+00:00", p)
        lifted = holdout.build(df, hold.get("m1"), hold.get("why", ""))
    finally:
        holdout.FROZEN.update(saved)
    return rep, lifted, real


def test_the_pipeline_writes_trades_only_from_its_final_slice(built) -> None:  # type: ignore[no-untyped-def]
    rep, doc, _ = built
    if rep.get("status") != "ok":
        pytest.skip("the simulated data gave no model step")
    for sid, v in doc["strategies"].items():
        assert v["why_none"] is None and v["trades"], sid
        slugs = [t["slug"] for t in v["trades"]]
        assert len(slugs) == len(set(slugs))                                   # one entry per market
        assert all(t["t_close"] >= doc["test_from"] for t in v["trades"])      # the untouched slice only
        assert all(math.isfinite(t["edge"]) and t["edge"] >= v["params"]["min_edge"] - 1e-9 for t in v["trades"])
    assert all(t["horizon"] == "5m" and t["cp"] <= 0.25 for t in doc["strategies"]["research_edge"]["trades"])
    assert all(t["cp"] <= 0.5 and t["agree"] >= 6 for t in doc["strategies"]["algo_ensemble"]["trades"])
    a, b = (len(doc["strategies"][s]["trades"]) for s in ("research_edge", "research_edge_2c"))
    assert b >= a                                                               # a lower bar takes more


def test_the_freeze_date_keeps_the_period_the_rule_was_picked_on_out(built) -> None:  # type: ignore[no-untyped-def]
    rep, _, real = built
    if rep.get("status") != "ok":
        pytest.skip("the simulated data gave no model step")
    # the simulated days (November 2026) all predate the freeze dates
    assert all(v["trades"] == [] and v["why_none"] is None for v in real["strategies"].values())


def test_no_model_step_gives_no_trades_and_says_why() -> None:
    df = selftest.simulate(hours=3.0)
    hold: dict[str, Any] = {}
    pipeline.analyse(df, None, hold)
    doc = holdout.build(df, hold.get("m1"), hold.get("why", ""))
    for v in doc["strategies"].values():
        assert v["trades"] == [] and v["why_none"]
