"""Read-only research snapshot for the health check: call-ledger accuracy, a backtest of the live
settings and the Early-value sweep, computed in memory and printed as compact JSON. Writes nothing.

    python -m ticklock.research.report --days 3 [--sweep]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from ticklock.db import models as m
from ticklock.db.session import dispose, session_scope
from ticklock.research import quick
from ticklock.research.calls import summarize
from ticklock.research.dataset import load_markets
from ticklock.store import current_settings, get_control


def _r(x: Any, d: int = 4) -> Any:
    return round(x, d) if isinstance(x, float) else x


def _brief_types(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": t["type"], "n": t["n"], "acc": _r(t["accuracy"]), "ci": [_r(c) for c in (t["ci"] or [])],
             "conf": _r(t["avg_confidence"]), "be": _r(t["break_even"]), "edge": _r(t["edge"]),
             "edge_ci": [_r(c) for c in (t["edge_ci"] or [])], "at": _r(t["avg_frac"], 2)} for t in summary["types"]]


async def main(days: int, sweep: bool) -> dict[str, Any]:
    out: dict[str, Any] = {"generated": datetime.now(UTC).isoformat(timespec="seconds"), "days": days}
    since = datetime.now(UTC) - timedelta(days=days)
    async with session_scope() as s:
        current, ver = await current_settings(s)
        cal = (await get_control(s, "calibration", {})).get("points")
        rows = [{"horizon": r.horizon, "asset": r.asset, "source": r.source, "traded": r.traded_window,
                 "reads": r.reads or {}} for r in (await s.execute(
                     select(m.CallRecord).where(m.CallRecord.window_end >= since))).scalars()]
    out["settings_version"] = ver
    for label, sub in (("ledger_all", rows), ("ledger_live", [r for r in rows if r["source"] == "live"]),
                       ("ledger_bot_windows", [r for r in rows if r["traded"]])):
        sm = summarize(sub)
        out[label] = {"markets": sm["n_markets"], "types": _brief_types(sm)}
    markets = await load_markets(days=days, horizons=tuple(current.windows))
    res = await asyncio.to_thread(quick.compare, markets, current, current, cal, [])
    out["backtest_live_settings"] = {
        "n_markets": res["n_markets"], "fidelity": res["fidelity"], "elapsed_s": res["elapsed_s"],
        "strategies": {k: {"n": v["n"], "win": _r(v["win_rate"]), "win_ci": [_r(c) for c in (v["win_ci"] or [])],
                           "ev": _r(v["ev"]), "ev_ci": [_r(c) for c in (v["ev_ci"] or [])], "pnl": _r(v["pnl"], 2),
                           "at": _r(v["avg_entry_frac"], 2)} for k, v in res["current"]["strategies"].items()},
        "calls": _brief_types(res["current"]["calls"]),
    }
    if sweep:
        sw = await asyncio.to_thread(quick.sweep, markets, current, cal)
        top = sorted(sw["rows"], key=lambda r: r["holdout"]["ev"] if r["holdout"]["ev"] is not None else -9)[-5:]
        out["sweep"] = {"verdict": sw["verdict"], "n_dev": sw["n_dev"], "n_holdout": sw["n_holdout"],
                        "picked_on_dev": sw["picked_on_dev"], "elapsed_s": sw["elapsed_s"],
                        "top_holdout": [{"params": r["params"], "dev_n": r["dev"]["n"], "dev_ev": _r(r["dev"]["ev"]),
                                         "hold_n": r["holdout"]["n"], "hold_win": _r(r["holdout"]["win_rate"]),
                                         "hold_ev": _r(r["holdout"]["ev"]),
                                         "hold_ev_ci": [_r(c) for c in (r["holdout"]["ev_ci"] or [])],
                                         "fdr": r["fdr_pass"], "dsr": _r(r["deflated_sharpe_prob"], 3),
                                         "passes": r["passes"]} for r in reversed(top)]}
    await dispose()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--sweep", action="store_true")
    a = ap.parse_args()
    print("RESEARCH_SNAPSHOT " + json.dumps(asyncio.run(main(a.days, a.sweep)), separators=(",", ":")))
