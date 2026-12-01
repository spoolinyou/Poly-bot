"""Paper-fill audit (D64): would the paper trades' profits survive realistic fills?

Paper entries walk the book the Engine saw at that moment, and the early exit (`exit_if_better`)
sells the whole position at the best bid with no check of the size resting there. This re-prices
every closed paper trade from the recorded book snapshots:

- entry: the first recorded book at least LATENCY_S after the trade opened, walked for the trade's
  size on the side it bought (asks for UP; 1 − YES bids for DOWN). Size beyond the book's top 10
  levels counts as unfilled, and the trade is scaled down to what filled;
- exit (EXIT_BETTER): the first recorded book at least LATENCY_S after the exit, walked for that size
  on the selling side (bids for UP; 1 − YES asks for DOWN); size the book doesn't hold is held to
  settlement instead;
- held: the same entry held to settlement, for comparison.

Fees: θ·p·(1−p) per contract on every fill (taker). Per strategy and window it reports P&L per
contract as recorded, re-priced, and held, each with its 95% interval, and how often the book was
too thin. Read-only; recorded data only.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import orjson
from sqlalchemy import text

LATENCY_S = 0.5           # an order reaches the venue about this long after the decision (live budget)
SLOW_S = 2.0              # stress test: the same trades with a much slower order
LOOKAHEAD_S = 5.0         # use a snapshot at most this long after; otherwise the trade is not checkable


def _levels(raw: str | None) -> list[tuple[float, float]]:
    return [(float(p), float(q)) for p, q in (orjson.loads(raw) if raw else [])]


def side_levels(bids: list[tuple[float, float]], asks: list[tuple[float, float]], side: str,
                buying: bool) -> list[tuple[float, float]]:
    """Levels in the side's own price terms, best first: what buying (or selling) that side meets."""
    if side == "UP":
        lv = asks if buying else bids
        return sorted(lv, key=lambda x: x[0], reverse=not buying)
    # DOWN = NO: buying NO meets YES bids at 1 − bid; selling NO meets YES asks at 1 − ask
    lv = [(1.0 - p, q) for p, q in (bids if buying else asks)]
    return sorted(lv, key=lambda x: x[0], reverse=not buying)


def walk(levels: list[tuple[float, float]], qty: float) -> tuple[float, float]:
    """(filled qty, total price paid or received) taking levels in order."""
    got = cash = 0.0
    for p, q in levels:
        take = min(q, qty - got)
        if take <= 0:
            break
        got += take
        cash += take * p
    return got, cash


def fee(p: float, theta: float) -> float:
    return theta * p * (1.0 - p)


def reprice(t: dict[str, Any], entry_book: tuple[list, list] | None, exit_book: tuple[list, list] | None) -> dict[str, Any] | None:
    """One trade re-priced. None when its entry book wasn't recorded."""
    qty, theta, side = float(t["qty"]), float(t["theta"]), t["side"]
    if entry_book is None or qty <= 0:
        return None
    got, paid = walk(side_levels(*entry_book, side, True), qty)
    if got <= 0:
        return {"filled": 0.0}
    avg = paid / got
    entry_cost = paid + got * fee(avg, theta)
    win = 1.0 if t["market_outcome"] == side else 0.0
    held = got * win - entry_cost
    real = held
    thin = False
    if t["exit_reason"] == "EXIT_BETTER":
        if exit_book is None:
            return {"filled": got / qty, "uncheckable_exit": True}
        sold, cash = walk(side_levels(*exit_book, side, False), got)
        thin = sold < got - 1e-9
        px = cash / sold if sold else 0.0
        real = (cash - sold * fee(px, theta)) + (got - sold) * win - entry_cost
    rec = float(t["pnl"]) / qty if qty else 0.0
    return {"filled": got / qty, "thin_exit": thin, "rec": rec, "real": real / got, "held": held / got,
            "entry_slip": avg - float(t["avg_cost"]), "early": t["exit_reason"] == "EXIT_BETTER"}


def _mean_ci(xs: list[float]) -> tuple[float | None, float | None]:
    if not xs:
        return None, None
    m = sum(xs) / len(xs)
    if len(xs) < 2:
        return m, None
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    return m, 1.96 * sd / math.sqrt(len(xs))


def summarise(rows: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for strat, hz, r in rows:
        groups[(strat, hz)].append(r)
        groups[(strat, "all")].append(r)
    out = []
    for (strat, hz), rs in sorted(groups.items()):
        ok = [r for r in rs if "real" in r]
        early = [r for r in ok if r["early"]]
        row: dict[str, Any] = {"strategy": strat, "window": hz, "trades": len(rs), "checked": len(ok),
                               "early_exits": len(early),
                               "thin_exits": sum(r["thin_exit"] for r in early) / len(early) if early else None,
                               "entry_fill": sum(r["filled"] for r in rs) / len(rs) if rs else None,
                               "entry_slip": _mean_ci([r["entry_slip"] for r in ok])[0]}
        for k in ("rec", "real", "held"):
            row[k], row[k + "_ci"] = _mean_ci([r[k] for r in ok])
        out.append(row)
    return out


async def run(conn: Any, days: int) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    trades = [dict(r) for r in (await conn.execute(text(
        "SELECT t.id, t.slug, t.horizon, t.side, t.qty::float8 AS qty, t.avg_cost::float8 AS avg_cost, t.pnl::float8 AS pnl, "
        "t.strategy_id, t.exit_reason, t.asset, extract(epoch FROM t.opened_at)::float8 AS opened, "
        "extract(epoch FROM t.closed_at)::float8 AS closed, m.outcome AS market_outcome, "
        "coalesce(m.fee_coefficient, 0.0695)::float8 AS theta FROM bot_trades t JOIN markets m ON m.slug = t.slug "
        "WHERE t.mode = 'paper' AND t.closed_at IS NOT NULL AND t.pnl IS NOT NULL AND t.qty > 0 "
        "AND m.outcome IN ('UP','DOWN') AND t.opened_at >= :since ORDER BY t.opened_at"), {"since": since})).mappings().all()]

    async def book_after(slug: str, t: float, lat: float) -> tuple[list, list] | None:
        row = (await conn.execute(text(
            "SELECT bids::text, asks::text FROM book_snapshots WHERE slug = :s AND ts >= :a AND ts <= :b "
            "ORDER BY ts LIMIT 1"), {"s": slug, "a": datetime.fromtimestamp(t + lat, UTC),
                                     "b": datetime.fromtimestamp(t + lat + LOOKAHEAD_S, UTC)})).first()
        return None if row is None else (_levels(row[0]), _levels(row[1]))

    rows: list[tuple[str, str, dict[str, Any]]] = []
    splits: list[tuple[str, str, dict[str, Any]]] = []
    unchecked = 0
    mid = (since.timestamp() + datetime.now(UTC).timestamp()) / 2
    for t in trades:
        early = t["exit_reason"] == "EXIT_BETTER"
        eb = await book_after(t["slug"], t["opened"], LATENCY_S)
        r = reprice(t, eb, await book_after(t["slug"], t["closed"], LATENCY_S) if early else None)
        if r is None:
            unchecked += 1
            continue
        rows.append((t["strategy_id"], t["horizon"], r))
        half = "first half" if t["opened"] < mid else "second half"
        splits.append((t["strategy_id"], half, r))
        splits.append((t["strategy_id"], f"coin {t['asset']}", r))
        slow = reprice(t, await book_after(t["slug"], t["opened"], SLOW_S),
                       await book_after(t["slug"], t["closed"], SLOW_S) if early else None)
        if slow is not None and "real" in slow:
            splits.append((t["strategy_id"], f"{SLOW_S:g} s orders", slow))
    return {"status": "ok" if rows else "empty", "days": days, "trades": len(trades), "unchecked": unchecked,
            "latency_s": LATENCY_S, "table": summarise(rows),
            "splits": [r for r in summarise(splits) if r["window"] != "all"]}


def table_lines(rep: dict[str, Any]) -> list[str]:
    c = lambda x: "—" if x is None else f"{100 * x:+.1f}"   # noqa: E731
    p = lambda x: "—" if x is None else f"{100 * x:.0f}"    # noqa: E731
    lines = [f"Paper-fill audit — {rep.get('days')} days, {rep.get('trades')} closed paper trades "
             f"({rep.get('unchecked')} without a recorded entry book). Re-priced from the recorded book "
             f"{rep.get('latency_s')} s after each decision, only the size on the book, taker fee on every fill. "
             "P&L ¢ per contract (95% CI).",
             "strategy | window | trades | checked | early exits | exits too thin % | entry filled % | "
             "entry slip ¢ | as recorded | re-priced | held to settlement"]
    for r in rep.get("table", []):
        def ci(k: str, r: dict[str, Any] = r) -> str:
            return f"{c(r[k])} (±{100 * (r[k + '_ci'] or 0):.1f})"
        lines.append(f"{r['strategy']} | {r['window']} | {r['trades']} | {r['checked']} | {r['early_exits']} | "
                     f"{p(r['thin_exits'])} | {p(r['entry_fill'])} | {c(r['entry_slip'])} | {ci('rec')} | "
                     f"{ci('real')} | {ci('held')}")
    lines.append("\nSplits (same re-pricing; slow = orders arriving %g s late): strategy | split | checked | re-priced | held" % SLOW_S)
    for r in rep.get("splits", []):
        lines.append(f"{r['strategy']} | {r['window']} | {r['checked']} | {c(r['real'])} (±{100 * (r['real_ci'] or 0):.1f}) | "
                     f"{c(r['held'])} (±{100 * (r['held_ci'] or 0):.1f})")
    return lines
