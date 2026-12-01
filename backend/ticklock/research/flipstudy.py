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
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import desc, select

from ticklock.config_schema import RuntimeSettings, Thresholds
from ticklock.db import models as m
from ticklock.model.calibration import Calibrator
from ticklock.model.fairvalue import FairValue, FairValueInputs, fair_value
from ticklock.model.rawindex import raw_from_a
from ticklock.research.backtest import MarketData, _book_for
from ticklock.research.calls import first_call
from ticklock.research.stats import wilson
from ticklock.signals.engine import Conditions, MarketCall, apply, evaluate
from ticklock.signals.ledger import CallLedger
from ticklock.venue.models import Book

log = logging.getLogger("ticklock.research")

SLIPPAGE = 0.01
# seconds between replayed decisions per window length: every second on 5 min, coarser on longer
# windows so the study fits the server (holds of ≥ 10 s are still resolved)
STRIDE = {"5m": 1, "15m": 2, "1h": 4}

VARIANTS: list[tuple[str, dict[str, Any]]] = [
    ("current", {}),
    ("flip hold 10 s", {"flip_hold_s": 10}),
    ("flip hold 30 s", {"flip_hold_s": 30}),
    ("flip hold 60 s", {"flip_hold_s": 60}),
    ("flip hold 120 s", {"flip_hold_s": 120}),
    ("flip bar 85%", {"flip_confidence": 0.85}),
    ("flip bar 90%", {"flip_confidence": 0.90}),
    ("flip 85% + 30 s", {"flip_confidence": 0.85, "flip_hold_s": 30}),
    ("flip 90% + 60 s", {"flip_confidence": 0.90, "flip_hold_s": 60}),
    ("call hold 10 s", {"call_hold_s": 10}),
    ("call hold 30 s", {"call_hold_s": 30}),
    ("call 30 s + flip 85% 30 s", {"call_hold_s": 30, "flip_confidence": 0.85, "flip_hold_s": 30}),
    ("never flip", {"flip_confidence": 0.99, "flip_hold_s": 600}),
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
    return {"called": True, "right": right, "win": right and not flipped, "flipped": flipped,
            "frac": float(fc["frac"]), "price": None if price is None else float(price), "ev": ev}


def _market(args: tuple[MarketData, dict[str, Any], dict[str, Any]]) -> tuple[str, list[dict[str, Any] | None]]:
    md, base, cal_points = args
    cal = Calibrator.from_points(cal_points) if cal_points else Calibrator.identity()
    th0 = Thresholds(**base)
    steps = prepare(md, cal, th0)
    if not steps:
        return md.horizon, [None] * len(VARIANTS)
    return md.horizon, [replay(md, steps, Thresholds(**{**base, **over})) for _, over in VARIANTS]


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
                          "ev": ev_mean, "ev_ci": (1.96 * ev_sd / math.sqrt(len(evs))) if ev_sd else None})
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
    return lines


CHUNK_H = 6          # markets are loaded six hours at a time (recorded books are large; the job has 1.4 GB)


async def _base() -> tuple[dict[str, Any], dict[str, Any], int]:
    from ticklock.db.session import session_scope
    from ticklock.store import get_control
    async with session_scope() as s:
        row = (await s.execute(select(m.SettingsVersion).order_by(desc(m.SettingsVersion.version)).limit(1))
               ).scalar_one_or_none()
        cal = (await get_control(s, "calibration", {})).get("points") or {}
    rt = RuntimeSettings.model_validate(row.data) if row is not None else RuntimeSettings()
    return rt.thresholds.model_dump(), cal, row.version if row is not None else 0


def main_run(out: str, days: int) -> dict[str, Any]:
    rep = asyncio.run(_run(days))
    if rep.get("status") == "ok":
        Path(out).mkdir(parents=True, exist_ok=True)
        tmp = Path(out) / "flips.json.tmp"
        tmp.write_text(json.dumps(rep))
        os.replace(tmp, Path(out) / "flips.json")
    return rep


async def _run(days: int) -> dict[str, Any]:
    """Six hours at a time: load the recorded markets, replay every variant, keep only the graded rows.
    One event loop for the whole job (the database engine is bound to it); the replay itself is
    plain computation, so it simply runs between the loads."""
    from ticklock.research.dataset import load_markets
    started = time.time()
    base, cal, version = await _base()
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    t = end - timedelta(days=days)
    results: list[tuple[str, list[dict[str, Any] | None]]] = []
    markets = 0
    while t < end:
        hi = min(end, t + timedelta(hours=CHUNK_H))
        mds = [md for md in await load_markets(since=t, until=hi) if md.fidelity == "recorded"]
        for md in mds:
            results.append(_market((md, base, cal)))
        markets += len(mds)
        log.info("flip study: %s → %s, %d recorded markets (%d so far, %.0f s)", t, hi, len(mds), markets,
                 time.time() - started)
        del mds
        t = hi
    if not markets:
        return {"status": "empty", "windows": {}}
    rep = {"status": "ok", "days": days, "markets": markets, "settings_version": version,
           "variants": [{"name": n, "settings": o} for n, o in VARIANTS], "windows": summarise(results),
           "seconds": round(time.time() - started)}
    return rep
