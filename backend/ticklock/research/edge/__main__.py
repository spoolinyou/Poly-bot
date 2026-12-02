"""CLI: `python -m ticklock.research.edge run|show|dips|flips|audit|exits|squawk|selftest`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from ticklock.research.edge import report

DEFAULT_OUT = "/var/lib/ticklock/data/edge"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ticklock.research.edge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="build the dataset (finished days are cached) and the report")
    r.add_argument("--out", default=DEFAULT_OUT)
    r.add_argument("--days", type=int, default=30)
    r.add_argument("--no-perp", action="store_true", help="don't fetch Kraken perpetual candles")
    r.add_argument("--rebuild", action="store_true", help="ignore cached days")
    s = sub.add_parser("show", help="print one report section")
    s.add_argument("section", choices=report.SECTIONS)
    s.add_argument("--out", default=DEFAULT_OUT)
    d = sub.add_parser("dips", help="after a call: how often the called side gets cheaper before the close")
    d.add_argument("--out", default=DEFAULT_OUT)
    d.add_argument("--days", type=int, default=30)
    d.add_argument("--show", choices=["5m", "15m", "1h", "5m-model", "5m-price", "flip"], default=None,
                   help="print one window length's table from the last saved run instead of running")
    fl = sub.add_parser("flips", help="anti-flip settings replayed over recorded markets (D62)")
    fl.add_argument("--out", default=DEFAULT_OUT)
    fl.add_argument("--days", type=int, default=7)
    fl.add_argument("--show", action="store_true", help="print the last saved run instead of running")
    au = sub.add_parser("audit", help="paper trades re-priced from the recorded books (D64)")
    au.add_argument("--days", type=int, default=30)
    ex = sub.add_parser("exits", help="buy at the call, sell early: replayed on recorded markets, train/test (D64)")
    ex.add_argument("--out", default=DEFAULT_OUT)
    ex.add_argument("--days", type=int, default=14)
    q = sub.add_parser("squawk", help="SquawkBot backtest on the recorded books (D66): holdout P&L, optional sweep")
    q.add_argument("--out", default=DEFAULT_OUT)
    q.add_argument("--days", type=int, default=30)
    q.add_argument("--sweep", action="store_true", help="sweep the research grid on the in-sample slice, then "
                                                         "judge each pick once on the holdout")
    q.add_argument("--show", action="store_true", help="print the last saved report instead of running")
    sub.add_parser("selftest", help="run the pipeline on simulated markets (no database)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stderr)
    if a.cmd == "run":
        from ticklock.research.edge import pipeline
        try:
            rep = pipeline.main_run(a.out, a.days, not a.no_perp, a.rebuild)
        except pipeline.AlreadyRunning as exc:
            print(f"EDGE_RUN_BUSY: {exc}")
            return 3
        print("\n".join(report.section(rep, "summary")))
        # OK only when the whole analysis ran. Too little data is not a failure, but it is not a result either.
        print("EDGE_RUN_OK" if rep.get("status") == "ok" else f"EDGE_RUN_INCOMPLETE: {rep.get('status')}")
        return 0
    if a.cmd == "dips":
        from ticklock.research.edge import dips
        if a.show:
            f = Path(a.out) / "dips.json"
            if not f.exists():
                print("no dips run yet")
                return 1
            rep = json.loads(f.read_text())
            if a.show == "flip":
                print("\n".join(dips.flip_lines(rep)))
                return 0
            hz, _, kinds = a.show.partition("-")
            print("\n".join(dips.table_lines(rep, hz, kinds or "all")))
            return 0
        rep = dips.main_run(a.out, a.days)
        print("\n".join(dips.report_lines(rep)[:6]))
        print("EDGE_DIPS_OK" if rep.get("rows") else "EDGE_DIPS_EMPTY")
        return 0
    if a.cmd == "squawk":
        import asyncio

        from ticklock.research import squawk_sim
        f = Path(a.out) / "squawk.json"
        if a.show:
            if not f.exists():
                print("no SquawkBot backtest yet")
                return 1
            print(squawk_sim.text_report(json.loads(f.read_text())))
            return 0
        rep = asyncio.run(squawk_sim.cli_run(days=a.days, sweep=a.sweep))
        Path(a.out).mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(rep, default=str))
        print(squawk_sim.text_report(rep))
        n = sum(st["holdout"]["headline"]["n"] for st in rep["strategies"].values())
        print("SQUAWK_SIM_OK" if n else "SQUAWK_SIM_EMPTY")
        return 0
    if a.cmd == "exits":
        from ticklock.research import exitsim
        rep = exitsim.main_run(a.out, a.days)
        done = rep.get("status") in ("ok", "partial")
        print("\n".join(exitsim.table_lines(rep)) if done else "no recorded markets")
        print("EDGE_EXITS_OK" if done else "EDGE_EXITS_EMPTY")
        return 0
    if a.cmd == "audit":
        import asyncio

        from ticklock.research.edge import paperaudit
        from ticklock.research.edge.loader import read_only_engine

        async def go() -> dict:
            eng = read_only_engine()
            try:
                async with eng.connect() as conn:
                    return await paperaudit.run(conn, a.days)
            finally:
                await eng.dispose()
        rep = asyncio.run(go())
        print("\n".join(paperaudit.table_lines(rep)))
        print("EDGE_AUDIT_OK" if rep.get("status") == "ok" else "EDGE_AUDIT_EMPTY")
        return 0
    if a.cmd == "flips":
        from ticklock.research import flipstudy
        if a.show:
            ff = Path(a.out) / "flips.json"
            if not ff.exists():
                print("no flip study run yet")
                return 1
            print("\n".join(flipstudy.table_lines(json.loads(ff.read_text()))))
            return 0
        rep = flipstudy.main_run(a.out, a.days)
        done = rep.get("status") in ("ok", "partial")
        print("\n".join(flipstudy.table_lines(rep)) if done else "no recorded markets")
        if rep.get("status") == "partial":
            print(f"PARTIAL: {rep.get('days')} of {rep.get('days_asked')} days so far; run again to add the rest")
        print("EDGE_FLIPS_OK" if done else "EDGE_FLIPS_EMPTY")
        return 0
    if a.cmd == "show":
        f = Path(a.out) / "report.json"
        if not f.exists():
            print("no report yet: run the job first")
            return 1
        print("\n".join(report.section(json.loads(f.read_text()), a.section)))
        return 0
    from ticklock.research.edge import selftest
    return selftest.main()


if __name__ == "__main__":
    raise SystemExit(main())
