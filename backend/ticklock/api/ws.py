"""WebSocket hub: relays the Engine's live bus (Redis pub/sub) to browsers.

Live by push, no polling. Admin-only topics (bot, events) are filtered by role;
Free members get the grid with the configured delay when paid plans are on.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from ticklock.api import security as sec
from ticklock.api.deps import Auth
from ticklock.api.entitlements import is_live_viewer, paid_settings
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.engine.live import CHANNEL
from ticklock.settings import get_settings

log = logging.getLogger("ticklock.ws")
router = APIRouter()

ADMIN_TOPICS = {"bot", "event", "notice"}
PUBLIC_TOPICS = {"grid", "feeds", "signal", "market", "chat", "notice", "presence"}


@dataclass(eq=False)   # identity equality, so clients can live in the hub's set (eq=True makes it unhashable)
class Client:
    ws: WebSocket
    auth: Auth
    topics: set[str] = field(default_factory=set)
    queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(maxsize=200))
    live_view: bool = True

    def wants(self, kind: str, data: Any) -> bool:
        if kind in ADMIN_TOPICS:
            return sec.role_at_least(self.auth.user.role, "admin") and kind in self.topics
        if kind == "market":
            return f"market:{(data or {}).get('slug')}" in self.topics
        if kind == "chat":
            return f"chat:{(data or {}).get('channel')}" in self.topics or "chat:*" in self.topics
        if kind in ("grid", "signal") and not self.live_view:
            return False      # delayed copies are sent by the delay loop instead
        return kind in self.topics


class Hub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()
        self.grid_history: deque[tuple[float, dict[str, Any]]] = deque(maxlen=4000)
        self._task: asyncio.Task[None] | None = None
        self._delay_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._relay())
        self._delay_task = asyncio.create_task(self._delayed())

    async def stop(self) -> None:
        for t in (self._task, self._delay_task):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t

    def delayed_grid(self, delay_s: int) -> dict[str, Any] | None:
        cutoff = time.time() - delay_s
        best = None
        for ts, g in self.grid_history:
            if ts <= cutoff:
                best = g
            else:
                break
        return best

    async def _relay(self) -> None:
        while True:
            try:
                pubsub = redis().pubsub()
                await pubsub.subscribe(CHANNEL)
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    raw = msg["data"]
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue
                    kind, data = parsed.get("type"), parsed.get("data")
                    if kind == "grid":
                        self.grid_history.append((time.time(), data))
                    self.broadcast(kind, data, raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("relay error: %s", exc)
                await asyncio.sleep(2)

    async def _delayed(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                paid, delay = await paid_settings()
            except Exception as exc:
                log.debug("paid settings unavailable: %s", exc)
                continue
            if not paid:
                continue
            old = self.delayed_grid(delay)
            if old is None:
                continue
            raw = json.dumps({"type": "grid", "data": {**old, "delayed_s": delay}})
            for c in list(self.clients):
                if not c.live_view and "grid" in c.topics:
                    self._put(c, raw)

    def broadcast(self, kind: str, data: Any, raw: str | None = None) -> None:
        payload = raw or json.dumps({"type": kind, "data": data}, default=str)
        for c in list(self.clients):
            if c.wants(kind, data):
                self._put(c, payload)

    @staticmethod
    def _put(c: Client, payload: str) -> None:
        if c.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                c.queue.get_nowait()      # drop the oldest: live data supersedes itself
        c.queue.put_nowait(payload)


hub = Hub()


def _origin_ok(ws: WebSocket) -> bool:
    s = get_settings()
    for header, secret in (("x-ticklock-origin", s.origin_secret_cloudfront), ("x-ticklock-edge", s.origin_secret_worker)):
        if secret is not None:
            got = ws.headers.get(header)
            if got is None or not hmac.compare_digest(got.encode(), secret.get_secret_value().encode()):
                return False
    origin = ws.headers.get("origin")
    if origin and s.is_prod:
        if urlsplit(origin).hostname != urlsplit(s.public_url).hostname:
            return False      # cross-site WebSocket hijacking guard
    return True


async def _auth(ws: WebSocket) -> Auth | None:
    token = ws.cookies.get(sec.SESSION_COOKIE)
    if not token:
        return None
    from datetime import UTC, datetime
    async with session_scope() as s:
        row = (await s.execute(select(m.AuthSession).where(m.AuthSession.token_hash == sec.token_hash(token)))
               ).scalar_one_or_none()
        if row is None or row.revoked or row.expires_at < datetime.now(UTC):
            return None
        user = await s.get(m.User, row.user_id)
        if user is None or not user.is_active or user.banned:
            return None
        if user.totp_enabled and not row.mfa_verified:
            return None
        s.expunge(row)
        s.expunge(user)
    return Auth(user, row)


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    auth = await _auth(ws)
    if auth is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    paid, _ = await paid_settings()
    client = Client(ws, auth, live_view=is_live_viewer(auth, paid))
    hub.clients.add(client)

    async def sender() -> None:
        while True:
            await ws.send_text(await client.queue.get())

    send_task = asyncio.create_task(sender())
    try:
        await ws.send_text(json.dumps({"type": "hello", "data": {"user": auth.user.display_name,
                                                                 "role": auth.user.role,
                                                                 "live_view": client.live_view}}))
        while True:
            msg = await ws.receive_text()
            try:
                req = json.loads(msg)
            except ValueError:
                continue
            if "subscribe" in req:
                topics = {str(t)[:120] for t in list(req["subscribe"])[:50]}
                allowed = {t for t in topics if t.split(":")[0] in PUBLIC_TOPICS | ADMIN_TOPICS}
                client.topics |= allowed
            elif "unsubscribe" in req:
                client.topics -= {str(t) for t in req["unsubscribe"]}
            elif "ping" in req:
                await client.queue.put(json.dumps({"type": "pong", "data": req.get("ping")}))
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.info("ws closed: %s", type(exc).__name__)
    finally:
        send_task.cancel()
        hub.clients.discard(client)
