"""Names people see (DECISIONS D49): PolyCracker, CrackerBot and Captain Polly; reserved for members."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import DB, REDIS, login, make_user

pytestmark = pytest.mark.skipif(not (DB and REDIS), reason="needs TEST_DATABASE_URL and TEST_REDIS_URL")


def test_the_site_bot_and_owner_names_are_reserved() -> None:
    from ticklock.api.routes.auth import looks_like_staff
    from ticklock.settings import Settings
    s = Settings()
    assert (s.app_name, s.engine_name, s.owner_name) == ("PolyCracker", "CrackerBot", "Captain Polly")
    for name in ("CrackerBot", "the crackerbot", "Captain Polly", "captainpolly99", "PolyCracker HQ", "TickLock", "Admin Joe"):
        assert looks_like_staff(name), name
    for name in ("Polly", "Cracker Jack fan", "Satoshi"):
        assert not looks_like_staff(name), name


async def test_the_owner_shows_as_captain_polly_and_members_cannot_take_the_names(client: Any) -> None:
    from sqlalchemy import select

    from ticklock.api.bootstrap import ensure_owner_name
    from ticklock.api.state import redis
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    async with session_scope() as s:
        for u in (await s.execute(select(m.User).where(m.User.role == "owner"))).scalars():
            u.role = "admin"                                   # keep one owner for this test
    uid, _ = await make_user("captain@example.com", role="owner")
    async with session_scope() as s:
        u = await s.get(m.User, uid)
        assert u is not None
        u.display_name = "Ty"
        u.is_test = False                                      # the real owner, not a throwaway account
    assert await ensure_owner_name() == "Captain Polly"
    assert await ensure_owner_name() is None                   # already right: nothing to do
    async with session_scope() as s:
        assert (await s.get(m.User, uid)).display_name == "Captain Polly"   # type: ignore[union-attr]
    async for k in redis().scan_iter("ticklock:rl:*"):
        await redis().delete(k)
    await make_user("crew@example.com")
    await login(client, "crew@example.com")
    for name in ("CrackerBot", "Captain Polly", "PolyCracker"):
        r = await client.put("/api/auth/profile", json={"display_name": name})
        assert r.status_code == 400 and "staff" in r.json()["detail"], name
    assert (await client.put("/api/auth/profile", json={"display_name": "Deckhand"})).status_code == 200
    async with session_scope() as s:                           # leave no real owner behind for other tests
        u = await s.get(m.User, uid)
        assert u is not None
        u.is_test, u.role = True, "admin"
