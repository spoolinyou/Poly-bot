"""Nightly re-run of the edge research from the research container.

Runs as a separate, niced process with a time limit so a slow or failing run can never hold up
the nightly gates or the dashboard's quick backtests. The job itself opens a read-only database
session; its only outputs are files under the data directory (report.md, report.json, dataset).
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence

log = logging.getLogger("ticklock.research")
DEFAULT_CMD = (sys.executable, "-m", "ticklock.research.edge", "run")


async def run_edge_job(cmd: Sequence[str] = DEFAULT_CMD, timeout_s: float = 3 * 3600) -> dict[str, str]:
    """Returns {"status": ok | failed | timeout, "summary": first lines of the report or the error tail}."""
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        return {"status": "failed", "summary": f"could not start: {exc}"}
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return {"status": "timeout", "summary": f"stopped after {int(timeout_s)} s"}
    text = out.decode(errors="replace")
    if proc.returncode == 0 and "EDGE_RUN_OK" in text:
        return {"status": "ok", "summary": "\n".join(text.splitlines()[:12])[:2000]}
    if proc.returncode == 0 and "EDGE_RUN_INCOMPLETE" in text:
        return {"status": "incomplete", "summary": "\n".join(text.splitlines()[:6])[:2000]}
    if proc.returncode == 3 and "EDGE_RUN_BUSY" in text:
        return {"status": "busy", "summary": "another run (the button) was in progress; skipped"}
    tail = (err.decode(errors="replace") or text).strip().splitlines()[-6:]
    return {"status": "failed", "summary": "\n".join(tail)[:2000]}
