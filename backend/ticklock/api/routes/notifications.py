"""In-app notifications (the bell): admin alerts, announcements, mentions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import desc, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api import security as sec
from ticklock.api.deps import Auth, csrf, db, require_user
from ticklock.db import models as m

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _audiences(auth: Auth) -> list[str]:
    aud = ["all", f"user:{auth.user.id}"]
    if sec.role_at_least(auth.user.role, "admin"):
        aud.append("admins")
    if sec.role_at_least(auth.user.role, "moderator"):
        aud.append("mods")
    return aud


@router.get("")
async def notifications(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.Notification).where(m.Notification.audience.in_(_audiences(auth)))
                                  .order_by(desc(m.Notification.ts)).limit(40))).scalars().all()
    read = set((await session.execute(select(m.NotificationRead.notification_id).where(
        m.NotificationRead.user_id == auth.user.id, m.NotificationRead.notification_id.in_([r.id for r in rows])))).scalars())
    out = [{"id": r.id, "ts": r.ts.isoformat(), "kind": r.kind, "title": r.title, "body": r.body, "link": r.link,
            "read": r.id in read} for r in rows]
    return {"notifications": out, "unread": sum(1 for n in out if not n["read"])}


@router.post("/read", dependencies=[Depends(csrf)])
async def mark_read(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, int]:
    ids = (await session.execute(select(m.Notification.id).where(
        m.Notification.audience.in_(_audiences(auth)),
        or_(m.Notification.id.not_in(select(m.NotificationRead.notification_id).where(
            m.NotificationRead.user_id == auth.user.id)))).order_by(desc(m.Notification.ts)).limit(200))).scalars().all()
    if ids:
        await session.execute(pg_insert(m.NotificationRead).values(
            [{"notification_id": i, "user_id": auth.user.id} for i in ids]).on_conflict_do_nothing())
    return {"marked": len(ids)}
