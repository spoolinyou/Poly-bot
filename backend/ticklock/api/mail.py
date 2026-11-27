"""Email (optional). Without SMTP settings nothing is sent: members join with invite
links and the owner shares reset links by hand (DECISIONS D4)."""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api import security as sec
from ticklock.db import models as m
from ticklock.settings import get_settings

log = logging.getLogger(__name__)


def email_enabled() -> bool:
    return bool(get_settings().smtp_host)


async def send(to: str, subject: str, body: str) -> bool:
    s = get_settings()
    if not s.smtp_host:
        return False
    import aiosmtplib  # optional dependency, imported only when SMTP is configured
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from or s.smtp_username, to, subject
    msg.set_content(body)
    try:
        await aiosmtplib.send(msg, hostname=s.smtp_host, port=s.smtp_port, start_tls=s.smtp_port != 465,
                              use_tls=s.smtp_port == 465, username=s.smtp_username or None,
                              password=s.smtp_password.get_secret_value() if s.smtp_password else None, timeout=20)
        return True
    except Exception as exc:
        log.error("email to %s failed: %s", to, type(exc).__name__)
        return False


async def one_time_token(session: AsyncSession, purpose: str, email: str, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    session.add(m.OneTimeToken(token_hash=sec.token_hash(token), purpose=purpose, email=email,
                               expires_at=datetime.now(UTC) + timedelta(hours=hours)))
    await session.flush()
    return token


async def send_verification(session: AsyncSession, user: m.User) -> None:
    if not email_enabled():
        return
    token = await one_time_token(session, "verify", user.email, 48)
    url = f"{get_settings().public_url.rstrip('/')}/verify-email?token={token}"
    await send(user.email, f"Confirm your {get_settings().app_name} email",
               f"Hi {user.display_name},\n\nConfirm your email: {url}\n\nIf you didn't sign up, ignore this email.\n")


async def send_reset(session: AsyncSession, user: m.User) -> bool:
    if not email_enabled():
        return False
    token = await one_time_token(session, "reset", user.email, hours=2)
    url = f"{get_settings().public_url.rstrip('/')}/reset?token={token}"
    return await send(user.email, f"Reset your {get_settings().app_name} password",
                      f"Someone (hopefully you) asked to reset your {get_settings().app_name} password.\n\n"
                      f"Choose a new one here (valid 2 hours):\n{url}\n\n"
                      "If it wasn't you, ignore this email — your password stays the same.")
