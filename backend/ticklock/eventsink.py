"""Where events go after `events.emit`: the database, admin notifications and the live log view.

Shared by the Engine and the API so both behave the same. A notification is raised for
problems an admin should see (ERROR/CRITICAL, risk warnings, live trades), de-duplicated
so a flapping feed doesn't flood the bell.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from ticklock import events
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.store import insert_event

log = logging.getLogger(__name__)

Publish = Callable[[str, Any], Awaitable[None]]
DEDUPE = timedelta(minutes=10)


def notify_worthy(rec: events.EventRecord) -> bool:
    if rec.severity in ("ERROR", "CRITICAL"):
        return True
    if rec.category == "RISK" and rec.severity == "WARN":
        return True
    return rec.category == "TRADE" and (rec.data or {}).get("mode") == "live"


def event_payload(rec: events.EventRecord) -> dict[str, Any]:
    row = rec.to_row()
    row["ts"] = rec.ts.isoformat()
    return row


async def store_and_notify(rec: events.EventRecord, publish: Publish | None = None) -> None:
    notify = notify_worthy(rec)
    created = False
    try:
        async with session_scope() as s:
            await insert_event(s, rec)
            if notify:
                since = datetime.now(UTC) - DEDUPE
                dup = (await s.execute(select(func.count()).select_from(m.Notification).where(
                    m.Notification.title == rec.summary[:200], m.Notification.ts >= since))).scalar_one()
                if not dup:
                    s.add(m.Notification(audience="admins", kind=rec.category.lower(), title=rec.summary[:200],
                                         body=(rec.reason or rec.fix or "")[:500], link=f"/admin/logs/{rec.id}",
                                         event_id=rec.id))
                    created = True
    except Exception as exc:
        log.error("event write failed: %s", exc)
    if publish is None:
        return
    try:
        await publish("event", event_payload(rec))
        if created:
            await publish("notice", {"title": rec.summary[:200], "link": f"/admin/logs/{rec.id}",
                                     "severity": rec.severity})
    except Exception as exc:
        log.warning("event publish failed: %s", exc)
