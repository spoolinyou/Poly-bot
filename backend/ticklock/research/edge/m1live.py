"""The research model (M1 logistic) for the Engine (D64): exported by the research job, applied live.

M1 = the market price (logit of the mid, its cube, checkpoint and window dummies) plus the features
that survived the screen, each oriented towards the favourite (state features), winsorised at the
fitted rows' 1st/99th percentile and z-scored, missing → 0; then the calibration map chosen
walk-forward. It is fitted here on every quoted row, with the penalty chosen on the middle slice.

`predict` reproduces analysis._fit_predict's M1 for one row exactly (tests/test_m1live.py), and is
only valid at the research checkpoints (CHECKPOINTS) because the design has a dummy per checkpoint.
A file fitted by different code (features, series, live inputs, this file) is refused.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ticklock.research.edge import config as cfg
from ticklock.research.edge import ensemble, features
from ticklock.research.edge.stats import fit_logit, logit, sigmoid

VERSION = 1
HZ_DUMMIES = ("15m", "1h")
MAX_AGE_S = 4 * 86400
MIN_SD = 1e-6


class InvalidModel(ValueError):
    pass


def code_version() -> str:
    """Ensemble inputs (features, series, live data, config) + this file (which holds its own copy of
    the design, tested equal to the research's) + stats (the fit) — any change needs a refit."""
    h = hashlib.sha256(ensemble.code_version().encode())
    here = Path(__file__).parent
    for name in (Path(__file__).name, "stats.py"):
        h.update(name.encode())
        h.update((here / name).read_bytes())
    return h.hexdigest()[:16]


# Named by the code it was fitted by: a run of other code never replaces the deployed Engine's file.
MODEL_FILE = f"research-m1-v{VERSION}-{code_version()}.json"


def _scale_params(ref: np.ndarray) -> list[float] | None:
    """analysis._scale's reference statistics: (lo, hi, mean, sd), or None when unusable."""
    r = ref[np.isfinite(ref)]
    if r.shape[0] < 50:
        return None
    lo, hi = np.percentile(r, [1, 99])
    rc = np.clip(r, lo, hi)
    sd = float(rc.std())
    if sd == 0:
        return None
    return [float(lo), float(hi), float(rc.mean()), sd]


def _oriented(values: np.ndarray, name: str, fav: np.ndarray) -> np.ndarray:
    return values * fav if features.KIND[name] == "state" else values


def _base_row(mid: float, cp: float, horizon: str) -> list[float]:
    lg = float(logit(mid))
    return [1.0, lg, lg ** 3, *[1.0 if cp == c else 0.0 for c in cfg.CHECKPOINTS[1:]],
            *[1.0 if horizon == h else 0.0 for h in HZ_DUMMIES]]


def fit_export(q: pd.DataFrame, survivors: list[str], c: float, platt: list[float], trained_through: int,
               evaluation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fit M1 on the quoted lag-0 rows `q` (analysis.prepare'd) and return the model file's content."""
    y = q["y_up"].to_numpy(float)
    fav = q["fav"].to_numpy(float)
    scale: dict[str, list[float] | None] = {}
    cols = []
    for n in survivors:
        v = _oriented(q[n].to_numpy(float), n, fav)
        sp = _scale_params(v)
        scale[n] = sp
        if sp is None:
            cols.append(np.zeros(len(q)))
        else:
            x = (np.clip(v, sp[0], sp[1]) - sp[2]) / sp[3]
            cols.append(np.where(np.isfinite(x), x, 0.0))
    b = np.asarray([_base_row(float(m), float(c_), str(h)) for m, c_, h in
                    zip(q["mid"].to_numpy(float), q["cp"].to_numpy(float), q["horizon"].to_numpy(), strict=True)])
    f = np.column_stack(cols) if cols else np.zeros((len(q), 0))
    pen = np.concatenate([np.full(b.shape[1], 1e-6), np.full(f.shape[1], 1.0 / c)])
    w = fit_logit(np.column_stack([b, f]), y, penal=pen)
    return {"version": VERSION, "code": code_version(), "trained_through": int(trained_through), "rows": len(q),
            "checkpoints": list(cfg.CHECKPOINTS), "features": list(survivors), "scale": scale,
            "w": [float(x) for x in w], "c": float(c), "platt": [float(platt[0]), float(platt[1])],
            "evaluation": evaluation or {}}


def validate(model: Any, now_s: float | None = None) -> dict[str, Any]:
    if not isinstance(model, dict) or model.get("version") != VERSION:
        raise InvalidModel("unknown research model version")
    if model.get("code") != code_version():
        raise InvalidModel("fitted by different code than this Engine runs (run the research job on the deployed commit)")
    if list(model.get("checkpoints") or []) != list(cfg.CHECKPOINTS):
        raise InvalidModel("checkpoints differ")
    feats = model.get("features")
    if not isinstance(feats, list) or any(n not in features.KIND for n in feats):
        raise InvalidModel("unknown features")
    w = model.get("w")
    n_base = 3 + len(cfg.CHECKPOINTS) - 1 + len(HZ_DUMMIES)
    if not isinstance(w, list) or len(w) != n_base + len(feats) or not all(
            isinstance(x, (int, float)) and math.isfinite(x) and abs(x) < 1e4 for x in w):
        raise InvalidModel("bad weights")
    pl = model.get("platt")
    if not (isinstance(pl, list) and len(pl) == 2 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in pl)):
        raise InvalidModel("bad calibration")
    sc = model.get("scale")
    if not isinstance(sc, dict) or set(sc) != set(feats):
        raise InvalidModel("bad scaling")
    for v in sc.values():
        if v is None:
            continue
        if not (isinstance(v, list) and len(v) == 4 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)
                and v[0] <= v[1] and v[3] >= MIN_SD):
            raise InvalidModel("bad scaling")
    tt = model.get("trained_through")
    if now_s is not None and (not isinstance(tt, (int, float)) or now_s - tt > MAX_AGE_S or tt > now_s + 3600):
        raise InvalidModel("model is more than 4 days old (or from the future)")
    return model


def predict(model: dict[str, Any], mid: float, cp: float, horizon: str, feats: dict[str, float]) -> float:
    """Calibrated P(UP) for one market at one checkpoint."""
    fav = 1.0 if mid >= 0.5 else -1.0
    x = _base_row(mid, cp, horizon)
    for n in model["features"]:
        sp = model["scale"].get(n)
        v = feats.get(n, math.nan)
        if sp is None or v is None or not math.isfinite(float(v)):
            x.append(0.0)
            continue
        v = float(v) * fav if features.KIND[n] == "state" else float(v)
        x.append((min(max(v, sp[0]), sp[1]) - sp[2]) / sp[3])
    z = float(np.dot(np.asarray(x), np.asarray(model["w"])))
    p = float(sigmoid(np.asarray(z)))
    a, slope = model["platt"]
    return float(sigmoid(np.asarray(a + slope * float(logit(p)))))
