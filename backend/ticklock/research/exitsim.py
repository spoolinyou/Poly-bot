"""Buy at the call, sell early (D64): the rule behind the paper record, replayed on every recorded market.

The paper-fill audit showed the `called_edge` paper trades keep a small profit after realistic fills,
and that it comes from the early exit: the position is sold when the best bid, after the fee, is
worth more than the model's probability of winning (by `exit_margin`). Paper trades are few and
mostly from one period, so this replays the same rule on every recorded, trusted market:

- entry: the first decision where the signal is CALLED or LOCKED (risk filter passed) and its edge
  after fees is at least `min_edge`; paid at the called side's ask + 1¢ slippage + taker fee;
- exit: at a later decision, sell at the side's best bid − 1¢ slippage − taker fee when
  (bid − fee) − P(win) ≥ `exit_margin`; otherwise held to settlement.

Every (min_edge, exit_margin) pair is scored on the older half of the data (train) and the newer
half (test). A setting is chosen on train only; the test half is the out-of-sample check.
Decisions are the backtester's (every ≥ 5 s, recorded books). Per-contract, ¢, 95% intervals.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ticklock.config_schema import Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.research import flipstudy
from ticklock.research.backtest import MarketData
from ticklock.signals.engine import MarketCall, State, apply, evaluate
from ticklock.signals.ledger import side_price

SLIP = 0.01
MIN_EDGES = (0.02, 0.04, 0.06, 0.10)
MARGINS: tuple[float | None, ...] = (0.01, 0.02, 0.04, 0.08, None)      # None = hold to settlement
GRID = [(e, x) for e in MIN_EDGES for x in MARGINS]


def _fee(p: float, theta: float) -> float:
    return theta * p * (1 - p)


def _bid(book: Any, side: str) -> float | None:
    if side == "UP":
        return float(book.best_bid) if book.best_bid is not None else None
    return 1.0 - float(book.best_ask) if book.best_ask is not None else None


Point = tuple[str, State, "str | None", "float | None", "float | None", "float | None", float]


def market_path(md: MarketData, steps: list[flipstudy.Step], th: Thresholds) -> list[Point]:
    """Per decision: (state name, state, side, edge, ask of that side, bid of that side, P(UP)) — the
    inputs every grid setting reads, computed once."""
    call = MarketCall(md.slug)
    out: list[Point] = []
    for st in steps:
        sig = evaluate(call, now_ms=st.t * 1000, fv=st.fv, p_cal_up=st.p_cal, book=st.book, theta=md.theta,
                       cond=st.cond, th=th)
        apply(call, sig, st.t * 1000)
        side = sig.side
        ask = side_price(st.book, side) if side in ("UP", "DOWN") else None
        out.append((sig.state.value, sig.state, side, sig.edge, None if ask is None else float(ask),
                    _bid(st.book, side) if side in ("UP", "DOWN") else None, float(st.p_cal)))
    return out


def trade(path: list[Point], md: MarketData, min_edge: float, margin: float | None) -> dict[str, Any] | None:
    theta = float(md.theta)
    for i, (_, state, side, edge, ask, _bid0, _p) in enumerate(path):
        if state not in (State.CALLED, State.LOCKED) or side not in ("UP", "DOWN") or edge is None or ask is None:
            continue
        if edge < min_edge:
            continue
        paid = min(ask + SLIP, 0.99)
        cost = paid + _fee(paid, theta)
        win = 1.0 if side == md.outcome else 0.0
        if margin is not None:
            for j in range(i + 1, len(path)):
                b = _bid_for(path, j, side)
                if b is None:
                    continue
                hold = path[j][6] if side == "UP" else 1 - path[j][6]
                if (b - _fee(b, theta)) - hold >= margin:
                    sell = max(b - SLIP, 0.0)
                    return {"pnl": sell - _fee(sell, theta) - cost, "early": True, "price": paid, "right": bool(win)}
        return {"pnl": win - cost, "early": False, "price": paid, "right": bool(win)}
    return None


def _bid_for(path: list[Point], j: int, side: str) -> float | None:
    """The side's bid at decision j (the path stores the bid of that decision's own side)."""
    _, _, s, _, ask, bid, _ = path[j]
    if s == side:
        return bid
    if s in ("UP", "DOWN") and ask is not None:
        return 1.0 - ask          # the other side's ask = 1 − this side's bid
    return None


def score(md: MarketData, steps: list[flipstudy.Step], th: Thresholds) -> list[dict[str, Any] | None]:
    path = market_path(md, steps, th)
    return [trade(path, md, e, x) for e, x in GRID]


def _mean_ci(xs: list[float]) -> tuple[float | None, float | None]:
    return flipstudy._mean_ci(xs)


def summarise(results: list[tuple[str, int, list[dict[str, Any] | None]]], split_s: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for hz in ("5m", "15m", "1h"):
        rows = [(t, r) for h, t, r in results if h == hz]
        table = []
        for k, (e, x) in enumerate(GRID):
            cell: dict[str, Any] = {"min_edge": e, "exit_margin": x}
            for part, keep in (("train", lambda t: t < split_s), ("test", lambda t: t >= split_s), ("all", lambda t: True)):
                got: list[dict[str, Any]] = [g for t, r in rows if keep(t) and (g := r[k]) is not None]
                m, ci = _mean_ci([g["pnl"] for g in got])
                cell[part] = {"n": len(got), "pnl": m, "ci": ci,
                              "win": sum(g["pnl"] > 0 for g in got) / len(got) if got else None,
                              "early": sum(g["early"] for g in got) / len(got) if got else None,
                              "price": sum(g["price"] for g in got) / len(got) if got else None}
            table.append(cell)
        trained = [c for c in table if c["train"]["n"] >= 100 and c["train"]["pnl"] is not None]
        best = max(trained, key=lambda c: c["train"]["pnl"] - (c["train"]["ci"] or 0)) if trained else None
        out[hz] = {"table": table, "chosen": None if best is None else [best["min_edge"], best["exit_margin"]]}
    return out


def table_lines(rep: dict[str, Any]) -> list[str]:
    def c(x: Any) -> str:
        return "—" if x is None else f"{100 * x:+.1f}"

    def part(d: dict[str, Any]) -> str:
        return f"{d['n']} / {c(d['pnl'])} (±{100 * (d['ci'] or 0):.1f}) / win {'—' if d['win'] is None else f'{100 * d['win']:.0f}'}%"

    lines = [f"Buy at the call, sell early — backtest, {rep.get('days')} days, {rep.get('markets')} markets; train = "
             f"markets ending before {rep.get('split')}, test = after. ¢ per contract after 1¢ slippage each way and "
             "taker fee on entry and exit. Setting chosen on train by its lower 95% bound."]
    for hz, w in rep.get("windows", {}).items():
        lines.append(f"\n{hz}: min edge | exit margin | train n / P&L (95% CI) / win | test n / P&L (95% CI) / win | "
                     "test: sold early % | avg entry ¢" + f"   chosen on train: {w.get('chosen')}")
        for r in w["table"]:
            x = "hold" if r["exit_margin"] is None else f"{100 * r['exit_margin']:.0f}¢"
            mark = " ◀" if w.get("chosen") == [r["min_edge"], r["exit_margin"]] else ""
            lines.append(f"{100 * r['min_edge']:.0f}¢ | {x} | {part(r['train'])} | {part(r['test'])} | "
                         f"{'—' if r['test']['early'] is None else f'{100 * r['test']['early']:.0f}'} | "
                         f"{'—' if r['test']['price'] is None else f'{100 * r['test']['price']:.1f}'}{mark}")
    return lines


async def _run(days: int, budget_s: int) -> dict[str, Any]:
    from ticklock.research.edge.loader import read_only_engine
    started = time.time()
    eng = read_only_engine()
    results: list[tuple[str, int, list[dict[str, Any] | None]]] = []
    end = int(datetime.now(UTC).replace(minute=0, second=0, microsecond=0).timestamp())
    step = flipstudy.CHUNK_H * 3600
    end -= end % step
    chunks = [(end - (k + 1) * step, end - k * step) for k in range(days * 24 // flipstudy.CHUNK_H)]
    done = 0
    try:
        async with eng.connect() as conn:
            base, cal_pts, version = await flipstudy._base(conn)
            cal = Calibrator.from_points(cal_pts) if cal_pts else Calibrator.identity()
            th = Thresholds(**base)
            for lo, hi in chunks:
                if time.time() - started > budget_s:
                    print(f"exit study: time budget reached after {done} of {len(chunks)} chunks", flush=True)
                    break
                for md in await flipstudy.load_chunk(conn, lo, hi):
                    steps = flipstudy.prepare(md, cal, th)
                    if steps:
                        results.append((md.horizon, md.close_s, score(md, steps, th)))
                done += 1
                print(f"exit study: chunk {done}/{len(chunks)}, {len(results)} markets, {time.time() - started:.0f} s",
                      flush=True)
    finally:
        await eng.dispose()
    if not results:
        return {"status": "empty"}
    ts = sorted(t for _, t, _ in results)
    split = ts[len(ts) // 2]
    return {"status": "ok" if done == len(chunks) else "partial", "days": round(done * flipstudy.CHUNK_H / 24, 2),
            "markets": len(results), "settings_version": version,
            "split": datetime.fromtimestamp(split, UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "windows": summarise(results, split)}


def main_run(out: str, days: int, budget_s: int = flipstudy.BUDGET_S) -> dict[str, Any]:
    rep = asyncio.run(_run(days, budget_s))
    if rep.get("status") in ("ok", "partial"):
        Path(out).mkdir(parents=True, exist_ok=True)
        tmp = Path(out) / "exits.json.tmp"
        tmp.write_text(json.dumps(rep))
        os.replace(tmp, Path(out) / "exits.json")
    return rep
