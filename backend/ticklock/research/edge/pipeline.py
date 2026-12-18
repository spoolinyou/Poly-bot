"""The job: build the dataset day by day (finished days are cached), then measure and judge.

Nothing here writes to the database. Outputs go to files under the output directory:
  rows-YYYYMMDD-v<N>.parquet   the dataset, one file per UTC day of window ends
  lag-YYYYMMDD-v<N>.json       cross-correlation sums for the spot → Polymarket delay
  report.json / report.md      the newest report
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import logging
import math
import os
import resource
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.special import ndtr
from sqlalchemy import text

from ticklock.research.edge import analysis, dataset, ensemble, features, holdout, leakcheck, loader, m1live, report
from ticklock.research.edge import config as cfg
from ticklock.research.edge.series import AssetData, MarketData

log = logging.getLogger("ticklock.research.edge")


def _cache_version() -> str:
    """Cache key for built days: the declared feature version plus a hash of the code that defines
    a row, so a changed feature can never be mixed with rows built by older code."""
    h = hashlib.sha256()
    here = Path(__file__).parent
    for name in ("features.py", "series.py", "dataset.py"):
        h.update((here / name).read_bytes())
    return f"{cfg.FEATURE_VERSION}-{h.hexdigest()[:8]}"


VER = _cache_version()


class AlreadyRunning(RuntimeError):
    """Another edge research run holds the output directory."""
LAG_RANGE = np.arange(-5, 21)        # seconds the Polymarket mid trails (+) or leads (−) spot


def lag_sums(md: MarketData, asset: AssetData) -> dict[str, list[float]] | None:
    """Cross-products of 1-second changes: Δ(probability implied by spot) at s against Δ(Polymarket
    mid) at s+lag, over the part of the window we loaded. Descriptive only (uses whole-window data)."""
    s0, s1 = md.t_open + 5, md.t_open + md.window_s // 2
    if md.book_ts.shape[0] < 20 or s1 - s0 < 60:
        return None
    secs = np.arange(s0 - 5, s1 + 21)
    k = np.searchsorted(md.book_ts, secs, side="right") - 1
    ok = k >= 0
    b = np.where(ok, md.bid_px[np.maximum(k, 0), 0], np.nan)
    a = np.where(ok, md.ask_px[np.maximum(k, 0), 0], np.nan)
    mid = (a + b) / 2
    i = secs - asset.t0
    if i[0] < 1900 or i[-1] >= asset.n:
        return None
    comp = asset.comp[i]
    idx = asset.index[i[0] - 1800:i[0]]
    dv = np.diff(idx)
    dv = dv[np.isfinite(dv)]
    if dv.shape[0] < 300:
        return None
    sig = math.sqrt(60.0 * float(np.mean(dv * dv)))
    if not sig > 0:
        return None
    d0 = np.maximum(md.t_close - 60 - secs, 0)
    base = np.nanmedian(asset.index[i[0] - 60:i[0]]) - np.nanmedian(asset.comp[i[0] - 90:i[0] - 30])
    p = ndtr((comp + base - md.price_to_beat) / (sig * np.sqrt(d0 + cfg.AVG_WINDOW_TERM)))
    dp, dm = np.diff(p), np.diff(mid)
    n = dp.shape[0]
    core = np.arange(5, n - 20)
    x = dp[core]
    out_xy, out_n = [], []
    for lag in LAG_RANGE:
        yv = dm[core + lag]
        m = np.isfinite(x) & np.isfinite(yv)
        out_xy.append(float((x[m] * yv[m]).sum()))
        out_n.append(float(m.sum()))
    m0 = np.isfinite(x)
    return {"xy": out_xy, "n": out_n, "xx": [float((x[m0] ** 2).sum())],
            "yy": [float(np.nansum(dm[core] ** 2))]}


def _day_bounds(day: str) -> tuple[int, int]:
    d0 = int(datetime.strptime(day, "%Y%m%d").replace(tzinfo=UTC).timestamp())
    return d0, d0 + 86400


async def build_day(engine: Any, day: str, markets: list[dict[str, Any]], all_markets: list[dict[str, Any]],
                    trusted: set[str], out_dir: Path, perp: bool, notes: dict[str, Any],
                    covered_from: int = 0) -> pd.DataFrame:
    """Rows for every trusted market whose window ended on `day` (UTC)."""
    d0, d1 = _day_bounds(day)
    lo = d0 - 3600 - cfg.LOOKBACK_S - 900
    hi = min(d1, int(time.time())) + 5
    by_key = {(m["asset"], m["horizon"], m["t_open"]): m for m in all_markets}
    by_end: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    series: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    for m in all_markets:
        by_end[(m["asset"], m["t_close"])].append(m)
        series[(m["asset"], m["horizon"])].append((m["t_close"], 1 if m["outcome"] == "UP" else -1))
    for outcomes in series.values():
        outcomes.sort()
    rows: list[dict[str, Any]] = []
    lag_acc: dict[str, dict[str, np.ndarray]] = {}
    async with engine.connect() as conn:
        assets: dict[str, AssetData] = {}
        for a in cfg.ASSETS:
            pp = None
            if perp:
                pt, pc, note = await asyncio.to_thread(loader.fetch_perp, a, lo, hi)
                notes.setdefault("perp", {})[f"{day}:{a}"] = note
                pp = (pt, pc)
            assets[a] = await loader.load_asset(conn, a, lo, hi, pp)
        todo = [m for m in markets if m["slug"] in trusted]
        for n_done, m in enumerate(todo):
            sib = None
            w = m["t_close"] - m["t_open"]
            for cand in by_end.get((m["asset"], m["t_close"]), []):
                cw = cand["t_close"] - cand["t_open"]
                if cw > w and (sib is None or cw < sib["t_close"] - sib["t_open"]):
                    sib = cand
            prior = [x for x in series[(m["asset"], m["horizon"])] if x[0] <= m["t_open"]][-5:]
            btc_m = by_key.get(("btc", m["horizon"], m["t_open"]))
            md = await loader.load_market(conn, m, sib, prior, float(btc_m["o"]) if btc_m else None)
            asset = assets[m["asset"]]
            rows.extend(dataset.build_rows(md, asset, assets["btc"] if m["asset"] != "btc" else None))
            ls = lag_sums(md, asset)
            if ls:
                acc = lag_acc.setdefault(m["horizon"], {k: np.zeros(len(v)) for k, v in ls.items()})
                for k, vals in ls.items():
                    acc[k] += np.asarray(vals)
                acc.setdefault("markets", np.zeros(1))[0] += 1
            if n_done < 3:                # self-check on real data: can any feature see the future?
                bad = leakcheck.leaking_columns(md, asset, assets["btc"] if m["asset"] != "btc" else None,
                                                checkpoints=(0.05, 0.25), lags=(0, 15, 60))
                lk = notes.setdefault("leak", {"markets": 0, "columns": []})
                lk["markets"] += 1
                lk["columns"] = sorted(set(lk["columns"]) | bad)
            if n_done % 200 == 0:
                log.info("edge %s: %d/%d markets", day, n_done, len(todo))
        # the existing model's reads at the same checkpoints (baseline b)
        reads = (await conn.execute(text(
            "SELECT slug, reads FROM call_records WHERE source = 'live' AND window_end >= :lo AND window_end < :hi"),
            {"lo": loader._dt(d0), "hi": loader._dt(d1)})).all()
    model_p: dict[tuple[str, float], float] = {}
    for slug, rd in reads:
        rd = rd if isinstance(rd, dict) else json.loads(rd or "{}")
        for key, cp in (("cp10", 0.10), ("cp25", 0.25), ("cp50", 0.50)):
            p_up = (rd.get(key) or {}).get("p_up")
            if p_up is not None:
                model_p[(slug, cp)] = float(p_up)
    df = pd.DataFrame(rows, columns=dataset.COLUMNS)
    df["base_model_p_up"] = [model_p.get((s, c), np.nan) for s, c in zip(df["slug"], df["cp"], strict=True)]
    perp_ok = (not perp) or all(str(v).startswith("ok") for k, v in notes.get("perp", {}).items()
                                if k.startswith(f"{day}:"))
    _save_day(out_dir, day, df, {"final": d1 + 2 * 3600 < time.time(), "covered_from": covered_from,
                                 "perp_ok": bool(perp and perp_ok), "markets_listed": len(markets),
                                 "markets_trusted": len(todo),
                                 "lag": {h: {k: a.tolist() for k, a in acc.items()} for h, acc in lag_acc.items()}})
    return df


def _atomic_write(path: Path, data: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(data)
    tmp.replace(path)


def _save_day(out_dir: Path, day: str, df: pd.DataFrame, meta: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / f".rows-{day}-v{VER}.{os.getpid()}.tmp"
    df.to_parquet(tmp, index=False)
    tmp.replace(out_dir / f"rows-{day}-v{VER}.parquet")
    _atomic_write(out_dir / f"lag-{day}-v{VER}.json", json.dumps(meta))


def _cached_day(out_dir: Path, day: str, need_from: int, perp: bool) -> pd.DataFrame | None:
    """A finished day from an earlier run — only if it was built by this exact feature code, was
    complete (covers the day from `need_from` on), and had the futures candles when they are wanted."""
    f = out_dir / f"rows-{day}-v{VER}.parquet"
    meta_f = out_dir / f"lag-{day}-v{VER}.json"
    if not (f.exists() and meta_f.exists()):
        return None
    try:
        meta = json.loads(meta_f.read_text())
    except ValueError:
        return None
    if not meta.get("final") or meta.get("covered_from", 1 << 62) > need_from or (perp and not meta.get("perp_ok")):
        return None
    return pd.read_parquet(f)


def _drop_old_versions(out_dir: Path) -> None:
    for f in list(out_dir.glob("rows-*-v*.parquet")) + list(out_dir.glob("lag-*-v*.json")):
        if f"-v{VER}." not in f.name:
            f.unlink(missing_ok=True)


def _save_report(out_dir: Path, rep: dict[str, Any]) -> None:
    """Write the report. A run that could not finish its analysis (too little data, say) never
    replaces an earlier complete report: it is saved beside it as report-incomplete.json."""
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "report"
    if rep.get("status") != "ok":
        try:
            if json.loads((out_dir / "report.json").read_text()).get("status") == "ok":
                name = "report-incomplete"
        except (OSError, ValueError):
            pass
    _atomic_write(out_dir / f"{name}.json", json.dumps(rep, default=_json))
    _atomic_write(out_dir / f"{name}.md", report.render(rep))


def lag_report(out_dir: Path, days: list[str] | None = None) -> dict[str, Any]:
    acc: dict[str, dict[str, np.ndarray]] = {}
    for f in sorted(out_dir.glob(f"lag-*-v{VER}.json")):
        if days is not None and f.name.split("-")[1] not in days:
            continue
        try:
            lag = json.loads(f.read_text()).get("lag", {})
        except ValueError:
            continue
        for h, d in lag.items():
            a = acc.setdefault(h, {k: np.zeros(len(v)) for k, v in d.items()})
            for k, v in d.items():
                a[k] += np.asarray(v)
    out: dict[str, Any] = {}
    for h, a in acc.items():
        denom = math.sqrt(float(a["xx"][0]) * float(a["yy"][0]))
        if not denom > 0:
            continue                                  # nothing moved (static books): no delay to report
        corr = (a["xy"] / denom).tolist()
        pos = np.asarray([c for lag, c in zip(LAG_RANGE, corr, strict=True) if lag >= 0])
        tot = float(np.clip(pos, 0, None).sum())
        within = {str(s): (float(np.clip(pos[:s + 1], 0, None).sum()) / tot if tot > 0 else NAN_)
                  for s in (0, 1, 2, 5, 10)}
        out[h] = {"markets": int(a.get("markets", np.zeros(1))[0]), "corr": [round(c, 4) for c in corr],
                  "peak_lag_s": int(LAG_RANGE[int(np.argmax(corr))]), "share_within": within}
    return out


NAN_ = float("nan")


def _open_lock(out_dir: Path) -> Any:
    out_dir.mkdir(parents=True, exist_ok=True)
    return (out_dir / ".lock").open("w")


async def run(out_dir: Path, days: int = 30, perp: bool = True, rebuild: bool = False,
              url: str | None = None) -> dict[str, Any]:
    lock = _open_lock(out_dir)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        lock.close()
        raise AlreadyRunning("another edge research run is writing to this directory") from exc
    try:
        return await _run_locked(out_dir, days, perp, rebuild, url)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


async def _run_locked(out_dir: Path, days: int, perp: bool, rebuild: bool, url: str | None) -> dict[str, Any]:
    started = time.time()
    notes: dict[str, Any] = {"cache_version": VER}
    _drop_old_versions(out_dir)
    engine = loader.read_only_engine(url)
    try:
        async with engine.connect() as conn:
            ro = (await conn.execute(text("SHOW default_transaction_read_only"))).scalar()
            notes["db_read_only"] = ro
            if ro != "on":
                raise RuntimeError("edge research refuses to run on a session that can write")
            clean = await loader.first_clean_second(conn)
            now = int(time.time())
            since = max(now - max(days, 1) * 86400, (clean or now) + 40 * 60)
            all_m = await loader.list_markets(conn, since - 6 * 3600, now)
            cand = [m for m in all_m if m["t_close"] >= since]
            trusted = await loader.trusted(conn, cand)
        notes["first_clean"] = clean
        notes["markets_listed"] = len(cand)
        notes["markets_trusted"] = len(trusted)
        by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for m in cand:
            by_day[datetime.fromtimestamp(m["t_close"], UTC).strftime("%Y%m%d")].append(m)
        frames = []
        for day in sorted(by_day):
            need_from = max(_day_bounds(day)[0], since)
            cached = None if rebuild else _cached_day(out_dir, day, need_from, perp)
            if cached is not None:
                frames.append(_slim(cached[cached["t_close"] >= since]))
                notes.setdefault("days_cached", []).append(day)
                continue
            t = time.time()
            frames.append(_slim(await build_day(engine, day, by_day[day], all_m, trusted, out_dir, perp, notes,
                                                covered_from=need_from)))
            notes.setdefault("days_built", {})[day] = round(time.time() - t, 1)
    finally:
        await engine.dispose()
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=dataset.COLUMNS)
    del frames
    hold: dict[str, Any] = {}
    rep = analyse(df, notes, hold)
    rep["lag"] = lag_report(out_dir, sorted(by_day))
    try:
        model_path = save_ensemble(out_dir, df, rep)
    except Exception as exc:                      # the report is kept; the Engine keeps no stale model either
        log.exception("fitting the algorithm ensemble failed")
        rep["notes"]["ensemble_error"] = f"{type(exc).__name__}: {exc}"[:300]
        model_path = None
    rep["notes"]["ensemble_model"] = str(model_path) if model_path else None
    try:
        m1_path = save_m1(out_dir, df, rep)
    except Exception as exc:                      # the report is kept; no stale model is left behind either
        log.exception("exporting the research model failed")
        (out_dir / m1live.MODEL_FILE).unlink(missing_ok=True)
        rep["notes"]["m1_error"] = f"{type(exc).__name__}: {exc}"[:300]
        m1_path = None
    rep["notes"]["m1_model"] = str(m1_path) if m1_path else None
    try:
        doc = holdout.build(df, hold.get("m1"), hold.get("why", ""))
        holdout.save(out_dir, doc)
        rep["notes"]["holdout_trades"] = {sid: len(v["trades"]) for sid, v in doc["strategies"].items()}
    except Exception as exc:                      # the gate then reads no trades: n = 0, never a pass
        log.exception("writing the strategies' holdout trades failed")
        (out_dir / holdout.FILE).unlink(missing_ok=True)
        rep["notes"]["holdout_error"] = f"{type(exc).__name__}: {exc}"[:300]
    rep["notes"]["seconds"] = round(time.time() - started, 1)
    rep["notes"]["peak_memory_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    _save_report(out_dir, rep)
    return rep


MODEL_FILE = ensemble.MODEL_FILE


def save_ensemble(out_dir: Path, df: pd.DataFrame, rep: dict[str, Any]) -> Path | None:
    """Fit the algorithm ensemble on every row and write the model file the Engine applies (D38).
    Its out-of-sample evaluation (rep["ensemble_eval"]) travels inside it. Too little data: nothing
    is written, and the Engine keeps the previous model (or shows the algos as unavailable)."""
    ev = rep.get("ensemble_eval") or {}
    if ev.get("status") != "ok":
        return None
    d = df[df["lag"] == 0]
    model = ensemble.validate(json.loads(json.dumps(
        ensemble.fit_model(df, int(d["t_close"].max()), {k: v for k, v in ev.items() if k != "algos"}),
        default=_json)))
    path = out_dir / MODEL_FILE
    out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(model, default=_json))
    return path


def save_m1(out_dir: Path, df: pd.DataFrame, rep: dict[str, Any]) -> Path | None:
    """Export the research model (M1, D64) for the Engine's paper strategy `research_edge`: fitted on
    every quoted row with the penalty and calibration the analysis chose. Its out-of-sample edge-rule
    results travel inside it. Nothing is written when the model step didn't run."""
    comb = rep.get("combine") or {}
    c = (comb.get("settings") or {}).get("M1 C")
    platt = (comb.get("calibration") or {}).get(analysis.M1, [0.0, 1.0])
    survivors = comb.get("survivors") or []
    path = out_dir / m1live.MODEL_FILE
    if rep.get("status") != "ok" or c is None or not survivors or comb.get("chosen") != analysis.M1:
        # the newest research doesn't back M1: the Engine must not keep trading an older one
        path.unlink(missing_ok=True)
        return None
    d = analysis.prepare(df)
    q = d[d["has_quote"]]
    ev = [r for r in rep.get("rules", []) if r.get("edge") is not None and r.get("source") == "model"]
    model = m1live.validate(json.loads(json.dumps(m1live.fit_export(
        q, survivors, float(c), platt, int(q["t_close"].max()),
        {"edge_rules": [{k: r.get(k) for k in ("edge", "latest", "skip", "n", "right", "ev", "ev_lo", "ev_hi", "by_window")}
                        for r in ev], "test_days": rep.get("test_days")}), default=_json)))
    out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(model, default=_json))
    return path


def _slim(df: pd.DataFrame) -> pd.DataFrame:
    """Feature columns as 32-bit floats: half the memory, far more precision than the data has."""
    cols = [c for c in features.NAMES if c in df.columns]
    return df.astype(dict.fromkeys(cols, np.float32))


def _json(o: Any) -> Any:
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.bool_):
        return bool(o)
    return str(o)


def analyse(df: pd.DataFrame, notes: dict[str, Any] | None = None,
            holdout_out: dict[str, Any] | None = None) -> dict[str, Any]:
    """Phases 2–7 on a built dataset. Pure: no database, no files. With `holdout_out`, also hands back
    the research model's final-slice predictions for the strategies' holdout trades (holdout.py, D76)."""
    hold = holdout_out if holdout_out is not None else {}
    rep: dict[str, Any] = {"generated": datetime.now(UTC).isoformat(timespec="seconds"), "notes": notes or {},
                           "feature_version": cfg.FEATURE_VERSION,
                           "fees": {"theta": cfg.THETA_TIER1, "theta_alt": cfg.THETA_TIER4, "slippage": cfg.SLIPPAGE}}
    d = analysis.prepare(df)
    rep["coverage"] = analysis.coverage(df, d)
    rep["ensemble_eval"] = ensemble.evaluate(df) if len(d) else {"status": "no data"}
    rep["specs"] = [{"name": s.name, "group": s.group, "kind": s.kind, "what": s.what} for s in features.SPECS]
    rep["not_recorded"] = [{"group": g, "what": w, "why": y} for g, w, y in features.NOT_RECORDED]
    if rep["coverage"].get("markets", 0) < 200 or int(d["has_quote"].sum()) < 1500:
        rep["status"] = "not enough recorded markets yet (need at least 200 with a quote)"
        hold["why"] = "research model: " + rep["status"]
        return rep
    rep["baselines"] = analysis.baselines(d)
    scr = analysis.screen(d, df)
    rep["screen"] = scr
    survivors = [r["feature"] for r in scr if r["window"] == "all" and r["survives"]]
    comb = analysis.combine(d, survivors)
    rep["combine"] = {k: v for k, v in comb.items() if not k.startswith("_")}
    if comb.get("status") != "ok":
        rep["status"] = comb.get("status", "model step did not run")
        hold["why"] = "research model: " + rep["status"]
        return rep
    # ---- from here on the final slice is read, once
    rep["models_test"] = analysis.judge_models(comb)
    te, chosen = comb["_test_frame"], comb["chosen"]
    p = comb["_test_pred"][chosen]
    if analysis.M1 in comb["_test_pred"]:
        hold["m1"] = (te, comb["_test_pred"][analysis.M1])
    else:
        hold["why"] = "research model: no indicator survived the screen, so there is no M1 to trade"
    rep["reliability"] = analysis.reliability(p, comb["_yte"], te["cluster"].to_numpy())
    rules = analysis.rule_grid(te, p, "model")
    rules += analysis.rule_grid(te, np.clip(te["mid"].to_numpy(float), 0.01, 0.99), "price")
    rep["rules"] = analysis.judge_rules(rules)
    if "_wf_frame" in comb:
        # the edge rules again on the walk-forward period (earlier weeks; see analysis.combine). Not part
        # of the multiple-testing family above: it re-checks the same rules on a second sample.
        wf = analysis.rule_grid(comb["_wf_frame"], comb["_wf_pred"], "model (walk-forward)")
        rep["edge_rules_wf"] = analysis.judge_rules([r for r in wf if r.get("edge") is not None])
    rep["test_days"] = float((te["t_close"].max() - te["t_close"].min()) / 86400)
    rep["status"] = "ok"
    return rep


def main_run(out: str, days: int, perp: bool, rebuild: bool) -> dict[str, Any]:
    try:
        os.nice(10)                       # never compete with the Engine for CPU
    except OSError:
        pass
    return asyncio.run(run(Path(out), days, perp, rebuild))
