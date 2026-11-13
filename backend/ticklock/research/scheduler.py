"""Research container: a quick backfill at start, the full job nightly (07:00 UTC),
and on demand when the dashboard sets the Redis key ticklock:research:run."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from ticklock import events
from ticklock.api.state import db_event_sink, redis
from ticklock.research.backfill import run_backfill
from ticklock.research.calls_backfill import backfill_call_records
from ticklock.research.edge.schedule import run_edge_job
from ticklock.research.jobs import recover_stale, run_next
from ticklock.research.nightly import run_nightly

log = logging.getLogger("ticklock.research")
RUN_KEY = "ticklock:research:run"
STATUS_KEY = "ticklock:research:status"
EDGE_STATUS_KEY = "ticklock:research:edge:status"


def next_run(now: datetime, hour: int = 7) -> datetime:
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


async def edge_rerun() -> dict[str, str]:
    """After the nightly job: rebuild the edge research report from the newest recordings
    (read-only; finished days are cached). A failure is logged, never raised."""
    try:
        res = await run_edge_job()
    except Exception as exc:
        log.exception("edge research re-run failed to run")
        res = {"status": "failed", "summary": str(exc)}
    if res["status"] == "ok":
        log.info("edge research re-run ok:\n%s", res["summary"])
    else:
        try:
            await events.emit("SYSTEM", "WARN", f"Edge research re-run {res['status']}",
                              reason=res["summary"][:500], fix="Press 'Edge research (read-only)' and read its log.")
        except Exception:
            log.exception("could not record the edge research warning")
    try:
        await redis().set(EDGE_STATUS_KEY, f"{datetime.now(UTC).isoformat()} {res['status']}", ex=7 * 86400)
    except Exception as exc:
        log.debug("status write failed: %s", exc)
    return res


async def main() -> None:
    events.configure_logging()
    events.register_sink(db_event_sink)
    await asyncio.sleep(60)          # let the engine and API settle first
    try:
        res = await run_backfill(quick=True)
        log.info("startup backfill: %s", res)
    except Exception:
        log.exception("startup backfill failed")
    try:
        await backfill_call_records()
    except Exception:
        log.exception("call-ledger backfill failed")
    try:
        await recover_stale()
    except Exception:
        log.exception("backtest queue recovery failed")
    due = next_run(datetime.now(UTC))
    edge_task: asyncio.Task[dict[str, str]] | None = None
    while True:
        try:
            while await run_next():        # dashboard backtests first: they're quick and someone is waiting
                pass
        except Exception:
            log.exception("backtest job runner failed")
        now = datetime.now(UTC)
        manual = False
        try:
            manual = bool(await redis().getdel(RUN_KEY))
        except Exception as exc:
            log.debug("redis check failed: %s", exc)
        if manual or now >= due:
            try:
                await redis().set(STATUS_KEY, f"running since {now.isoformat()}", ex=6 * 3600)
            except Exception as exc:
                log.debug("status write failed: %s", exc)
            report = await run_nightly()
            try:
                await redis().set(STATUS_KEY, f"last run {datetime.now(UTC).isoformat()}: "
                                  f"{report.get('result') or report.get('error') or 'done'}", ex=7 * 86400)
            except Exception as exc:
                log.debug("status write failed: %s", exc)
            due = next_run(datetime.now(UTC))
            # in the background: quick backtests from the dashboard keep running meanwhile
            if not manual and (edge_task is None or edge_task.done()):
                edge_task = asyncio.create_task(edge_rerun())
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
