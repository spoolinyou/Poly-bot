"""Pipeline self-test on simulated markets (no database).

Two worlds: an efficient one, where the book already prices everything (the pipeline must NOT
find an edge), and one where the book prices off stale spot (the pipeline MUST find it).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ticklock.research.edge import dataset, pipeline, report, synth
from ticklock.research.edge.config import LOOKBACK_S


def simulate(hours: float = 60.0, book_lag_s: int = 0, seed: int = 3, horizon: str = "5m",
             lags: tuple[int, ...] = (0, 15), noise: float = 0.0) -> pd.DataFrame:
    """`noise` is added to the simulated book's mid. At 0 the book quotes the true probability
    (to the cent), so no feature can add anything; with noise, "distance" features genuinely do."""
    rng = np.random.default_rng(seed)
    t0 = 1_794_000_000 - (1_794_000_000 % 3600)
    n = LOOKBACK_S + 1200 + int(hours * 3600)
    assets = {}
    raws = {}
    for a, px in (("btc", 70000.0), ("eth", 3500.0)):
        assets[a], raws[a] = synth.make_asset(a, t0, n, rng, price=px)
    w = {"5m": 300, "15m": 900, "1h": 3600}[horizon]
    first = t0 + LOOKBACK_S + 900
    first -= first % w
    rows: list[dict[str, Any]] = []
    prior: dict[str, list[tuple[int, int]]] = {"btc": [], "eth": []}
    for t_open in range(first, t0 + n - w - 5, w):
        btc_o = float(assets["btc"].index[t_open - t0 - 1])
        for a in ("btc", "eth"):
            md = synth.make_market(assets[a], raws[a], horizon, t_open, rng, book_lag_s=book_lag_s, noise=noise)
            md.prior = prior[a][-5:]
            md.btc_price_to_beat = btc_o if a != "btc" else None
            rows.extend(dataset.build_rows(md, assets[a], assets["btc"] if a != "btc" else None, lags=lags))
            prior[a].append((md.t_close, 1 if md.outcome == "UP" else -1))
    df = pd.DataFrame(rows, columns=dataset.COLUMNS)
    df["base_model_p_up"] = np.nan
    return df


def main() -> int:
    ok = True
    for name, lag in (("efficient book", 0), ("book 20 s stale", 20)):
        rep = pipeline.analyse(simulate(book_lag_s=lag))
        print(f"=== {name} ===")
        print("\n".join(report.section(rep, "summary")))
        surv = rep.get("combine", {}).get("survivors", [])
        gate = sum(1 for r in rep.get("rules", []) if r.get("gate"))
        print("\n".join(report.section(rep, "rank_all")[:12]))
        print("\n".join(report.section(rep, "models")))
        if rep.get("status") != "ok":
            ok = False
            continue
        if lag == 0 and (gate or rep["combine"]["chosen"] != "M0 price only"):
            ok = False
        if lag and not surv:
            ok = False
    print("EDGE_SELFTEST_OK" if ok else "EDGE_SELFTEST_FAILED")
    return 0 if ok else 1
