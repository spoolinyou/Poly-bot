"""Nightly research job (Section 4.2).

1. Backfill what the venue serves; 2. build the dataset; 3. fit calibration on
development data; 4. walk-forward + untouched holdout per candidate; 5. gates:

  to paper: holdout EV > 0 after fees and slippage, ≥ 300 holdout trades, Wilson 95% CI,
            calibration chart, and passing multiple-testing correction (BH-FDR q=0.10
            across candidates AND deflated-Sharpe probability ≥ 0.95)
  to live : ≥ 14 days and ≥ 200 trades at the paper stage, paper results inside the
            backtest CI, no hard-rule breaches → "Eligible for live"

Live trading still needs the Live switch (or auto-promote). Live results drifting
outside the CI send a strategy back to paper with an alert. Nothing is ever forced live.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ticklock import events, hard_rules
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.research import backtest, stats
from ticklock.research.backfill import run_backfill
from ticklock.research.dataset import load_markets
from ticklock.settings import get_settings
from ticklock.store import current_settings, get_control, set_control
from ticklock.strategies import CANDIDATES, live_block_reason, specs_for

log = logging.getLogger("ticklock.research")


def _summ(trades: list[backtest.SimTrade]) -> dict[str, Any]:
    pnls = [float(t.pnl) for t in trades]
    rets = [float(t.pnl) / 5.0 for t in trades]
    ts = stats.trade_stats(pnls, [float(t.fee) for t in trades], [float(t.slippage) for t in trades], rets)
    d = ts.as_dict()
    d["fidelity"] = sorted({t.fidelity for t in trades})
    d["label"] = "backtest"
    return d


async def _stage_stats(sid: str, stage_filter: str) -> tuple[list[m.BotTrade], datetime | None]:
    async with session_scope() as s:
        strat = await s.get(m.Strategy, sid)
        since = strat.paper_since if strat and stage_filter == "paper" else (strat.live_since if strat else None)
        q = select(m.BotTrade).where(m.BotTrade.strategy_id == sid, m.BotTrade.closed_at.is_not(None),
                                     m.BotTrade.mode == ("live" if stage_filter == "live" else "paper"))
        if since:
            q = q.where(m.BotTrade.opened_at >= since)
        rows = list((await s.execute(q)).scalars())
    return rows, since


async def run_nightly(skip_backfill: bool = False) -> dict[str, Any]:
    started = datetime.now(UTC)
    async with session_scope() as s:
        run_row = m.ResearchRun(status="running")
        s.add(run_row)
        await s.flush()
        run_id = run_row.id
        runtime, _ = await current_settings(s)
    report: dict[str, Any] = {"started": started.isoformat()}
    try:
        if not skip_backfill:
            report["backfill"] = await run_backfill()
        markets = await load_markets(horizons=tuple(runtime.windows), spot=True)   # spot: feed_lag (D76)
        report["markets"] = len(markets)
        report["fidelity"] = {"recorded": sum(1 for x in markets if x.fidelity == "recorded"),
                              "backfill": sum(1 for x in markets if x.fidelity == "backfill")}
        if len(markets) < 50:
            report["result"] = "not enough settled windows yet (need ≥ 50); nothing can pass its gates"
            await _finish(run_id, "done", report)
            return report
        res = backtest.run(markets, runtime.thresholds, specs_for(runtime))
        report.update({k: res[k] for k in ("n_markets", "n_dev", "n_holdout", "span")})
        # Calibration quality on the untouched holdout (with the map fitted on development data)
        from ticklock.model.calibration import Calibrator
        cal = Calibrator.from_points(res["calibration"]) if res["calibration"] else Calibrator.identity()
        hp = res["holdout_predictions"]
        probs = [cal.apply(p, h) for p, _, h in hp]
        outs = [y for _, y, _ in hp]
        report["calibration"] = {"brier": stats.brier(probs, outs), "brier_uncalibrated": stats.brier([p for p, _, _ in hp], outs),
                                 "reliability": stats.reliability(probs, outs), "n": len(hp)}
        if res["calibration"]:
            version = started.strftime("%Y%m%d")
            async with session_scope() as s:
                await set_control(s, "calibration", _jsonable({"points": res["calibration"], "version": version,
                                                               "fitted_on": res["n_dev"]}), "research")
        # Per-strategy statistics and gates
        holdout = res["holdout"]
        pvals: dict[str, float] = {}
        per: dict[str, dict[str, Any]] = {}
        sharpes: list[float] = []
        # The research model's and the ensemble's strategies are judged on the edge research's holdout
        # (D76): this replay has neither model, so it can't take their trades.
        edge_judged, report["edge_holdout"] = edge_holdout(runtime)
        for spec in CANDIDATES:
            if spec.id in edge_judged:
                hs = edge_judged[spec.id]
                per[spec.id] = {"holdout": hs, "folds": []}
            else:
                ht = [t for t in holdout if t.strategy == spec.id]
                folds = [_summ([t for t in f if t.strategy == spec.id]) for f in res["folds"]]
                hs = _summ(ht)
                per[spec.id] = {"holdout": hs, "folds": folds}
            pvals[spec.id] = hs["p_value"]
            if hs["sharpe"] is not None:
                sharpes.append(hs["sharpe"])
        # SquawkBot is judged on its own simulator's holdout (D67): same gates, same multiple-testing pool.
        report["squawk"] = await _squawk_holdout(runtime, per, pvals, sharpes)
        fdr = stats.benjamini_hochberg(pvals, q=0.10)
        var_sr = (sum((x - sum(sharpes) / len(sharpes)) ** 2 for x in sharpes) / max(1, len(sharpes) - 1)) \
            if len(sharpes) > 1 else None
        stages = {}
        async with session_scope() as s:
            stages = await get_control(s, "strategy_stages", {})
        for spec in CANDIDATES:
            hs = per[spec.id]["holdout"]
            dsr = stats.deflated_sharpe(hs["sharpe"] or 0.0, hs["n"], len(CANDIDATES), sr_var_across_trials=var_sr)
            checks = {
                "positive_ev_after_costs": (hs["expectancy"] or 0) > 0,
                "min_trades_300": hs["n"] >= hard_rules.GATE_PAPER_MIN_TRADES,
                "fdr_pass": fdr[spec.id],
                "deflated_sharpe_95": dsr >= 0.95,
                "calibration_chart": bool(report["calibration"]["reliability"]),
            }
            per[spec.id]["gate_paper"] = {"checks": checks, "deflated_sharpe_prob": dsr, "passed": all(checks.values())}
            current = stages.get(spec.id, "research")
            new = current
            reason = ""
            if current == "research" and all(checks.values()):
                new, reason = "paper", "passed the backtest gate → paper trading (counts toward the live gate)"
            elif current == "research":
                failed = [k for k, ok in checks.items() if not ok]
                reason = "research: not yet — " + ", ".join(failed)
            if current in ("paper", "eligible"):
                rows, since = await _stage_stats(spec.id, "paper")
                pnl = [float(r.pnl or 0) for r in rows]
                ps = stats.trade_stats(pnl)
                days = (datetime.now(UTC) - since).days if since else 0
                lo, hi = hs["win_ci"]
                inside = ps.n > 0 and ps.win_rate is not None and lo <= ps.win_rate <= hi and (ps.expectancy or 0) > 0
                breaches = await _hard_rule_breaches(spec.id, since)
                live_checks = {"passed_backtest_gate": per[spec.id]["gate_paper"]["passed"],
                               "days_14": days >= hard_rules.GATE_LIVE_MIN_PAPER_DAYS,
                               "paper_trades_200": ps.n >= hard_rules.GATE_LIVE_MIN_PAPER_TRADES,
                               "inside_backtest_ci": inside, "no_hard_rule_breaches": breaches == 0}
                per[spec.id]["gate_live"] = {"checks": live_checks, "paper": ps.as_dict(), "days": days}
                new, reason = after_live_gate(spec.id, current, all(live_checks.values()), runtime.auto_promote,
                                              new, reason)
            if current == "live":
                rows, _ = await _stage_stats(spec.id, "live")
                ls = stats.trade_stats([float(r.pnl or 0) for r in rows])
                lo, hi = hs["win_ci"]
                if ls.n >= 30 and ls.win_rate is not None and not (lo <= ls.win_rate <= hi):
                    new, reason = "paper", f"live win rate {ls.win_rate:.1%} (n={ls.n}) drifted outside backtest CI → paper"
                    await events.emit("RISK", "CRITICAL", f"Strategy {spec.name} dropped back to paper",
                                      reason=reason, data={"strategy": spec.id},
                                      fix="Review it on the Strategies page before re-enabling.")
            if new != current:
                stages[spec.id] = new
                await events.emit("ADMIN", "INFO", f"Strategy {spec.name}: {current} → {new}", actor="research",
                                  reason=reason, fault=False)
            async with session_scope() as s:
                row = await s.get(m.Strategy, spec.id)
                if row:
                    row.status, row.status_reason = new, reason
                    row.stats = _jsonable(per[spec.id]["holdout"])
                    row.gate_report = _jsonable(per[spec.id])
                    if new == "paper" and current != "paper" and row.paper_since is None:
                        row.paper_since = datetime.now(UTC)
                    if new == "live" and current != "live":
                        row.live_since = datetime.now(UTC)
        async with session_scope() as s:
            await set_control(s, "strategy_stages", stages, "research")
        report["strategies"] = {k: {"gate": v["gate_paper"], "holdout_n": v["holdout"]["n"],
                                    "holdout_ev": v["holdout"]["expectancy"], "win_rate": v["holdout"]["win_rate"],
                                    "win_ci": v["holdout"]["win_ci"]} for k, v in per.items()}
        report["export"] = await export_parquet()
        await _finish(run_id, "done", report)
        any_pass = any(v["gate_paper"]["passed"] for v in per.values())
        await events.emit("SYSTEM", "INFO", "Nightly research finished: " +
                          ("a strategy passed its gate" if any_pass else "no strategy passed its gates yet (normal early on)"),
                          actor="research", fault=False, data={"markets": len(markets)})
    except Exception as exc:
        log.exception("research failed")
        report["error"] = f"{type(exc).__name__}: {exc}"
        await _finish(run_id, "failed", report)
        await events.emit("SYSTEM", "ERROR", "Nightly research failed", reason=report["error"],
                          fix="Use 'Analyze with Claude' on this entry; research retries tomorrow.")
    return report


def edge_holdout(runtime: Any, now_s: float | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Gate summaries for the strategies the edge research judges (D76), from the trades it wrote on its
    untouched newest slice. A missing, stale or mismatched file gives n = 0 with the reason: never a pass."""
    from ticklock.research.edge import holdout as eh
    specs = {s.id: s for s in specs_for(runtime)}         # the parameters the Engine runs
    path = Path(get_settings().data_dir) / "edge" / eh.FILE
    usd = float(backtest.STAKE) * float(runtime.thresholds.called_size_fraction)
    out: dict[str, dict[str, Any]] = {}
    info: dict[str, Any] = {}
    for sid in eh.STRATEGIES:
        spec = specs.get(sid)
        if spec is None:
            continue
        try:
            entry = eh.load(path, sid, spec.params, now_s)
            trades = entry["trades"]
            why = None
        except eh.Unusable as exc:
            entry, trades, why = {}, [], str(exc)
        money = [eh.dollars(t, usd) for t in trades]
        ts = stats.trade_stats([x[0] for x in money], [x[1] for x in money], [x[2] for x in money],
                               [x[0] / float(backtest.STAKE) for x in money])
        d = ts.as_dict()
        d.update({"fidelity": ["edge research holdout"], "label": "backtest", "source": "edge research holdout (D76)",
                  "frozen": eh.FROZEN[sid][0], "test_from": entry.get("test_from"), "test_to": entry.get("test_to"),
                  "unusable": why})
        out[sid] = d
        info[sid] = {"n": d["n"], "unusable": why, "test_from": entry.get("test_from"), "test_to": entry.get("test_to")}
    return out, info


SQUAWK_NIGHTLY_DAYS = 21


def squawk_summary(h: dict[str, Any]) -> dict[str, Any]:
    """The simulator's honest P&L figure in the shape the gates read (n, expectancy, win_ci, sharpe, p_value)."""
    return {"n": h["n"], "wins": h["wins"], "win_rate": h["win_rate"], "win_ci": h["win_ci"] or [0.0, 1.0],
            "pnl": h["net_pnl"], "expectancy": h["ev_trade"], "ev_ci": h["ev_trade_ci"], "fees": h["fees"],
            "slippage": h["slippage"], "max_drawdown": h["max_drawdown"], "profit_factor": h["profit_factor"],
            "sharpe": h["sharpe"], "p_value": h["p_value"], "label": "backtest", "source": "squawk_sim holdout",
            "break_even": h["break_even"], "stops": h["stops"]}


async def _squawk_holdout(runtime: Any, per: dict[str, dict[str, Any]], pvals: dict[str, float],
                          sharpes: list[float]) -> dict[str, Any]:
    from ticklock.research import squawk_sim
    try:
        rep = await squawk_sim.run(runtime, days=SQUAWK_NIGHTLY_DAYS, conservative=True)
    except Exception as exc:              # the CrackerBot gates still run; SquawkBot stays where it is
        log.exception("SquawkBot simulation failed")
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    for sid in squawk_sim.STRATEGIES:
        hs = squawk_summary(rep["strategies"][sid]["holdout"]["headline"])
        per[sid] = {"holdout": hs, "folds": [], "range": rep.get("range"), "split": rep.get("split")}
        pvals[sid] = float(hs["p_value"])
        if hs["sharpe"] is not None:
            sharpes.append(hs["sharpe"])
    return {"range": rep.get("range"), "markets": rep.get("markets"), "split": rep.get("split"),
            "elapsed_s": rep.get("elapsed_s")}


def after_live_gate(spec_id: str, current: str, passed: bool, auto_promote: bool, new: str,
                    reason: str) -> tuple[str, str]:
    """Stage after the live gate check of a paper/eligible strategy. Auto-promote never takes a strategy
    live that the hard rules keep out of live (SquawkBot while LIVE_EXITS_ENABLED is off)."""
    if passed:
        new, reason = "eligible", "Eligible for live: paper results held up for 2+ weeks"
        blocked = live_block_reason(spec_id)
        if auto_promote and blocked:
            reason += f" — not auto-promoted: {blocked}"
        elif auto_promote:
            new, reason = "live", "auto-promoted (setting on): live at 25% size for 2 weeks"
    elif current == "eligible":
        new, reason = "paper", "paper results drifted outside the backtest CI → back to paper"
    return new, reason


def is_breach(actor: str, data: dict[str, Any] | None, strategy_id: str) -> bool:
    """A RISK/CRITICAL event counts against a strategy's live gate when a safety rule tripped on its own
    (dead-man switch, a changed venue rule, a strategy dropped back to paper) and it concerns this strategy
    or no particular one. A person's deliberate action is not a breach: kill-switch drills, the Live switch
    and promotions (actor admin:/user:) were counted before D75 and kept every strategy out of live."""
    if actor.startswith(PERSON_ACTORS):
        return False
    return (data or {}).get("strategy") in (None, strategy_id)


PERSON_ACTORS = ("admin:", "user:")


async def _hard_rule_breaches(strategy_id: str, since: datetime | None) -> int:
    async with session_scope() as s:
        q = select(m.Event).where(m.Event.category == "RISK", m.Event.severity == "CRITICAL")
        if since:
            q = q.where(m.Event.ts >= since)
        rows = (await s.execute(q)).scalars().all()
    return sum(1 for e in rows if is_breach(e.actor, e.data, strategy_id))


async def _finish(run_id: int, status: str, report: dict[str, Any]) -> None:
    async with session_scope() as s:
        row = await s.get(m.ResearchRun, run_id)
        if row:
            row.status, row.finished_at, row.report = status, datetime.now(UTC), _jsonable(report)


def _jsonable(obj: Any) -> Any:
    import json
    import math
    def fix(x: Any) -> Any:
        if isinstance(x, float) and (math.isinf(x) or math.isnan(x)):
            return None
        if isinstance(x, dict):
            return {str(k): fix(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [fix(v) for v in x]
        return x
    return json.loads(json.dumps(fix(obj), default=str))


async def export_parquet() -> dict[str, Any]:
    """Daily Parquet export of settled windows + bot trades for notebooks (research/)."""
    import polars as pl
    out_dir = Path(get_settings().data_dir) / "parquet"
    out_dir.mkdir(parents=True, exist_ok=True)
    async with session_scope() as s:
        mk = (await s.execute(select(m.Market.slug, m.Market.asset, m.Market.horizon, m.Market.window_start,
                                     m.Market.window_end, m.Market.price_to_beat, m.Market.settlement_price,
                                     m.Market.outcome).where(m.Market.outcome.is_not(None)))).all()
        bt = (await s.execute(select(m.BotTrade.id, m.BotTrade.mode, m.BotTrade.strategy_id, m.BotTrade.slug,
                                     m.BotTrade.side, m.BotTrade.qty, m.BotTrade.avg_cost, m.BotTrade.fees,
                                     m.BotTrade.pnl, m.BotTrade.outcome, m.BotTrade.opened_at,
                                     m.BotTrade.closed_at))).all()
    day = datetime.now(UTC).strftime("%Y%m%d")
    files = {}
    if mk:
        df = pl.DataFrame([dict(r._mapping) for r in mk]).with_columns(pl.all().cast(pl.Utf8))
        p = out_dir / f"markets-{day}.parquet"
        df.write_parquet(p)
        files["markets"] = str(p)
    if bt:
        df = pl.DataFrame([dict(r._mapping) for r in bt]).with_columns(pl.all().cast(pl.Utf8))
        p = out_dir / f"bot_trades-{day}.parquet"
        df.write_parquet(p)
        files["bot_trades"] = str(p)
    return files
