"""Algorithm ensemble (DECISIONS D38): several algorithms, each a model over one group of
indicators, vote UP or DOWN; a stacker combines their votes into one probability.

The owner asked for calls made from many indicators and custom algorithms. This module fits them
on the recorded dataset (the same rows and features the edge research uses), measures them out of
sample against the market price, and writes a model file the Engine applies live
(`ensemble-model.json`). The market price is deliberately not an input: the ensemble is what the
indicators say on their own, and the report shows how that compares with the price.

Every number the report prints is a backtest on recorded live data; trading on it is paper-only
until it passes the usual gates (strategy `algo_ensemble`).
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ticklock.research.edge import config as cfg
from ticklock.research.edge import features
from ticklock.research.edge.dataset import assign_split
from ticklock.research.edge.stats import cluster_mean, fit_logit, logloss, pnl_per_contract, share_ci, sigmoid

MODEL_VERSION = 5                 # 5: combiner weights are never negative (2026-11-27)
# The Engine applies a model only if the code that fitted it computes features and votes exactly as
# the Engine's own deployed code does (same files, byte for byte), and only while it is fresh.
CODE_FILES = ("features.py", "series.py", "dataset.py", "livedata.py", "ensemble.py", "config.py")
MAX_MODEL_AGE_S = 4 * 86400
MIN_SD = 1e-6                     # a scale this small (or coefficients this large) can only be damage
MAX_COEF = 1e3
# An algo "votes" only with at least half of its inputs; the ensemble votes only with enough algos.
MIN_INPUT_SHARE = 0.5
MIN_VOTING = 7
MIN_COVERAGE = 0.9               # share of the last 3 h of spot data the store must hold


def code_version() -> str:
    h = hashlib.sha256()
    here = Path(__file__).parent
    for name in CODE_FILES:
        h.update(name.encode())
        h.update((here / name).read_bytes())
    return h.hexdigest()[:16]


# The file name carries the version and the code it was fitted by, so a research job running other
# code (the daily schedule runs from the default branch) writes a file this Engine never reads
# instead of replacing its model (D63, D64).
MODEL_FILE = f"ensemble-model-v{MODEL_VERSION}-{code_version()}.json"


@dataclass(frozen=True)
class Algo:
    name: str
    label: str
    what: str
    features: tuple[str, ...]


ALGOS: tuple[Algo, ...] = (
    Algo("trend", "Trend", "Moving averages, MACD, rate of change, directional index, VWAP, on-balance volume",
         ("ci_ema9_21", "ci_ema_dist21", "ci_ema_dist50", "ci_macd_hist", "ci_roc5", "ci_roc15", "ci_di_diff",
          "ci_vwap_dist", "ci_obv_slope", "rg_er_signed")),
    Algo("oscillators", "Oscillators", "RSI, Stochastic, CCI, Bollinger, Keltner, Donchian, money flow",
         ("ci_rsi7", "ci_rsi14", "ci_stoch14", "ci_cci20", "ci_boll_pos", "ci_keltner_pos", "ci_donchian_pos",
          "ci_mfi14")),
    Algo("position", "Position", "Where the price stands against the price to beat, allowing for time left",
         ("pos_z", "pos_z_index", "pos_runup")),
    Algo("order_flow", "Order flow", "Polymarket book and trade flow, spot exchanges' buying vs selling",
         ("pm_ofi_1s", "pm_ofi_5s", "pm_ofi_15s", "pm_ofi_60s", "pm_mlofi_15s", "pm_mlofi_60s", "pm_imb_l1",
          "pm_imb_l5", "pm_imb_l10", "pm_micro_minus_mid", "pm_slope_imb", "pmt_flow_5s", "pmt_flow_15s",
          "pmt_flow_60s", "pmt_cvd", "pmt_large_share", "sp_flow_5s", "sp_flow_15s", "sp_flow_60s", "sp_cvd",
          "sp_flow_z60")),
    Algo("momentum", "Momentum & lead-lag", "Recent spot moves, spot ahead of the settlement average, BTC leading",
         ("ll_raw_minus_index_z", "ll_ret_5s", "ll_ret_15s", "ll_ret_60s", "ll_btc_ret_15s", "ll_btc_ret_60s",
          "ll_btc_pos_z", "pm_mid_ret_15s", "pm_mid_ret_60s", "vol_jump_signed")),
    Algo("custom", "Custom", "Price lag, pressure, cross-venue agreement, exhaustion, sibling gap, boundary flow",
         ("cu_lag_score", "cu_lag_closing", "cu_pressure", "cu_xvenue_agree", "cu_exhaustion", "cu_sibling_gap",
          "cu_boundary_flow")),
    Algo("streak", "Streak", "Results of the previous windows of the same coin and length",
         ("st_prev1", "st_prev3", "st_prev5")),
    Algo("timeframes", "Higher timeframes", "Spot return over 5 minutes, 15 minutes, 1 hour and 2 hours",
         ("htf_ret_5m", "htf_ret_15m", "htf_ret_1h", "htf_ret_2h")),
    Algo("crowd", "Crowd drift", "Polymarket's own price: move since the open, place in its range, gap to its 2-minute average",
         ("pm_mid_ret_open", "pm_range_pos", "pm_mid_dev_120s")),
    Algo("futures", "Futures", "Kraken perpetual future: premium over spot vs its last hour, and its lead over spot",
         ("dv_basis_dev", "dv_perp_lead")),
    # scalping algos (D53): the indicators scalpers use most, on 15-second and 1-minute bars
    Algo("fast_trend", "Fast trend", "EMA 9/21 on 15-second bars, Hull MA slope, Supertrend, Parabolic SAR",
         ("sc_ema9_21_15s", "sc_hma_slope", "sc_supertrend", "sc_psar")),
    Algo("fast_osc", "Fast oscillators", "Stochastic RSI, Williams %R and RSI on 15-second bars, Fisher transform",
         ("sc_stochrsi", "sc_willr_15s", "sc_rsi_15s", "sc_fisher")),
    Algo("breakout", "Breakout & squeeze", "Opening-range breakout, Bollinger squeeze, 5-minute Donchian, VWAP since the open",
         ("sc_orb", "sc_squeeze", "sc_donchian5", "sc_avwap_open")),
)
assert len(ALGOS) % 2 == 1, "an odd number of algos, so a vote can't tie (owner's request, D53)"
ALGO_NAMES = tuple(a.name for a in ALGOS)
HORIZONS = tuple(cfg.HORIZON_S)
MIN_ROWS_PER_HORIZON = 1500
RIDGE = 1.0


# --------------------------------------------------------------------------- fitting

def _scaling(x: np.ndarray) -> tuple[list[float], list[float], list[float], list[float]]:
    lo, hi, mu, sd = [], [], [], []
    for j in range(x.shape[1]):
        col = x[:, j]
        col = col[np.isfinite(col)]
        if col.shape[0] < 30:
            a = b = m = 0.0
            s = 1.0
        else:
            a, b = (float(v) for v in np.percentile(col, [1, 99]))
            c = np.clip(col, a, b)
            m, s = float(c.mean()), float(c.std()) or 1.0
        lo.append(a)
        hi.append(b)
        mu.append(m)
        sd.append(s)
    return lo, hi, mu, sd


def _scale(x: np.ndarray, sc: dict[str, list[float]]) -> np.ndarray:
    lo, hi = np.asarray(sc["lo"]), np.asarray(sc["hi"])
    mu, sd = np.asarray(sc["mean"]), np.asarray(sc["sd"])
    z = (np.clip(x, lo, hi) - mu) / sd
    return np.where(np.isfinite(z), z, 0.0)                    # missing input = "no opinion"


def _fit_one(rows: pd.DataFrame, names: tuple[str, ...]) -> dict[str, Any]:
    x = rows[list(names)].to_numpy(float)
    y = rows["y_up"].to_numpy(float)
    lo, hi, mu, sd = _scaling(x)
    sc = {"lo": lo, "hi": hi, "mean": mu, "sd": sd}
    z = _scale(x, sc)
    design = np.column_stack([np.ones(len(z)), z])
    pen = np.concatenate([[1e-6], np.full(z.shape[1], RIDGE)])
    b = fit_logit(design, y, penal=pen)
    return {**sc, "intercept": float(b[0]), "coef": [float(v) for v in b[1:]]}


def _groups(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Rows per horizon when there are enough, else everything pooled under '*'."""
    out = {h: df[df["horizon"] == h] for h in HORIZONS if (df["horizon"] == h).sum() >= MIN_ROWS_PER_HORIZON}
    out["*"] = df
    return out


def fit_algos(df: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """{algo name: {horizon or '*': fitted parameters}}"""
    groups = _groups(df)
    return {a.name: {h: _fit_one(g, a.features) for h, g in groups.items()} for a in ALGOS}


def _params(fitted: dict[str, Any], horizon: str) -> dict[str, Any]:
    return fitted.get(horizon) or fitted["*"]


def algo_logits(fitted: dict[str, dict[str, Any]], df: pd.DataFrame) -> np.ndarray:
    """(rows, algos) log-odds of UP from each algorithm."""
    out = np.zeros((len(df), len(ALGOS)))
    hz = df["horizon"].to_numpy()
    for k, a in enumerate(ALGOS):
        x = df[list(a.features)].to_numpy(float)
        for h in np.unique(hz):
            m = hz == h
            p = _params(fitted[a.name], str(h))
            out[m, k] = p["intercept"] + _scale(x[m], p) @ np.asarray(p["coef"])
    return out


def _blocks(t_close: np.ndarray, k: int = 5) -> list[tuple[np.ndarray, np.ndarray]]:
    """Forward-chaining folds: fit on everything before a block (with an hour's gap), predict it."""
    ends = np.unique(t_close)
    cuts = [ends[min(int(i * ends.shape[0] / k), ends.shape[0] - 1)] for i in range(1, k)]
    out = []
    for i, c in enumerate(cuts):
        hi = cuts[i + 1] if i + 1 < len(cuts) else t_close.max() + 1
        out.append((t_close < c, (t_close >= c + cfg.SPLIT_GAP_S) & (t_close < hi)))
    return out


def fit_stack(df: pd.DataFrame) -> tuple[dict[str, Any], np.ndarray, np.ndarray]:
    """The combiner's weights, fitted on walk-forward algo votes (never on votes the algos were fitted
    on). Returns (stack params per horizon, the out-of-fold logits, mask of rows they cover)."""
    tc = df["t_close"].to_numpy()
    oof = np.full((len(df), len(ALGOS)), np.nan)
    for fit_m, pred_m in _blocks(tc):
        if fit_m.sum() < 500 or pred_m.sum() < 50:
            continue
        oof[pred_m] = algo_logits(fit_algos(df[fit_m]), df[pred_m])
    covered = np.isfinite(oof).all(axis=1)
    y = df["y_up"].to_numpy(float)
    hz = df["horizon"].to_numpy()
    stack: dict[str, Any] = {}
    for h in [*HORIZONS, "*"]:
        m = covered & ((hz == h) if h != "*" else True)
        if m.sum() < (300 if h != "*" else 50):
            continue
        design = np.column_stack([np.ones(int(m.sum())), oof[m]])
        b = fit_nonneg(design, y[m], np.concatenate([[1e-6], np.full(len(ALGOS), RIDGE)]))
        stack[h] = {"intercept": float(b[0]), "coef": [float(v) for v in b[1:]]}
    if "*" not in stack:                                       # too little history: an equal-weight vote
        stack["*"] = {"intercept": 0.0, "coef": [1.0 / len(ALGOS)] * len(ALGOS)}
    return stack, oof, covered


def fit_nonneg(design: np.ndarray, y: np.ndarray, penal: np.ndarray) -> np.ndarray:
    """Combiner weights that are never negative (stacking with non-negative weights, Breiman 1996).
    The algos all read overlapping price data; fitted freely, the combiner gave some of them negative
    weights to cancel double counting, so an algo calling DOWN pushed the vote UP — "13/13 agree DOWN"
    with green on the weight bar (owner, 2026-11-27). Here the most negative algo is dropped and the
    rest refitted until none is negative; a dropped algo gets weight 0. Column 0 is the intercept."""
    keep = list(range(design.shape[1]))
    while True:
        b = fit_logit(design[:, keep], y, penal=penal[keep])
        if len(keep) == 1 or float(np.min(b[1:])) >= 0:
            break
        keep.pop(1 + int(np.argmin(b[1:])))
    out = np.zeros(design.shape[1])
    out[keep] = b
    return out


def combine(stack: dict[str, Any], logits: np.ndarray, horizons: np.ndarray) -> np.ndarray:
    out = np.zeros(logits.shape[0])
    for h in np.unique(horizons):
        m = horizons == h
        p = stack.get(str(h)) or stack["*"]
        out[m] = p["intercept"] + logits[m] @ np.asarray(p["coef"])
    return sigmoid(out)


def fit_model(df: pd.DataFrame, trained_through: int, evaluation: dict[str, Any] | None = None) -> dict[str, Any]:
    """The live model file: algos and stacker fitted on every row given."""
    d = df[df["lag"] == 0]
    stack, _, _ = fit_stack(d)
    fitted = fit_algos(d)
    return {"version": MODEL_VERSION, "feature_version": cfg.FEATURE_VERSION, "code": code_version(),
            "trained_through": trained_through,
            "rows": len(d), "algos": [{"name": a.name, "label": a.label, "what": a.what, "features": list(a.features),
                                       "params": fitted[a.name]} for a in ALGOS],
            "stack": stack, "evaluation": evaluation or {}}


# --------------------------------------------------------------------------- applying (live)

class InvalidModel(ValueError):
    pass


def validate(model: Any, now_s: float | None = None) -> dict[str, Any]:
    """The Engine applies only a model file that matches this exact shape, with finite numbers and the
    features it knows, fitted by this exact code, and recent. Anything else is refused (and the cards
    say the algos are unavailable)."""
    def finite_list(v: Any, n: int, lim: float = 1e9) -> bool:
        return isinstance(v, list) and len(v) == n and all(isinstance(x, (int, float)) and math.isfinite(x)
                                                           and abs(x) <= lim for x in v)
    if not isinstance(model, dict) or model.get("version") != MODEL_VERSION:
        raise InvalidModel("unknown model version")
    if model.get("feature_version") != cfg.FEATURE_VERSION or model.get("code") != code_version():
        raise InvalidModel("fitted by different code than this Engine runs (run the research job on the deployed commit)")
    tt = model.get("trained_through")
    if now_s is not None and (not isinstance(tt, (int, float)) or now_s - tt > MAX_MODEL_AGE_S):
        raise InvalidModel("model is more than 4 days old")
    algos = model.get("algos")
    if not isinstance(algos, list) or [a.get("name") for a in algos if isinstance(a, dict)] != list(ALGO_NAMES):
        raise InvalidModel("algos do not match this code")
    for a, spec in zip(algos, ALGOS, strict=True):
        if a.get("features") != list(spec.features):
            raise InvalidModel(f"{spec.name}: features do not match this code")
        params = a.get("params")
        if not isinstance(params, dict) or "*" not in params or not set(params) <= {*HORIZONS, "*"}:
            raise InvalidModel(f"{spec.name}: bad parameters")
        n = len(spec.features)
        for p in params.values():
            if not (isinstance(p, dict) and all(finite_list(p.get(k), n) for k in ("lo", "hi", "mean", "sd"))
                    and finite_list(p.get("coef"), n, MAX_COEF)
                    and isinstance(p.get("intercept"), (int, float)) and abs(p["intercept"]) <= MAX_COEF
                    and all(float(s) >= MIN_SD for s in p["sd"])):
                raise InvalidModel(f"{spec.name}: bad numbers")
    stack = model.get("stack")
    if not isinstance(stack, dict) or "*" not in stack or not set(stack) <= {*HORIZONS, "*"}:
        raise InvalidModel("bad combiner")
    for p in stack.values():
        if not (isinstance(p, dict) and finite_list(p.get("coef"), len(ALGOS), MAX_COEF)
                and isinstance(p.get("intercept"), (int, float)) and abs(p["intercept"]) <= MAX_COEF):
            raise InvalidModel("bad combiner numbers")
        if min(p["coef"]) < 0:
            raise InvalidModel("a combiner weight is negative (an algo's call would be turned around)")
    return model


def apply(model: dict[str, Any], feats: dict[str, float], horizon: str) -> dict[str, Any]:
    """One market at one moment: each algorithm's P(UP), the combined P(UP), how many agree, and how
    many of each algo's inputs were available (an algo with none is reported as having no view)."""
    votes: list[dict[str, Any]] = []
    logits = np.zeros(len(ALGOS))
    for k, (a, spec) in enumerate(zip(model["algos"], ALGOS, strict=True)):
        p = _params(a["params"], horizon)
        x = np.asarray([[feats.get(f, math.nan) for f in spec.features]], dtype=float)
        have = int(np.isfinite(x).sum())
        z = float(p["intercept"] + (_scale(x, p) @ np.asarray(p["coef"]))[0])
        logits[k] = z
        votes.append({"name": spec.name, "label": spec.label, "p_up": round(float(sigmoid(np.asarray(z))), 4),
                      "inputs": have, "of": len(spec.features)})
    p_up = float(combine(model["stack"], logits[None, :], np.asarray([horizon]))[0])
    if not (math.isfinite(p_up) and np.isfinite(logits).all()):
        raise InvalidModel("the model produced a number that is not finite")
    side = "UP" if p_up >= 0.5 else "DOWN"
    # Each algo's pull on the combined vote: its weight in the combiner × its own log-odds. An algo
    # with a negative weight that says UP pulls toward DOWN, so the direction shown is the pull's.
    st = model["stack"].get(horizon) or model["stack"]["*"]
    pulls = np.asarray(st["coef"], dtype=float) * logits
    total = float(np.abs(pulls).sum())
    for v, pull in zip(votes, pulls, strict=True):
        v["votes"] = v["inputs"] >= MIN_INPUT_SHARE * v["of"]
        v["pull"] = round(float(pull), 4)
        v["share"] = round(abs(float(pull)) / total, 4) if total > 0 else 0.0
        v["toward"] = "UP" if pull > 0 else ("DOWN" if pull < 0 else None)
    agree = sum(1 for v in votes if v["votes"] and (v["p_up"] >= 0.5) == (side == "UP"))
    voting = sum(1 for v in votes if v["votes"])
    up_w = float(pulls[pulls > 0].sum()) / total if total > 0 else 0.5
    return {"p_up": round(p_up, 4), "side": side, "conf": round(max(p_up, 1 - p_up), 4), "agree": agree,
            "voting": voting, "usable": voting >= MIN_VOTING, "algos": votes,
            "weight_up": round(up_w, 4), "weight_side": round(up_w if side == "UP" else 1 - up_w, 4),
            "pulling_up": int((pulls > 0).sum()), "pulling_down": int((pulls < 0).sum()),
            "base": round(float(st["intercept"]), 4)}


# --------------------------------------------------------------------------- evaluation (report)

def evaluate(df: pd.DataFrame) -> dict[str, Any]:
    """Fit on the oldest 70%, judge on the newest 30% (the same split as the edge research)."""
    d = df[df["lag"] == 0].sort_values(["t_close", "slug", "cp"]).reset_index(drop=True)
    d["split"] = assign_split(d["t_close"].to_numpy(), cfg.TRAIN_FRAC, cfg.VALID_FRAC, cfg.SPLIT_GAP_S)
    d["cluster"] = (d["t_close"] - 1) // 3600
    dev, te = d[d["split"].isin(["train", "valid"])], d[d["split"] == "test"].reset_index(drop=True)
    if len(dev) < 2000 or len(te) < 500:
        return {"status": "not enough rows yet"}
    algos = fit_algos(dev)
    stack, _, _ = fit_stack(dev)
    lg = algo_logits(algos, te)
    hz = te["horizon"].to_numpy()
    p_ens = combine(stack, lg, hz)
    y = te["y_up"].to_numpy(float)
    g = te["cluster"].to_numpy()
    mid = te["mid"].to_numpy(float)
    quoted = np.isfinite(mid)
    out: dict[str, Any] = {"status": "ok", "rows_dev": len(dev), "rows_test": len(te),
                           "test_from": int(te["t_close"].min()), "test_to": int(te["t_close"].max()), "algos": []}

    def score(name: str, p: np.ndarray) -> dict[str, Any]:
        q = quoted
        right, lo, hi = share_ci((p[q] >= 0.5) == (y[q] == 1), g[q])
        gain, glo, ghi, _, _ = cluster_mean(logloss(np.clip(mid[q], 0.01, 0.99), y[q]) - logloss(p[q], y[q]), g[q])
        up = p[q] >= 0.5
        cost = np.where(up, te["ask"].to_numpy(float)[q], 1 - te["bid"].to_numpy(float)[q])
        win = up == (y[q] == 1)
        ev, elo, ehi, _, _ = cluster_mean(pnl_per_contract(win, cost, cfg.THETA_TIER1, cfg.SLIPPAGE), g[q])
        return {"name": name, "n": int(q.sum()), "right": right, "right_lo": lo, "right_hi": hi,
                "gain_vs_price": gain * 1e4, "gain_lo": glo * 1e4, "gain_hi": ghi * 1e4,
                "price": float(cost.mean()), "ev": ev, "ev_lo": elo, "ev_hi": ehi}

    for k, a in enumerate(ALGOS):
        out["algos"].append({**score(a.label, sigmoid(lg[:, k])), "algo": a.name})
    out["ensemble"] = score("Ensemble", p_ens)
    out["price"] = score("Market price", np.clip(mid, 0.01, 0.99))
    out["rules"] = []
    for bar in (0.60, 0.65, 0.70, 0.75, 0.80):
        conf = np.maximum(p_ens, 1 - p_ens)
        el = quoted & (conf >= bar) & (te["cp"].to_numpy() <= 0.50 + 1e-9)
        codes = pd.factorize(te["slug"])[0]
        first = el & (pd.Series(el).groupby(codes).cumsum().to_numpy() == 1)
        up = p_ens[first] >= 0.5
        cost = np.where(up, te["ask"].to_numpy(float)[first], 1 - te["bid"].to_numpy(float)[first])
        win = up == (y[first] == 1)
        n = int(first.sum())
        if n == 0:
            out["rules"].append({"bar": bar, "n": 0})
            continue
        r, lo, hi = share_ci(win, g[first])
        ev, elo, ehi, _, _ = cluster_mean(pnl_per_contract(win, cost, cfg.THETA_TIER1, cfg.SLIPPAGE), g[first])
        out["rules"].append({"bar": bar, "n": n, "right": r, "right_lo": lo, "right_hi": hi,
                             "price": float(cost.mean()), "ev": ev, "ev_lo": elo, "ev_hi": ehi,
                             "verdict": ("profitable" if elo > 0 else "loses money" if ehi < 0 else
                                         "break-even (cannot tell from zero)"),
                             "unproven": n < cfg.GATE_MIN_TRADES})
    return out


def report_lines(ev: dict[str, Any] | None) -> list[str]:
    if not ev or ev.get("status") != "ok":
        return [f"Algorithm ensemble: {(ev or {}).get('status', 'not run')}"]

    def pct(x: float) -> str:
        return f"{x * 100:.1f}" if math.isfinite(x) else "–"

    def c(x: float) -> str:
        return f"{x * 100:+.1f}" if math.isfinite(x) else "–"

    out = [f"Algorithm ensemble — fitted on {ev['rows_dev']} older rows, judged on {ev['rows_test']} newest rows "
           "(backtest on recorded live data; fee Θ=0.095 and 1c slippage in the EV). 'vs price' = log-loss gain over "
           "the market price ×1e-4: + means it knew something the price did not.",
           "algo | rows | right % (95% CI) | vs price ×1e-4 (CI) | follow its side: paid c | EV c (CI)"]
    for r in [*ev["algos"], ev["ensemble"], ev["price"]]:
        out.append(f"{r['name']} | {r['n']} | {pct(r['right'])} ({pct(r['right_lo'])}–{pct(r['right_hi'])}) | "
                   f"{r['gain_vs_price']:+.1f} ({r['gain_lo']:+.1f}…{r['gain_hi']:+.1f}) | {r['price'] * 100:.1f} | "
                   f"{c(r['ev'])} ({c(r['ev_lo'])}…{c(r['ev_hi'])})")
    out.append("Ensemble call rules (first checkpoint by half-way where the ensemble is at least this sure):")
    for r in ev["rules"]:
        if not r["n"]:
            out.append(f"≥{round(r['bar'] * 100)}% | 0 calls")
            continue
        out.append(f"≥{round(r['bar'] * 100)}% | {r['n']} calls | right {pct(r['right'])}% ({pct(r['right_lo'])}–"
                   f"{pct(r['right_hi'])}) | paid {r['price'] * 100:.1f}c | EV {c(r['ev'])}c ({c(r['ev_lo'])}…"
                   f"{c(r['ev_hi'])}) → {r['verdict'].upper()}{' · UNPROVEN' if r['unproven'] else ''}")
    return out


_unknown = {f for a in ALGOS for f in a.features} - set(features.NAMES)
assert not _unknown, f"algos use unknown features: {_unknown}"
_state = {f for a in ALGOS for f in a.features if features.KIND[f] != "dir"}
assert not _state, f"algos must use directional features only: {_state}"
