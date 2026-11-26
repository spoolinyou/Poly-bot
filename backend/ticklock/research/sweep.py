"""Threshold/parameter sweep (backtest only — never trades, never changes live config).

Grid-searches signal thresholds and strategy parameters on walk-forward development
data, picks per strategy the config with the best *lower* 95% confidence bound on
return per $ risked (fees and slippage included, minimum sample size enforced), and
then scores that one config once on the untouched holdout. Earlier entries win ties,
so with equal evidence the sweep prefers configs that call sooner.

    python -m ticklock.research.sweep --days 5 --out ../docs/research/sweep.json

`--days` pulls settled markets straight from the venue's public read-only endpoints
(no keys, no orders) into memory; it doesn't need the database.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import logging
import math
import random
import statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from ticklock.config_schema import Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.research import backtest
from ticklock.research.backtest import EntryPolicy, MarketData, MissedCall, SimTrade, Snapshot
from ticklock.research.stats import wilson
from ticklock.strategies import CANDIDATES, StrategySpec
from ticklock.venue.fees import DEFAULT_TAKER_THETA

log = logging.getLogger("ticklock.sweep")

MIN_TRADES = 30          # a config with fewer dev trades can't win
TRADED = ("called_edge", "late_window", "locked_only")   # feed_lag needs spot data; cross_window is a placeholder

GRID: dict[str, list[Any]] = {
    "called": [0.70, 0.75, 0.80, 0.85],
    "min_edge": [Decimal("0.02"), Decimal("0.03"), Decimal("0.05")],
    "max_spread": [Decimal("0.04"), Decimal("0.06")],
}
LATE_FRAC = [0.2, 0.33, 0.5]


@dataclass(frozen=True)
class Config:
    called: float
    min_edge: Decimal
    max_spread: Decimal
    late_frac: float

    def thresholds(self, base: Thresholds) -> Thresholds:
        return base.model_copy(update={"called": self.called, "called_exit": min(base.called_exit, self.called - 0.05),
                                       "min_edge": self.min_edge, "max_spread": self.max_spread})

    def label(self) -> str:
        return f"called={self.called} min_edge={self.min_edge} max_spread={self.max_spread} late_frac={self.late_frac}"


def grid() -> list[Config]:
    return [Config(c, e, s, f) for c, e, s, f in itertools.product(GRID["called"], GRID["min_edge"],
                                                                   GRID["max_spread"], LATE_FRAC)]


def specs_for(cfg: Config) -> list[StrategySpec]:
    out = []
    for s in CANDIDATES:
        if s.id not in TRADED:
            continue
        out.append(replace(s, params={**s.params, "max_frac_left": cfg.late_frac}) if s.id == "late_window" else s)
    return out


def pooled_ci(pnls: list[float], costs: list[float], reps: int = 1000, seed: int = 7) -> tuple[float, float, float]:
    """Return per $ staked (Σpnl / Σcost) with a bootstrap 95% CI over trades."""
    n = len(pnls)
    if n == 0 or sum(costs) <= 0:
        return 0.0, -math.inf, math.inf
    point = sum(pnls) / sum(costs)
    if n < 2:
        return point, -math.inf, math.inf
    rng = random.Random(seed)
    boots = []
    for _ in range(reps):
        idx = [rng.randrange(n) for _ in range(n)]
        c = sum(costs[i] for i in idx)
        boots.append(sum(pnls[i] for i in idx) / c if c > 0 else 0.0)
    boots.sort()
    return point, boots[int(0.025 * reps)], boots[int(0.975 * reps) - 1]


def summarize(trades: list[SimTrade], stake: Decimal = backtest.STAKE) -> dict[str, Any]:
    pnls = [float(t.pnl) for t in trades]
    costs = [float(t.price * t.contracts + t.fee) for t in trades]
    wins = sum(1 for t in trades if t.win)
    m, lo, hi = pooled_ci(pnls, costs)
    lead = [t.lead_s for t in trades if hasattr(t, "lead_s")]
    return {
        "n": len(trades), "wins": wins, "win_rate": wins / len(trades) if trades else None,
        "win_ci95": list(wilson(wins, len(trades))),
        "return_per_dollar": m, "return_ci95": [lo, hi],
        "pnl_usd": sum(pnls), "staked_usd": sum(costs), "fees_usd": float(sum(t.fee for t in trades)),
        "slippage_usd": float(sum(t.slippage for t in trades)),
        "avg_entry_price": statistics.fmean(float(t.price) for t in trades) if trades else None,
        "cheap_entries_lt_10c": sum(1 for t in trades if t.price < Decimal("0.10")),
        "median_seconds_before_close": statistics.median(lead) if lead else None,
        "stake_usd": float(stake), "fees_and_slippage_included": True,
    }


# ── worker (top-level so it pickles) ────────────────────────────────────────
_W: dict[str, Any] = {}


def _init(markets: list[MarketData], knots: dict[str, Any], base: Thresholds) -> None:
    _W["markets"], _W["cal"], _W["base"] = markets, Calibrator.from_points(knots) if knots else Calibrator.identity(), base


def _run_cfg(cfg: Config) -> tuple[Config, dict[str, list[SimTrade]]]:
    th = cfg.thresholds(_W["base"])
    per: dict[str, list[SimTrade]] = defaultdict(list)
    for md in _W["markets"]:
        for t in backtest.simulate_market(md, th, _W["cal"], specs_for(cfg)):
            t.lead_s = md.close_s - t.t  # type: ignore[attr-defined]
            per[t.strategy].append(t)
    return cfg, dict(per)


def sweep(markets: list[MarketData], base: Thresholds | None = None, workers: int = 4,
          configs: list[Config] | None = None) -> dict[str, Any]:
    base = base or Thresholds()
    configs = configs or grid()
    folds, hold = backtest.purged_walk_forward(markets)
    dev = [m for f in folds for m in f]
    preds: list[tuple[float, int, str]] = []
    for md in dev:
        backtest.simulate_market(md, base, Calibrator.identity(), [], None, preds)
    try:
        knots = backtest.fit_isotonic(preds)
    except ImportError:          # sklearn lives in the research image only
        knots = {}

    def run_all(ms: list[MarketData], cfgs: list[Config]) -> list[tuple[Config, dict[str, list[SimTrade]]]]:
        if workers <= 1:
            _init(ms, knots, base)
            return [_run_cfg(c) for c in cfgs]
        with ProcessPoolExecutor(workers, initializer=_init, initargs=(ms, knots, base)) as ex:
            return list(ex.map(_run_cfg, cfgs, chunksize=max(1, len(cfgs) // (workers * 4))))

    dev_results = run_all(dev, configs)
    table: dict[str, list[dict[str, Any]]] = defaultdict(list)
    best: dict[str, tuple[Config, dict[str, Any]]] = {}
    for cfg, per in dev_results:
        for sid in TRADED:
            if sid != "late_window" and cfg.late_frac != LATE_FRAC[0]:
                continue            # late_frac only matters to late_window; don't count duplicates
            s = summarize(per.get(sid, []))
            table[sid].append({"config": cfg.label(), **s})
            if s["n"] < MIN_TRADES:
                continue
            key = (s["return_ci95"][0], s["median_seconds_before_close"] or 0)
            cur = best.get(sid)
            if cur is None or key > (cur[1]["return_ci95"][0], cur[1]["median_seconds_before_close"] or 0):
                best[sid] = (cfg, s)
    n_trials = sum(len(v) for v in table.values())
    out: dict[str, Any] = {
        "kind": "backtest", "fidelity": sorted({m.fidelity for m in markets}),
        "generated": datetime.now(UTC).isoformat(timespec="seconds"),
        "n_markets": len(markets), "n_dev": len(dev), "n_holdout": len(hold),
        "span": [datetime.fromtimestamp(min(m.open_s for m in markets), UTC).isoformat() if markets else None,
                 datetime.fromtimestamp(max(m.close_s for m in markets), UTC).isoformat() if markets else None],
        "configs_tried": n_trials, "min_trades": MIN_TRADES, "calibrated": bool(knots),
        "baseline": {}, "best": {}, "dev_table": table,
    }
    default_cfg = Config(base.called, base.min_edge, base.max_spread, 0.33)
    to_hold = {default_cfg} | {c for c, _ in best.values()}
    hold_res = dict(run_all(hold, sorted(to_hold, key=lambda c: c.label()))) if hold else {}
    for sid in TRADED:
        out["baseline"][sid] = {"config": default_cfg.label(),
                                "holdout": summarize(hold_res.get(default_cfg, {}).get(sid, []))}
        if sid in best:
            cfg, s = best[sid]
            h = summarize(hold_res.get(cfg, {}).get(sid, []))
            out["best"][sid] = {"config": cfg.label(), "dev": s, "holdout": h,
                                "holdout_confirms": h["n"] >= MIN_TRADES and h["return_ci95"][0] > 0}
        else:
            out["best"][sid] = {"config": None, "reason": f"no config reached {MIN_TRADES} dev trades"}
    return out


# ── entry study: buy now vs. wait for a better price ───────────────────────
def entry_policies() -> list[EntryPolicy]:
    out = [EntryPolicy()]
    for d in (Decimal("0.01"), Decimal("0.02"), Decimal("0.03"), Decimal("0.05"), Decimal("0.08")):
        for w in (60, 180, 600):
            out.append(EntryPolicy("patient", d, Decimal("0.99"), w))
    for cap in (Decimal("0.75"), Decimal("0.80"), Decimal("0.85"), Decimal("0.90")):
        out.append(EntryPolicy("patient", Decimal("0"), cap, 600))
    return out


def _run_policy(pol: EntryPolicy) -> tuple[EntryPolicy, dict[str, list[SimTrade]], list[MissedCall]]:
    th = _W["base"]
    per: dict[str, list[SimTrade]] = defaultdict(list)
    missed: list[MissedCall] = []
    specs = [s for s in CANDIDATES if s.id in TRADED]
    for md in _W["markets"]:
        for t in backtest.simulate_market(md, th, _W["cal"], specs, entry=pol, missed=missed):
            t.lead_s = md.close_s - t.t  # type: ignore[attr-defined]
            per[t.strategy].append(t)
    return pol, dict(per), missed


def _entry_summary(trades: list[SimTrade], missed: list[MissedCall]) -> dict[str, Any]:
    s = summarize(trades)
    calls = len(trades) + len(missed)
    mw = sum(1 for m in missed if m.win)
    reasons: dict[str, int] = defaultdict(int)
    for m in missed:
        reasons[m.reason] += 1
    return {**s, "calls": calls, "fill_rate": len(trades) / calls if calls else None,
            "missed": len(missed), "missed_would_have_won": mw,
            "missed_win_rate": mw / len(missed) if missed else None, "missed_reasons": dict(reasons)}


def entry_study(markets: list[MarketData], base: Thresholds | None = None, workers: int = 4,
                policies: list[EntryPolicy] | None = None) -> dict[str, Any]:
    """Per strategy: pick the entry policy with the best lower 95% bound on development data,
    then score it and 'take' once each on the untouched holdout."""
    base = base or Thresholds()
    policies = policies or entry_policies()
    folds, hold = backtest.purged_walk_forward(markets)
    dev = [m for f in folds for m in f]
    preds: list[tuple[float, int, str]] = []
    for md in dev:
        backtest.simulate_market(md, base, Calibrator.identity(), [], None, preds)
    try:
        knots = backtest.fit_isotonic(preds)
    except ImportError:
        knots = {}

    def run_all(ms: list[MarketData], pols: list[EntryPolicy]) -> list[tuple[EntryPolicy, dict[str, list[SimTrade]], list[MissedCall]]]:
        if workers <= 1:
            _init(ms, knots, base)
            return [_run_policy(p) for p in pols]
        with ProcessPoolExecutor(workers, initializer=_init, initargs=(ms, knots, base)) as ex:
            return list(ex.map(_run_policy, pols))

    table: dict[str, list[dict[str, Any]]] = defaultdict(list)
    best: dict[str, EntryPolicy] = {}
    best_key: dict[str, tuple[float, float]] = {}
    for pol, per, missed in run_all(dev, policies):
        for sid in TRADED:
            row = _entry_summary(per.get(sid, []), [m for m in missed if m.strategy == sid])
            table[sid].append({"policy": pol.label(), **row})
            if row["n"] < MIN_TRADES:
                continue
            key = (row["return_ci95"][0], row["return_per_dollar"])
            if sid not in best_key or key > best_key[sid]:
                best[sid], best_key[sid] = pol, key
    to_hold = sorted({EntryPolicy()} | set(best.values()), key=lambda p: p.label())
    held = {pol: (per, missed) for pol, per, missed in run_all(hold, to_hold)} if hold else {}
    out: dict[str, Any] = {
        "kind": "backtest", "study": "entry", "fidelity": sorted({m.fidelity for m in markets}),
        "generated": datetime.now(UTC).isoformat(timespec="seconds"), "n_markets": len(markets),
        "n_dev": len(dev), "n_holdout": len(hold), "policies_tried": len(policies), "min_trades": MIN_TRADES,
        "thresholds": {"called": base.called, "min_edge": str(base.min_edge), "max_spread": str(base.max_spread)},
        "span": [datetime.fromtimestamp(min(m.open_s for m in markets), UTC).isoformat() if markets else None,
                 datetime.fromtimestamp(max(m.close_s for m in markets), UTC).isoformat() if markets else None],
        "strategies": {}, "dev_table": table,
    }
    for sid in TRADED:
        def h(pol: EntryPolicy, sid: str = sid) -> dict[str, Any]:
            per, missed = held.get(pol, ({}, []))
            return _entry_summary(per.get(sid, []), [m for m in missed if m.strategy == sid])
        entry: dict[str, Any] = {"take_holdout": h(EntryPolicy())}
        if sid in best:
            bh = h(best[sid])
            entry.update({"best_policy": best[sid].label(), "best_holdout": bh,
                          "beats_take_on_holdout": bh["n"] >= MIN_TRADES and
                          bh["return_ci95"][0] > entry["take_holdout"]["return_per_dollar"]})
        out["strategies"][sid] = entry
    return out


# ── loading straight from the public API ────────────────────────────────────
async def load_from_api(days: int, horizons: tuple[str, ...] = ("5m", "15m", "1h"),
                        assets: tuple[str, ...] = ("btc", "eth", "sol", "xrp"),
                        max_markets: int = 4000) -> list[MarketData]:
    from ticklock.venue.client import VenueClient, VenueError
    from ticklock.venue.models import parse_market
    from ticklock.venue.rules import parse_rules

    client = VenueClient()
    try:
        since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        mks, offset = [], 0
        while True:
            page = await client.list_markets_page(offset=offset, closed=True, end_date_min=since)
            for p in page:
                mk = parse_market(p)
                if (mk and mk.horizon in horizons and mk.asset in assets and mk.outcome()
                        and mk.price_to_beat is not None and parse_rules(mk).tradeable):
                    mks.append(mk)
            if len(page) < 100:
                break
            offset += 100
            await asyncio.sleep(0.3)
        mks = sorted(mks, key=lambda m: m.window_end_ms)[-max_markets:]
        log.info("%d settled markets", len(mks))
        if not mks:
            return []
        lo = min(m.window_start_ms for m in mks) // 1000 - 7200
        hi = max(m.window_end_ms for m in mks) // 1000
        minutes: dict[str, dict[int, float]] = defaultdict(dict)
        for asset in {m.asset for m in mks}:
            cur = lo
            while cur < hi:
                end = min(hi, cur + 3599 * 60)
                data = await client.index_history([asset], cur, end, "ASSET_PRICE_BUCKET_1M")
                for series in data.get("series") or []:
                    for c in series.get("candles") or []:
                        if int(c.get("tickCount") or 0):
                            minutes[asset][int(c["timestamp"]) + 59] = float(c["close"])
                cur = end + 60
                await asyncio.sleep(0.3)
        out: list[MarketData] = []
        for i, mk in enumerate(mks):
            s0, s1 = mk.window_start_ms // 1000, mk.window_end_ms // 1000
            try:
                data = await client.price_history(mk.slug, **{"timestamp.startTimestamp": s0 - 120,
                                                              "timestamp.endTimestamp": s1, "fidelity": 1})
            except VenueError as exc:
                log.debug("price history %s: %s", mk.slug, exc)
                continue
            outcome = mk.outcome()
            assert outcome is not None and mk.price_to_beat is not None
            md = MarketData(mk.slug, mk.asset, mk.horizon, s0, s1, mk.price_decimals, mk.price_to_beat,
                            outcome, mk.fee_coefficient or DEFAULT_TAKER_THETA, "backfill")
            md.a_hist = {t: v for t, v in minutes.get(mk.asset, {}).items() if s0 - 7200 <= t <= s1}
            for p in data.get("history") or []:
                lp, sp = p.get("longPrice"), p.get("shortPrice")
                t_idx = (int(p["timestamp"]) // 60) * 60 - 1
                if lp is None or sp is None or t_idx not in md.a_hist:
                    continue
                md.snapshots.append(Snapshot(t_idx, md.a_hist[t_idx], Decimal(str(lp)), 1 - Decimal(str(sp))))
            if md.snapshots:
                out.append(md)
            if i % 200 == 0:
                log.info("prices %d/%d", i, len(mks))
            await asyncio.sleep(0.25)          # ≤ 4 req/s, far under the 25/s limit
        return out
    finally:
        await client.close()


def save_cache(path: str, markets: list[MarketData]) -> None:
    import pickle
    with open(path, "wb") as f:
        pickle.dump(markets, f)


def load_cache(path: str) -> list[MarketData] | None:
    """Our own cache file only (written by save_cache): pickle must never read untrusted files."""
    import os
    import pickle
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return list(pickle.load(f))  # noqa: S301 - local cache we wrote


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--horizons", default="5m,15m,1h")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-markets", type=int, default=4000)
    ap.add_argument("--out", default="sweep.json")
    ap.add_argument("--cache", default="", help="pickle file: load markets from it if present, else save them to it")
    ap.add_argument("--fetch-only", action="store_true")
    ap.add_argument("--entry-study", action="store_true", help="compare buying now with resting limit entries")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    markets = load_cache(a.cache) if a.cache else None
    if markets is None:
        markets = asyncio.run(load_from_api(a.days, tuple(a.horizons.split(",")), max_markets=a.max_markets))
        if a.cache:
            save_cache(a.cache, markets)
    if a.fetch_only:
        print(f"cached {len(markets)} markets")
        return
    if a.entry_study:
        res = entry_study(markets, workers=a.workers)
        with open(a.out, "w") as f:
            json.dump(res, f, indent=1, default=str)
        for sid, v in res["strategies"].items():
            print(sid, json.dumps({k: v[k] for k in v if k != "dev_table"}, default=str)[:900])
        return
    res = sweep(markets, workers=a.workers)
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1, default=str)
    print(json.dumps({k: res[k] for k in ("n_markets", "n_dev", "n_holdout", "span", "configs_tried")}, default=str))
    for sid, b in res["best"].items():
        print(sid, json.dumps(b, default=str)[:600])


if __name__ == "__main__":
    main()
