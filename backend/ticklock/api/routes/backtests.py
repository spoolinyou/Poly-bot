"""Quick backtests from the dashboard (admin): queue a job, the research container runs it."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, csrf, db, require_role
from ticklock.config_schema import RuntimeSettings
from ticklock.db import models as m

router = APIRouter(prefix="/api/backtests", tags=["backtests"])
admin = require_role("admin")
MAX_ACTIVE = 2


class JobIn(BaseModel):
    kind: Literal["compare", "sweep", "squawk"] = "compare"
    settings: dict[str, Any] | None = None           # candidate; None = the live settings
    days: int = Field(7, ge=1, le=30)
    horizons: list[str] | None = None
    label: str = Field("", max_length=80)
    # SquawkBot (kind "squawk"): an optional date range inside the last `days`, and the fee basis of the headline
    date_from: date | None = None
    date_to: date | None = None
    conservative: bool = True            # headline at the higher of each market's Θ and 0.095 (D64)


def _brief(j: m.BacktestJob) -> dict[str, Any]:
    r = j.result or {}
    return {"id": j.id, "kind": (j.params or {}).get("kind", "compare"), "label": j.label, "status": j.status,
            "created_at": j.created_at.isoformat(), "created_by": j.created_by,
            "finished_at": j.finished_at.isoformat() if j.finished_at else None, "error": j.error,
            "n_markets": r.get("n_markets") or r.get("n_dev"), "elapsed_s": r.get("elapsed_s"),
            "days": (j.params or {}).get("days")}


@router.post("", dependencies=[Depends(csrf)])
async def create(body: JobIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    if body.settings is not None:
        try:
            RuntimeSettings.model_validate(body.settings)
        except ValidationError as exc:
            msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:6]]
            raise HTTPException(400, "Settings not valid — " + "; ".join(msgs)) from exc
    if body.horizons and any(h not in {"5m", "15m", "1h", "4h", "1d"} for h in body.horizons):
        raise HTTPException(400, "unknown window")
    if body.date_from and body.date_to and body.date_from > body.date_to:
        raise HTTPException(400, "date_from is after date_to")
    active = (await session.execute(select(func.count()).select_from(m.BacktestJob).where(
        m.BacktestJob.status.in_(("queued", "running"))))).scalar_one()
    if active >= MAX_ACTIVE:
        raise HTTPException(429, "Two backtests are already queued or running — wait for one to finish.")
    job = m.BacktestJob(created_by=auth.actor, label=body.label, status="queued",
                        params=body.model_dump(mode="json"))
    session.add(job)
    await session.flush()
    return {"id": job.id, "status": job.status}


@router.get("")
async def list_jobs(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.BacktestJob).order_by(desc(m.BacktestJob.created_at)).limit(20))).scalars()
    return {"jobs": [_brief(j) for j in rows]}


@router.get("/{job_id}")
async def get_job(job_id: int, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    j = await session.get(m.BacktestJob, job_id)
    if j is None:
        raise HTTPException(404, "no such backtest")
    return {**_brief(j), "params": j.params, "result": j.result}
