"""Flip study (D62): would anti-flip settings make the calls better or worse?

Replays the bot's real calling logic (signals.engine.evaluate/apply and the call ledger) second by
second over recorded markets, the same way the backtester does, once per variant of the anti-flip
settings (flip bar, flip hold, first-call hold). Per window length and variant it reports what the
owner's "Today's calls" grades — the first called side, a flip counts as wrong — plus what a variant
could cost: windows left uncalled, how late the first call comes, what its side costs to buy, and the
expected value of buying it (taker fee and 1¢ slippage, held to settlement).

Backtest on recorded data only. Variants are compared on the same markets; differences between them
are what matters, and every rate has its 95% interval. Nothing here changes the live settings.
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import orjson
from sqlalchemy import text

from ticklock.config_schema import RuntimeSettings, Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.model.fairvalue import FairValue, FairValueInputs, fair_value
from ticklock.model.rawindex import raw_from_a
from ticklock.research.backtest import MarketData, Snapshot, _book_for
from ticklock.research.calls import first_call
from ticklock.research.dataset import HISTORY_S
from ticklock.research.stats import wilson
from ticklock.signals import engine as engine_mod
from ticklock.signals import ledger as ledger_mod
from ticklock.signals.engine import Conditions, MarketCall, apply, evaluate
from ticklock.signals.ledger import CallLedger, side_price
from ticklock.venue.fees import DEFAULT_TAKER_THETA
from ticklock.venue.models import Book, Level

log = logging.getLogger("ticklock.research")

SLIPPAGE = 0.01
DIP_C = (5, 10, 20)   # resting buys this many cents under the first call's price
LEVELS_C = (80, 75, 70, 65, 60, 55, 50)   # resting buys at a fixed price after the call (owner: "wait for 60–70c")
# seconds between replayed decisions per window length: every second on 5 min, coarser on longer
# windows so the study fits the server (holds of ≥ 10 s are still resolved)
STRIDE = {"5m": 1, "15m": 2, "1h": 4}

VARIANTS: list[tuple[str, dict[str, Any]]] = [
    ("current", {}),
    ("call 30 s + flip 85% 30 s", {"call_hold_s": 30, "flip_confidence": 0.85, "flip_hold_s": 30}),
    ("call 60 s + flip 85% 30 s", {"call_hold_s": 60, "flip_confidence": 0.85, "flip_hold_s": 30}),
    # stricter calls (owner, 2026-12-01: "looking for 80% or greater"): a higher bar to call at all
    ("call bar 80% + hold 30 s", {"called": 0.80, "called_exit": 0.75, "call_hold_s": 30, "flip_confidence": 0.85, "flip_hold_s": 30}),
    ("call bar 85% + hold 30 s", {"called": 0.85, "called_exit": 0.80, "call_hold_s": 30, "flip_confidence": 0.90, "flip_hold_s": 30}),
    ("call bar 90% + hold 30 s", {"called": 0.90, "called_exit": 0.85, "call_hold_s": 30, "flip_confidence": 0.95, "flip_hold_s": 30}),
    ("call bar 85% + hold 60 s", {"called": 0.85, "called_exit": 0.80, "call_hold_s": 60, "flip_confidence": 0.90, "flip_hold_s": 60}),
    ("call bar 90% + hold 60 s", {"called": 0.90, "called_exit": 0.85, "call_hold_s": 60, "flip_confidence": 0.95, "flip_hold_s": 60}),
    ("call bar 95% + hold 30 s", {"called": 0.95, "called_exit": 0.90, "call_hold_s": 30, "flip_confidence": 0.97, "flip_hold_s": 30}),
]


@dataclass
class Step:
    t: int
    fv: FairValue
    p_cal: float
    book: Book
    cond: Conditions


class SigmaWindow:
    """backtest.sigma_from_hist for recorded data, in O(1) per second: per-second σ of A over the
    30 minutes before t, from prefix sums of squared one-second differences."""

    def __init__(self, a_hist: dict[int, float], lo: int, hi: int) -> None:
        self.lo = lo
        n = hi - lo + 1
        self.sq = [0.0] * (n + 1)
        self.cnt = [0] * (n + 1)
        for i in range(n):
            s = lo + i
            ok = s in a_hist and (s - 1) in a_hist
            d = a_hist[s] - a_hist[s - 1] if ok else 0.0
            self.sq[i + 1] = self.sq[i] + d * d
            self.cnt[i + 1] = self.cnt[i] + (1 if ok else 0)

    def sigma(self, t: int) -> float | None:
        a = max(0, t - 1800 - self.lo)
        b = t - self.lo + 1
        c = self.cnt[b] - self.cnt[a]
        if c < 120:
            return None
        return math.sqrt(60.0 * (self.sq[b] - self.sq[a]) / c)


def prepare(md: MarketData, cal: Calibrator, th: Thresholds) -> list[Step]:
    """The inputs of every decision in one market (independent of the anti-flip settings)."""
    stride = STRIDE.get(md.horizon, 1)
    keys = sorted(md.a_hist)
    sw = SigmaWindow(md.a_hist, md.open_s - 1802, md.close_s)
    steps: list[Step] = []
    for snap in md.snapshots:
        if snap.t < md.open_s or snap.t >= md.close_s - 1 or (snap.t - md.open_s) % stride:
            continue
        sigma = sw.sigma(snap.t)
        if sigma is None:
            continue
        i0, i1 = bisect.bisect_left(keys, snap.t - 180), bisect.bisect_right(keys, snap.t)
        a_series = {s: md.a_hist[s] for s in keys[i0:i1]}
        a_series[snap.t] = snap.a_value
        fv = fair_value(FairValueInputs(now_s=snap.t + 0.5, open_s=md.open_s, close_s=md.close_s,
                                        decimals=md.decimals, price_to_beat=md.ptb, a_series=a_series,
                                        raw_now=raw_from_a(a_series, snap.t), raw_past={}, sigma=sigma,
                                        est_error=sigma * 3))
        book = _book_for(snap)
        cond = Conditions()
        if book.spread is not None and book.spread > th.max_spread:
            cond.risk_reasons.append("wide spread")
        if book.best_bid is None or book.best_ask is None:
            cond.risk_reasons.append("one-sided book")
        steps.append(Step(snap.t, fv, cal.apply(fv.p_up, md.horizon), book, cond))
    return steps


def replay(md: MarketData, steps: list[Step], th: Thresholds) -> dict[str, Any] | None:
    """One market under one setting: the graded first call, as Today's calls grades it."""
    call, led = MarketCall(md.slug), CallLedger()
    span = max(1, md.close_s - md.open_s)
    for st in steps:
        sig = evaluate(call, now_ms=st.t * 1000, fv=st.fv, p_cal_up=st.p_cal, book=st.book, theta=md.theta,
                       cond=st.cond, th=th)
        apply(call, sig, st.t * 1000)
        led.observe(sig, (st.t - md.open_s) / span, st.book, md.theta)
    final = call.locked_side or call.called_side
    row = led.row(outcome=md.outcome, result="", final_side=final, final_state=call.call_state.value,
                  final_conf=None, first_side=call.first_side)
    fc = first_call(row["reads"])
    if fc is None:
        return {"called": False}
    flipped = bool(row["flips"]) or bool((row["reads"].get("final") or {}).get("flipped_from")) or (
        final in ("UP", "DOWN") and final != fc["side"])
    right = fc["side"] == md.outcome
    price = fc.get("price")
    ev = None
    if price is not None:
        paid = min(float(price) + SLIPPAGE, 1.0)
        ev = (1.0 if right else 0.0) - paid - float(md.theta) * paid * (1 - paid)
    # the called side's lowest cost after the first call (decision points, every ≥ 5 s), and what a
    # resting buy DIP_C below the call price would have done: filled only if the side got that cheap
    t_call = md.open_s + float(fc["frac"]) * span
    later = [float(q) for st in steps if st.t > t_call and (q := side_price(st.book, fc["side"])) is not None]
    low = min(later) if later else None
    dips: dict[str, Any] = {}
    if price is not None and low is not None:
        for c in DIP_C:
            lim = float(price) - c / 100
            if lim > 0 and low <= lim:
                dips[str(c)] = (1.0 if right else 0.0) - lim - float(md.theta) * lim * (1 - lim)
    levels: dict[str, Any] = {}
    if price is not None and low is not None:
        for c in LEVELS_C:
            lim = c / 100
            if lim < float(price) and low <= lim:
                levels[str(c)] = (1.0 if right else 0.0) - lim - float(md.theta) * lim * (1 - lim)
    return {"called": True, "right": right, "win": right and not flipped, "flipped": flipped,
            "frac": float(fc["frac"]), "price": None if price is None else float(price), "ev": ev,
            "low": low, "dips": dips, "levels": levels}


def _market(args: tuple[MarketData, dict[str, Any], dict[str, Any]]) -> tuple[str, list[dict[str, Any] | None]]:
    md, base, cal_points = args
    cal = Calibrator.from_points(cal_points) if cal_points else Calibrator.identity()
    th0 = Thresholds(**base)
    steps = prepare(md, cal, th0)
    if not steps:
        return md.horizon, [None] * len(VARIANTS)
    return md.horizon, [replay(md, steps, Thresholds(**{**base, **over})) for _, over in VARIANTS]


def _mean_ci(xs: list[float]) -> tuple[float | None, float | None]:
    if not xs:
        return None, None
    m = sum(xs) / len(xs)
    if len(xs) < 2:
        return m, None
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    return m, 1.96 * sd / math.sqrt(len(xs))


def _lows(called: list[dict[str, Any]]) -> dict[str, Any]:
    """After the first call: the side's average lowest cost (all calls, and the calls that were
    right), and per resting-buy depth: how often it filled, how often a fill won, EV per fill."""
    have = [g for g in called if g.get("low") is not None and g.get("price") is not None]
    right = [g for g in have if g["right"]]
    out: dict[str, Any] = {
        "low": sum(g["low"] for g in have) / len(have) if have else None,
        "low_price": sum(g["price"] for g in have) / len(have) if have else None,
        "low_right": sum(g["low"] for g in right) / len(right) if right else None,
        "low_right_price": sum(g["price"] for g in right) / len(right) if right else None, "dip": {}}
    for c in DIP_C:
        fills = [g for g in have if str(c) in (g.get("dips") or {})]
        evs = [g["dips"][str(c)] for g in fills]
        m, ci = _mean_ci(evs)
        out["dip"][str(c)] = {"filled": len(fills) / len(have) if have else None, "fills": len(fills),
                              "win": sum(g["right"] for g in fills) / len(fills) if fills else None,
                              "ev": m, "ev_ci": ci}
    for c in LEVELS_C:
        above = [g for g in have if g["price"] > c / 100]          # called above this price
        fills = [g for g in above if str(c) in (g.get("levels") or {})]
        evs = [g["levels"][str(c)] for g in fills]
        m, ci = _mean_ci(evs)
        out.setdefault("level", {})[str(c)] = {
            "above": len(above), "filled": len(fills) / len(above) if above else None, "fills": len(fills),
            "right_filled": (sum(1 for g in fills if g["right"]) / sum(1 for g in above if g["right"]))
            if any(g["right"] for g in above) else None,
            "win": sum(g["right"] for g in fills) / len(fills) if fills else None, "ev": m, "ev_ci": ci}
    return out


def summarise(results: list[tuple[str, list[dict[str, Any] | None]]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for hz in sorted({h for h, _ in results}, key=lambda h: list(STRIDE).index(h) if h in STRIDE else 9):
        rows = [r for h, r in results if h == hz and r[0] is not None]
        table = []
        for k, (name, over) in enumerate(VARIANTS):
            got: list[dict[str, Any]] = [x for r in rows if (x := r[k]) is not None]
            called = [g for g in got if g["called"]]
            n, nc = len(got), len(called)
            wins = sum(g["win"] for g in called)
            rights = sum(g["right"] for g in called)
            flips = sum(g["flipped"] for g in called)
            evs = [g["ev"] for g in called if g["ev"] is not None]
            prices = [g["price"] for g in called if g["price"] is not None]
            ev_mean = sum(evs) / len(evs) if evs else None
            ev_sd = math.sqrt(sum((e - ev_mean) ** 2 for e in evs) / (len(evs) - 1)) if len(evs) > 1 and ev_mean is not None else None
            lo, hi = wilson(wins, nc) if nc else (None, None)
            table.append({"variant": name, "settings": over, "markets": n, "called": nc,
                          "called_pct": nc / n if n else None, "tally_win": wins / nc if nc else None,
                          "tally_lo": lo, "tally_hi": hi, "first_right": rights / nc if nc else None,
                          "flipped": flips / nc if nc else None,
                          "frac": sum(g["frac"] for g in called) / nc if nc else None,
                          "price": sum(prices) / len(prices) if prices else None,
                          "ev": ev_mean, "ev_ci": (1.96 * ev_sd / math.sqrt(len(evs))) if ev_sd else None,
                          **_lows(called)})
        out[hz] = table
    return out


def table_lines(rep: dict[str, Any]) -> list[str]:
    pc = lambda x: "—" if x is None else f"{100 * x:.1f}"   # noqa: E731
    lines = [f"Flip study — backtest on recorded data, {rep.get('days')} days, {rep.get('markets')} markets "
             f"(base settings v{rep.get('settings_version')}). Tally win = first called side right and no flip "
             "(as Today's calls). EV = buying the first call's side at its price, 1¢ slippage, taker fee, held to "
             "settlement, ¢ per contract."]
    for hz, table in rep.get("windows", {}).items():
        lines.append(f"\n{hz}: variant | markets | called % | tally win % (95% CI) | first side right % | flipped % "
                     "| first call at % of window | price ¢ | EV ¢ (95% CI)")
        for r in table:
            ev = "—" if r["ev"] is None else f"{100 * r['ev']:+.1f} (±{100 * (r['ev_ci'] or 0):.1f})"
            lines.append(f"{r['variant']} | {r['markets']} | {pc(r['called_pct'])} | {pc(r['tally_win'])} "
                         f"({pc(r['tally_lo'])}–{pc(r['tally_hi'])}) | {pc(r['first_right'])} | {pc(r['flipped'])} | "
                         f"{pc(r['frac'])} | {pc(r['price'])} | {ev}")
        lines.append(f"\n{hz} after the first call: variant | called side's price at the call ¢ | its lowest later ¢ "
                     "| right calls: price → lowest ¢ | " + " | ".join(
                         f"buy {c}¢ under: filled % / win % / EV ¢ per fill (95% CI) [fills]" for c in DIP_C))
        for r in table:
            d = r.get("dip") or {}
            cells = []
            for c in DIP_C:
                x = d.get(str(c)) or {}
                ev = "—" if x.get("ev") is None else f"{100 * x['ev']:+.1f} (±{100 * (x.get('ev_ci') or 0):.1f})"
                cells.append(f"{pc(x.get('filled'))} / {pc(x.get('win'))} / {ev} [{x.get('fills', 0)}]")
            lines.append(f"{r['variant']} | {pc(r.get('low_price'))} | {pc(r.get('low'))} | "
                         f"{pc(r.get('low_right_price'))} → {pc(r.get('low_right'))} | " + " | ".join(cells))
        lines.append(f"\n{hz} resting buy at a fixed price after the first call (calls made above it): variant | "
                     + " | ".join(f"{c}¢: calls / reached % / right calls that reached % / win % of fills / "
                                  "EV ¢ per fill (95% CI)" for c in LEVELS_C))
        for r in table:
            cells = []
            for c in LEVELS_C:
                x = (r.get("level") or {}).get(str(c)) or {}
                ev = "—" if x.get("ev") is None else f"{100 * x['ev']:+.1f} (±{100 * (x.get('ev_ci') or 0):.1f})"
                cells.append(f"{x.get('above', 0)} / {pc(x.get('filled'))} / {pc(x.get('right_filled'))} / "
                             f"{pc(x.get('win'))} / {ev}")
            lines.append(f"{r['variant']} | " + " | ".join(cells))
    return lines


CHUNK_H = 6          # markets are loaded and replayed six hours at a time
BUDGET_S = 80 * 60   # stop starting new chunks after this (the server job's limit is 100 min); report what's done
DECISION_GAP_S = 5   # one decision every ≥ 5 s with an index print that second (as research.dataset)


def _levels(raw: str | None, reverse: bool) -> list[Level]:
    out = [Level(Decimal(str(p)), Decimal(str(q))) for p, q in (orjson.loads(raw) if raw else [])]
    out.sort(key=lambda lv: lv.price, reverse=reverse)
    return out


async def load_chunk(conn: Any, lo: int, hi: int) -> list[MarketData]:
    """Recorded, trusted markets ending in [lo, hi), loaded lean (DECISIONS D62): raw SQL, one index
    query per coin for the whole chunk, and only the book rows a decision uses are parsed. The
    ORM loader (research.dataset) parsed every recorded book second of a week and timed out."""
    from ticklock.research.edge.loader import trusted
    rows = (await conn.execute(text(
        "SELECT slug, asset, horizon, extract(epoch FROM window_start)::bigint AS t_open, "
        "extract(epoch FROM window_end)::bigint AS t_close, price_decimals, price_to_beat::text AS ptb, outcome, "
        "fee_coefficient::text AS theta FROM markets WHERE outcome IN ('UP','DOWN') AND price_to_beat IS NOT NULL "
        "AND rule_status = 'RECOGNIZED' AND horizon = ANY(:h) AND window_end >= :lo AND window_end < :hi "
        "ORDER BY window_end, slug"), {"h": list(STRIDE), "lo": _dt(lo), "hi": _dt(hi)})).mappings().all()
    mk = [dict(r) for r in rows]
    if not mk:
        return []
    ok = await trusted(conn, mk)
    mk = [x for x in mk if x["slug"] in ok]
    if not mk:
        return []
    t0 = min(x["t_open"] for x in mk) - HISTORY_S - 5
    t1 = max(x["t_close"] for x in mk) + 1
    a_by: dict[str, dict[int, float]] = {}
    for asset in sorted({x["asset"] for x in mk}):
        a_by[asset] = {int(ts): float(v) for ts, v in (await conn.execute(text(
            "SELECT extract(epoch FROM ts)::bigint, value::float8 FROM index_ticks WHERE asset = :a "
            "AND ts >= :lo AND ts <= :hi"), {"a": asset, "lo": _dt(t0), "hi": _dt(t1)})).all()}
    out: list[MarketData] = []
    for x in mk:
        a_all = a_by.get(x["asset"], {})
        md = MarketData(x["slug"], x["asset"], x["horizon"], x["t_open"], x["t_close"], x["price_decimals"],
                        Decimal(x["ptb"]), x["outcome"], Decimal(x["theta"]) if x["theta"] else DEFAULT_TAKER_THETA,
                        "recorded")
        md.a_hist = {s: a_all[s] for s in range(x["t_open"] - HISTORY_S, x["t_close"] + 1) if s in a_all}
        books = (await conn.execute(text(
            "SELECT extract(epoch FROM ts)::float8, bids::text, asks::text, state, exchange_ms FROM book_snapshots "
            "WHERE slug = :s AND ts >= :lo AND ts <= :hi ORDER BY ts"),
            {"s": x["slug"], "lo": _dt(x["t_open"]), "hi": _dt(x["t_close"])})).all()
        last_t = -10
        for ts_f, bids, asks, state, ex_ms in books:
            t = int(ts_f)
            if t - last_t < DECISION_GAP_S or t not in md.a_hist:
                continue
            bk = Book(x["slug"], _levels(bids, True), _levels(asks, False), state or "", ex_ms, int(ts_f * 1000))
            md.snapshots.append(Snapshot(t, md.a_hist[t], bk.best_ask, bk.best_bid, bk))
            last_t = t
        if md.snapshots:
            out.append(md)
    return out


def _dt(s: int | float) -> datetime:
    return datetime.fromtimestamp(s, UTC)


async def _base(conn: Any) -> tuple[dict[str, Any], dict[str, Any], int]:
    row = (await conn.execute(text("SELECT version, data::text FROM settings_versions ORDER BY version DESC LIMIT 1"))).first()
    cal_row = (await conn.execute(text("SELECT value::text FROM control_state WHERE key = 'calibration'"))).first()
    cal = (json.loads(cal_row[0]) if cal_row else {}).get("points") or {}
    rt = RuntimeSettings.model_validate(json.loads(row[1])) if row is not None else RuntimeSettings()
    return rt.thresholds.model_dump(), cal, int(row[0]) if row is not None else 0


def _cache_key(base: dict[str, Any], cal: dict[str, Any]) -> str:
    """Saved chunk results are reused only for the same variants, settings, calibration and code."""
    code = Path(__file__).read_bytes() + Path(engine_mod.__file__).read_bytes() + Path(ledger_mod.__file__).read_bytes()
    blob = json.dumps([VARIANTS, base, cal, STRIDE, DECISION_GAP_S], sort_keys=True, default=str).encode() + code
    return hashlib.sha256(blob).hexdigest()[:16]


def main_run(out: str, days: int, budget_s: int = BUDGET_S) -> dict[str, Any]:
    rep = asyncio.run(_run(days, Path(out), budget_s))
    if rep.get("status") in ("ok", "partial"):
        Path(out).mkdir(parents=True, exist_ok=True)
        tmp = Path(out) / "flips.json.tmp"
        tmp.write_text(json.dumps(rep))
        os.replace(tmp, Path(out) / "flips.json")
    return rep


def _say(msg: str) -> None:
    print(msg, flush=True)


async def _run(days: int, out: Path, budget_s: int) -> dict[str, Any]:
    """Six hours at a time, newest first: load the recorded markets, replay every variant, keep only
    the graded rows. Each chunk's rows are saved, so a run cut short by the time budget is picked up
    by the next one; the report always says how many days it covers."""
    from ticklock.research.edge.loader import read_only_engine
    started = time.time()
    eng = read_only_engine()
    results: list[tuple[str, list[dict[str, Any] | None]]] = []
    markets = done_chunks = 0
    end = int(datetime.now(UTC).replace(minute=0, second=0, microsecond=0).timestamp())
    step = CHUNK_H * 3600
    end -= end % step
    chunks = [(end - (k + 1) * step, end - k * step) for k in range(days * 24 // CHUNK_H)]
    try:
        async with eng.connect() as conn:
            base, cal, version = await _base(conn)
            cache = out / "flips-cache" / _cache_key(base, cal)
            for lo, hi in chunks:
                f = cache / f"{lo}.json"
                if f.exists():
                    got = [(h, r) for h, r in json.loads(f.read_text())]
                    src = "saved"
                else:
                    if time.time() - started > budget_s:
                        _say(f"flip study: time budget reached after {done_chunks} of {len(chunks)} chunks")
                        break
                    got = [_market((md, base, cal)) for md in await load_chunk(conn, lo, hi)]
                    cache.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_suffix(".tmp")
                    tmp.write_text(json.dumps(got))
                    os.replace(tmp, f)
                    src = "replayed"
                results.extend(got)
                markets += len(got)
                done_chunks += 1
                _say(f"flip study: {_dt(lo):%m-%d %H:%M}–{_dt(hi):%H:%M} UTC {src}: {len(got)} markets "
                     f"({markets} so far, {time.time() - started:.0f} s)")
    finally:
        await eng.dispose()
    if not markets:
        return {"status": "empty", "windows": {}}
    covered = done_chunks * CHUNK_H / 24
    return {"status": "ok" if done_chunks == len(chunks) else "partial", "days": round(covered, 2),
            "days_asked": days, "markets": markets, "settings_version": version,
            "variants": [{"name": n, "settings": o} for n, o in VARIANTS], "windows": summarise(results),
            "seconds": round(time.time() - started)}
