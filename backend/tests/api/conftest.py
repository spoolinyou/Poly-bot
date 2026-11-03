"""API integration tests against a real Postgres and Redis.

Set TEST_DATABASE_URL (postgresql+asyncpg://...) and TEST_REDIS_URL to run them; CI provides
both as service containers. Without them these tests are skipped (unit tests still run).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pyotp
import pytest

DB = os.environ.get("TEST_DATABASE_URL")
REDIS = os.environ.get("TEST_REDIS_URL")
BACKEND = Path(__file__).resolve().parents[2]
CF_SECRET = "cf-origin-secret-for-tests-0123456789abcdef"
EDGE_SECRET = "edge-origin-secret-for-tests-0123456789abcdef"
TEST_PASSWORD = "correct horse battery"   # throwaway test accounts only
ORIGIN_HEADERS = {"X-TickLock-Origin": CF_SECRET, "x-ticklock-edge": EDGE_SECRET}

pytestmark = pytest.mark.skipif(not (DB and REDIS), reason="needs TEST_DATABASE_URL and TEST_REDIS_URL")


def _env() -> dict[str, str]:
    return {"DATABASE_URL": DB or "", "REDIS_URL": REDIS or "", "TICKLOCK_ENV": "test",
            "SESSION_SECRET": "test-session-secret-0123456789abcdef0123456789", "COOKIE_SECURE": "false",
            "ORIGIN_SECRET_CLOUDFRONT": CF_SECRET, "ORIGIN_SECRET_WORKER": EDGE_SECRET,
            "TICKLOCK_PUBLIC_URL": "http://testserver", "OWNER_EMAIL": "owner@example.com",
            "UPLOADS_DIR": str(BACKEND / ".pytest-uploads"), "DATA_DIR": str(BACKEND / ".pytest-data")}


@pytest.fixture(scope="session", autouse=True)
def _services() -> None:
    if not (DB and REDIS):
        return
    os.environ.update(_env())
    from ticklock.settings import get_settings
    get_settings.cache_clear()

    async def reset() -> None:
        import redis.asyncio as aioredis
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        eng = create_async_engine(DB or "")
        async with eng.begin() as c:
            await c.execute(text("drop schema public cascade"))
            await c.execute(text("create schema public"))
        await eng.dispose()
        r = aioredis.from_url(REDIS or "")
        await r.flushdb()
        await r.aclose()
    asyncio.run(reset())
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env={**os.environ, **_env()},
                   check=True, capture_output=True)


@pytest.fixture
async def app() -> AsyncIterator[Any]:
    from ticklock.api import state
    from ticklock.api.app import create_app
    a = create_app()
    async with a.router.lifespan_context(a):
        yield a
    # Each test runs on its own event loop: drop clients bound to this one.
    if state._redis is not None:
        await state._redis.aclose()
        state._redis = None


@pytest.fixture
async def client(app: Any) -> AsyncIterator[Any]:
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                 headers=ORIGIN_HEADERS) as c:
        yield c


async def make_user(email: str, role: str = "member", password: str = TEST_PASSWORD, totp: bool = False,
                    name: str | None = None) -> tuple[int, str | None]:
    from sqlalchemy import select

    from ticklock.api import security as sec
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    secret = pyotp.random_base32() if totp else None
    async with session_scope() as s:
        existing = (await s.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()
        if existing:
            return existing.id, secret
        u = m.User(email=email, display_name=name or email.split("@")[0].replace(".", "")[:30], role=role,
                   password_hash=sec.hash_password(password), email_verified=True, is_test=True,
                   totp_enabled=totp, totp_secret_enc=sec.encrypt(secret) if secret else None)
        s.add(u)
        await s.flush()
        return u.id, secret


async def fresh_code(user_id: int, secret: str) -> str:
    """A TOTP code the server will accept once (clears the replay marker first)."""
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    async with session_scope() as s:
        u = await s.get(m.User, user_id)
        assert u is not None
        u.totp_last_step = None
    return pyotp.TOTP(secret).now()


async def login(client: Any, email: str, password: str = TEST_PASSWORD, secret: str | None = None,
                user_id: int | None = None) -> str:
    r = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    data = r.json()
    if data.get("mfa_required"):
        assert secret and user_id
        r = await client.post("/api/auth/mfa", json={"code": await fresh_code(user_id, secret)})
        assert r.status_code == 200, r.text
        data = r.json()
    csrf = data["user"]["csrf_token"]
    client.headers["X-CSRF-Token"] = csrf
    return csrf
