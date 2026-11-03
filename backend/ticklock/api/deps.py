"""FastAPI dependencies: DB session, current user, roles, MFA, CSRF, rate limits."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api import security as sec
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.db.session import session_factory


async def db() -> AsyncIterator[AsyncSession]:
    async with session_factory()() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


@dataclass
class Auth:
    user: m.User
    session: m.AuthSession

    @property
    def actor(self) -> str:
        prefix = "admin" if sec.role_at_least(self.user.role, "admin") else "user"
        return f"{prefix}:{self.user.id}"


def client_ip(request: Request) -> str:
    # CloudFront and the Worker append the viewer address; take the first hop we were given.
    for header in ("cf-connecting-ip", "x-forwarded-for"):
        v = request.headers.get(header)
        if v:
            return v.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


async def optional_auth(request: Request, session: AsyncSession = Depends(db)) -> Auth | None:
    token = request.cookies.get(sec.SESSION_COOKIE)
    if not token:
        return None
    row = (await session.execute(select(m.AuthSession).where(m.AuthSession.token_hash == sec.token_hash(token)))
           ).scalar_one_or_none()
    now = datetime.now(UTC)
    if row is None or row.revoked or row.expires_at < now:
        return None
    user = await session.get(m.User, row.user_id)
    if user is None or not user.is_active or user.banned:
        return None
    if (now - row.last_seen).total_seconds() > 60:
        row.last_seen = now
    return Auth(user, row)


async def require_session(auth: Auth | None = Depends(optional_auth)) -> Auth:
    """Signed in (password step done) — MFA may still be pending."""
    if auth is None:
        raise HTTPException(401, "Sign in first.")
    return auth


async def require_user(auth: Auth = Depends(require_session)) -> Auth:
    """Fully signed in: MFA done when the account has 2FA, and admins must have 2FA."""
    if auth.user.totp_enabled and not auth.session.mfa_verified:
        raise HTTPException(401, "Enter your 2FA code to finish signing in.")
    return auth


def require_role(role: str) -> Callable[..., Awaitable[Auth]]:
    async def dep(auth: Auth = Depends(require_user)) -> Auth:
        if not sec.role_at_least(auth.user.role, role):
            raise HTTPException(403, "You don't have access to this.")
        if sec.role_at_least(role, "admin") and not (auth.user.totp_enabled and auth.session.mfa_verified):
            raise HTTPException(403, "Admins must turn on 2FA (Account → Security) before using admin tools.")
        return auth
    return dep


async def csrf(request: Request, auth: Auth | None = Depends(optional_auth)) -> None:
    """Double-submit CSRF check for state-changing requests made with a session cookie."""
    if request.method in ("GET", "HEAD", "OPTIONS") or auth is None:
        return
    if not sec.csrf_ok(auth.session.csrf_token, request.headers.get("x-csrf-token")):
        raise HTTPException(403, "Security check failed (CSRF). Reload the page and try again.")


async def rate_limit(key: str, limit: int, window_s: int) -> None:
    """Fixed-window counter in Redis; fails open only if Redis is down."""
    bucket = f"ticklock:rl:{key}:{int(datetime.now(UTC).timestamp()) // window_s}"
    try:
        r = redis()
        n = await r.incr(bucket)
        if n == 1:
            await r.expire(bucket, window_s + 5)
    except Exception:
        return
    if n > limit:
        raise HTTPException(429, "Too many attempts. Wait a minute and try again.")


def limited(name: str, limit: int, window_s: int) -> Callable[..., Awaitable[None]]:
    async def dep(request: Request) -> None:
        await rate_limit(f"{name}:{client_ip(request)}", limit, window_s)
    return dep
