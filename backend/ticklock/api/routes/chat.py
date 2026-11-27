"""Members chat (Discord-style) with moderation and anti-scam checks.

Text is untrusted: cleaned and checked by ticklock.chat_safety, stored as plain text and
rendered by the dashboard as text nodes. Images are re-encoded by Pillow (metadata dropped).
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import secrets
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import chat_safety, events
from ticklock.api import security as sec
from ticklock.api.deps import Auth, csrf, db, rate_limit, require_role, require_user
from ticklock.api.state import publish, redis
from ticklock.db import models as m
from ticklock.settings import get_settings

log = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])
mod_only = require_role("moderator")
EMOJI = {"👍", "🔥", "🎯", "😂", "👀", "❤️", "🚀", "✅", "❌", "🤔"}
MAX_UPLOAD = 5 * 1024 * 1024
MAX_SIDE = 4096


class PostIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    reply_to: int | None = None
    upload_id: str | None = Field(None, max_length=40)


class EditIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class ReactIn(BaseModel):
    emoji: str = Field(max_length=16)


class ReportIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


class ReadIn(BaseModel):
    last_id: int


class ModIn(BaseModel):
    reason: str = Field("", max_length=300)
    minutes: int = Field(60, ge=1, le=60 * 24 * 365)
    message_id: int | None = None


class ReportAction(BaseModel):
    action: str = Field(pattern="^(dismiss|delete_message|resolve)$")


class FilterIn(BaseModel):
    kind: str = Field(pattern="^(word|domain|regex)$")
    pattern: str = Field(min_length=2, max_length=200)
    action: str = Field("block", pattern="^(block|flag)$")


class ChannelIn(BaseModel):
    slowmode_s: int | None = Field(None, ge=0, le=3600)
    read_only: bool | None = None


def upload_dir() -> Path:
    p = Path(get_settings().uploads_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _staff(role: str) -> bool:
    return sec.role_at_least(role, "moderator")


def can_post(user: m.User, ch: m.ChatChannel) -> bool:
    if user.banned or not user.is_active:
        return False
    if user.muted_until and user.muted_until > datetime.now(UTC):
        return False
    return not ch.read_only or _staff(user.role)


async def _channel(session: AsyncSession, slug: str) -> m.ChatChannel:
    ch = (await session.execute(select(m.ChatChannel).where(m.ChatChannel.slug == slug))).scalar_one_or_none()
    if ch is None:
        raise HTTPException(404, "No such channel.")
    return ch


async def serialize(session: AsyncSession, msgs: list[m.ChatMessage], me: int) -> list[dict[str, Any]]:
    if not msgs:
        return []
    ids = [x.id for x in msgs]
    users = {u.id: u for u in (await session.execute(select(m.User).where(
        m.User.id.in_({x.user_id for x in msgs if x.user_id})))).scalars()}
    reacts: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for r in (await session.execute(select(m.ChatReaction).where(m.ChatReaction.message_id.in_(ids)))).scalars():
        reacts[r.message_id][r.emoji].append(r.user_id)
    parent_ids = {x.reply_to for x in msgs if x.reply_to}
    parents = {p.id: p for p in (await session.execute(select(m.ChatMessage).where(m.ChatMessage.id.in_(parent_ids)))).scalars()} \
        if parent_ids else {}
    pusers = {u.id: u for u in (await session.execute(select(m.User).where(
        m.User.id.in_({p.user_id for p in parents.values() if p.user_id})))).scalars()} if parents else {}
    chans = {c.id: c.slug for c in (await session.execute(select(m.ChatChannel))).scalars()}
    uploads = {u.id: u for u in (await session.execute(select(m.Upload).where(
        m.Upload.id.in_({x.image_id for x in msgs if x.image_id})))).scalars()} if any(x.image_id for x in msgs) else {}
    out = []
    for x in msgs:
        u = users.get(x.user_id) if x.user_id else None
        author = {"id": u.id, "name": u.display_name, "role": u.role, "staff_badge": u.staff_badge} if u else \
            {"id": 0, "name": get_settings().engine_name, "role": "bot", "staff_badge": True}
        p = parents.get(x.reply_to) if x.reply_to else None
        verdict = chat_safety.check(x.body) if not x.deleted else None
        up = uploads.get(x.image_id) if x.image_id else None
        out.append({
            "id": x.id, "channel": chans.get(x.channel_id, ""), "user": author,
            "body": "" if x.deleted else x.body, "created_at": x.created_at.isoformat(),
            "edited_at": x.edited_at.isoformat() if x.edited_at else None, "deleted": x.deleted, "pinned": x.pinned,
            "reply_to": {"id": p.id, "user": pusers[p.user_id].display_name if p.user_id in pusers else get_settings().engine_name,
                         "body": "(deleted)" if p.deleted else p.body[:140]} if p else None,
            "reactions": [{"emoji": e, "count": len(us), "me": me in us} for e, us in reacts[x.id].items()],
            "attachments": [{"id": up.id, "url": f"/api/chat/uploads/{up.id}", "w": up.width, "h": up.height}]
            if up and not x.deleted else [],
            "links": verdict.links if verdict else [],
        })
    return out


async def _broadcast(session: AsyncSession, ch: m.ChatChannel, msg: m.ChatMessage, event: str, me: int) -> dict[str, Any]:
    data = (await serialize(session, [msg], me))[0]
    data["reactions"] = [{**r, "me": False} for r in data["reactions"]]      # "me" is per viewer
    try:
        await publish("chat", {"channel": ch.slug, "event": event, "message": data})
    except Exception as exc:     # the message is saved; viewers see it on their next load
        log.warning("chat broadcast failed: %s", exc)
    return data


# ---------------------------------------------------------------- channels and messages
@router.get("/api/chat/channels")
async def channels(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.ChatChannel).order_by(m.ChatChannel.position, m.ChatChannel.id))).scalars().all()
    read = await redis().hgetall(f"ticklock:chat:read:{auth.user.id}")
    out = []
    for c in rows:
        last = int(read.get(c.slug, 0) or 0)
        unread = (await session.execute(select(func.count()).select_from(m.ChatMessage).where(
            m.ChatMessage.channel_id == c.id, m.ChatMessage.id > last, m.ChatMessage.deleted.is_(False)))).scalar_one()
        out.append({"slug": c.slug, "name": c.name, "description": c.topic, "read_only": c.read_only,
                    "slowmode_s": c.slow_mode_s, "unread": min(int(unread), 99), "can_post": can_post(auth.user, c)})
    return {"channels": out}


@router.get("/api/chat/{slug}/messages")
async def messages(slug: str, before: int | None = None, limit: int = Query(50, ge=1, le=100),
                   auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    ch = await _channel(session, slug)
    q = select(m.ChatMessage).where(m.ChatMessage.channel_id == ch.id)
    if before:
        q = q.where(m.ChatMessage.id < before)
    rows = list((await session.execute(q.order_by(desc(m.ChatMessage.id)).limit(limit + 1))).scalars().all())
    more = len(rows) > limit
    rows = list(reversed(rows[:limit]))
    pins = list((await session.execute(select(m.ChatMessage).where(
        m.ChatMessage.channel_id == ch.id, m.ChatMessage.pinned.is_(True), m.ChatMessage.deleted.is_(False))
        .order_by(desc(m.ChatMessage.id)).limit(20))).scalars().all())
    return {"messages": await serialize(session, rows, auth.user.id), "pins": await serialize(session, pins, auth.user.id),
            "has_more": more}


@router.post("/api/chat/{slug}/read", dependencies=[Depends(csrf)])
async def mark_read(slug: str, body: ReadIn, auth: Auth = Depends(require_user)) -> dict[str, bool]:
    await redis().hset(f"ticklock:chat:read:{auth.user.id}", slug, str(body.last_id))
    return {"ok": True}


async def _filters(session: AsyncSession) -> list[tuple[str, str, str]]:
    return [(f.kind, f.pattern, f.action) for f in (await session.execute(select(m.ChatFilter))).scalars()]


async def _mentions(session: AsyncSession, text: str, author: m.User, ch: m.ChatChannel, msg_id: int) -> list[int]:
    names = {n.lower() for n in re.findall(r"@([\w.-]{2,40})", text)}
    if not names:
        return []
    users = (await session.execute(select(m.User).where(func.lower(m.User.display_name).in_(names),
                                                        m.User.is_active.is_(True)))).scalars().all()
    for u in users:
        if u.id != author.id:
            session.add(m.Notification(audience=f"user:{u.id}", kind="mention", title=f"{author.display_name} mentioned you in #{ch.name}",
                                       body=text[:200], link=f"/chat/{ch.slug}"))
    return [u.id for u in users]


async def _auto_report(session: AsyncSession, msg: m.ChatMessage, flags: list[str]) -> None:
    session.add(m.ChatReport(message_id=msg.id, reporter_id=msg.user_id or 0, reason="auto: " + ", ".join(flags)[:280]))
    session.add(m.Notification(audience="mods", kind="report", title="Chat message flagged for review",
                               body=msg.body[:200], link="/admin/moderation"))


@router.post("/api/chat/{slug}/messages", dependencies=[Depends(csrf)])
async def post_message(slug: str, body: PostIn, auth: Auth = Depends(require_user),
                       session: AsyncSession = Depends(db)) -> dict[str, Any]:
    ch = await _channel(session, slug)
    if not can_post(auth.user, ch):
        if auth.user.muted_until and auth.user.muted_until > datetime.now(UTC):
            raise HTTPException(403, f"You're muted until {auth.user.muted_until:%Y-%m-%d %H:%M} UTC.")
        raise HTTPException(403, "Only staff can post in this channel.")
    await rate_limit(f"chat:{auth.user.id}", 8, 10)
    if ch.slow_mode_s and not _staff(auth.user.role):
        if not await redis().set(f"ticklock:slow:{ch.id}:{auth.user.id}", "1", ex=ch.slow_mode_s, nx=True):
            raise HTTPException(429, f"Slow mode: one message every {ch.slow_mode_s} s in this channel.")
    verdict = chat_safety.check(body.body, await _filters(session))
    if verdict.blocked:
        await events.emit("CHAT", "WARN", "Chat message blocked by anti-scam checks", actor=auth.actor,
                          reason=verdict.blocked, fault=False, data={"channel": slug})
        raise HTTPException(400, verdict.blocked)
    if body.upload_id:
        up = await session.get(m.Upload, body.upload_id)
        if up is None or up.user_id != auth.user.id:
            raise HTTPException(400, "That image isn't yours or has expired.")
    if body.reply_to:
        parent = await session.get(m.ChatMessage, body.reply_to)
        if parent is None or parent.channel_id != ch.id:
            raise HTTPException(400, "The message you're replying to isn't in this channel.")
    msg = m.ChatMessage(channel_id=ch.id, user_id=auth.user.id, body=verdict.text, reply_to=body.reply_to,
                        image_id=body.upload_id, flags=verdict.flags)
    session.add(msg)
    await session.flush()
    msg.mentions = await _mentions(session, verdict.text, auth.user, ch, msg.id)
    if verdict.flags:
        await _auto_report(session, msg, verdict.flags)
    await session.flush()
    await session.refresh(msg)
    return await _broadcast(session, ch, msg, "message", auth.user.id)


async def _own_or_mod(session: AsyncSession, mid: int, auth: Auth, own_only: bool = False) -> tuple[m.ChatMessage, m.ChatChannel]:
    msg = await session.get(m.ChatMessage, mid)
    if msg is None or msg.deleted:
        raise HTTPException(404, "Message not found.")
    if msg.user_id != auth.user.id and (own_only or not _staff(auth.user.role)):
        raise HTTPException(403, "You can only change your own messages.")
    ch = await session.get(m.ChatChannel, msg.channel_id)
    assert ch is not None
    return msg, ch


@router.put("/api/chat/messages/{mid}", dependencies=[Depends(csrf)])
async def edit_message(mid: int, body: EditIn, auth: Auth = Depends(require_user),
                       session: AsyncSession = Depends(db)) -> dict[str, Any]:
    msg, ch = await _own_or_mod(session, mid, auth, own_only=True)
    verdict = chat_safety.check(body.body, await _filters(session))
    if verdict.blocked:
        raise HTTPException(400, verdict.blocked)
    msg.body, msg.edited_at, msg.flags = verdict.text, datetime.now(UTC), verdict.flags
    if verdict.flags:
        await _auto_report(session, msg, verdict.flags)
    await session.flush()
    return await _broadcast(session, ch, msg, "edit", auth.user.id)


@router.delete("/api/chat/messages/{mid}", dependencies=[Depends(csrf)])
async def delete_message(mid: int, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    msg, ch = await _own_or_mod(session, mid, auth)
    msg.deleted, msg.deleted_by = True, auth.user.id
    if msg.user_id != auth.user.id:
        session.add(m.ModAction(actor_id=auth.user.id, action="delete", target_user_id=msg.user_id,
                                target_message_id=msg.id, channel_id=ch.id))
    await session.flush()
    await _broadcast(session, ch, msg, "delete", auth.user.id)
    return {"ok": True}


@router.post("/api/chat/messages/{mid}/react", dependencies=[Depends(csrf)])
async def react(mid: int, body: ReactIn, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    if body.emoji not in EMOJI:
        raise HTTPException(400, "Unsupported reaction.")
    await rate_limit(f"react:{auth.user.id}", 30, 30)
    msg = await session.get(m.ChatMessage, mid)
    if msg is None or msg.deleted:
        raise HTTPException(404, "Message not found.")
    existing = await session.get(m.ChatReaction, (mid, auth.user.id, body.emoji))
    if existing:
        await session.delete(existing)
    else:
        session.add(m.ChatReaction(message_id=mid, user_id=auth.user.id, emoji=body.emoji))
    await session.flush()
    ch = await session.get(m.ChatChannel, msg.channel_id)
    assert ch is not None
    return await _broadcast(session, ch, msg, "react", auth.user.id)


@router.post("/api/chat/messages/{mid}/pin", dependencies=[Depends(csrf)])
async def pin(mid: int, auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    msg = await session.get(m.ChatMessage, mid)
    if msg is None or msg.deleted:
        raise HTTPException(404, "Message not found.")
    msg.pinned = not msg.pinned
    session.add(m.ModAction(actor_id=auth.user.id, action="pin" if msg.pinned else "unpin", target_message_id=mid,
                            channel_id=msg.channel_id))
    await session.flush()
    ch = await session.get(m.ChatChannel, msg.channel_id)
    assert ch is not None
    return await _broadcast(session, ch, msg, "pin", auth.user.id)


@router.post("/api/chat/messages/{mid}/report", dependencies=[Depends(csrf)])
async def report(mid: int, body: ReportIn, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    await rate_limit(f"report:{auth.user.id}", 10, 3600)
    msg = await session.get(m.ChatMessage, mid)
    if msg is None:
        raise HTTPException(404, "Message not found.")
    session.add(m.ChatReport(message_id=mid, reporter_id=auth.user.id, reason=body.reason))
    session.add(m.Notification(audience="mods", kind="report", title=f"{auth.user.display_name} reported a message",
                               body=body.reason, link="/admin/moderation"))
    return {"ok": True}


# ---------------------------------------------------------------- images
@router.post("/api/chat/uploads", dependencies=[Depends(csrf)])
async def upload(file: UploadFile = File(...), auth: Auth = Depends(require_user),
                 session: AsyncSession = Depends(db)) -> dict[str, Any]:
    from PIL import Image, ImageOps, UnidentifiedImageError
    await rate_limit(f"upload:{auth.user.id}", 10, 600)
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "Images must be 5 MB or smaller.")
    Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()
        img: Image.Image = Image.open(io.BytesIO(raw))
        if img.format not in ("PNG", "JPEG", "WEBP", "GIF"):
            raise HTTPException(400, "Use a PNG, JPEG, WEBP or GIF image.")
        img = ImageOps.exif_transpose(img)
        img.thumbnail((2048, 2048))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB")
        out = io.BytesIO()
        img.save(out, format="WEBP", quality=85, method=4)    # re-encode: drops metadata and anything hidden
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "That file isn't a valid image.") from exc
    data = out.getvalue()
    uid = secrets.token_urlsafe(18)
    (upload_dir() / f"{uid}.webp").write_bytes(data)
    session.add(m.Upload(id=uid, user_id=auth.user.id, mime="image/webp", size=len(data), width=img.width,
                         height=img.height, sha256=hashlib.sha256(data).hexdigest()))
    return {"id": uid, "url": f"/api/chat/uploads/{uid}", "w": img.width, "h": img.height}


@router.get("/api/chat/uploads/{uid}")
async def get_upload(uid: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> FileResponse:
    up = await session.get(m.Upload, uid)
    path = upload_dir() / f"{uid}.webp"
    if up is None or not path.exists():
        raise HTTPException(404, "Image not found.")
    return FileResponse(path, media_type="image/webp", headers={
        "Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Content-Disposition": "inline"})


# ---------------------------------------------------------------- moderation
async def _target(session: AsyncSession, uid: int, auth: Auth) -> m.User:
    u = await session.get(m.User, uid)
    if u is None:
        raise HTTPException(404, "User not found.")
    if u.id == auth.user.id or sec.ROLE_RANK.get(u.role, 0) >= sec.ROLE_RANK.get(auth.user.role, 0):
        raise HTTPException(403, "You can only moderate members below your own role.")
    return u


@router.post("/api/mod/users/{uid}/{action}", dependencies=[Depends(csrf)])
async def moderate(uid: int, action: str, body: ModIn, auth: Auth = Depends(mod_only),
                   session: AsyncSession = Depends(db)) -> dict[str, Any]:
    if action not in ("mute", "unmute", "kick", "ban", "unban"):
        raise HTTPException(404, "Unknown action.")
    u = await _target(session, uid, auth)
    until = None
    if action == "mute":
        until = datetime.now(UTC) + timedelta(minutes=body.minutes)
        u.muted_until = until
    elif action == "unmute":
        u.muted_until = None
    elif action in ("kick", "ban"):
        from sqlalchemy import update
        await session.execute(update(m.AuthSession).where(m.AuthSession.user_id == u.id).values(revoked=True))
        if action == "ban":
            u.banned = True
    elif action == "unban":
        u.banned = False
    session.add(m.ModAction(actor_id=auth.user.id, action=action, target_user_id=u.id, target_message_id=body.message_id,
                            reason=body.reason, duration_s=body.minutes * 60 if action == "mute" else None))
    await events.emit("CHAT", "WARN" if action in ("ban", "kick") else "INFO", f"Moderator {action}: {u.display_name}",
                      actor=auth.actor, reason=body.reason, fault=False, data={"target": u.id})
    return {"ok": True, "until": until.isoformat() if until else None}


@router.get("/api/mod/reports")
async def reports(status: str = "open", auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    q = select(m.ChatReport).order_by(desc(m.ChatReport.created_at)).limit(100)
    if status == "open":
        q = q.where(m.ChatReport.resolution.is_(None))
    rows = (await session.execute(q)).scalars().all()
    out = []
    for r in rows:
        msg = await session.get(m.ChatMessage, r.message_id)
        if msg is None:
            continue
        author = await session.get(m.User, msg.user_id) if msg.user_id else None
        reporter = await session.get(m.User, r.reporter_id) if r.reporter_id else None
        ch = await session.get(m.ChatChannel, msg.channel_id)
        out.append({"id": r.id, "created_at": r.created_at.isoformat(), "reason": r.reason,
                    "reporter": reporter.display_name if reporter else "system", "auto": r.reason.startswith("auto:"),
                    "status": r.resolution or "open",
                    "message": {"id": msg.id, "channel": ch.slug if ch else "", "author": author.display_name if author else get_settings().engine_name,
                                "author_id": msg.user_id or 0, "body": msg.body, "deleted": msg.deleted}})
    return {"reports": out}


@router.post("/api/mod/reports/{rid}", dependencies=[Depends(csrf)])
async def resolve_report(rid: int, body: ReportAction, auth: Auth = Depends(mod_only),
                         session: AsyncSession = Depends(db)) -> dict[str, bool]:
    r = await session.get(m.ChatReport, rid)
    if r is None:
        raise HTTPException(404, "Report not found.")
    if body.action == "delete_message":
        msg = await session.get(m.ChatMessage, r.message_id)
        if msg and not msg.deleted:
            msg.deleted, msg.deleted_by = True, auth.user.id
            session.add(m.ModAction(actor_id=auth.user.id, action="delete", target_user_id=msg.user_id,
                                    target_message_id=msg.id, channel_id=msg.channel_id, reason=f"report #{rid}"))
            ch = await session.get(m.ChatChannel, msg.channel_id)
            if ch:
                await session.flush()
                await _broadcast(session, ch, msg, "delete", auth.user.id)
    r.resolution, r.resolved_by = ("dismissed" if body.action == "dismiss" else "actioned"), auth.user.id
    return {"ok": True}


@router.get("/api/mod/log")
async def mod_log(auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.ModAction).order_by(desc(m.ModAction.ts)).limit(200))).scalars().all()
    ids = {r.actor_id for r in rows} | {r.target_user_id for r in rows if r.target_user_id}
    names = {u.id: u.display_name for u in (await session.execute(select(m.User).where(m.User.id.in_(ids)))).scalars()}
    return {"actions": [{"id": r.id, "ts": r.ts.isoformat(), "moderator": names.get(r.actor_id, "?"), "action": r.action,
                         "target": names.get(r.target_user_id or 0, f"message {r.target_message_id}" if r.target_message_id else ""),
                         "reason": r.reason, "until": (r.ts + timedelta(seconds=r.duration_s)).isoformat() if r.duration_s else None}
                        for r in rows]}


@router.get("/api/mod/filters")
async def filters(auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.ChatFilter).order_by(m.ChatFilter.id))).scalars().all()
    return {"filters": [{"id": f.id, "kind": f.kind, "pattern": f.pattern, "action": f.action, "created_by": str(f.created_by)}
                        for f in rows]}


@router.post("/api/mod/filters", dependencies=[Depends(csrf)])
async def add_filter(body: FilterIn, auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    if body.kind == "regex" and not chat_safety.regex_ok(body.pattern):
        raise HTTPException(400, "That pattern is invalid or too complex (nested repeats aren't allowed).")
    exists = (await session.execute(select(m.ChatFilter).where(m.ChatFilter.kind == body.kind,
                                                               m.ChatFilter.pattern == body.pattern))).scalar_one_or_none()
    if exists:
        raise HTTPException(400, "That filter already exists.")
    session.add(m.ChatFilter(kind=body.kind, pattern=body.pattern, action=body.action, created_by=auth.user.id))
    session.add(m.ModAction(actor_id=auth.user.id, action="filter", reason=f"{body.kind} {body.action}: {body.pattern}"[:300]))
    return {"ok": True}


@router.delete("/api/mod/filters/{fid}", dependencies=[Depends(csrf)])
async def del_filter(fid: int, auth: Auth = Depends(mod_only), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    await session.execute(delete(m.ChatFilter).where(m.ChatFilter.id == fid))
    return {"ok": True}


@router.post("/api/mod/channels/{slug}", dependencies=[Depends(csrf)])
async def update_channel(slug: str, body: ChannelIn, auth: Auth = Depends(mod_only),
                         session: AsyncSession = Depends(db)) -> dict[str, bool]:
    ch = await _channel(session, slug)
    if body.slowmode_s is not None:
        ch.slow_mode_s = body.slowmode_s
        session.add(m.ModAction(actor_id=auth.user.id, action="slowmode", channel_id=ch.id, duration_s=body.slowmode_s))
    if body.read_only is not None:
        if not sec.role_at_least(auth.user.role, "admin"):
            raise HTTPException(403, "Only admins can change who may post.")
        ch.read_only = body.read_only
    return {"ok": True}
