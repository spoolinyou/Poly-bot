"""Accounts: owner setup, invite sign-up, login, 2FA (TOTP), passkeys, sessions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ticklock import events
from ticklock.api import security as sec
from ticklock.api.deps import Auth, client_ip, csrf, db, limited, rate_limit, require_session, require_user
from ticklock.api.state import redis
from ticklock.config_schema import RuntimeSettings
from ticklock.db import models as m
from ticklock.settings import get_settings
from ticklock.store import current_settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SetupOwnerIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str
    display_name: str = Field(min_length=2, max_length=40)


class SignupIn(BaseModel):
    email: EmailStr
    password: str
    display_name: str = Field(min_length=2, max_length=40)
    invite: str = Field("", max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


class ResetIn(BaseModel):
    token: str
    password: str


def user_out(u: m.User, sess: m.AuthSession | None = None) -> dict[str, Any]:
    return {
        "id": u.id, "email": u.email, "display_name": u.display_name, "role": u.role, "plan": u.plan,
        "email_verified": u.email_verified, "totp_enabled": u.totp_enabled, "staff_badge": u.staff_badge,
        "mfa_verified": bool(sess and sess.mfa_verified), "csrf_token": sess.csrf_token if sess else None,
        "needs_2fa_setup": sec.role_at_least(u.role, "admin") and not u.totp_enabled,
        "is_test": u.is_test,
    }


async def start_session(session: AsyncSession, response: Response, request: Request, user: m.User,
                        mfa_verified: bool) -> m.AuthSession:
    token = sec.new_token()
    row = m.AuthSession(id=sec.new_token(12)[:32], user_id=user.id, token_hash=sec.token_hash(token),
                        csrf_token=sec.new_token(24), expires_at=sec.session_expiry(), mfa_verified=mfa_verified,
                        ip=client_ip(request), user_agent=(request.headers.get("user-agent") or "")[:300])
    session.add(row)
    user.last_login = datetime.now(UTC)
    response.set_cookie(sec.SESSION_COOKIE, token, max_age=sec.SESSION_DAYS * 86400, httponly=True,
                        secure=get_settings().cookie_secure, samesite="lax", path="/")
    await session.flush()
    return row


def _norm(email: str) -> str:
    return email.strip().lower()


# ---------------------------------------------------------------- owner setup (one-time code)
@router.get("/setup-owner/status")
async def setup_status(session: AsyncSession = Depends(db)) -> dict[str, Any]:
    owners = (await session.execute(select(func.count()).select_from(m.User).where(
        m.User.role == "owner", m.User.is_test.is_(False)))).scalar_one()
    return {"owner_exists": owners > 0}


@router.post("/setup-owner", dependencies=[Depends(limited("setup-owner", 10, 600))])
async def setup_owner(body: SetupOwnerIn, request: Request, response: Response,
                      session: AsyncSession = Depends(db)) -> dict[str, Any]:
    tok = await session.get(m.OneTimeToken, sec.token_hash(body.token.strip()))
    now = datetime.now(UTC)
    if tok is None or tok.purpose != "owner_setup" or tok.used_at is not None or tok.expires_at < now:
        raise HTTPException(400, "That setup link is invalid or expired. Run '2 · Deploy backend' to get a new one.")
    problem = sec.password_problem(body.password, tok.email)
    if problem:
        raise HTTPException(400, problem)
    existing = (await session.execute(select(m.User).where(m.User.email == tok.email))).scalar_one_or_none()
    if existing:
        user = existing
        user.role, user.password_hash, user.is_active = "owner", sec.hash_password(body.password), True
    else:
        user = m.User(email=tok.email, display_name=body.display_name.strip(), role="owner",
                      password_hash=sec.hash_password(body.password), email_verified=True, staff_badge=True)
        session.add(user)
    tok.used_at = now
    await session.flush()
    sess = await start_session(session, response, request, user, mfa_verified=False)
    await events.emit("AUTH", "INFO", "Owner account created", actor=f"admin:{user.id}", fault=False,
                      next_actions=["Turn on 2FA now (required for the owner)"])
    return {"user": user_out(user, sess)}


# ---------------------------------------------------------------- sign up / log in
@router.post("/signup", dependencies=[Depends(limited("signup", 10, 3600))])
async def signup(body: SignupIn, request: Request, response: Response,
                 session: AsyncSession = Depends(db)) -> dict[str, Any]:
    settings, _ = await current_settings(session)
    email = _norm(body.email)
    invite: m.Invite | None = None
    if not settings.open_signup or body.invite:
        invite = (await session.execute(select(m.Invite).where(
            m.Invite.code_hash == sec.token_hash(body.invite.strip())))).scalar_one_or_none()
        now = datetime.now(UTC)
        if invite is None or invite.revoked or invite.expires_at < now or invite.uses >= invite.max_uses:
            raise HTTPException(400, "That invite code isn't valid. Ask the owner for a new invite link.")
    if (await session.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none():
        raise HTTPException(400, "An account with that email already exists. Try signing in.")
    problem = sec.password_problem(body.password, email)
    if problem:
        raise HTTPException(400, problem)
    if looks_like_staff(body.display_name):
        raise HTTPException(400, "That name looks like staff — pick another so members aren't misled.")
    role = invite.role if invite and invite.role in ("member", "moderator") else "member"
    user = m.User(email=email, display_name=body.display_name.strip(), role=role,
                  password_hash=sec.hash_password(body.password))
    session.add(user)
    if invite:
        invite.uses += 1
    await session.flush()
    sess = await start_session(session, response, request, user, mfa_verified=False)
    await events.emit("USER", "INFO", f"New {role} signed up", actor=f"user:{user.id}", fault=False,
                      data={"invite_id": invite.id if invite else None})
    from ticklock.api.mail import send_verification
    await send_verification(session, user)
    return {"user": user_out(user, sess)}


@router.post("/login", dependencies=[Depends(limited("login", 20, 300))])
async def login(body: LoginIn, request: Request, response: Response,
                session: AsyncSession = Depends(db)) -> dict[str, Any]:
    email = _norm(body.email)
    await rate_limit(f"login-email:{email}", 10, 900)
    user = (await session.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()
    now = datetime.now(UTC)
    if user and user.locked_until and user.locked_until > now:
        mins = int((user.locked_until - now).total_seconds() // 60) + 1
        raise HTTPException(423, f"Too many failed sign-ins. Try again in {mins} min.")
    if user is None or not sec.verify_password(user.password_hash, body.password) or not user.is_active or user.banned:
        if user:
            user.failed_logins += 1
            if user.failed_logins >= sec.MAX_FAILED_LOGINS:
                user.locked_until = now + timedelta(minutes=sec.LOCKOUT_MINUTES)
                user.failed_logins = 0
                await events.emit("AUTH", "WARN", "Account locked after repeated failed sign-ins",
                                  actor=f"user:{user.id}", data={"ip": client_ip(request)})
        await events.emit("AUTH", "WARN", "Failed sign-in", actor="system", fault=False,
                          data={"ip": client_ip(request)})
        # Save the failure count before refusing: the request's transaction rolls back on errors,
        # which would otherwise undo the counter and the lockout.
        await session.commit()
        raise HTTPException(401, "Email or password is wrong.")
    user.failed_logins = 0
    sess = await start_session(session, response, request, user, mfa_verified=not user.totp_enabled)
    await events.emit("AUTH", "INFO", "Signed in", actor=f"user:{user.id}", fault=False,
                      data={"ip": client_ip(request), "mfa_pending": user.totp_enabled})
    return {"user": user_out(user, sess), "mfa_required": user.totp_enabled}


@router.post("/mfa", dependencies=[Depends(limited("mfa", 20, 300))])
async def mfa(body: CodeIn, auth: Auth = Depends(require_session), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    user = auth.user
    if not user.totp_enabled or not user.totp_secret_enc:
        raise HTTPException(400, "2FA isn't turned on for this account.")
    await rate_limit(f"mfa-user:{user.id}", 8, 300)
    step = sec.verify_totp(sec.decrypt(user.totp_secret_enc), body.code, user.totp_last_step)
    if step is None:
        await events.emit("AUTH", "WARN", "Wrong 2FA code", actor=f"user:{user.id}", fault=False)
        raise HTTPException(401, "That code didn't work. Codes change every 30 seconds.")
    user.totp_last_step = step
    auth.session.mfa_verified = True
    return {"user": user_out(user, auth.session)}


@router.post("/logout", dependencies=[Depends(csrf)])
async def logout(response: Response, auth: Auth = Depends(require_session)) -> dict[str, str]:
    auth.session.revoked = True
    response.delete_cookie(sec.SESSION_COOKIE, path="/")
    return {"ok": "signed out"}


@router.post("/logout-all", dependencies=[Depends(csrf)])
async def logout_all(response: Response, auth: Auth = Depends(require_session),
                     session: AsyncSession = Depends(db)) -> dict[str, Any]:
    res = await session.execute(update(m.AuthSession).where(m.AuthSession.user_id == auth.user.id,
                                                            m.AuthSession.revoked.is_(False)).values(revoked=True))
    response.delete_cookie(sec.SESSION_COOKIE, path="/")
    await events.emit("AUTH", "INFO", "Signed out everywhere", actor=auth.actor, fault=False)
    return {"ok": True, "sessions_ended": getattr(res, "rowcount", None)}


@router.get("/me")
async def me(auth: Auth = Depends(require_session)) -> dict[str, Any]:
    return {"user": user_out(auth.user, auth.session)}


@router.get("/sessions")
async def sessions(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.AuthSession).where(
        m.AuthSession.user_id == auth.user.id, m.AuthSession.revoked.is_(False),
        m.AuthSession.expires_at > datetime.now(UTC)).order_by(m.AuthSession.last_seen.desc()))).scalars().all()
    return {"sessions": [{"id": r.id, "created_at": r.created_at.isoformat(), "last_seen": r.last_seen.isoformat(),
                          "ip": r.ip, "user_agent": r.user_agent, "current": r.id == auth.session.id} for r in rows]}


@router.delete("/sessions/{sid}", dependencies=[Depends(csrf)])
async def end_session(sid: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    row = await session.get(m.AuthSession, sid)
    if row is None or row.user_id != auth.user.id:
        raise HTTPException(404, "Session not found.")
    row.revoked = True
    return {"ok": True}


@router.post("/password", dependencies=[Depends(csrf)])
async def change_password(body: PasswordIn, auth: Auth = Depends(require_user),
                          session: AsyncSession = Depends(db)) -> dict[str, bool]:
    if not sec.verify_password(auth.user.password_hash, body.old_password):
        raise HTTPException(400, "Current password is wrong.")
    problem = sec.password_problem(body.new_password, auth.user.email)
    if problem:
        raise HTTPException(400, problem)
    auth.user.password_hash = sec.hash_password(body.new_password)
    await session.execute(update(m.AuthSession).where(m.AuthSession.user_id == auth.user.id,
                                                      m.AuthSession.id != auth.session.id).values(revoked=True))
    await events.emit("AUTH", "INFO", "Password changed; other sessions signed out", actor=auth.actor, fault=False)
    return {"ok": True}


@router.post("/reset", dependencies=[Depends(limited("reset", 10, 3600))])
async def reset_password(body: ResetIn, session: AsyncSession = Depends(db)) -> dict[str, bool]:
    tok = await session.get(m.OneTimeToken, sec.token_hash(body.token))
    now = datetime.now(UTC)
    if tok is None or tok.purpose != "reset" or tok.used_at or tok.expires_at < now:
        raise HTTPException(400, "That reset link is invalid or expired.")
    user = (await session.execute(select(m.User).where(m.User.email == tok.email))).scalar_one_or_none()
    if user is None:
        raise HTTPException(400, "Account not found.")
    problem = sec.password_problem(body.password, user.email)
    if problem:
        raise HTTPException(400, problem)
    user.password_hash, user.failed_logins, user.locked_until = sec.hash_password(body.password), 0, None
    tok.used_at = now
    await session.execute(update(m.AuthSession).where(m.AuthSession.user_id == user.id).values(revoked=True))
    await events.emit("AUTH", "INFO", "Password reset with a one-time link", actor=f"user:{user.id}", fault=False)
    return {"ok": True}


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/verify-email", dependencies=[Depends(limited("verify", 30, 3600))])
async def verify_email(body: TokenIn, session: AsyncSession = Depends(db)) -> dict[str, bool]:
    tok = await session.get(m.OneTimeToken, sec.token_hash(body.token))
    if tok is None or tok.purpose != "verify" or tok.used_at or tok.expires_at < datetime.now(UTC):
        raise HTTPException(400, "That verification link is invalid or expired.")
    await session.execute(update(m.User).where(m.User.email == tok.email).values(email_verified=True))
    tok.used_at = datetime.now(UTC)
    return {"ok": True}


# ---------------------------------------------------------------- TOTP enrolment
@router.post("/totp/setup", dependencies=[Depends(csrf)])
async def totp_setup(auth: Auth = Depends(require_session)) -> dict[str, str]:
    if auth.user.totp_enabled and not auth.session.mfa_verified:
        raise HTTPException(401, "Enter your current 2FA code first.")
    secret = sec.new_totp_secret()
    await redis().set(f"ticklock:totp-pending:{auth.user.id}", sec.encrypt(secret), ex=600)
    return {"secret": secret, "otpauth_uri": sec.totp_uri(secret, auth.user.email)}


@router.post("/totp/enable", dependencies=[Depends(csrf), Depends(limited("totp-enable", 20, 600))])
async def totp_enable(body: CodeIn, auth: Auth = Depends(require_session)) -> dict[str, Any]:
    blob = await redis().get(f"ticklock:totp-pending:{auth.user.id}")
    if not blob:
        raise HTTPException(400, "Start 2FA setup again (the QR code expired).")
    secret = sec.decrypt(str(blob))
    step = sec.verify_totp(secret, body.code, None)
    if step is None:
        raise HTTPException(400, "That code didn't match. Check the time on your phone and try again.")
    auth.user.totp_secret_enc, auth.user.totp_enabled, auth.user.totp_last_step = sec.encrypt(secret), True, step
    auth.session.mfa_verified = True
    await redis().delete(f"ticklock:totp-pending:{auth.user.id}")
    await events.emit("AUTH", "INFO", "2FA turned on", actor=auth.actor, fault=False)
    return {"user": user_out(auth.user, auth.session)}


@router.post("/totp/disable", dependencies=[Depends(csrf)])
async def totp_disable(body: CodeIn, auth: Auth = Depends(require_user)) -> dict[str, Any]:
    if sec.role_at_least(auth.user.role, "admin"):
        raise HTTPException(400, "2FA is required for owners and admins.")
    if not auth.user.totp_secret_enc or sec.verify_totp(sec.decrypt(auth.user.totp_secret_enc), body.code,
                                                         auth.user.totp_last_step) is None:
        raise HTTPException(400, "That code didn't work.")
    auth.user.totp_enabled, auth.user.totp_secret_enc = False, None
    await events.emit("AUTH", "WARN", "2FA turned off", actor=auth.actor, fault=False)
    return {"user": user_out(auth.user, auth.session)}


# ---------------------------------------------------------------- passkeys (WebAuthn)
def _rp() -> tuple[str, str]:
    url = get_settings().public_url
    host = urlsplit(url).hostname or "localhost"
    return host, url.rstrip("/")


@router.post("/passkey/register/options", dependencies=[Depends(csrf)])
async def passkey_register_options(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> Any:
    rp_id, _ = _rp()
    creds = (await session.execute(select(m.WebAuthnCredential).where(
        m.WebAuthnCredential.user_id == auth.user.id))).scalars().all()
    opts = generate_registration_options(
        rp_id=rp_id, rp_name=get_settings().app_name, user_name=auth.user.email,
        user_id=str(auth.user.id).encode(), user_display_name=auth.user.display_name,
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                               user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id)) for c in creds],
    )
    await redis().set(f"ticklock:webauthn-reg:{auth.user.id}", bytes_to_base64url(opts.challenge), ex=300)
    return json.loads(options_to_json(opts))


@router.post("/passkey/register/verify", dependencies=[Depends(csrf)])
async def passkey_register_verify(request: Request, auth: Auth = Depends(require_user),
                                  session: AsyncSession = Depends(db)) -> dict[str, bool]:
    body = await request.json()
    challenge = await redis().get(f"ticklock:webauthn-reg:{auth.user.id}")
    if not challenge:
        raise HTTPException(400, "Passkey setup timed out. Try again.")
    rp_id, origin = _rp()
    try:
        ver = verify_registration_response(credential=body.get("credential", body), expected_challenge=base64url_to_bytes(str(challenge)),
                                           expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True)
    except Exception as exc:
        raise HTTPException(400, f"Passkey couldn't be verified: {type(exc).__name__}") from exc
    session.add(m.WebAuthnCredential(user_id=auth.user.id, credential_id=bytes_to_base64url(ver.credential_id),
                                     public_key=bytes_to_base64url(ver.credential_public_key),
                                     sign_count=ver.sign_count, name=str(body.get("name") or "Passkey")[:60]))
    await redis().delete(f"ticklock:webauthn-reg:{auth.user.id}")
    await events.emit("AUTH", "INFO", "Passkey added", actor=auth.actor, fault=False)
    return {"ok": True}


@router.post("/passkey/login/options", dependencies=[Depends(limited("passkey", 30, 300))])
async def passkey_login_options() -> Any:
    rp_id, _ = _rp()
    opts = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    chal = bytes_to_base64url(opts.challenge)
    await redis().set(f"ticklock:webauthn-auth:{chal}", "1", ex=300)
    return json.loads(options_to_json(opts))


@router.post("/passkey/login/verify", dependencies=[Depends(limited("passkey", 30, 300))])
async def passkey_login_verify(request: Request, response: Response, session: AsyncSession = Depends(db)) -> dict[str, Any]:
    body = await request.json()
    cred = body.get("credential", body)
    try:
        client_data = json.loads(base64url_to_bytes(cred["response"]["clientDataJSON"]))
        chal = client_data["challenge"]
    except Exception as exc:
        raise HTTPException(400, "Malformed passkey response.") from exc
    if not await redis().delete(f"ticklock:webauthn-auth:{chal}"):
        raise HTTPException(400, "Passkey sign-in timed out. Try again.")
    row = (await session.execute(select(m.WebAuthnCredential).where(
        m.WebAuthnCredential.credential_id == cred.get("id", "")))).scalar_one_or_none()
    if row is None:
        raise HTTPException(401, "This passkey isn't registered here.")
    rp_id, origin = _rp()
    try:
        ver = verify_authentication_response(credential=cred, expected_challenge=base64url_to_bytes(chal),
                                             expected_rp_id=rp_id, expected_origin=origin,
                                             credential_public_key=base64url_to_bytes(row.public_key),
                                             credential_current_sign_count=row.sign_count, require_user_verification=True)
    except Exception as exc:
        raise HTTPException(401, f"Passkey sign-in failed: {type(exc).__name__}") from exc
    row.sign_count = ver.new_sign_count
    row.last_used_at = datetime.now(UTC)
    user = await session.get(m.User, row.user_id)
    if user is None or not user.is_active or user.banned:
        raise HTTPException(401, "Account unavailable.")
    sess = await start_session(session, response, request, user, mfa_verified=True)   # passkey = phishing-resistant MFA
    await events.emit("AUTH", "INFO", "Signed in with a passkey", actor=f"user:{user.id}", fault=False)
    return {"user": user_out(user, sess), "mfa_required": False}


@router.get("/settings-public")
async def public_settings(session: AsyncSession = Depends(db)) -> dict[str, Any]:
    s: RuntimeSettings
    s, _ = await current_settings(session)
    cfg = get_settings()
    return {"app_name": cfg.app_name, "open_signup": s.open_signup, "paid_plans_enabled": s.paid_plans_enabled,
            "email_enabled": bool(cfg.smtp_host), "stripe_enabled": bool(cfg.stripe_secret_key)}


# ---------------------------------------------------------------- account extras
class EmailIn(BaseModel):
    email: EmailStr


class ProfileIn(BaseModel):
    display_name: str = Field(min_length=2, max_length=40)


@router.post("/reset/request", dependencies=[Depends(limited("reset-request", 5, 3600))])
async def reset_request(body: EmailIn, session: AsyncSession = Depends(db)) -> dict[str, str]:
    """Same answer whether or not the account exists (no account discovery)."""
    from ticklock.api.mail import email_enabled, send_reset
    if not email_enabled():
        return {"message": "Email isn't set up on this PolyCracker yet. Ask the owner or an admin for a one-time "
                           "reset link (Admin → Users → Reset link)."}
    user = (await session.execute(select(m.User).where(m.User.email == _norm(body.email)))).scalar_one_or_none()
    if user and user.is_active and not user.banned:
        await send_reset(session, user)
    return {"message": "If that email has an account, a reset link is on its way (valid 2 hours)."}


@router.post("/verify-email/resend", dependencies=[Depends(csrf), Depends(limited("verify-resend", 5, 3600))])
async def verify_resend(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, str]:
    from ticklock.api.mail import email_enabled, send_verification
    if auth.user.email_verified:
        return {"message": "Your email is already verified."}
    if not email_enabled():
        return {"message": "Email isn't set up on this PolyCracker yet, so verification emails can't be sent."}
    await send_verification(session, auth.user)
    return {"message": f"Verification email sent to {auth.user.email}."}


@router.get("/passkeys")
async def passkeys(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.WebAuthnCredential).where(m.WebAuthnCredential.user_id == auth.user.id)
                                  .order_by(m.WebAuthnCredential.created_at))).scalars().all()
    return {"passkeys": [{"id": r.id, "name": r.name, "created_at": r.created_at.isoformat(),
                          "last_used": r.last_used_at.isoformat() if r.last_used_at else None} for r in rows]}


@router.delete("/passkeys/{pid}", dependencies=[Depends(csrf)])
async def delete_passkey(pid: int, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    row = await session.get(m.WebAuthnCredential, pid)
    if row is None or row.user_id != auth.user.id:
        raise HTTPException(404, "Passkey not found.")
    await session.delete(row)
    await events.emit("AUTH", "INFO", "Passkey removed", actor=auth.actor, fault=False)
    return {"ok": True}


def looks_like_staff(name: str) -> bool:
    """Names members may not take: roles, the site, the bot and the owner (D49), old names included."""
    cfg = get_settings()
    words = {"admin", "moderator", "support", "ticklock", "owner", "staff", "polymarket",
             *(n.lower().replace(" ", "") for n in (cfg.app_name, cfg.engine_name, cfg.owner_name) if n)}
    flat = name.lower().replace(" ", "")
    return any(w and w in flat for w in words)


@router.put("/profile", dependencies=[Depends(csrf)])
async def profile(body: ProfileIn, auth: Auth = Depends(require_user)) -> dict[str, Any]:
    from ticklock.chat_safety import clean, domain_problem
    name = clean(body.display_name)
    if len(name) < 2 or "@" in name or "http" in name.lower() or (domain_problem(name) is not None and "." in name):
        raise HTTPException(400, "Pick a plain display name (no links or @).")
    if not auth.user.staff_badge and auth.user.role != "owner" and looks_like_staff(name):
        raise HTTPException(400, "That name looks like staff — pick another so members aren't misled.")
    auth.user.display_name = name
    return {"user": user_out(auth.user, auth.session)}

