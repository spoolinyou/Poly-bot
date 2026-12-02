"""Plain-text report sections. Each section stays under ~140 lines so it survives the 150-line
tail that the server-command wrapper returns."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from ticklock.research.edge import config as cfg
from ticklock.research.edge.ensemble import ALGOS

SECTIONS = ("summary", "coverage", "baselines", "lag", "rank_all", "rank_5m", "rank_15m", "rank_1h",
            "fifths", "models", "rules", "cheap", "edges", "edges_wf", "algos", "gaps")


def _f(x: Any, nd: int = 1, pct: bool = False, sign: bool = False) -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "–"
    v = float(x) * (100 if pct else 1)
    return f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"


def _c(x: Any) -> str:
    """Dollars per contract → cents with a sign."""
    return _f(None if x is None else float(x) * 100, 1, sign=True) if x is not None else "–"


def _ts(s: int | None) -> str:
    return datetime.fromtimestamp(s, UTC).strftime("%m-%d %H:%M") if s else "–"


def _rule_name(r: dict[str, Any]) -> str:
    if r.get("edge") is not None:
        return f"edge≥{round(r['edge'] * 100)}c by {round(r['latest'] * 100)}% skip:{r['skip']}"
    mp = "any price" if r["max_price"] is None else f"≤{round(r['max_price'] * 100)}c"
    return f"p≥{round(r['bar'] * 100)}% {mp} by {round(r['latest'] * 100)}% skip:{r['skip']}"


def best_rules(rep: dict[str, Any]) -> dict[str, Any]:
    rules = [r for r in rep.get("rules", []) if r["source"] == "model"]
    out: dict[str, Any] = {"win": None, "win_floor": None, "profit": None, "cheap": None}
    for floor in (cfg.GATE_MIN_TRADES, 100, 30):
        pool = [r for r in rules if r["n"] >= floor]
        if pool:
            out["win"], out["win_floor"] = max(pool, key=lambda r: (r["right"], r["n"])), floor
            break
    gate = [r for r in rules if r.get("gate")]
    out["profit"] = max(gate, key=lambda r: r["ev_lo"]) if gate else None
    cheap = [r for r in rules if r["max_price"] is not None and r["max_price"] <= 0.65 and r["n"] >= 30]
    out["cheap"] = max(cheap, key=lambda r: (r["right"], r["n"])) if cheap else None
    return out


def _rule_sentence(r: dict[str, Any]) -> str:
    be = r["price"] + cfg.SLIPPAGE + cfg.THETA_TIER1 * (r["price"] + cfg.SLIPPAGE) * (1 - r["price"] - cfg.SLIPPAGE)
    return (f"{_rule_name(r)}: {r['n']} calls ({_f(r.get('per_day'), 0)}/day), right {_f(r['right'], 1, True)}% "
            f"(95% CI {_f(r['right_lo'], 1, True)}–{_f(r['right_hi'], 1, True)}%), quoted {_f(r['price'] * 100, 1)}c "
            f"(+{round(cfg.SLIPPAGE * 100)}c slippage), "
            f"break-even {_f(be * 100, 1)}%, EV {_c(r['ev'])}c per contract (CI {_c(r['ev_lo'])}…{_c(r['ev_hi'])}c) "
            f"→ {r['verdict'].upper()}"
            f"{f' · UNPROVEN (under {cfg.GATE_MIN_TRADES} calls)' if r['unproven'] else ''}")


def summary(rep: dict[str, Any]) -> list[str]:
    cov = rep.get("coverage", {})
    out = [f"EDGE RESEARCH — {rep.get('generated')}  (backtest on recorded live data; final-slice numbers are "
           f"out of sample; fees Θ={cfg.THETA_TIER1} and {round(cfg.SLIPPAGE * 100)}c slippage included)",
           f"Status: {rep.get('status')}",
           f"Data: {cov.get('markets', 0)} markets over {cov.get('days', 0)} days "
           f"({_ts(cov.get('first_open'))} → {_ts(cov.get('last_close'))} UTC)."]
    if rep.get("status") != "ok":
        return out
    te = [b for b in rep["baselines"] if b["scope"] == "test" and b["baseline"].startswith("a.") and b.get("n")]
    for b in te:
        if b["cp"] in (0.10, 0.50):
            out.append(f"Follow the price, {b['window']} at {round(b['cp'] * 100)}%: right {_f(b['right'], 1, True)}% "
                       f"(CI {_f(b['right_lo'], 1, True)}–{_f(b['right_hi'], 1, True)}) "
                       f"at {_f(b['price'] * 100, 1)}c, EV {_c(b['ev'])}c (CI {_c(b['ev_lo'])}…{_c(b['ev_hi'])}c), "
                       f"n={b['n']}")
    scr = [r for r in rep["screen"] if r["window"] == "all" and r.get("status") == "ok"]
    surv = [r["feature"] for r in scr if r["survives"]]
    out.append(f"Features: {len(scr)} measured; {len(surv)} add information beyond the price on the development "
               f"data after correcting for the number tried: {', '.join(surv) if surv else 'none'}.")
    comb = rep["combine"]
    mt = {(m["model"], m["window"]): m for m in rep["models_test"]}
    ch = mt.get((comb["chosen"], "all"), {})
    out.append(f"Model chosen walk-forward on the first 70%: {comb['chosen']}. On the final slice its log-loss gain over the "
               f"price-only fit is {_f(ch.get('gain_vs_price'), 1, sign=True)} (×1e-4; CI "
               f"{_f(ch.get('gain_lo'), 1, sign=True)}…{_f(ch.get('gain_hi'), 1, sign=True)}).")
    lo, hi = ch.get("gain_lo"), ch.get("gain_hi")
    if comb["chosen"] == "M0 price only":
        out.append("→ Nothing clearly improved on the price walk-forward, so the model IS the calibrated price.")
    elif not (isinstance(lo, float) and math.isfinite(lo) and isinstance(hi, float) and math.isfinite(hi)):
        out.append("→ The model could not be compared with the price out of sample (too few independent hours).")
    elif lo > 0:
        out.append("→ The model beats the price out of sample.")
    elif hi < 0:
        out.append("→ The model is WORSE than the price out of sample: the features that passed the screen on "
                   "older data pointed the wrong way on the newest data.")
    else:
        out.append("→ The model does NOT beat the price out of sample (the interval includes zero): the features "
                   "that passed the screen on older data did not hold up on the newest data.")
    n_rules = len(rep.get("rules", []))
    out.append(f"The 'best' rules below are picked from {n_rules} rules by looking at the final slice, so their "
               "intervals are optimistic: they describe, they are not candidates. Only the profit gate is corrected "
               "for the number tried.")
    br = best_rules(rep)
    if br["win"]:
        out.append(f"Best rule for win rate (≥{br['win_floor']} calls): " + _rule_sentence(br["win"]))
    else:
        out.append("Best rule for win rate: no rule made 30 calls on the final slice.")
    if br["cheap"]:
        out.append("Best rule that calls while cheap (≤65c): " + _rule_sentence(br["cheap"]))
    else:
        out.append("Calls while cheap (≤65c): no such rule made 30 calls — the model almost never disagrees "
                   "with a cheap price.")
    out.append("Best rule for profit: " + (_rule_sentence(br["profit"]) if br["profit"] else
               "NO RULE PASSED (needs ≥300 final-slice calls, EV interval above zero, false-discovery "
               "control and deflated Sharpe ≥ 0.95)."))
    ev = rep.get("ensemble_eval") or {}
    if ev.get("status") == "ok":
        e, pr = ev["ensemble"], ev["price"]
        out.append(f"Algorithm ensemble ({len(ALGOS)} algos, no price input), newest slice: right {_f(e['right'], 1, True)}% "
                   f"(CI {_f(e['right_lo'], 1, True)}–{_f(e['right_hi'], 1, True)}) vs the price "
                   f"{_f(pr['right'], 1, True)}% (CI {_f(pr['right_lo'], 1, True)}–{_f(pr['right_hi'], 1, True)}); "
                   f"following its side: EV {_c(e['ev'])}c (CI {_c(e['ev_lo'])}…{_c(e['ev_hi'])}c).")
    lk = rep["notes"].get("leak")
    if lk:
        out.append(f"Look-ahead self-check on {lk['markets']} real markets: "
                   f"{'no feature changed when the future was scrambled' if not lk['columns'] else 'LEAK in ' + ', '.join(lk['columns'])}.")
    return out


def coverage(rep: dict[str, Any]) -> list[str]:
    cov, notes = rep.get("coverage", {}), rep.get("notes", {})
    out = [f"markets listed {notes.get('markets_listed')} · trusted recording {notes.get('markets_trusted')} · "
           f"in dataset {cov.get('markets')} · rows {cov.get('rows')} · days {cov.get('days')}",
           f"clean recording starts {_ts(notes.get('first_clean'))} UTC · database session read-only: "
           f"{notes.get('db_read_only')} · run took {notes.get('seconds')} s · peak memory "
           f"{notes.get('peak_memory_mb')} MB",
           "window | markets | rows with a two-sided quote at 5% | 10% | 25% | 50%"]
    for hz, v in cov.get("by_window", {}).items():
        qd = v["quoted"]
        out.append(f"{hz} | {v['markets']} | " + " | ".join(str(qd[str(cp)]) for cp in cfg.CHECKPOINTS))
    out.append("slice | markets | window ends from → to (UTC)")
    for sp, v in cov.get("splits", {}).items():
        out.append(f"{sp} | {v['markets']} | {_ts(v['from'])} → {_ts(v['to'])}")
    perp = notes.get("perp", {})
    okp = sum(1 for v in perp.values() if str(v).startswith("ok"))
    out.append(f"Kraken perpetual candles: {okp} of {len(perp)} fetches ok" +
               (f" (e.g. {next(iter(perp.values()))})" if perp else ""))
    out.append(f"days built {notes.get('days_built')} · days from cache {notes.get('days_cached')}")
    fill = cov.get("feature_fill", {})
    low = sorted((v, k) for k, v in fill.items() if v < 0.9)
    out.append("features filled in under 90% of rows: " + (", ".join(f"{k} {round(v * 100)}%" for v, k in low) or "none"))
    return out


def baselines(rep: dict[str, Any]) -> list[str]:
    out = ["scope | window | at | baseline | n | right % (95% CI) | price paid c | EV c/contract (95% CI) | EV at Θ=0.0695"]
    for b in rep.get("baselines", []):
        if not b.get("n"):
            continue
        out.append(f"{b['scope']} | {b['window']} | {round(b['cp'] * 100)}% | {b['baseline']} | {b['n']} | "
                   f"{_f(b['right'], 1, True)} ({_f(b['right_lo'], 1, True)}–{_f(b['right_hi'], 1, True)}) | "
                   f"{_f(b['price'] * 100, 1)} | {_c(b['ev'])} ({_c(b['ev_lo'])}…{_c(b['ev_hi'])}) | {_c(b['ev_tier4'])}")
    return out


def lag(rep: dict[str, Any]) -> list[str]:
    out = ["How long the Polymarket mid takes to follow a move in spot (1-second resolution; correlation of "
           "1 s changes at each delay; descriptive, all clean data)."]
    for hz, v in rep.get("lag", {}).items():
        sw = v["share_within"]
        out.append(f"{hz}: {v['markets']} markets · strongest at {v['peak_lag_s']} s · share of the response within "
                   f"0 s {_f(sw.get('0'), 0, True)}%, 1 s {_f(sw.get('1'), 0, True)}%, 2 s {_f(sw.get('2'), 0, True)}%, "
                   f"5 s {_f(sw.get('5'), 0, True)}%, 10 s {_f(sw.get('10'), 0, True)}%")
        out.append("   delay s: " + " ".join(f"{i - 5}:{c:+.3f}" for i, c in enumerate(v["corr"])))
    return out


def rank(rep: dict[str, Any], window: str) -> list[str]:
    rows = [r for r in rep.get("screen", []) if r["window"] == window]
    ok = sorted([r for r in rows if r.get("status") == "ok"],
                key=lambda r: -(r["gain"] if math.isfinite(r.get("gain", float("nan"))) else -1e9))
    out = [f"Window {window}, development data only. gain = out-of-fold log-loss improvement over the price "
           "(×1e-4, + is better); z = strength beyond the price (clustered); FDR = passes false-discovery control; "
           "old/new = z in the older 60% / newer 40%; decay = z when the feature is 5/15/60 s old.",
           "# | feature | kind | n | gain ±se | z | FDR | old | new | sign holds | decay 5/15/60 | verdict"]
    for i, r in enumerate(ok, 1):
        verdict = ("ADDS" if r["survives"] else f"same as {r['alias_of']}" if r.get("alias_of") else
                   "unproven" if r["unproven"] else "nothing")
        kind = next((s["kind"] for s in rep["specs"] if s["name"] == r["feature"]), "")
        out.append(f"{i} | {r['feature']} | {kind} | {r['n']} | {_f(r['gain'], 1, sign=True)} ±{_f(r['gain_se'], 1)} | "
                   f"{_f(r['z'], 1, sign=True)} | {'y' if r['fdr'] else 'n'} | {_f(r['z_old'], 1, sign=True)} | "
                   f"{_f(r['z_new'], 1, sign=True)} | {'y' if r['sign_holds'] else 'n'} | "
                   f"{_f(r.get('z_lag5'), 1, sign=True)}/{_f(r.get('z_lag15'), 1, sign=True)}/"
                   f"{_f(r.get('z_lag60'), 1, sign=True)} | {verdict}")
    skipped = [r["feature"] for r in rows if r.get("status") != "ok"]
    if skipped:
        out.append("not measurable (too few rows): " + ", ".join(skipped))
    return out


def fifths(rep: dict[str, Any]) -> list[str]:
    rows = [r for r in rep.get("screen", []) if r["window"] == "all" and r.get("status") == "ok"]
    rows.sort(key=lambda r: -abs(r["z"]) if math.isfinite(r["z"]) else 0)
    out = ["Top 20 by |z|, all windows, development data. Each fifth of the feature (low → high): how often UP "
           "happened (for 'state' features: how often the favourite won) / what the price said, n per fifth.",
           "feature | fifth 1 … fifth 5 (happened%/priced% ±CI half-width)"]
    for r in rows[:20]:
        cells = [f"{_f(q['rate'], 0, True)}/{_f(q['priced'], 0, True)} ±{_f((q['hi'] - q['lo']) / 2, 0, True)}"
                 for q in r["fifths"]]
        out.append(f"{r['feature']} (n≈{r['fifths'][0]['n'] if r['fifths'] else 0}) | " + " | ".join(cells))
    return out


def models(rep: dict[str, Any]) -> list[str]:
    comb = rep.get("combine", {})
    out = [f"rows: {comb.get('n')} · features given to the logistic model: {comb.get('survivors') or 'none'}",
           f"settings chosen on the middle slice: {comb.get('settings')} · model chosen walk-forward: {comb.get('chosen')}",
           f"calibration maps (intercept, slope; 0 and 1 = left alone): {comb.get('calibration')}",
           "MIDDLE SLICE (used to choose settings) — model | log-loss | Brier | gain vs price ×1e-4 (CI)"]
    for m in comb.get("valid", []):
        out.append(f"{m['model']} | {_f(m['logloss'], 4)} | {_f(m['brier'], 4)} | "
                   f"{_f(m['gain_vs_price'], 1, sign=True)} ({_f(m['gain_lo'], 1, sign=True)}…{_f(m['gain_hi'], 1, sign=True)})")
    out.append("WALK-FORWARD over the first 70% (used to choose the model) — model | n | log-loss | "
               "gain vs price ×1e-4 (CI)")
    for m in comb.get("walk_forward", []):
        out.append(f"{m['model']} | {m['n']} | {_f(m['logloss'], 4)} | "
                   f"{_f(m['gain_vs_price'], 1, sign=True)} ({_f(m['gain_lo'], 1, sign=True)}…{_f(m['gain_hi'], 1, sign=True)})")
    out.append("FINAL SLICE — model | window | n | log-loss | Brier | gain vs price ×1e-4 (CI)")
    for m in rep.get("models_test", []):
        out.append(f"{m['model']} | {m['window']} | {m['n']} | {_f(m['logloss'], 4)} | {_f(m['brier'], 4)} | "
                   f"{_f(m['gain_vs_price'], 1, sign=True)} "
                   f"({_f(m['gain_lo'], 1, sign=True)}…{_f(m['gain_hi'], 1, sign=True)})")
    if comb.get("m1_coefs"):
        out.append("logistic coefficients per 1 sd: " + ", ".join(f"{k} {v:+.3f}" for k, v in comb["m1_coefs"].items()))
    if comb.get("m2_top"):
        out.append("boosted trees leaned most on: " + ", ".join(f"{n}" for n, _ in comb["m2_top"]))
    out.append("Calibration of the chosen model on the final slice — said % | right % (95% CI) | n")
    for b in rep.get("reliability", []):
        out.append(f"{_f(b['said'], 1, True)} | {_f(b['right'], 1, True)} ({_f(b['lo'], 1, True)}–{_f(b['hi'], 1, True)}) | {b['n']}")
    return out


def _rule_row(r: dict[str, Any]) -> str:
    coins = " ".join(f"{a}:{v['n']}/{_f(v.get('right'), 0, True)}" for a, v in (r.get("by_coin") or {}).items() if v["n"])
    wins = " ".join(f"{h}:{v['n']}/{_f(v.get('right'), 0, True)}/{_c(v.get('ev'))}" for h, v in (r.get("by_window") or {}).items() if v["n"])
    return (f"{r['source']} | {_rule_name(r)} | {r['n']} | {_f(r.get('per_day'), 0)} | {_f(r['right'], 1, True)} "
            f"({_f(r['right_lo'], 0, True)}–{_f(r['right_hi'], 0, True)}) | {_f(r['price'] * 100, 1)} | {_c(r['ev'])} "
            f"({_c(r['ev_lo'])}…{_c(r['ev_hi'])}) | {_c(r.get('ev_tier4'))} | {_c(r.get('ev_fill_1s_later'))} | "
            f"{r.get('worst_streak', '–')} | {'y' if r['fdr'] else 'n'}/{_f(r['dsr'], 2)} | {r['verdict']}"
            f"{' UNPROVEN' if r['unproven'] else ''} | {coins} | {wins}")


RULE_HEAD = ("source | rule | calls | /day | right % (CI) | quote c | EV c (CI) | EV Θ=0.0695 | EV filled 1 s later | "
             "worst losing streak | FDR/deflated Sharpe | verdict | by coin n/right% | by window n/right%/EV c "
             "(the by-coin and by-window cells are raw counts and shares, too small for an interval)")


def rules(rep: dict[str, Any]) -> list[str]:
    rs = rep.get("rules", [])
    live = [r for r in rs if r["n"] >= 30]
    out = [f"{len(rs)} rules tried on the final slice ({_f(rep.get('test_days'), 2)} days); {len(live)} made ≥30 "
           f"calls; {sum(1 for r in rs if r.get('gate'))} passed the gate; verdicts: " +
           ", ".join(f"{v} {sum(1 for r in live if r['verdict'] == v)}" for v in
                     ("profitable", "break-even (cannot tell from zero)", "loses money")),
           "Ranked by share right (rules with ≥100 calls; top 25).", RULE_HEAD]
    top = sorted([r for r in rs if r["n"] >= 100], key=lambda r: (-r["right"], -r["n"]))[:25]
    out += [_rule_row(r) for r in top]
    return out


def edges(rep: dict[str, Any]) -> list[str]:
    rs = [r for r in rep.get("rules", []) if r.get("edge") is not None and r["source"] == "model"]
    out = ["Edge rules (D64): buy the model's side when its probability beats the cost + slippage + fee by "
           "the edge, first time by the checkpoint.", RULE_HEAD]
    for r in sorted(rs, key=lambda r: (r["edge"], r["latest"], r["skip"])):
        out.append(_rule_row(r) if r["n"] else f"{r['source']} | {_rule_name(r)} | 0 calls")
    return out


def edges_wf(rep: dict[str, Any]) -> list[str]:
    rs = rep.get("edge_rules_wf") or []
    out = ["Edge rules on the walk-forward period (D64): the same rules on the earlier weeks, each block predicted "
           "by M1 fitted only on blocks before it (the feature screen and M1's penalty did use this period, so "
           "this is a second sample, not a clean holdout). Not in the multiple-testing family.", RULE_HEAD]
    for r in sorted(rs, key=lambda r: (r["edge"], r["latest"], r["skip"])):
        out.append(_rule_row(r) if r["n"] else f"{r['source']} | {_rule_name(r)} | 0 calls")
    return out


def cheap(rep: dict[str, Any]) -> list[str]:
    rs = [r for r in rep.get("rules", []) if r["max_price"] is not None and r["max_price"] <= 0.65 and r["skip"] == "none"]
    out = ["Rules that only call while the called side is cheap (≤55c or ≤65c), no skip filter — every one, "
           "model and price-as-model.", RULE_HEAD]
    for r in sorted(rs, key=lambda r: (r["source"], r["max_price"], r["bar"], r["latest"])):
        out.append(_rule_row(r) if r["n"] else f"{r['source']} | {_rule_name(r)} | 0 calls")
    return out


def algos(rep: dict[str, Any]) -> list[str]:
    from ticklock.research.edge.ensemble import report_lines
    return report_lines(rep.get("ensemble_eval"))


def gaps(rep: dict[str, Any]) -> list[str]:
    out = ["Not computable from what is recorded today:"]
    out += [f"- [{g['group']}] {g['what']} — {g['why']}" for g in rep.get("not_recorded", [])]
    out.append("UNPROVEN whatever they show (history too short):")
    days = rep.get("coverage", {}).get("days", 0)
    for name, need in cfg.NEEDS_DAYS.items():
        out.append(f"- {name}: needs about {need} days, have {days}")
    for hz, v in rep.get("coverage", {}).get("by_window", {}).items():
        if v["markets"] < 1000:
            out.append(f"- everything on the {hz} window: {v['markets']} markets so far (thin under ~1,000)")
    return out


def section(rep: dict[str, Any], name: str) -> list[str]:
    if name == "summary":
        return summary(rep)
    if name.startswith("rank_"):
        return rank(rep, name[5:])
    fn = {"edges": edges, "edges_wf": edges_wf, "coverage": coverage, "baselines": baselines, "lag": lag, "fifths": fifths, "models": models,
          "rules": rules, "cheap": cheap, "gaps": gaps, "algos": algos}.get(name)
    if fn is None:
        return [f"unknown section {name}; one of {', '.join(SECTIONS)}"]
    stamp = f"[report generated {rep.get('generated')} · code {rep.get('notes', {}).get('cache_version')}]"
    if name not in ("coverage", "gaps", "lag", "algos") and rep.get("status") != "ok":
        return [stamp, f"not available: {rep.get('status')}"]
    return [stamp, *fn(rep)]


def render(rep: dict[str, Any]) -> str:
    out: list[str] = []
    for s in SECTIONS:
        out += [f"## {s}", "", "```", *section(rep, s), "```", ""]
    return "\n".join(out)
