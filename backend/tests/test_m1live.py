"""The research model for the Engine (D64): the exported M1 predicts exactly what the research's M1
does, and bad or stale files are refused."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from ticklock.research.edge import analysis, m1live, selftest
from ticklock.research.edge import features as fz


@pytest.fixture(scope="module")
def data() -> tuple:
    df = selftest.simulate(hours=20.0, book_lag_s=20)
    d = analysis.prepare(df)
    q = d[d["has_quote"]].reset_index(drop=True)
    survivors = [n for n in fz.NAMES if np.isfinite(q[n].to_numpy(float)).sum() > 200][:6]
    assert any(fz.KIND[n] == "state" for n in survivors) or survivors
    return q, survivors


def test_live_prediction_equals_the_research_m1(data: tuple) -> None:
    q, survivors = data
    ref = analysis._fit_predict(q, q, survivors, 1.0, 4, 0)[analysis.M1]
    model = json.loads(json.dumps(m1live.fit_export(q, survivors, 1.0, [0.0, 1.0], int(time.time()))))
    m1live.validate(model, time.time())
    for i in range(0, len(q), max(1, len(q) // 40)):
        r = q.iloc[i]
        got = m1live.predict(model, float(r["mid"]), float(r["cp"]), str(r["horizon"]),
                             {n: float(r[n]) for n in survivors})
        assert got == pytest.approx(float(ref[i]), abs=1e-9)


def test_calibration_map_is_applied(data: tuple) -> None:
    q, survivors = data
    m0 = m1live.fit_export(q, survivors, 1.0, [0.0, 1.0], int(time.time()))
    m1 = {**m0, "platt": [0.2, 1.0]}
    r = q.iloc[0]
    f = {n: float(r[n]) for n in survivors}
    p0 = m1live.predict(m0, float(r["mid"]), float(r["cp"]), str(r["horizon"]), f)
    p1 = m1live.predict(m1, float(r["mid"]), float(r["cp"]), str(r["horizon"]), f)
    assert p1 > p0


def test_bad_files_are_refused(data: tuple) -> None:
    q, survivors = data
    m = m1live.fit_export(q, survivors, 1.0, [0.0, 1.0], int(time.time()))
    first = survivors[0]
    for bad in ({**m, "version": 0}, {**m, "code": "x"}, {**m, "w": m["w"][:-1]}, {**m, "features": ["nope"]},
                {**m, "trained_through": time.time() - 5 * 86400}, {**m, "w": [float("nan")] * len(m["w"])},
                {**m, "trained_through": time.time() + 86400}, {**m, "scale": {}},
                {**m, "scale": {**m["scale"], first: [0.0, 1.0, 0.0, 0.0]}},
                {**m, "scale": {**m["scale"], first: [2.0, 1.0, 0.0, 1.0]}}):
        with pytest.raises(m1live.InvalidModel):
            m1live.validate(bad, time.time())


def test_the_pipeline_exports_the_model(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from ticklock.research.edge import pipeline
    df = selftest.simulate(hours=60.0, book_lag_s=20)
    rep = pipeline.analyse(df)
    if rep.get("status") != "ok" or not (rep.get("combine") or {}).get("survivors"):
        pytest.skip("the simulated data gave no survivors")
    path = pipeline.save_m1(tmp_path, df, rep)
    assert path is not None and path.name == m1live.MODEL_FILE
    model = m1live.validate(json.loads(path.read_text()))      # simulated data is old: no age check here
    assert model["features"] == rep["combine"]["survivors"]
    # when the newest research doesn't choose M1, the old file is removed: nothing stale keeps trading
    other = {**rep, "combine": {**rep["combine"], "chosen": "M0 price only"}}
    assert pipeline.save_m1(tmp_path, df, other) is None and not path.exists()
