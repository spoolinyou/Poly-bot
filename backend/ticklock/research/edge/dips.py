"""After a call: does the called side get cheaper before the close, how cheap, and does waiting pay?

Owner's question (2026-11-25): take calls that are right at least 75% of the time (e.g. "UP at 50% of
the window"), and see how often the called side's price later moves against the call — a cheaper
entry — while the market still settles the way it was called; how cheap it gets, and how often it
reaches a level like 50¢.

For every settled market and every call type it read, this measures the called side's buy price
(UP: best ask; DOWN: 1 − best bid) from the second after the call until END_GUARD_S before the
close, and records the lowest price, when it happened, and whether the call was right. Call types:
the Engine's own reads from `call_records` (checkpoint reads, first LEAN/CALLED, LOCKED, and the
algorithm ensemble's reads) and, as the baseline, "follow the price" at 25/50/75/90% of the window.

The honest number is not "how often do winners dip" but "how often is a call right *given* that it
dipped to my limit" — a resting order fills more often on calls that are going wrong. Both are
reported, with a resting-limit strategy priced next to buying at the call.

Read-only, like the rest of the edge research. Everything is a backtest on recorded live data.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import os
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import text

from ticklock.research.edge import loader
from ticklock.research.edge.config import HORIZON_S, SLIPPAGE, THETA_TIER1
from ticklock.research.edge.stats import cluster_mean, pnl_per_contract, share_ci

log = logging.getLogger("ticklock.research.edge")

ENGINE_KINDS = ("cp10", "cp25", "cp50", "cp75", "cp90", "lean", "called", "locked",
                "e_cp25", "e_cp50", "e_cp75", "e_lean", "e_called")
PRICE_CPS = (0.25, 0.50, 0.75, 0.90)
KIND_LABEL = {"cp10": "Model at 10%", "cp25": "Model at 25%", "cp50": "Model at 50%", "cp75": "Model at 75%",
              "cp90": "Model at 90%", "lean": "Model's first LEAN", "called": "Model's first CALLED",
              "locked": "Model's LOCKED", "e_cp25": "Algos at 25%", "e_cp50": "Algos at 50%",
              "e_cp75": "Algos at 75%", "e_lean": "Algos' first lean", "e_called": "Algos' first call",
              **{f"px{round(c * 100)}": f"Follow the price at {round(c * 100)}%" for c in PRICE_CPS}}
CONF_BANDS = (0.75, 0.80, 0.90)          # the call's own confidence at least this
DIPS = (0.05, 0.10, 0.15, 0.20, 0.30)    # cheaper than the entry by at least this
LEVELS = (0.50, 0.60, 0.70)              # reaches this price or lower
LIMITS = (0.05, 0.10, 0.20)              # resting buy this much under the entry
END_GUARD_S = 3                          # the last seconds before the close are not counted
MIN_N = 30
TARGET_RIGHT = 0.75                      # the owner's bar: groups right at least this often
VALID = "best_bid > 0 AND best_ask < 1 AND best_bid < best_ask"


# --------------------------------------------------------------------------- the per-call table

def side_path(sec: np.ndarray, lo_ask: np.ndarray, hi_bid: np.ndarray, side: str) -> np.ndarray:
    """Cheapest buy price of `side` seen in each recorded second (NaN where nothing was quoted)."""
    return lo_ask if side == "UP" else 1.0 - hi_bid


def state_at(sec: np.ndarray, bid: np.ndarray, ask: np.ndarray, t: float) -> tuple[float, float]:
    """The last quoted (bid, ask) in a second ≤ t − 1 or in second t (the book as of t)."""
    k = int(np.searchsorted(sec, math.floor(t), side="right")) - 1
    return (float(bid[k]), float(ask[k])) if k >= 0 else (math.nan, math.nan)


def calls_for_market(m: dict[str, Any], reads: dict[str, Any] | None, book: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    """One row per call this market had: side, confidence, entry, lowest later price, right."""
    sec = book["sec"]
    if sec.shape[0] == 0 or m["outcome"] not in ("UP", "DOWN"):
        return []
    w = m["t_close"] - m["t_open"]
    out: list[dict[str, Any]] = []
    calls: list[tuple[str, str, float, float, float]] = []      # kind, side, conf, frac, entry
    for kind in ENGINE_KINDS:
        r = (reads or {}).get(kind)
        if not r or r.get("side") not in ("UP", "DOWN") or r.get("frac") is None or r.get("conf") is None:
            continue
        price = r.get("price")
        calls.append((kind, r["side"], float(r["conf"]), float(r["frac"]), float(price) if price is not None else math.nan))
    for cp in PRICE_CPS:
        b, a = state_at(sec, book["bid"], book["ask"], m["t_open"] + cp * w)
        if not (0 < b < a < 1):
            continue
        mid = (a + b) / 2
        side = "UP" if mid >= 0.5 else "DOWN"
        calls.append((f"px{round(cp * 100)}", side, max(mid, 1 - mid), cp, a if side == "UP" else 1 - b))
    end = m["t_close"] - END_GUARD_S
    for kind, side, conf, frac, entry in calls:
        t_c = m["t_open"] + frac * w
        if not math.isfinite(entry):
            b, a = state_at(sec, book["bid"], book["ask"], t_c)
            entry = a if side == "UP" else 1 - b
        if not (0 < entry < 1):
            continue
        k0 = int(np.searchsorted(sec, math.floor(t_c), side="right"))    # seconds after the call's second
        k1 = int(np.searchsorted(sec, end, side="right"))
        path = side_path(sec[k0:k1], book["lo_ask"][k0:k1], book["hi_bid"][k0:k1], side)
        ok = np.isfinite(path) & (path > 0) & (path < 1)
        if ok.any():
            j = int(np.argmin(np.where(ok, path, np.inf)))
            low, low_frac = float(path[j]), float((sec[k0 + j] - m["t_open"]) / w)
        else:
            low, low_frac = math.nan, math.nan
        out.append({"slug": m["slug"], "asset": m["asset"], "horizon": m["horizon"], "kind": kind, "side": side,
                    "conf": conf, "frac": frac, "entry": entry, "low": low, "low_frac": low_frac,
                    "right": side == m["outcome"], "t_close": m["t_close"],
                    "theta": float(m["theta"]) if m.get("theta") else THETA_TIER1})
    return out


# --------------------------------------------------------------------------- summarising

def _share(mask: np.ndarray, groups: np.ndarray) -> list[float]:
    p, lo, hi = share_ci(mask, groups)
    return [round(p, 4), round(lo, 4), round(hi, 4)]


def _ev(x: np.ndarray, groups: np.ndarray) -> list[float | None]:
    m, lo, hi, _, _ = cluster_mean(x, groups)
    return [round(m, 4), round(lo, 4) if math.isfinite(lo) else None, round(hi, 4) if math.isfinite(hi) else None]


def summarise_group(g: pd.DataFrame) -> dict[str, Any]:
    """Everything the report says about one (window, call type, confidence band)."""
    cl = ((g["t_close"].to_numpy() - 1) // 3600).astype(np.int64)        # rows in one clock hour move together
    right = g["right"].to_numpy(bool)
    entry, low = g["entry"].to_numpy(float), g["low"].to_numpy(float)
    has = np.isfinite(low)
    theta = float(np.nanmedian(g["theta"].to_numpy(float)))
    newer = g["t_close"].to_numpy() >= np.median(g["t_close"].to_numpy())
    res: dict[str, Any] = {
        "n": len(g), "days": round((g["t_close"].max() - g["t_close"].min()) / 86400, 1),
        "right": _share(right, cl), "entry": round(float(entry.mean()), 4),
        "ev_now": _ev(pnl_per_contract(right, entry, theta, SLIPPAGE), cl),
        "low_median": {k: round(float(np.median(low[has & s])), 4) if (has & s).any() else None
                       for k, s in (("all", np.ones_like(right)), ("right", right), ("wrong", ~right))},
        "low_frac_median": round(float(np.nanmedian(g["low_frac"].to_numpy(float))), 3) if has.any() else None,
        "drop_median": {k: round(float(np.median((entry - low)[has & s])), 4) if (has & s).any() else None
                        for k, s in (("all", np.ones_like(right)), ("right", right))},
        "dips": [], "levels": [], "limits": [],
    }
    lowv = np.where(has, low, np.inf)
    for d in DIPS:
        hit = lowv <= entry - d + 1e-9
        res["dips"].append(_touch(d, hit, right, cl))
    for lv in LEVELS:
        elig = entry > lv + 0.02                       # only calls bought above the level can "dip" to it
        if elig.sum() < MIN_N:
            continue
        hit = lowv[elig] <= lv + 1e-9
        res["levels"].append({"level": lv, "of": int(elig.sum()), **_touch(lv, hit, right[elig], cl[elig])})
    for d in LIMITS:
        lim = entry - d
        ok = lim > 0.01
        for strict in (False, True):
            fill = ok & (lowv <= lim - (0.01 if strict else 0.0) + 1e-9)
            row: dict[str, Any] = {"under": d, "strict": strict, "fill": _share(fill, cl), "fills": int(fill.sum())}
            if fill.sum() >= MIN_N:
                f_r, f_lim, f_cl = right[fill], lim[fill], cl[fill]
                row["right_if_filled"] = _share(f_r, f_cl)
                row["ev_fill_maker"] = _ev(pnl_per_contract(f_r, f_lim, 0.0, 0.0), f_cl)
                row["ev_fill_taker_fee"] = _ev(pnl_per_contract(f_r, f_lim, theta, 0.0), f_cl)
                per_call = np.where(fill, pnl_per_contract(right, lim, 0.0, 0.0), 0.0)
                row["ev_per_call_maker"] = _ev(per_call, cl)
                halves = {}
                for name, sel in (("older", ~newer), ("newer", newer)):
                    fs = fill & sel
                    if fs.sum() >= 10:
                        halves[name] = _ev(pnl_per_contract(right[fs], lim[fs], 0.0, 0.0), cl[fs])[0]
                row["ev_fill_halves"] = halves
            res["limits"].append(row)
    return res


def _touch(x: float, hit: np.ndarray, right: np.ndarray, cl: np.ndarray) -> dict[str, Any]:
    r: dict[str, Any] = {"at": x, "all": _share(hit, cl), "of_right": _share(hit[right], cl[right]) if right.any() else None,
                         "of_wrong": _share(hit[~right], cl[~right]) if (~right).any() else None, "hits": int(hit.sum())}
    if hit.sum() >= MIN_N:
        r["right_if_hit"] = _share(right[hit], cl[hit])
    return r


FLIP_BUCKETS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0001)
FLIP_KINDS = ("cp25", "cp50", "cp75", "cp90", "called")


def flip_check(df: pd.DataFrame) -> list[dict[str, Any]]:
    """The live flip watch says: chance the call's side is behind before the close ≈ 2 × (1 − confidence)
    (D41). Here: that estimate against how often the side's price really fell to 50¢ or less."""
    out: list[dict[str, Any]] = []
    if df.empty:
        return out
    d = df[df["kind"].isin(FLIP_KINDS) & np.isfinite(df["low"].to_numpy(float))]
    for (hz, kind), g in d.groupby(["horizon", "kind"], sort=True):
        conf = g["conf"].to_numpy(float)
        hit = g["low"].to_numpy(float) <= 0.5 + 1e-9
        cl = ((g["t_close"].to_numpy() - 1) // 3600).astype(np.int64)
        for lo, hi in itertools.pairwise(FLIP_BUCKETS):
            m = (conf >= lo) & (conf < hi)
            if m.sum() < MIN_N:
                continue
            pred = float(np.minimum(1.0, 2 * (1 - conf[m])).mean())
            out.append({"horizon": hz, "kind": kind, "conf": [lo, min(hi, 1.0)], "n": int(m.sum()),
                        "predicted": round(pred, 4), "observed": _share(hit[m], cl[m])})
    return out


def flip_lines(rep: dict[str, Any]) -> list[str]:
    rows = rep.get("flip_check") or []
    out = ["Flip check (D41): predicted chance the call's side is behind before the close, 2 × (1 − confidence), "
           "against how often its price really fell to 50¢ or less. window | call | confidence | calls | predicted | observed (95% CI)"]
    for r in rows:
        out.append(f"{r['horizon']} | {KIND_LABEL.get(r['kind'], r['kind'])} | {r['conf'][0] * 100:.0f}–{r['conf'][1] * 100:.0f}% | "
                   f"{r['n']:,} | {r['predicted'] * 100:.0f}% | {_p(r['observed'])}")
    return out


def summarise(df: pd.DataFrame) -> dict[str, Any]:
    groups = []
    if not df.empty:
        for (hz, kind), g0 in df.groupby(["horizon", "kind"], sort=True):
            for band in CONF_BANDS:
                g = g0[g0["conf"] >= band - 1e-9]
                if len(g) < MIN_N:
                    continue
                groups.append({"horizon": hz, "kind": kind, "label": KIND_LABEL.get(kind, kind), "min_conf": band,
                               **summarise_group(g)})
    return {"groups": groups, "flip_check": flip_check(df), "rows": len(df), "markets": int(df["slug"].nunique()) if not df.empty else 0,
            "from": int(df["t_close"].min()) if not df.empty else None,
            "to": int(df["t_close"].max()) if not df.empty else None}


# --------------------------------------------------------------------------- report text

def _p(x: list[float] | None) -> str:
    if not x:
        return "—"
    return f"{x[0] * 100:.0f}% ({x[1] * 100:.0f}–{x[2] * 100:.0f})"


def _c(x: float | None, sign: bool = False) -> str:
    if x is None or not math.isfinite(x):
        return "—"
    return f"{x * 100:+.1f}¢" if sign else f"{x * 100:.0f}¢"


def _evs(x: list[Any] | None) -> str:
    if not x or x[0] is None:
        return "—"
    ci = f" ({_c(x[1], True)}…{_c(x[2], True)})" if x[1] is not None else ""
    return f"{_c(x[0], True)}{ci}"


def report_lines(rep: dict[str, Any]) -> list[str]:
    out = ["After a call: how often the called side gets cheaper before the close, how cheap, and whether waiting pays.",
           f"Backtest on recorded live data: {rep.get('markets', 0):,} markets, {rep.get('rows', 0):,} calls, "
           f"{_day(rep.get('from'))} → {_day(rep.get('to'))}. Prices are the called side's buy price "
           f"(UP = ask, DOWN = 1 − bid), from the second after the call until {END_GUARD_S} s before the close.",
           "Read 'right if it dipped' first: a resting order fills more often on calls that are going wrong. "
           "Limit fills: filled if the price reached the limit ('touch') or went 1¢ through it ('strict'), "
           "maker fee 0 (UNVERIFIED; taker-fee figure beside it), no queue position modelled, so fills are optimistic. "
           "95% intervals allow for calls in the same clock hour moving together. Not a proven rule: the groups "
           "below were not chosen in advance, so a pattern needs newer data (older|newer half shown) and paper.",
           ""]
    groups = rep.get("groups", [])
    hit = [g for g in groups if g["right"][0] >= TARGET_RIGHT]
    out.append(f"{len(hit)} of {len(groups)} groups (≥ {MIN_N} calls) were right at least {TARGET_RIGHT:.0%} of the time.")
    for g in sorted(hit, key=lambda g: (list(HORIZON_S).index(g["horizon"]) if g["horizon"] in HORIZON_S else 9,
                                         g["kind"], g["min_conf"])):
        out += ["", *group_lines(g)]
    rest = [g for g in groups if g["right"][0] < TARGET_RIGHT]
    if rest:
        out += ["", f"Below {TARGET_RIGHT:.0%} right (summary only):"]
        out += [f"  {g['horizon']} · {g['label']} · ≥{g['min_conf']:.0%} sure: n={g['n']:,}, right {_p(g['right'])}, "
                f"entry {_c(g['entry'])}, cheaper by ≥10¢ later {_p(g['dips'][1]['all'])}" for g in rest]
    return out


def _pct(x: list[float] | None) -> str:
    return "—" if not x else f"{x[0] * 100:.0f}"


def table_lines(rep: dict[str, Any], horizon: str, kinds: str = "all") -> list[str]:
    """One line per group for one window length (fits in a server log). `kinds`: all | model | price."""
    gs = [g for g in rep.get("groups", []) if g["horizon"] == horizon
          and (kinds == "all" or (kinds == "price") == g["kind"].startswith("px"))]
    tests = [(g, lim) for g in gs for lim in g["limits"] if not lim["strict"] and lim.get("ev_fill_maker")]
    above = sum(1 for _, lim in tests if (lim["ev_fill_maker"][1] or -1) > 0)
    out = [f"{horizon} windows ({kinds} calls): {len(gs)} groups. Columns: calls | right % (95% CI) | avg entry | "
           "median lowest later price, right calls / wrong calls | share that got ≥10¢ cheaper → right % when it did | "
           "share that reached ≤50¢ → right % when it did | resting buy 10¢ under: filled %, right % when filled, "
           "EV per fill (95% CI), older|newer half. ★ = right ≥ 75%.",
           f"Multiple testing: {len(tests)} limit tests here, {above} with an EV interval above zero "
           f"(about {0.025 * len(tests):.0f} would by chance)."]
    for g in sorted(gs, key=lambda g: (g["kind"], g["min_conf"])):
        d10: dict[str, Any] = next((d for d in g["dips"] if abs(d["at"] - 0.10) < 1e-9), {})
        l50: dict[str, Any] = next((x for x in g["levels"] if abs(x["level"] - 0.50) < 1e-9), {})
        lim: dict[str, Any] = next((x for x in g["limits"] if abs(x["under"] - 0.10) < 1e-9 and not x["strict"]), {})
        h = lim.get("ev_fill_halves") or {}
        star = "★" if g["right"][0] >= TARGET_RIGHT else " "
        out.append(
            f"{star} {g['label']} ≥{g['min_conf'] * 100:.0f}% | {g['n']:,} | {_p(g['right'])} | {_c(g['entry'])} | "
            f"low {_c(g['low_median']['right'])}/{_c(g['low_median']['wrong'])} | "
            f"≥10¢ {_pct(d10.get('all'))}% → {_pct(d10.get('right_if_hit'))}% | "
            f"≤50¢ {_pct(l50.get('all'))}% → {_pct(l50.get('right_if_hit'))}% | "
            f"−10¢: {_pct(lim.get('fill'))}%, {_pct(lim.get('right_if_filled'))}%, {_evs(lim.get('ev_fill_maker'))}, "
            f"{_c(h.get('older'), True)}|{_c(h.get('newer'), True)} | buy now {_evs(g['ev_now'])}")
    return out


def group_lines(g: dict[str, Any]) -> list[str]:
    lines = [f"{g['horizon']} · {g['label']} · ≥{g['min_conf']:.0%} sure — {g['n']:,} calls over {g['days']} days: "
             f"right {_p(g['right'])}, bought at {_c(g['entry'])} on average, EV buying at the call {_evs(g['ev_now'])}"]
    lm, dm = g["low_median"], g["drop_median"]
    lines.append(f"  lowest price after the call (median): all {_c(lm['all'])}, calls that were right {_c(lm['right'])}, "
                 f"wrong {_c(lm['wrong'])}; drop from entry {_c(dm['all'])} (right calls {_c(dm['right'])}); "
                 f"lowest point at {(g['low_frac_median'] or 0) * 100:.0f}% of the window (median)")
    for d in g["dips"]:
        if d["at"] not in (0.05, 0.10, 0.20, 0.30):
            continue
        lines.append(f"  ≥{d['at'] * 100:.0f}¢ cheaper later: {_p(d['all'])} of calls (right calls {_p(d['of_right'])}, "
                     f"wrong {_p(d['of_wrong'])}) → right if it dipped {_p(d.get('right_if_hit'))} [n={d['hits']}]")
    for lv in g["levels"]:
        lines.append(f"  reached {lv['level'] * 100:.0f}¢ or less (of {lv['of']} bought above it): {_p(lv['all'])} "
                     f"(right calls {_p(lv['of_right'])}) → right if it got there {_p(lv.get('right_if_hit'))} [n={lv['hits']}]")
    for lim in g["limits"]:
        if lim["strict"]:
            continue
        strict: dict[str, Any] = next((x for x in g["limits"] if x["strict"] and x["under"] == lim["under"]), {})
        h = lim.get("ev_fill_halves") or {}
        lines.append(f"  resting buy {lim['under'] * 100:.0f}¢ under: filled {_p(lim['fill'])} (strict {_p(strict.get('fill'))}), "
                     f"right when filled {_p(lim.get('right_if_filled'))}, EV per fill {_evs(lim.get('ev_fill_maker'))} "
                     f"(taker fee {_evs(lim.get('ev_fill_taker_fee'))}; strict {_evs(strict.get('ev_fill_maker'))}), "
                     f"per call {_evs(lim.get('ev_per_call_maker'))}; older|newer half {_c(h.get('older'), True)}|{_c(h.get('newer'), True)}")
    return lines


def _day(s: int | None) -> str:
    return datetime.fromtimestamp(s, UTC).strftime("%Y-%m-%d") if s else "—"


# --------------------------------------------------------------------------- database (read-only)

async def _books(conn: Any, slugs: list[str], lo: int, hi: int) -> dict[str, dict[str, np.ndarray]]:
    """Per market and second: the last quote of the second, the lowest ask and the highest bid in it."""
    rows = (await conn.execute(text(
        "SELECT slug, floor(extract(epoch FROM ts))::bigint AS s, min(best_ask)::float8, max(best_bid)::float8, "
        "(array_agg(best_bid ORDER BY ts DESC))[1]::float8, (array_agg(best_ask ORDER BY ts DESC))[1]::float8 "
        f"FROM book_snapshots WHERE slug = ANY(:s) AND ts >= :lo AND ts < :hi AND {VALID} "
        "GROUP BY slug, s ORDER BY slug, s"), {"s": slugs, "lo": loader._dt(lo), "hi": loader._dt(hi)})).all()
    acc: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for r in rows:
        acc[r[0]].append(r[1:])
    out = {}
    for slug, rs in acc.items():
        a = np.asarray(rs, dtype=float)
        out[slug] = {"sec": a[:, 0], "lo_ask": a[:, 1], "hi_bid": a[:, 2], "bid": a[:, 3], "ask": a[:, 4]}
    return out


async def run(out_dir: Path, days: int, url: str | None = None) -> dict[str, Any]:
    started = time.time()
    engine = loader.read_only_engine(url)
    rows: list[dict[str, Any]] = []
    try:
        async with engine.connect() as conn:
            if (await conn.execute(text("SHOW default_transaction_read_only"))).scalar() != "on":
                raise RuntimeError("edge research refuses to run on a session that can write")
            clean = await loader.first_clean_second(conn)
            now = int(time.time())
            since = max(now - max(days, 1) * 86400, (clean or now) + 40 * 60)
            markets = await loader.list_markets(conn, since, now)
            trusted = await loader.trusted(conn, markets)
            markets = [m for m in markets if m["slug"] in trusted]
            reads = {r[0]: r[1] for r in (await conn.execute(text(
                "SELECT slug, reads FROM call_records WHERE window_end >= :lo AND slug = ANY(:s)"),
                {"lo": loader._dt(since), "s": [m["slug"] for m in markets]})).all()}
            by_hour: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for m in markets:
                by_hour[m["t_open"] // 3600].append(m)
            for hour in sorted(by_hour):
                ms = by_hour[hour]
                books = await _books(conn, [m["slug"] for m in ms], min(m["t_open"] for m in ms),
                                     max(m["t_close"] for m in ms) + 1)
                for m in ms:
                    r = reads.get(m["slug"])
                    rows += calls_for_market(m, r if isinstance(r, dict) else (json.loads(r) if r else None),
                                             books.get(m["slug"], {"sec": np.zeros(0)}))
    finally:
        await engine.dispose()
    return await asyncio.to_thread(_finish, rows, out_dir, started)


def _finish(rows: list[dict[str, Any]], out_dir: Path, started: float) -> dict[str, Any]:
    rep = summarise(pd.DataFrame(rows))
    rep["seconds"] = round(time.time() - started, 1)
    rep["made"] = int(time.time())
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "dips.json.tmp"
    tmp.write_text(json.dumps(rep))
    os.replace(tmp, out_dir / "dips.json")
    return rep


def main_run(out: str, days: int) -> dict[str, Any]:
    try:
        os.nice(10)
    except OSError:
        pass
    return asyncio.run(run(Path(out), days))
