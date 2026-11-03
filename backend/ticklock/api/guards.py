"""Re-confirmation for dangerous admin actions: a fresh 2FA code every time.

A signed-in admin session already passed 2FA once; the kill switch, the Live switch,
settings changes and similar actions ask for a *new* code so a hijacked or unattended
session can't use them. Codes can't be replayed (the last accepted step is stored).
"""

from __future__ import annotations

from fastapi import HTTPException
from pydantic import BaseModel, Field

from ticklock.api import security as sec
from ticklock.api.deps import Auth, rate_limit


class Confirmed(BaseModel):
    code: str = Field(min_length=6, max_length=12)
    reason: str = Field("", max_length=500)


async def require_fresh_code(auth: Auth, code: str) -> None:
    await rate_limit(f"confirm:{auth.user.id}", 10, 300)
    if not auth.user.totp_enabled or not auth.user.totp_secret_enc:
        raise HTTPException(403, "Turn on 2FA (Account → Security) to use admin controls.")
    step = sec.verify_totp(sec.decrypt(auth.user.totp_secret_enc), code.replace(" ", ""), auth.user.totp_last_step)
    if step is None:
        raise HTTPException(403, "That 2FA code didn't work (codes change every 30 seconds and can't be reused).")
    auth.user.totp_last_step = step
