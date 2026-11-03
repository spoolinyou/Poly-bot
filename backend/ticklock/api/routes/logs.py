"""Structured logs: filter, search, permalink, related entries by trace, export, daily digest."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, db, require_role
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.settings import get_settings
from ticklock.store import event_row_dict

router = APIRouter(prefix="/api/logs", tags=["logs"])
admin = require_role("admin")


def _query(severity: str, category: str, label: str, q: str, trace_id: str, since: str, before: str) -> Any:
    stmt = select(m.Event)
    if severity:
        stmt = stmt.where(m.Event.severity.in_([s.strip().upper() for s in severity.split(",")]))
    if category:
        stmt = stmt.where(m.Event.category.in_([c.strip().upper() for c in category.split(",")]))
    if label:
        stmt = stmt.where(m.Event.label == label.upper())
    if trace_id:
        stmt = stmt.where(m.Event.trace_id == trace_id.strip())
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(m.Event.summary.ilike(like), m.Event.reason.ilike(like), m.Event.actor.ilike(like)))
    if since:
        try:
            stmt = stmt.where(m.Event.ts >= datetime.fromisoformat(since))
        except ValueError as exc:
            raise HTTPException(400, "since must be an ISO date/time") from exc
    if before:
        stmt = stmt.where(m.Event.id < before)
    return stmt


@router.get("")
async def logs(severity: str = "", category: str = "", label: str = "", q: str = "", trace_id: str = "",
               since: str = "", before: str = "", limit: int = Query(100, ge=1, le=500),
               auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(_query(severity, category, label, q, trace_id, since, before)
                                  .order_by(desc(m.Event.id)).limit(limit))).scalars().all()
    return {"events": [event_row_dict(e) for e in rows], "next_before": rows[-1].id if len(rows) == limit else None}


@router.get("/digest")
async def digest(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(hours=24)
    sev = dict((await session.execute(select(m.Event.severity, func.count()).where(m.Event.ts >= since)
                                      .group_by(m.Event.severity))).all())
    cat = dict((await session.execute(select(m.Event.category, func.count()).where(m.Event.ts >= since)
                                      .group_by(m.Event.category))).all())
    top = (await session.execute(select(m.Event.summary, func.count(), func.max(m.Event.ts), func.max(m.Event.id))
                                 .where(m.Event.ts >= since, m.Event.label == "FAULT")
                                 .group_by(m.Event.summary).order_by(desc(func.count())).limit(8))).all()
    return {"since": since.isoformat(), "by_severity": {k: int(v) for k, v in sev.items()},
            "by_category": {k: int(v) for k, v in cat.items()},
            "top_faults": [{"summary": s, "n": int(n), "last": last.isoformat(), "id": eid} for s, n, last, eid in top]}


@router.get("/export")
async def export(severity: str = "", category: str = "", label: str = "", q: str = "", trace_id: str = "",
                 since: str = "", auth: Auth = Depends(admin)) -> StreamingResponse:
    stmt = _query(severity, category, label, q, trace_id, since, "").order_by(desc(m.Event.id)).limit(20_000)

    async def gen() -> AsyncIterator[bytes]:
        async with session_scope() as s:
            for e in (await s.execute(stmt)).scalars():
                yield (json.dumps(event_row_dict(e), default=str) + "\n").encode()

    name = f"ticklock-logs-{datetime.now(UTC):%Y%m%dT%H%M}.jsonl"
    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


def code_links(e: m.Event) -> dict[str, str]:
    repo = get_settings().repo_url.rstrip("/")
    ref = e.commit if e.commit and e.commit != "unknown" else "main"
    out: dict[str, str] = {}
    if e.code_location and ":" in e.code_location and "/" in e.code_location:
        path, line = e.code_location.rsplit(":", 1)
        out["file"] = f"{repo}/blob/{ref}/{path}#L{line}"
    if e.commit and e.commit != "unknown":
        out["commit"] = f"{repo}/commit/{e.commit}"
    return out


@router.get("/{eid}")
async def log_entry(eid: str, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    e = await session.get(m.Event, eid)
    if e is None:
        raise HTTPException(404, "Log entry not found (entries older than the retention window are removed).")
    related: list[m.Event] = []
    if e.trace_id:
        related = list((await session.execute(select(m.Event).where(m.Event.trace_id == e.trace_id, m.Event.id != e.id)
                                              .order_by(m.Event.id).limit(50))).scalars().all())
    return {"event": event_row_dict(e), "related": [event_row_dict(r) for r in related], "links": code_links(e)}
