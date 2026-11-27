"""First-run data: default settings, chat channels, plans and the owner setup code."""

from __future__ import annotations

import contextlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from ticklock import events
from ticklock.api import security as sec
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.settings import get_settings
from ticklock.store import current_settings

CHANNELS = [
    ("announcements", "announcements", "Official news from the PolyCracker team", True, 0),
    ("general", "general", "Talk about anything PolyCracker", False, 1),
    ("signals", "signals", "CrackerBot posts its LOCKED calls and results here", True, 2),
    ("btc", "btc", "Bitcoin windows", False, 3),
    ("alts", "alts", "ETH, SOL, XRP windows", False, 4),
]
PLANS = [
    ("free", "Free", 0, ["Signals with a delay", "Charts", "Performance summary"], 1),
    ("pro", "Pro", 2900, ["Live signals", "Chat", "Full stats and breakdowns"], 2),
]
OWNER_SETUP_KEY = "ticklock:owner-setup-link"


async def ensure_bootstrap() -> None:
    async with session_scope() as s:
        await current_settings(s)    # creates settings v1 when empty
        have = {c.slug: c for c in (await s.execute(select(m.ChatChannel))).scalars()}
        for slug, name, topic, ro, pos in CHANNELS:
            if slug not in have:
                s.add(m.ChatChannel(slug=slug, name=name, topic=topic, read_only=ro, position=pos))
            elif "TickLock" in (have[slug].topic or ""):          # the old name in a default description (D49)
                have[slug].topic = topic
        plans = {p.id for p in (await s.execute(select(m.Plan))).scalars()}
        for pid, name, cents, feats, pos in PLANS:
            if pid not in plans:
                s.add(m.Plan(id=pid, name=name, price_cents=cents, features=feats, position=pos,
                             signal_delay_s=300 if pid == "free" else 0, trial_days=7 if pid == "pro" else 0))
    await ensure_owner_name()
    await ensure_owner_setup()


async def ensure_owner_name() -> str | None:
    """The owner shows as OWNER_NAME everywhere (D49): the owner account's display name follows it."""
    want = (get_settings().owner_name or "").strip()[:40]
    if not want:
        return None
    async with session_scope() as s:
        owner = (await s.execute(select(m.User).where(m.User.role == "owner", m.User.is_test.is_(False))
                                 .order_by(m.User.id).limit(1))).scalar_one_or_none()
        if owner is None or owner.display_name == want:
            return None
        old, owner.display_name = owner.display_name, want
    await events.emit("ADMIN", "INFO", f"Owner's display name set to {want}", fault=False, data={"was": old})
    return want


async def ensure_owner_setup() -> str | None:
    """While no real owner exists, keep one valid setup code for OWNER_EMAIL and publish the
    link for '2 · Deploy backend' to show in its run summary."""
    s = get_settings()
    email = (s.owner_email or "").strip().lower()
    if not email:
        return None
    async with session_scope() as db:
        owners = (await db.execute(select(func.count()).select_from(m.User).where(
            m.User.role == "owner", m.User.is_test.is_(False)))).scalar_one()
        if owners:
            with contextlib.suppress(Exception):
                await redis().delete(OWNER_SETUP_KEY)
            return None
        now = datetime.now(UTC)
        live = (await db.execute(select(m.OneTimeToken).where(
            m.OneTimeToken.purpose == "owner_setup", m.OneTimeToken.used_at.is_(None),
            m.OneTimeToken.expires_at > now + timedelta(hours=1)))).scalars().first()
        try:
            cached = await redis().get(OWNER_SETUP_KEY)
        except Exception:
            cached = None
        if live is not None and cached:
            return str(cached)
        token = secrets.token_urlsafe(24)
        db.add(m.OneTimeToken(token_hash=sec.token_hash(token), purpose="owner_setup", email=email,
                              expires_at=now + timedelta(days=7)))
    link = f"{s.public_url.rstrip('/')}/setup?token={token}"
    with contextlib.suppress(Exception):
        await redis().set(OWNER_SETUP_KEY, link, ex=7 * 86400)
    await events.emit("AUTH", "INFO", "Owner setup link created (valid 7 days, one use)", fault=False,
                      next_actions=["Open the link from the '2 · Deploy backend' run summary"])
    return link
