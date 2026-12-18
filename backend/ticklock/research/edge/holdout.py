"""Holdout trades for the strategies the nightly replay can't simulate (D76).

The nightly backtest (research/backtest.py) rebuilds the Engine's signal from the index alone. It has
no research-model read and no algorithm vote, so `research_edge`, `research_edge_2c` and
`algo_ensemble` had no holdout trades and could never pass the backtest gate. The edge research
already fits both models on its older 70% and predicts its newest 30% once (the M1 prediction it
judges its edge rules on; the ensemble prediction of `ensemble.evaluate`). This module applies each
strategy's live entry rule to those predictions and writes the trades for the nightly gate:

  - one entry per market, at the first checkpoint the live rule takes, held to settlement;
  - bought at the side's ask + 1¢ slippage with the market's own taker fee, as the Engine prices a read;
  - only windows that opened after the rule was frozen (FROZEN): a rule picked by looking at a period
    can't be judged on that period.

What it can't copy, and which way that leans, is in DECISIONS D76: the risk filter and the main
signal's state aren't replayed (the paper record is filtered by them), and the ensemble votes only
at the research checkpoints (5/10/25/50%) where the Engine re-votes every few seconds.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ticklock.research.edge import config as cfg

FILE = "holdout-trades.json"
VERSION = 1
MAX_AGE_S = 3 * 86400          # older than this, the nightly gate reads no trades (n = 0, never a pass)

# The entry rule each strategy trades, as the Engine runs it, and when it was last changed. Trades
# count only from windows that opened after that moment. Changing a rule (strategies.py) fails
# test_edge_holdout until the date here moves with it.
FROZEN: dict[str, tuple[str, dict[str, Any]]] = {
    # D64/D65: both bars were picked on the edge research's newest slice up to 2026-12-02 01:09 UTC
    "research_edge": ("2026-12-02T02:00:00+00:00",
                      {"min_edge": 0.04, "max_frac_elapsed": 0.25, "horizons": ("5m",), "max_age_ms": 10_000}),
    "research_edge_2c": ("2026-12-02T02:00:00+00:00",
                         {"min_edge": 0.02, "max_frac_elapsed": 0.25, "horizons": ("5m",), "max_age_ms": 10_000}),
    # D41 bars (2026-11-26); D53's thirteen algos and D57's non-negative combiner (2026-11-27 13:21 UTC)
    "algo_ensemble": ("2026-11-28T00:00:00+00:00",
                      {"min_confidence": 0.75, "min_edge": 0.02, "max_frac_elapsed": 0.5, "min_agree": 6,
                       "min_weight": 0.65, "max_age_ms": 15_000}),
}
STRATEGIES = tuple(FROZEN)


def frozen_s(sid: str) -> int:
    return int(datetime.fromisoformat(FROZEN[sid][0]).timestamp())


# --------------------------------------------------------------------------- pricing and picking

def _priced(te: pd.DataFrame, up: np.ndarray, conf: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(quoted, price of the side, the market's fee coefficient, edge) per row — the Engine's
    `_price_vote`: edge = conf − paid − θ·paid·(1 − paid), paid = price + 1¢ slippage (at most $1)."""
    bid, ask = te["bid"].to_numpy(float), te["ask"].to_numpy(float)
    quoted = np.isfinite(bid) & np.isfinite(ask) & (bid > 0) & (bid < ask) & (ask < 1)
    price = np.where(up, ask, 1 - bid)
    th = te["y_theta_listed"].to_numpy(float) if "y_theta_listed" in te else np.full(len(te), np.nan)
    theta = np.where(np.isfinite(th) & (th > 0), th, cfg.THETA_TIER1)
    paid = np.minimum(price + cfg.SLIPPAGE, 1.0)
    edge = conf - paid - theta * paid * (1 - paid)
    return quoted, price, theta, np.where(quoted, edge, -np.inf)


def _first(te: pd.DataFrame, el: np.ndarray) -> np.ndarray:
    """Row positions of the first eligible checkpoint of each market (te sorted by market, then cp)."""
    codes = pd.factorize(te["slug"])[0]
    first = el & (pd.Series(el).groupby(codes).cumsum().to_numpy() == 1)
    return np.flatnonzero(first)


def _ordered(te: pd.DataFrame, *arrays: np.ndarray) -> tuple[pd.DataFrame, list[np.ndarray]]:
    order = np.lexsort((te["cp"].to_numpy(), te["slug"].to_numpy()))
    return te.iloc[order].reset_index(drop=True), [a[order] for a in arrays]


def _rows(te: pd.DataFrame, idx: np.ndarray, up: np.ndarray, conf: np.ndarray, price: np.ndarray,
          theta: np.ndarray, edge: np.ndarray, extra: dict[str, np.ndarray] | None = None) -> list[dict[str, Any]]:
    y = te["y_up"].to_numpy() == 1
    out = []
    for i in idx:
        r = {"slug": str(te["slug"].iat[i]), "asset": str(te["asset"].iat[i]), "horizon": str(te["horizon"].iat[i]),
             "t_open": int(te["t_open"].iat[i]), "t_close": int(te["t_close"].iat[i]), "t": int(te["t"].iat[i]),
             "cp": float(te["cp"].iat[i]), "side": "UP" if up[i] else "DOWN", "conf": round(float(conf[i]), 4),
             "price": round(float(price[i]), 4), "theta": round(float(theta[i]), 4),
             "edge": round(float(edge[i]), 4), "win": bool(up[i] == y[i])}
        for k, v in (extra or {}).items():
            r[k] = round(float(v[i]), 4)
        out.append(r)
    return sorted(out, key=lambda r: (r["t"], r["slug"]))


def build(df: pd.DataFrame, m1_test: tuple[pd.DataFrame, np.ndarray] | None, m1_why: str = "") -> dict[str, Any]:
    """The whole file: `m1_test` is the research model's final-slice frame and its calibrated P(UP)
    (analysis.combine, fitted on the older 70% only), or None with `m1_why`."""
    per: dict[str, list[dict[str, Any]] | None] = {}
    notes: dict[str, str] = {}
    rng: list[int] = []
    for sid in ("research_edge", "research_edge_2c"):
        if m1_test is None:
            per[sid], notes[sid] = None, m1_why or "research model: the model step did not run"
            continue
        te, p = m1_test
        per[sid] = research_trades(te, p, FROZEN[sid][1], frozen_s(sid))
        rng += [int(te["t_close"].min()), int(te["t_close"].max())] if len(te) else []
    trades, why = ensemble_holdout(df, FROZEN["algo_ensemble"][1], frozen_s("algo_ensemble"))
    per["algo_ensemble"] = trades
    if trades is None:
        notes["algo_ensemble"] = why
    return document(per, min(rng) if rng else None, max(rng) if rng else None, notes)


def research_trades(te: pd.DataFrame, p_up: np.ndarray, params: dict[str, Any], since_s: int) -> list[dict[str, Any]]:
    """`research_edge*`: the research model read at a checkpoint no later than `max_frac_elapsed` of a
    window in `horizons`, bought when the read's edge clears `min_edge` (strategies._research_intent)."""
    te, (p,) = _ordered(te, np.asarray(p_up, float))
    up, conf = p >= 0.5, np.maximum(p, 1 - p)
    quoted, price, theta, edge = _priced(te, up, conf)
    el = (quoted & np.isfinite(p) & te["horizon"].isin(list(params["horizons"])).to_numpy()
          & (te["cp"].to_numpy(float) <= float(params["max_frac_elapsed"]) + 1e-9)
          & (edge >= float(params["min_edge"])) & (te["t_open"].to_numpy() >= since_s))
    return _rows(te, _first(te, el), up, conf, price, theta, edge)


def ensemble_votes(algos_features: list[tuple[str, ...]], te: pd.DataFrame, logits: np.ndarray,
                   coefs: np.ndarray, p_up: np.ndarray, min_input_share: float) -> dict[str, np.ndarray]:
    """`ensemble.apply`, vectorised over rows: how many algos vote (have at least `min_input_share` of
    their inputs), how many of those agree with the combined side, and the combined pull's share
    toward that side. `coefs` holds each row's combiner weights (its horizon's)."""
    have = np.column_stack([np.isfinite(te[list(f)].to_numpy(float)).sum(axis=1) for f in algos_features])
    need = np.asarray([min_input_share * len(f) for f in algos_features])
    votes = have >= need
    up = p_up >= 0.5
    algo_up = logits >= 0                       # sigmoid(z) ≥ 0.5
    agree = (votes & (algo_up == up[:, None])).sum(axis=1)
    pulls = coefs * logits
    total = np.abs(pulls).sum(axis=1)
    up_w = np.where(total > 0, np.where(pulls > 0, pulls, 0.0).sum(axis=1) / np.where(total > 0, total, 1.0), 0.5)
    return {"agree": agree, "voting": votes.sum(axis=1), "weight_side": np.where(up, up_w, 1 - up_w)}


def ensemble_holdout(df: pd.DataFrame, params: dict[str, Any], since_s: int) -> tuple[list[dict[str, Any]] | None, str]:
    """`ensemble.evaluate`'s fit (algos and combiner on the older 70%), its vote on the newest 30%, and the
    trades `algo_ensemble` takes on it. Refitted here rather than taken from `evaluate`: ensemble.py is
    part of the live model file's fingerprint (D65), so it stays untouched."""
    from ticklock.research.edge import ensemble as ens
    from ticklock.research.edge.dataset import assign_split
    d = df[df["lag"] == 0].sort_values(["t_close", "slug", "cp"]).reset_index(drop=True)
    d["split"] = assign_split(d["t_close"].to_numpy(), cfg.TRAIN_FRAC, cfg.VALID_FRAC, cfg.SPLIT_GAP_S)
    dev, te = d[d["split"].isin(["train", "valid"])], d[d["split"] == "test"].reset_index(drop=True)
    if len(dev) < 2000 or len(te) < 500:          # evaluate's own floor
        return None, "ensemble: not enough rows to fit and judge it yet"
    algos = ens.fit_algos(dev)
    stack, _, _ = ens.fit_stack(dev)
    lg = ens.algo_logits(algos, te)
    hz = te["horizon"].to_numpy()
    p = ens.combine(stack, lg, hz)
    coefs = np.vstack([np.asarray((stack.get(str(h)) or stack["*"])["coef"], float) for h in hz])
    votes = ensemble_votes([a.features for a in ens.ALGOS], te, lg, coefs, p, ens.MIN_INPUT_SHARE)
    return ensemble_trades(te, p, votes, params, ens.MIN_VOTING, since_s), ""


def ensemble_trades(te: pd.DataFrame, p_up: np.ndarray, votes: dict[str, np.ndarray], params: dict[str, Any],
                    min_voting: int, since_s: int) -> list[dict[str, Any]]:
    """`algo_ensemble`: a usable vote (≥ `min_voting` algos voting) by `max_frac_elapsed` of the window,
    at least `min_confidence` sure, `min_agree` algos and `min_weight` of the pull on its side, and an
    edge of at least `min_edge` (strategies._ensemble_intent)."""
    te, (p, agree, voting, wside) = _ordered(te, np.asarray(p_up, float), votes["agree"], votes["voting"],
                                            votes["weight_side"])
    up, conf = p >= 0.5, np.maximum(p, 1 - p)
    quoted, price, theta, edge = _priced(te, up, conf)
    el = (quoted & np.isfinite(p) & (voting >= min_voting)
          & (te["cp"].to_numpy(float) <= float(params["max_frac_elapsed"]) + 1e-9)
          & (conf >= float(params["min_confidence"])) & (edge >= float(params["min_edge"]))
          & (agree >= int(params["min_agree"])) & (wside >= float(params["min_weight"]))
          & (te["t_open"].to_numpy() >= since_s))
    return _rows(te, _first(te, el), up, conf, price, theta, edge,
                 {"agree": agree, "voting": voting, "weight_side": wside})


# --------------------------------------------------------------------------- the file

def document(per: dict[str, list[dict[str, Any]] | None], test_from: int | None, test_to: int | None,
             notes: dict[str, str] | None = None) -> dict[str, Any]:
    strategies: dict[str, Any] = {}
    for sid in STRATEGIES:
        trades = per.get(sid)
        strategies[sid] = {"frozen": FROZEN[sid][0], "params": FROZEN[sid][1],
                           "trades": trades if trades is not None else [],
                           "why_none": (notes or {}).get(sid) if trades is None else None}
    return {"version": VERSION, "generated": int(time.time()), "test_from": test_from, "test_to": test_to,
            "slippage": cfg.SLIPPAGE, "strategies": strategies}


def save(out_dir: Path, doc: dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / FILE
    tmp = out_dir / f".{FILE}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(doc, default=_plain))
    tmp.replace(path)
    return path


def _plain(o: Any) -> Any:
    if isinstance(o, tuple):
        return list(o)
    if isinstance(o, (np.integer, np.floating)):
        return o.item()
    if isinstance(o, np.bool_):
        return bool(o)
    return str(o)


class Unusable(ValueError):
    pass


def load(path: Path, sid: str, params: dict[str, Any], now_s: float | None = None) -> dict[str, Any]:
    """The file's entry for one strategy, or Unusable with the reason. Refused when the file is missing,
    of another version, older than MAX_AGE_S, or written for a rule other than the one the Engine runs."""
    if not path.exists():
        raise Unusable("no edge research holdout file yet (the Edge research job writes it)")
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Unusable(f"holdout file unreadable: {type(exc).__name__}") from exc
    if not isinstance(doc, dict) or doc.get("version") != VERSION:
        raise Unusable("holdout file of another version")
    age = (now_s if now_s is not None else time.time()) - float(doc.get("generated") or 0)
    if age > MAX_AGE_S:
        raise Unusable(f"holdout file is {age / 86400:.1f} days old (the Edge research job hasn't run)")
    entry = (doc.get("strategies") or {}).get(sid)
    if not isinstance(entry, dict):
        raise Unusable("strategy not in the holdout file")
    if _norm(entry.get("params")) != _norm(params) or entry.get("frozen") != FROZEN[sid][0]:
        raise Unusable("holdout file was written for a different rule than the Engine runs")
    if entry.get("why_none"):
        raise Unusable(str(entry["why_none"])[:200])
    trades = entry.get("trades")
    if not isinstance(trades, list):
        raise Unusable("holdout file has no trade list")
    for t in trades:
        if not (isinstance(t, dict) and t.get("side") in ("UP", "DOWN") and isinstance(t.get("win"), bool)
                and all(isinstance(t.get(k), (int, float)) and math.isfinite(t[k]) for k in ("price", "theta"))
                and 0 < float(t["price"]) < 1 and 0 <= float(t["theta"]) < 1):
            raise Unusable("holdout file has a malformed trade")
    return {**entry, "test_from": doc.get("test_from"), "test_to": doc.get("test_to"), "generated": doc.get("generated")}


def _norm(p: Any) -> Any:
    return json.loads(json.dumps(p, default=_plain, sort_keys=True)) if p is not None else None


def dollars(trade: dict[str, Any], usd: float) -> tuple[float, float, float]:
    """(P&L, fee, slippage) in dollars for `usd` spent on one trade: contracts = usd / (paid + fee per
    contract), as the nightly replay sizes a taker fill; held to settlement."""
    paid = min(float(trade["price"]) + cfg.SLIPPAGE, 1.0)
    fee_pc = float(trade["theta"]) * paid * (1 - paid)
    qty = usd / (paid + fee_pc)
    pnl = qty * ((1.0 if trade["win"] else 0.0) - paid - fee_pc)
    return pnl, qty * fee_pc, qty * (paid - float(trade["price"]))
