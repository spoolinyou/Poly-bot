"""Create or refresh the end-to-end test accounts (is_test=True) from JSON on stdin.

Input: {"member": {"email", "password"}, "moderator": {...}, "admin": {"email", "password", "totp_secret"}}
The 'E2E tests' workflow generates the credentials, stores them in SSM (SecureString) and pipes
them in here; nothing is printed except a count. Test accounts never count as the owner, never
receive invites and are shown with a 'test' tag in Admin → Users.
"""

from __future__ import annotations

import asyncio
import json
import sys

from sqlalchemy import select, update

from ticklock.api import security as sec
from ticklock.db import models as m
from ticklock.db.session import dispose, session_scope

ROLES = {"member", "moderator", "admin"}


async def retire() -> int:
    """After a run: disable every test account and end its sessions, so session cookies left
    in test traces or artifacts are useless. The next run re-enables them with new passwords."""
    async with session_scope() as s:
        ids = list((await s.execute(select(m.User.id).where(m.User.is_test.is_(True)))).scalars())
        if ids:
            await s.execute(update(m.User).where(m.User.id.in_(ids)).values(is_active=False))
            await s.execute(update(m.AuthSession).where(m.AuthSession.user_id.in_(ids)).values(revoked=True))
    await dispose()
    print(f"E2E_USERS_RETIRED n={len(ids)}")
    return 0


async def main() -> int:
    if "--retire" in sys.argv[1:]:
        return await retire()
    data = json.loads(sys.stdin.read())
    n = 0
    async with session_scope() as s:
        for role, acct in data.items():
            if role not in ROLES:
                raise SystemExit(f"unknown role {role}")
            email = str(acct["email"]).strip().lower()
            if not email.endswith("@e2e.ticklock.example.com"):
                raise SystemExit("test accounts must use the @e2e.ticklock.example.com domain")
            u = (await s.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()
            if u is None:
                u = m.User(email=email, display_name=f"e2e-{role}", role=role, is_test=True, email_verified=True)
                s.add(u)
            if not u.is_test:
                raise SystemExit("refusing to modify a real account")
            u.role, u.password_hash, u.is_active, u.banned, u.muted_until = role, sec.hash_password(acct["password"]), True, False, None
            u.failed_logins, u.locked_until = 0, None
            totp = acct.get("totp_secret")
            u.totp_enabled, u.totp_secret_enc, u.totp_last_step = bool(totp), sec.encrypt(totp) if totp else None, None
            await s.flush()
            await s.execute(update(m.AuthSession).where(m.AuthSession.user_id == u.id).values(revoked=True))
            n += 1
        # Accounts from the first E2E run used a domain the email validator rejects; switch them off.
        await s.execute(update(m.User).where(m.User.is_test.is_(True), m.User.email.like("%@e2e.ticklock.invalid"))
                        .values(is_active=False))
    await dispose()
    print(f"E2E_USERS_OK n={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
