"""Call-ledger statistics: how often each type of call was right, at what confidence and price.

Everything carries n and a 95% Wilson interval (CLAUDE.md rule 8). "Break-even" is the average
cost of the called side plus the taker fee at that moment: buying the call paid on average
only if accuracy beat it. Slippage isn't in the ledger — backtests and paper fills include it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from ticklock.research.stats import wilson
from ticklock.signals.ledger import TYPE_LABEL, TYPE_ORDER

CONF_BANDS: tuple[tuple[float, float], ...] = ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 0.97),
                                               (0.97, 1.0001))


def band_label(lo: float, hi: float) -> str:
    return f"{lo * 100:.0f}–{min(hi, 1) * 100:.0f}%"


def tally(reads: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rs = [r for r in reads if r.get("right") is not None]
    n = len(rs)
    wins = sum(1 for r in rs if r["right"])
    priced = [r for r in rs if r.get("price") is not None]
    be = [r["price"] + (r.get("fee") or 0.0) for r in priced]
    acc = wins / n if n else None
    out: dict[str, Any] = {
        "n": n, "right": wins, "accuracy": acc, "ci": list(wilson(wins, n)) if n else None,
        "avg_confidence": sum(r["conf"] for r in rs) / n if n else None,
        "avg_frac": sum(r.get("frac") or 0 for r in rs) / n if n else None,
        "n_priced": len(priced),
        "break_even": sum(be) / len(be) if be else None,
    }
    if priced:
        pw = sum(1 for r in priced if r["right"])
        p_acc = pw / len(priced)
        out["edge"] = p_acc - out["break_even"]          # accuracy on priced reads − average break-even
        lo, hi = wilson(pw, len(priced))
        out["edge_ci"] = [lo - out["break_even"], hi - out["break_even"]]
    else:
        out["edge"], out["edge_ci"] = None, None
    out["calibration_gap"] = (acc - out["avg_confidence"]) if n else None   # + = more right than it claimed
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: {'horizon', 'asset', 'reads': {type: read}} — returns per type, per confidence band
    and per horizon. A read counts once per market and type."""
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_type_h: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        for t, r in (row.get("reads") or {}).items():
            if t in TYPE_LABEL and r.get("side") in ("UP", "DOWN") and r.get("conf") is not None:
                by_type[t].append(r)
                by_type_h[(t, row["horizon"])].append(r)
    types = []
    for t in TYPE_ORDER:
        reads = by_type.get(t, [])
        if not reads:
            continue
        bands = []
        for lo, hi in CONF_BANDS:
            sub = [r for r in reads if lo <= r["conf"] < hi]
            if sub:
                bands.append({"band": band_label(lo, hi), "lo": lo, "hi": min(hi, 1.0), **tally(sub)})
        horizons = [{"horizon": h, **tally(v)} for (tt, h), v in sorted(by_type_h.items()) if tt == t]
        types.append({"type": t, "label": TYPE_LABEL[t], **tally(reads), "bands": bands, "horizons": horizons})
    return {"n_markets": len(rows), "types": types}


def recent(rows: list[dict[str, Any]], limit: int = 100) -> list[dict[str, Any]]:
    """Newest first, one line per market with its first call, LOCKED call and final result."""
    out = []
    for row in rows[:limit]:
        reads = row.get("reads") or {}
        first = reads.get("called") or reads.get("lean")
        out.append({
            "slug": row["slug"], "asset": row["asset"], "horizon": row["horizon"], "window_end": row["window_end"],
            "outcome": row["outcome"], "result": row["result"], "final_side": row["final_side"],
            "final_state": row["final_state"], "flips": row.get("flips", 0), "source": row["source"],
            "early": reads.get("cp25"), "first_call": first,
            "first_call_type": "called" if reads.get("called") else ("lean" if reads.get("lean") else None),
            "locked": reads.get("locked"), "final": reads.get("final"),
        })
    return out


# --------------------------------------------------------------------------- today's tally (D42)

def first_call(reads: dict[str, Any]) -> dict[str, Any] | None:
    """The window's first CALLED signal (a LOCKED call counts when it came first)."""
    cands = [r for r in (reads.get("called"), reads.get("locked"))
             if r and r.get("side") in ("UP", "DOWN") and r.get("frac") is not None]
    return min(cands, key=lambda r: float(r["frac"])) if cands else None


def daily_tally(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Today's signal calls, graded from the first called side. A call that flipped at any point is
    not a win, even if it flipped back or the new side won. Windows with no CALLED signal, and void
    windows, are not counted. rows: newest first, as `_rows` returns them."""
    seq: list[dict[str, Any]] = []
    for row in rows:
        if row.get("outcome") not in ("UP", "DOWN"):
            continue
        reads = row.get("reads") or {}
        fc = first_call(reads)
        if fc is None:
            continue
        final = reads.get("final") or {}
        flipped = bool(row.get("flips") or 0) or bool(final.get("flipped_from")) or (
            row.get("final_side") in ("UP", "DOWN") and row.get("final_side") != fc["side"])
        seq.append({"slug": row["slug"], "asset": row["asset"], "horizon": row["horizon"],
                    "window_end": row["window_end"], "side": fc["side"], "conf": fc.get("conf"),
                    "outcome": row["outcome"], "flipped": flipped,
                    "win": fc["side"] == row["outcome"] and not flipped})
    seq.reverse()                                            # oldest first, for the strip of results

    def count(items: list[dict[str, Any]]) -> dict[str, Any]:
        n, w = len(items), sum(1 for x in items if x["win"])
        return {"n": n, "right": w, "accuracy": w / n if n else None, "ci": list(wilson(w, n)) if n else None,
                "flipped": sum(1 for x in items if x["flipped"])}

    by_h: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_m: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for x in seq:
        by_h[x["horizon"]].append(x)
        by_m[(x["asset"], x["horizon"])].append(x)
    return {**count(seq), "horizons": [{"horizon": h, **count(v)} for h, v in sorted(by_h.items())],
            # one record per coin and timeframe: what the Today panel shows (D53)
            "markets": [{"asset": a, "horizon": h, **count(v)} for (a, h), v in sorted(by_m.items())],
            "calls": seq[-300:]}
