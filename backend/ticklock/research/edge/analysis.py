"""Phases 2–7: baselines, one-feature-at-a-time measurement, combined models, call rules, verdicts.

Discipline: features are screened and models chosen on the development data (the oldest 70%:
"train" + "valid"). The newest 30% ("test") is read exactly once, by `judge`, after every choice
has been made.
"""

from __future__ import annotations

import math
import warnings
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sps

from ticklock.research import stats as rstats
from ticklock.research.edge import config as cfg
from ticklock.research.edge import features
from ticklock.research.edge.dataset import assign_split
from ticklock.research.edge.stats import (
    NAN,
    cluster_mean,
    coef_z,
    fit_logit,
    logit,
    logloss,
    pnl_per_contract,
    share_ci,
    sigmoid,
    worst_streak,
)

WINDOWS = ("all", "5m", "15m", "1h")
# Indicators that are the same number under another name: measured, never counted twice.
ALIASES = {"ci_willr14": "ci_stoch14"}
MONOTONE_UP = ("L", "pos_z", "pos_z_index")


# --------------------------------------------------------------------------- preparation

def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Lag-0 rows with the columns the analysis needs."""
    d = df[df["lag"] == 0].copy()
    d = d.sort_values(["t_close", "slug", "cp"]).reset_index(drop=True)
    d["has_quote"] = np.isfinite(d["mid"].to_numpy(float))
    d["split"] = assign_split(d["t_close"].to_numpy(), cfg.TRAIN_FRAC, cfg.VALID_FRAC, cfg.SPLIT_GAP_S)
    # Rows in one clock hour are treated as moving together: the four coins, the checkpoints of a
    # market, and the 5- and 15-minute windows inside the same hour, which share slow inputs such
    # as a 50-minute moving average. Quarter-hour groups made those inputs look far too certain.
    d["cluster"] = (d["t_close"] - 1) // 3600
    d["L"] = logit(d["mid"].fillna(0.5).to_numpy(float))
    d.loc[~d["has_quote"], "L"] = np.nan
    d["fav"] = np.where(d["mid"] >= 0.5, 1.0, -1.0)
    if "base_model_p_up" not in d:
        d["base_model_p_up"] = np.nan
    return d


def coverage(df: pd.DataFrame, d: pd.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if d.empty:
        return {"markets": 0}
    t0, t1 = int(d["t_open"].min()), int(d["t_close"].max())
    out["first_open"], out["last_close"] = t0, t1
    out["days"] = round((t1 - t0) / 86400, 2)
    out["markets"] = int(d["slug"].nunique())
    out["by_window"] = {}
    for hz in cfg.HORIZON_S:
        s = d[d["horizon"] == hz]
        out["by_window"][hz] = {"markets": int(s["slug"].nunique()), "quoted": {
            str(cp): int(s[(s["cp"] == cp) & s["has_quote"]].shape[0]) for cp in cfg.CHECKPOINTS}}
    out["splits"] = {}
    for sp in ("train", "valid", "test", "gap"):
        s = d[d["split"] == sp]
        out["splits"][sp] = {"markets": int(s["slug"].nunique()),
                             "from": int(s["t_close"].min()) if len(s) else None,
                             "to": int(s["t_close"].max()) if len(s) else None}
    out["rows"] = int(df.shape[0])
    nn = {n: float(np.isfinite(d[n].to_numpy(float)).mean()) for n in features.NAMES}
    out["feature_fill"] = {k: round(v, 3) for k, v in nn.items()}
    return out


# --------------------------------------------------------------------------- phase 2: baselines

def _trade_summary(win: np.ndarray, cost: np.ndarray, groups: np.ndarray) -> dict[str, Any]:
    n = int(win.shape[0])
    if n == 0:
        return {"n": 0}
    p, lo, hi = share_ci(win, groups)
    ev, elo, ehi, _, pv = cluster_mean(pnl_per_contract(win, cost, cfg.THETA_TIER1, cfg.SLIPPAGE), groups)
    ev4 = float(pnl_per_contract(win, cost, cfg.THETA_TIER4, cfg.SLIPPAGE).mean())
    return {"n": n, "right": p, "right_lo": lo, "right_hi": hi, "price": float(cost.mean()),
            "ev": ev, "ev_lo": elo, "ev_hi": ehi, "ev_p": pv, "ev_tier4": ev4}


def baselines(d: pd.DataFrame) -> list[dict[str, Any]]:
    """(a) follow the price, (b) the existing model's side, (c) distance from the price to beat."""
    out = []
    q = d[d["has_quote"]]
    for scope in ("all", "test"):
        sub = q if scope == "all" else q[q["split"] == "test"]
        for hz in cfg.HORIZON_S:
            for cp in cfg.CHECKPOINTS:
                s = sub[(sub["horizon"] == hz) & (sub["cp"] == cp)]
                y = s["y_up"].to_numpy() == 1
                for name, score in (("a. follow the price", s["mid"].to_numpy(float) - 0.5),
                                    ("b. existing model", s["base_model_p_up"].to_numpy(float) - 0.5),
                                    ("c. distance", s["pos_z_index"].to_numpy(float))):
                    ok = np.isfinite(score)
                    up = score[ok] >= 0
                    cost = np.where(up, s["ask"].to_numpy(float)[ok], 1 - s["bid"].to_numpy(float)[ok])
                    r = _trade_summary(up == y[ok], cost, s["cluster"].to_numpy()[ok])
                    out.append({"scope": scope, "window": hz, "cp": cp, "baseline": name, **r})
    return out


# --------------------------------------------------------------------------- phase 4: one feature at a time

def base_design(s: pd.DataFrame, with_h: bool) -> np.ndarray:
    lg = s["L"].to_numpy(float)
    cols = [np.ones(len(s)), lg, lg ** 3]
    cols += [(s["cp"].to_numpy() == cp).astype(float) for cp in cfg.CHECKPOINTS[1:]]
    if with_h:
        cols += [(s["horizon"].to_numpy() == hz).astype(float) for hz in ("15m", "1h")]
    return np.column_stack(cols)


def _scale(v: np.ndarray, ref: np.ndarray) -> tuple[np.ndarray, bool]:
    """Winsorise at the reference 1st/99th percentile and z-score with reference mean/sd."""
    r = ref[np.isfinite(ref)]
    if r.shape[0] < 50:
        return np.full(v.shape[0], np.nan), False
    lo, hi = np.percentile(r, [1, 99])
    rc = np.clip(r, lo, hi)
    sd = float(rc.std())
    if sd == 0:
        return np.full(v.shape[0], np.nan), False
    return (np.clip(v, lo, hi) - float(rc.mean())) / sd, True


def _oriented(s: pd.DataFrame, name: str, values: np.ndarray | None = None) -> np.ndarray:
    v = s[name].to_numpy(float) if values is None else values
    return v * s["fav"].to_numpy(float) if features.KIND[name] == "state" else v


def _time_blocks(t_close: np.ndarray, k: int) -> np.ndarray:
    ends = np.unique(t_close)
    return np.asarray([ends[min(int(i * ends.shape[0] / k), ends.shape[0] - 1)] for i in range(1, k)])


def screen_one(s: pd.DataFrame, name: str, lagged: dict[int, pd.DataFrame], with_h: bool) -> dict[str, Any]:
    """Everything Phase 4 asks for, for one feature on one set of development rows."""
    raw = _oriented(s, name)
    x, ok_scale = _scale(raw, raw)
    ok = np.isfinite(x)
    res: dict[str, Any] = {"feature": name, "n": int(ok.sum())}
    if not ok_scale or ok.sum() < 200:
        return {**res, "status": "too few rows"}
    sub = s[ok]
    y = sub["y_up"].to_numpy(float)
    g = sub["cluster"].to_numpy()
    tc = sub["t_close"].to_numpy()
    b_des = base_design(sub, with_h)
    xx = np.column_stack([b_des, x[ok]])
    coef, z, p = coef_z(xx, y, g)
    res.update({"coef": coef, "z": z, "p": p})
    # out-of-fold gain in log-loss over the price-only fit (forward chaining, 4 folds)
    cuts = _time_blocks(tc, 5)
    diffs, dg = [], []
    for i in range(len(cuts)):
        tr = tc < cuts[i]
        hi = cuts[i + 1] if i + 1 < len(cuts) else tc.max() + 1
        te = (tc >= cuts[i] + cfg.SPLIT_GAP_S) & (tc < hi)
        if tr.sum() < 200 or te.sum() < 50:
            continue
        b0, b1 = fit_logit(b_des[tr], y[tr]), fit_logit(xx[tr], y[tr])
        diffs.append(logloss(sigmoid(b_des[te] @ b0), y[te]) - logloss(sigmoid(xx[te] @ b1), y[te]))
        dg.append(g[te])
    if diffs:
        gain, _, _, se, _ = cluster_mean(np.concatenate(diffs), np.concatenate(dg))
        res.update({"gain": gain * 1e4, "gain_se": se * 1e4 if math.isfinite(se) else NAN,
                    "gain_n": int(sum(len(x_) for x_ in diffs))})
    else:
        res.update({"gain": NAN, "gain_se": NAN, "gain_n": 0})
    # does the sign hold in the older 60% and the newer 40%?
    ends = np.unique(tc)
    cut = ends[int(0.6 * ends.shape[0])]
    old, new = tc < cut, tc >= cut
    co, zo, _ = coef_z(xx[old], y[old], g[old])
    cn, zn, _ = coef_z(xx[new], y[new], g[new])
    res.update({"z_old": zo, "z_new": zn,
                "sign_holds": bool(math.isfinite(co) and math.isfinite(cn) and co * cn > 0)})
    # decay: the feature as it was 5, 15, 60 s earlier, against the price now
    for lag, ld in lagged.items():
        lv = _oriented(s, name, ld[name].to_numpy(float))
        xl, _ = _scale(lv, raw)
        okl = np.isfinite(xl)
        if okl.sum() < 200:
            res[f"z_lag{lag}"] = NAN
            continue
        sl = s[okl]
        _, zl, _ = coef_z(np.column_stack([base_design(sl, with_h), xl[okl]]), sl["y_up"].to_numpy(float),
                          sl["cluster"].to_numpy())
        res[f"z_lag{lag}"] = zl
    # fifths of the feature: how often UP (or the favourite) happened vs what the price said
    try:
        bins = pd.qcut(raw[ok], 5, labels=False, duplicates="drop")
    except ValueError:
        bins = np.zeros(int(ok.sum()), dtype=int)
    state = features.KIND[name] == "state"
    mid = sub["mid"].to_numpy(float)
    hit = (y == 1) if not state else ((mid >= 0.5) == (y == 1))
    implied = mid if not state else np.maximum(mid, 1 - mid)
    fifths = []
    for b in sorted(set(int(v) for v in bins)):
        m = np.asarray(bins) == b
        n = int(m.sum())
        rate, lo, hi2 = share_ci(hit[m], g[m])
        fifths.append({"n": n, "rate": rate, "lo": lo, "hi": hi2, "priced": float(implied[m].mean())})
    res["fifths"] = fifths
    res["status"] = "ok"
    return res


def screen(d: pd.DataFrame, df: pd.DataFrame) -> list[dict[str, Any]]:
    """Phase 4 on the development rows, for every feature and window. Adds FDR flags and a verdict."""
    dev = d[d["has_quote"] & d["split"].isin(["train", "valid"])]
    key = ["slug", "cp"]
    lagged_all = {}
    for lag in cfg.LAGS:
        if lag == 0:
            continue
        ld = df[df["lag"] == lag].set_index(key)
        lagged_all[lag] = ld
    out: list[dict[str, Any]] = []
    for win in WINDOWS:
        s = dev if win == "all" else dev[dev["horizon"] == win]
        if len(s) < 300:
            continue
        idx = pd.MultiIndex.from_frame(s[key])
        lagged = {lag: ld.reindex(idx) for lag, ld in lagged_all.items()}
        for name in features.NAMES:
            r = screen_one(s, name, lagged, with_h=(win == "all"))
            r["window"] = win
            out.append(r)
    pv = {f"{r['window']}|{r['feature']}": r["p"] for r in out
          if r.get("status") == "ok" and math.isfinite(r["p"]) and r["feature"] not in ALIASES}
    passed = rstats.benjamini_hochberg(pv, cfg.FDR_Q) if pv else {}
    days = (d["t_close"].max() - d["t_open"].min()) / 86400 if len(d) else 0.0
    for r in out:
        r["fdr"] = bool(passed.get(f"{r['window']}|{r['feature']}", False))
        need = cfg.NEEDS_DAYS.get(r["feature"])
        r["unproven"] = bool((need is not None and days < need) or r["n"] < 1000)
        r["needs_days"] = need
        r["alias_of"] = ALIASES.get(r["feature"])
        r["survives"] = bool(r.get("status") == "ok" and r["fdr"] and r.get("sign_holds") and not r["unproven"]
                             and math.isfinite(r.get("gain", NAN)) and r["gain"] > 0 and not r["alias_of"])
    return out


# --------------------------------------------------------------------------- phase 5: combine

def _feature_matrix(s: pd.DataFrame, ref: pd.DataFrame, names: list[str]) -> np.ndarray:
    cols = []
    for n in names:
        x, ok = _scale(_oriented(s, n), _oriented(ref, n))
        cols.append(np.where(np.isfinite(x), x, 0.0) if ok else np.zeros(len(s)))
    return np.column_stack(cols) if cols else np.zeros((len(s), 0))


def _platt(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Calibration map p → sigmoid(a + (1 + b)·logit p), shrunk towards "leave it alone"."""
    lg = logit(p)
    return fit_logit(np.column_stack([np.ones(len(p)), lg]), y, penal=np.asarray([50.0, 5.0]), offset=lg)


def _apply_platt(ab: np.ndarray, p: np.ndarray) -> np.ndarray:
    return sigmoid(ab[0] + (1.0 + ab[1]) * logit(p))


def _gbm_matrix(s: pd.DataFrame) -> tuple[np.ndarray, list[str]]:
    names = ["L", "cp", "hz", *features.NAMES]
    hz = s["horizon"].map({"5m": 0.0, "15m": 1.0, "1h": 2.0}).to_numpy(float)
    x = np.column_stack([s["L"].to_numpy(float), s["cp"].to_numpy(float), hz,
                         s[list(features.NAMES)].to_numpy(float)])
    return x, names


def _fit_gbm(xtr: np.ndarray, ytr: np.ndarray, init_tr: np.ndarray, names: list[str], leaves: int,
             rounds: int, xva: np.ndarray | None = None, yva: np.ndarray | None = None,
             init_va: np.ndarray | None = None) -> tuple[Any, int]:
    import lightgbm as lgb
    params = {"objective": "binary", "learning_rate": 0.03, "num_leaves": leaves, "min_data_in_leaf": 200,
              "feature_fraction": 0.5, "bagging_fraction": 0.8, "bagging_freq": 1, "lambda_l2": 10.0,
              "monotone_constraints": [1 if n in MONOTONE_UP else 0 for n in names], "verbosity": -1,
              "num_threads": 1, "seed": 7, "deterministic": True, "force_row_wise": True}
    dtr = lgb.Dataset(xtr, ytr, init_score=init_tr, feature_name=names, free_raw_data=False)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if xva is not None and yva is not None:
            dva = lgb.Dataset(xva, yva, init_score=init_va, reference=dtr)
            bst = lgb.train(params, dtr, num_boost_round=rounds, valid_sets=[dva],
                            callbacks=[lgb.early_stopping(30, verbose=False)])
            return bst, int(bst.best_iteration or 0)
        bst = lgb.train(params, dtr, num_boost_round=max(rounds, 1))
    return bst, rounds


def _metrics(p: np.ndarray, y: np.ndarray) -> dict[str, float]:
    return {"logloss": float(logloss(p, y).mean()), "brier": float(((p - y) ** 2).mean()),
            "accuracy": float(((p >= 0.5) == (y == 1)).mean())}


M0, M1, M2, M3 = "M0 price only", "M1 logistic", "M2 boosted trees", "M3 average of 1 and 2"


def _fit_predict(fit: pd.DataFrame, pred: pd.DataFrame, survivors: list[str], c: float | None, leaves: int,
                 rounds: int, info: dict[str, Any] | None = None) -> dict[str, np.ndarray]:
    """Fit every model on `fit` with fixed settings and predict `pred`."""
    y = fit["y_up"].to_numpy(float)
    b_f, b_p = base_design(fit, True), base_design(pred, True)
    w0 = fit_logit(b_f, y)
    out = {M0: sigmoid(b_p @ w0)}
    if survivors and c is not None:
        f_f, f_p = _feature_matrix(fit, fit, survivors), _feature_matrix(pred, fit, survivors)
        pen = np.concatenate([np.full(b_f.shape[1], 1e-6), np.full(f_f.shape[1], 1.0 / c)])
        w1 = fit_logit(np.column_stack([b_f, f_f]), y, penal=pen)
        out[M1] = sigmoid(np.column_stack([b_p, f_p]) @ w1)
        if info is not None:
            info["m1_coefs"] = {n: float(v) for n, v in zip(survivors, w1[b_f.shape[1]:], strict=True)}
    if rounds > 0:
        x_f, names = _gbm_matrix(fit)
        x_p, _ = _gbm_matrix(pred)
        bst, _ = _fit_gbm(x_f, y, b_f @ w0, names, leaves, rounds)
        out[M2] = sigmoid(b_p @ w0 + bst.predict(x_p, raw_score=True))
        if info is not None:
            imp = sorted(zip(names, bst.feature_importance("gain"), strict=True), key=lambda kv: -kv[1])[:10]
            info["m2_top"] = [(n, round(float(v), 1)) for n, v in imp if v > 0]
    else:
        out[M2] = out[M0].copy()
    out[M3] = sigmoid((logit(out.get(M1, out[M0])) + logit(out[M2])) / 2)
    return out


def combine(d: pd.DataFrame, survivors: list[str]) -> dict[str, Any]:
    """Fit on train, choose settings and the model on valid, calibrate on walk-forward predictions
    over train+valid, refit on train+valid. Returns final-slice predictions for the caller to judge once."""
    q = d[d["has_quote"]]
    tr, va, te = q[q["split"] == "train"], q[q["split"] == "valid"], q[q["split"] == "test"]
    out: dict[str, Any] = {"n": {"train": len(tr), "valid": len(va), "test": len(te)}, "survivors": survivors}
    if len(tr) < 500 or len(va) < 200 or len(te) < 200:
        out["status"] = "not enough rows to fit and judge a model"
        return out
    ytr, yva, yte = (x["y_up"].to_numpy(float) for x in (tr, va, te))
    dev = pd.concat([tr, va])
    settings: dict[str, Any] = {}

    # ---- settings, chosen on the middle slice
    b_tr, b_va = base_design(tr, True), base_design(va, True)
    w0 = fit_logit(b_tr, ytr)
    c_best: float | None = None
    if survivors:
        f_tr, f_va = _feature_matrix(tr, tr, survivors), _feature_matrix(va, tr, survivors)
        best = math.inf
        for c in (0.01, 0.1, 1.0, 10.0):
            pen = np.concatenate([np.full(b_tr.shape[1], 1e-6), np.full(f_tr.shape[1], 1.0 / c)])
            w1 = fit_logit(np.column_stack([b_tr, f_tr]), ytr, penal=pen)
            ll = float(logloss(sigmoid(np.column_stack([b_va, f_va]) @ w1), yva).mean())
            if ll < best:
                best, c_best = ll, c
        settings["M1 C"] = c_best
    x_tr, gnames = _gbm_matrix(tr)
    x_va, _ = _gbm_matrix(va)
    best_g = (math.inf, 4, 0)
    for leaves in (4, 8):
        bst, it = _fit_gbm(x_tr, ytr, b_tr @ w0, gnames, leaves, 300, x_va, yva, b_va @ w0)
        pv = sigmoid(b_va @ w0 + (bst.predict(x_va, num_iteration=it, raw_score=True) if it > 0 else 0.0))
        ll = float(logloss(pv, yva).mean())
        if ll < best_g[0]:
            best_g = (ll, leaves, it)
    leaves_best, rounds_best = best_g[1], best_g[2]
    settings["M2 leaves"], settings["M2 rounds"] = leaves_best, rounds_best

    p_va = _fit_predict(tr, va, survivors, c_best, leaves_best, rounds_best)
    g_va = va["cluster"].to_numpy()
    table = []
    for name, pv in p_va.items():
        gain, lo, hi, _, _ = cluster_mean(logloss(p_va[M0], yva) - logloss(pv, yva), g_va)
        table.append({"model": name, **_metrics(pv, yva), "gain_vs_price": gain * 1e4,
                      "gain_lo": lo * 1e4, "gain_hi": hi * 1e4})
    out.update({"valid": table, "settings": settings})

    # ---- walk-forward predictions over train + valid (never the final slice): fit on everything
    #      before a block, predict the block. Used to choose the model and to calibrate it.
    tc = dev["t_close"].to_numpy()
    cuts = _time_blocks(tc, 5)
    oof: dict[str, list[np.ndarray]] = {}
    oof_y: list[np.ndarray] = []
    oof_g: list[np.ndarray] = []
    oof_rows: list[pd.DataFrame] = []
    for i in range(len(cuts)):
        hi_t = cuts[i + 1] if i + 1 < len(cuts) else tc.max() + 1
        m_fit, m_pred = tc < cuts[i], (tc >= cuts[i] + cfg.SPLIT_GAP_S) & (tc < hi_t)
        if m_fit.sum() < 400 or m_pred.sum() < 50:
            continue
        pr = _fit_predict(dev[m_fit], dev[m_pred], survivors, c_best, leaves_best, rounds_best)
        for k, v in pr.items():
            oof.setdefault(k, []).append(v)
        oof_y.append(dev[m_pred]["y_up"].to_numpy(float))
        oof_g.append(dev[m_pred]["cluster"].to_numpy())
        oof_rows.append(dev[m_pred])

    # ---- which model: more complexity only if its walk-forward improvement is clearly above zero
    #      (95% interval, hourly clusters). Otherwise the answer is "the price".
    chosen = M0
    wf = []
    if oof_y:
        y_o, g_o = np.concatenate(oof_y), np.concatenate(oof_g)
        p_o = {k: np.concatenate(v) for k, v in oof.items()}
        for name, pv in p_o.items():
            gain, lo, hi, _, _ = cluster_mean(logloss(p_o[M0], y_o) - logloss(pv, y_o), g_o)
            wf.append({"model": name, **_metrics(pv, y_o), "gain_vs_price": gain * 1e4, "gain_lo": lo * 1e4,
                       "gain_hi": hi * 1e4, "n": len(y_o)})
            _, c_lo, _, _, _ = cluster_mean(logloss(p_o[chosen], y_o) - logloss(pv, y_o), g_o)
            if name != chosen and math.isfinite(c_lo) and c_lo > 0:
                chosen = name
    out["walk_forward"] = wf
    out["chosen"] = chosen
    # the walk-forward rows and M1's predictions on them: a second, earlier sample for the edge rules
    # (D64). Fitted only on earlier blocks, but the feature screen and M1's penalty used this period.
    if oof_rows and M1 in oof:
        out["_wf_frame"] = pd.concat(oof_rows)
        out["_wf_pred"] = np.concatenate(oof[M1])
    platt = ({k: _platt(np.concatenate(v), np.concatenate(oof_y)) for k, v in oof.items()} if oof_y else {})
    out["calibration"] = {k: [round(float(v[0]), 3), round(float(1 + v[1]), 3)] for k, v in platt.items()}

    # ---- refit on train + valid, predict the final slice
    info: dict[str, Any] = {}
    p_te = _fit_predict(dev, te, survivors, c_best, leaves_best, rounds_best, info)
    out.update(info)
    out.setdefault("m2_top", [])
    out["_test_pred"] = {k: (_apply_platt(platt[k], v) if k in platt else v) for k, v in p_te.items()}
    out["_test_frame"] = te
    out["_yte"] = yte
    out["status"] = "ok"
    return out


def judge_models(comb: dict[str, Any]) -> list[dict[str, Any]]:
    """The one look at the final slice: every model against the price-only fit and the raw price."""
    te, p_te, yte = comb["_test_frame"], comb["_test_pred"], comb["_yte"]
    g = te["cluster"].to_numpy()
    raw = te["mid"].to_numpy(float)
    rows = [{"model": "raw market price", "window": "all", **_metrics(raw, yte), "gain_vs_price": NAN,
             "gain_lo": NAN, "gain_hi": NAN, "n": len(te)}]
    for name, p in p_te.items():
        for win in WINDOWS:
            m = np.ones(len(te), dtype=bool) if win == "all" else (te["horizon"].to_numpy() == win)
            if m.sum() < 50:
                continue
            diff = logloss(p_te["M0 price only"][m], yte[m]) - logloss(p[m], yte[m])
            gain, lo, hi, _, _ = cluster_mean(diff, g[m])
            rows.append({"model": name, "window": win, **_metrics(p[m], yte[m]), "gain_vs_price": gain * 1e4,
                         "gain_lo": lo * 1e4, "gain_hi": hi * 1e4, "n": int(m.sum())})
    return rows


def reliability(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> list[dict[str, float]]:
    """Is "70%" right about 70% of the time? Confidence in the called side, in 5-point bands."""
    conf = np.maximum(p, 1 - p)
    hit = (p >= 0.5) == (y == 1)
    out = []
    for lo in np.arange(0.5, 1.0, 0.05):
        m = (conf >= lo) & (conf < lo + 0.05)
        if m.sum() >= 20:
            right, a, b = share_ci(hit[m], groups[m])
            out.append({"band": float(lo), "n": int(m.sum()), "said": float(conf[m].mean()),
                        "right": right, "lo": a, "hi": b})
    return out


# --------------------------------------------------------------------------- phases 6–7: rules

def _skip_flags(te: pd.DataFrame, up: np.ndarray) -> dict[str, np.ndarray]:
    size = np.where(up, te["ask_size"].to_numpy(float), te["bid_size"].to_numpy(float))
    spread = te["ask"].to_numpy(float) - te["bid"].to_numpy(float)
    chop = ~(te["pos_crossings"].to_numpy(float) < 3)
    spike = ~(te["vol_ratio"].to_numpy(float) <= 2.0)
    thin = ~((size >= 100) & (spread <= 0.03))
    none = np.zeros(len(te), dtype=bool)
    return {"none": none, "chop": chop, "vol_spike": spike, "thin_book": thin, "all": chop | spike | thin}


# Edge rules (D64): buy the model's side when its probability beats the cost (slippage and taker fee
# included) by at least this much. Kept here, not in config.py, so the live model's code hash is unchanged.
RULE_EDGES: tuple[float, ...] = (0.02, 0.04, 0.06, 0.10)


def rule_grid(te: pd.DataFrame, p: np.ndarray, source: str) -> list[dict[str, Any]]:
    """Every rule = first checkpoint (no later than `latest`) where the called side's probability
    is at least `bar`, it costs at most `max_price`, and the skip filter is off. One call per market."""
    te = te.reset_index(drop=True)
    order = np.lexsort((te["cp"].to_numpy(), te["slug"].to_numpy()))
    te, p = te.iloc[order].reset_index(drop=True), p[order]
    y = te["y_up"].to_numpy() == 1
    up = p >= 0.5
    conf = np.maximum(p, 1 - p)
    cost = np.where(up, te["ask"].to_numpy(float), 1 - te["bid"].to_numpy(float))
    c1 = np.where(up, te["x1_ask"].to_numpy(float), 1 - te["x1_bid"].to_numpy(float))
    c1 = np.where(np.isfinite(c1), c1, cost)
    win = up == y
    skips = _skip_flags(te, up)
    cp = te["cp"].to_numpy(float)
    slug = te["slug"].to_numpy()
    days = max((te["t_close"].max() - te["t_close"].min()) / 86400, 1e-9)
    codes = pd.factorize(slug)[0]
    # edge rules (D64): the model's probability minus what the side costs (+ slippage + taker fee)
    paid_all = np.minimum(cost + cfg.SLIPPAGE, 1.0)
    edge = conf - paid_all - cfg.THETA_TIER1 * paid_all * (1 - paid_all)

    def one(el: np.ndarray, spec: dict[str, Any]) -> dict[str, Any]:
        pick = el & (pd.Series(el).groupby(codes).cumsum().to_numpy() == 1)   # first eligible row per market
        sel = te[pick].assign(_win=win[pick], _cost=cost[pick], _c1=c1[pick]).sort_values(["t", "slug"], kind="stable")
        w, c, g = sel["_win"].to_numpy(), sel["_cost"].to_numpy(float), sel["cluster"].to_numpy()
        r = _trade_summary(w, c, g)
        rule = {"source": source, **spec, **r}
        if r["n"]:
            pnl = pnl_per_contract(w, c, cfg.THETA_TIER1, cfg.SLIPPAGE)
            ret = pnl / np.minimum(c + cfg.SLIPPAGE, 1.0)
            rule["per_day"] = r["n"] / days
            rule["ev_fill_1s_later"] = float(pnl_per_contract(w, sel["_c1"].to_numpy(float),
                                                             cfg.THETA_TIER1, cfg.SLIPPAGE).mean())
            rule["worst_streak"] = worst_streak(w)
            rule["sharpe"] = rstats.sharpe(list(ret)) if r["n"] > 2 else None
            rule["skew"] = float(sps.skew(ret)) if r["n"] > 2 else 0.0
            rule["kurt"] = float(sps.kurtosis(ret, fisher=False)) if r["n"] > 3 else 3.0
            rule["by_coin"] = {a: _mini(sel[sel["asset"] == a]) for a in cfg.ASSETS}
            rule["by_window"] = {h: _mini(sel[sel["horizon"] == h]) for h in cfg.HORIZON_S}
        return rule

    out = []
    for bar in cfg.RULE_BARS:
        for maxp in cfg.RULE_MAX_PRICE:
            for latest in cfg.RULE_LATEST:
                for sk in cfg.RULE_SKIPS:
                    el = (conf >= bar) & (cp <= latest + 1e-9) & ~skips[sk]
                    if maxp is not None:
                        el &= cost <= maxp + 1e-9
                    out.append(one(el, {"bar": bar, "max_price": maxp, "latest": latest, "skip": sk}))
    for e in RULE_EDGES:
        for latest in cfg.RULE_LATEST:
            for sk in ("none", "all"):
                el = (edge >= e) & (cp <= latest + 1e-9) & ~skips[sk]
                out.append(one(el, {"bar": 0.5, "edge": e, "max_price": None, "latest": latest, "skip": sk}))
    return out


def _mini(sel: pd.DataFrame) -> dict[str, Any]:
    n = len(sel)
    if not n:
        return {"n": 0}
    w, c = sel["_win"].to_numpy(), sel["_cost"].to_numpy(float)
    return {"n": n, "right": float(w.mean()), "price": float(c.mean()),
            "ev": float(pnl_per_contract(w, c, cfg.THETA_TIER1, cfg.SLIPPAGE).mean())}


def judge_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Multiple-testing correction across every rule tried, the repo's gates, and a plain verdict."""
    live = [r for r in rules if r["n"] >= 30]
    pv = {str(i): (r["ev_p"] if math.isfinite(r.get("ev_p", NAN)) else 1.0) for i, r in enumerate(live)}
    passed = rstats.benjamini_hochberg(pv, cfg.FDR_Q) if pv else {}
    srs = [r["sharpe"] for r in live if r.get("sharpe") is not None]
    sr_var = float(np.var(srs)) if len(srs) > 1 else None
    for i, r in enumerate(live):
        r["fdr"] = bool(passed.get(str(i), False))
        r["dsr"] = (rstats.deflated_sharpe(r["sharpe"], r["n"], len(live), r.get("skew", 0.0), r.get("kurt", 3.0),
                                           sr_var) if r.get("sharpe") is not None else 0.0)
    for r in rules:
        r.setdefault("fdr", False)
        r.setdefault("dsr", 0.0)
        lo, hi = r.get("ev_lo", NAN), r.get("ev_hi", NAN)
        if r["n"] < 30 or not math.isfinite(lo):
            r["verdict"] = "too few calls to say"
        elif lo > 0 and r["fdr"]:
            r["verdict"] = "profitable"
        elif hi < 0:
            r["verdict"] = "loses money"
        else:
            r["verdict"] = "break-even (cannot tell from zero)"
        r["unproven"] = r["n"] < cfg.GATE_MIN_TRADES
        r["gate"] = bool(r["n"] >= cfg.GATE_MIN_TRADES and math.isfinite(lo) and lo > 0 and r["fdr"]
                         and r["dsr"] >= cfg.DSR_MIN)
    return rules
