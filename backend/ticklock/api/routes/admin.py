"""Admin: users, invites, Setup & Ops (GitHub Actions buttons), server health, billing overview."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events
from ticklock.api import security as sec
from ticklock.api.deps import Auth, csrf, db, require_role
from ticklock.api.guards import Confirmed, require_fresh_code
from ticklock.api.routes.bot import engine_state
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.settings import get_settings

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin = require_role("admin")

BUTTONS = [
    ("check-setup", "0-check-setup.yml", "0 · Check my setup", "Checks every key and account PolyCracker uses and explains anything missing.", False),
    ("setup-server", "1-setup-server.yml", "1 · Set up server", "Creates or repairs the AWS server and reinstalls PolyCracker on it. Data is kept.", True),
    ("deploy-backend", "2-deploy-backend.yml", "2 · Deploy backend", "Ships the latest backend; rolls back by itself if the new version fails its health check.", False),
    ("deploy-frontend", "3-deploy-frontend.yml", "3 · Deploy frontend", "Builds and publishes the dashboard to Cloudflare.", False),
    ("connect-domain", "4-connect-domain.yml", "4 · Connect domain", "Points your own domain at the dashboard (needs CUSTOM_DOMAIN).", False),
    ("health-check", "5-health-check.yml", "5 · Health check", "Tests the public site, every service, the feeds and latency to the venue.", False),
    ("update-everything", "update-everything.yml", "Update everything", "Deploy backend, then frontend, then a health check.", False),
    ("rollback", "rollback.yml", "Roll back", "Returns the server to the previous version.", True),
    ("backup-now", "backup-now.yml", "Backup now", "Encrypted database backup plus a disk snapshot.", False),
]


class UserChange(Confirmed):
    role: str | None = Field(None, pattern="^(member|moderator|admin)$")
    staff_badge: bool | None = None
    is_active: bool | None = None
    sign_out: bool = False
    reset_link: bool = False


class InviteIn(BaseModel):
    role: str = Field("member", pattern="^(member|moderator)$")
    max_uses: int = Field(1, ge=1, le=100)
    days: int = Field(7, ge=1, le=90)
    note: str = Field("", max_length=80)


# ---------------------------------------------------------------- users
@router.get("/users")
async def users(q: str = "", auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    stmt = select(m.User).order_by(desc(m.User.created_at)).limit(300)
    if q.strip():
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(m.User.email).like(like), func.lower(m.User.display_name).like(like)))
    rows = (await session.execute(stmt)).scalars().all()
    return {"users": [{"id": u.id, "email": u.email, "display_name": u.display_name, "role": u.role, "plan": u.plan,
                       "is_active": u.is_active, "banned": u.banned, "staff_badge": u.staff_badge,
                       "muted_until": u.muted_until.isoformat() if u.muted_until else None, "totp_enabled": u.totp_enabled,
                       "email_verified": u.email_verified, "created_at": u.created_at.isoformat(),
                       "last_login": u.last_login.isoformat() if u.last_login else None, "is_test": u.is_test} for u in rows]}


@router.post("/users/{uid}", dependencies=[Depends(csrf)])
async def change_user(uid: int, body: UserChange, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    u = await session.get(m.User, uid)
    if u is None:
        raise HTTPException(404, "User not found.")
    if u.id == auth.user.id or u.role == "owner":
        raise HTTPException(403, "You can't change your own account or the owner's here.")
    out: dict[str, Any] = {"ok": True}
    changes: dict[str, Any] = {}
    if body.role is not None and body.role != u.role:
        if body.role == "admin" and auth.user.role != "owner":
            raise HTTPException(403, "Only the owner can make someone an admin.")
        if u.role == "admin" and auth.user.role != "owner":
            raise HTTPException(403, "Only the owner can change an admin's role.")
        changes["role"] = [u.role, body.role]
        u.role = body.role
    if body.staff_badge is not None:
        changes["staff_badge"] = body.staff_badge
        u.staff_badge = body.staff_badge
    if body.is_active is not None:
        changes["is_active"] = body.is_active
        u.is_active = body.is_active
    if body.sign_out or body.is_active is False:
        await session.execute(update(m.AuthSession).where(m.AuthSession.user_id == u.id).values(revoked=True))
        changes["signed_out"] = True
    if body.reset_link:
        token = sec.new_token()
        session.add(m.OneTimeToken(token_hash=sec.token_hash(token), purpose="reset", email=u.email,
                                   expires_at=datetime.now(UTC) + timedelta(hours=24)))
        out["reset_link"] = f"{get_settings().public_url.rstrip('/')}/reset?token={token}"
        changes["reset_link"] = "created"
    await events.emit("USER", "WARN" if "role" in changes else "INFO", f"Admin changed user {u.display_name}",
                      actor=auth.actor, reason=body.reason, fault=False, data={"user": u.id, "changes": changes})
    return out


# ---------------------------------------------------------------- invites
@router.get("/invites")
async def invites(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.Invite).order_by(desc(m.Invite.created_at)).limit(200))).scalars().all()
    names = {u.id: u.display_name for u in (await session.execute(select(m.User).where(
        m.User.id.in_({r.created_by for r in rows})))).scalars()}
    return {"invites": [{"id": r.id, "role": r.role, "note": r.note, "uses": r.uses, "max_uses": r.max_uses,
                         "expires_at": r.expires_at.isoformat(), "revoked": r.revoked, "created_at": r.created_at.isoformat(),
                         "created_by": names.get(r.created_by, "?"), "hint": r.hint} for r in rows]}


@router.post("/invites", dependencies=[Depends(csrf)])
async def create_invite(body: InviteIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, str]:
    code = sec.new_token(18)
    session.add(m.Invite(code_hash=sec.token_hash(code), hint=code[-4:], role=body.role, max_uses=body.max_uses,
                         expires_at=datetime.now(UTC) + timedelta(days=body.days), created_by=auth.user.id, note=body.note))
    await events.emit("USER", "INFO", f"Invite created ({body.role}, {body.max_uses} use(s), {body.days} days)",
                      actor=auth.actor, fault=False, data={"note": body.note})
    return {"link": f"{get_settings().public_url.rstrip('/')}/signup?invite={code}"}


@router.delete("/invites/{iid}", dependencies=[Depends(csrf)])
async def revoke_invite(iid: int, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    inv = await session.get(m.Invite, iid)
    if inv is None:
        raise HTTPException(404, "Invite not found.")
    inv.revoked = True
    return {"ok": True}


# ---------------------------------------------------------------- health
def _meminfo() -> dict[str, float] | None:
    try:
        info = {k: int(v.split()[0]) for k, v in (ln.split(":", 1) for ln in open("/proc/meminfo") if ":" in ln)}
        return {"total_mb": info["MemTotal"] / 1024, "available_mb": info.get("MemAvailable", info["MemFree"]) / 1024}
    except (OSError, KeyError, ValueError):
        return None


@router.get("/health")
async def admin_health(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    db_info: dict[str, Any] = {"ok": False, "size_mb": None, "rows": {}}
    try:
        db_info["size_mb"] = float((await session.execute(text("select pg_database_size(current_database())"))).scalar_one()) / 1e6
        db_info["ok"] = True
        for t in ("index_ticks", "book_snapshots", "spot_ticks", "signal_events", "bot_trades", "markets"):
            try:
                n = (await session.execute(text("select approximate_row_count(:t)"), {"t": t})).scalar_one()
            except Exception:
                await session.rollback()
                n = (await session.execute(text("select reltuples::bigint from pg_class where relname = :t"), {"t": t})).scalar_one_or_none()
            db_info["rows"][t] = int(n or 0)
    except Exception as exc:
        checks.append({"name": "Database", "ok": False, "detail": type(exc).__name__})
    redis_info: dict[str, Any] = {"ok": False, "used_mb": None}
    try:
        mem = await redis().info("memory")
        redis_info = {"ok": True, "used_mb": float(mem.get("used_memory", 0)) / 1e6}
    except Exception as exc:
        checks.append({"name": "Redis", "ok": False, "detail": type(exc).__name__})
    eng = await engine_state()
    disk = None
    try:
        st = os.statvfs(get_settings().data_dir)
        disk = {"total_gb": st.f_frsize * st.f_blocks / 1e9, "free_gb": st.f_frsize * st.f_bavail / 1e9}
    except OSError:
        pass
    memory = _meminfo()
    hb = eng.get("heartbeat_age_ms")
    status = eng.get("status") or {}
    checks += [
        {"name": "Engine heartbeat", "ok": hb is not None and hb < 10_000, "detail": "missing" if hb is None else f"{hb / 1000:.1f} s"},
        {"name": "Engine mode", "ok": True, "detail": f"{status.get('mode', '?')}, {status.get('markets', 0)} markets tracked"},
        {"name": "Recorder", "ok": not status.get("recorder_errors"), "detail": f"{status.get('recorder_rows', 0):,} rows written, {status.get('recorder_errors', 0)} errors"},
        {"name": "Disk space", "ok": bool(disk and disk["free_gb"] > 5), "detail": f"{disk['free_gb']:.1f} GB free" if disk else "unknown"},
        {"name": "Memory", "ok": bool(memory and memory["available_mb"] > 300), "detail": f"{memory['available_mb']:.0f} MB available" if memory else "unknown"},
    ]
    try:
        load = list(os.getloadavg())
    except OSError:
        load = None
    return {"commit": get_settings().git_commit, "uptime_s": None, "engine": eng, "db": db_info, "redis": redis_info,
            "disk": disk, "memory": memory, "load": load, "checks": checks}


# ---------------------------------------------------------------- Setup & Ops (GitHub Actions)
def _gh() -> httpx.AsyncClient | None:
    tok = get_settings().github_token
    if not tok or not tok.get_secret_value():
        return None
    return httpx.AsyncClient(base_url="https://api.github.com", timeout=15, headers={
        "Authorization": f"Bearer {tok.get_secret_value()}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "PolyCracker"})


@router.get("/ops")
async def ops(auth: Auth = Depends(admin)) -> dict[str, Any]:
    repo = get_settings().github_repo
    gh = _gh()
    out = []
    for bid, wf, name, desc_, danger in BUTTONS:
        last = None
        if gh is not None:
            try:
                r = await gh.get(f"/repos/{repo}/actions/workflows/{wf}/runs", params={"per_page": 1})
                runs = r.json().get("workflow_runs") or [] if r.status_code == 200 else []
                if runs:
                    last = {"status": runs[0]["status"], "conclusion": runs[0]["conclusion"], "url": runs[0]["html_url"],
                            "created_at": runs[0]["created_at"]}
            except (httpx.HTTPError, ValueError, KeyError):
                last = None
        out.append({"id": bid, "name": name, "description": desc_, "danger": danger, "last_run": last})
    if gh is not None:
        await gh.aclose()
    return {"gh_token": gh is not None, "repo": repo, "actions_url": f"https://github.com/{repo}/actions", "buttons": out}


@router.post("/ops/{bid}", dependencies=[Depends(csrf)])
async def run_button(bid: str, body: Confirmed, auth: Auth = Depends(admin)) -> dict[str, str]:
    await require_fresh_code(auth, body.code)
    btn = next((b for b in BUTTONS if b[0] == bid), None)
    if btn is None:
        raise HTTPException(404, "Unknown button.")
    gh = _gh()
    if gh is None:
        raise HTTPException(400, "Add the TICKLOCK_GH_TOKEN secret (Actions: read and write) to run buttons from here.")
    repo = get_settings().github_repo
    ref = os.environ.get("TICKLOCK_DEPLOY_REF", "main")
    try:
        r = await gh.post(f"/repos/{repo}/actions/workflows/{btn[1]}/dispatches", json={"ref": ref})
    finally:
        await gh.aclose()
    if r.status_code not in (201, 204):
        raise HTTPException(502, f"GitHub refused to start the workflow (HTTP {r.status_code}). Check the token's permissions.")
    await events.emit("DEPLOY", "INFO", f"Button pressed from the dashboard: {btn[2]}", actor=auth.actor,
                      reason=body.reason, fault=False)
    return {"url": f"https://github.com/{repo}/actions/workflows/{btn[1]}"}


# ---------------------------------------------------------------- billing overview
@router.get("/billing")
async def billing(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    from ticklock.store import current_settings
    s = get_settings()
    rt, _ = await current_settings(session)
    plans = (await session.execute(select(m.Plan).order_by(m.Plan.position))).scalars().all()
    subs = (await session.execute(select(m.Subscription, m.User.email).join(m.User, m.User.id == m.Subscription.user_id)
                                  .order_by(desc(m.Subscription.updated_at)).limit(200))).all()
    key = s.stripe_secret_key.get_secret_value() if s.stripe_secret_key else ""
    mrr = sum(sub.amount_cents for sub, _ in subs if sub.status in ("active", "trialing")) / 100
    return {"enabled": rt.paid_plans_enabled, "stripe_ready": bool(key),
            "stripe_mode": "test" if key.startswith("sk_test") else "live" if key else "none",
            "webhook_ready": bool(s.stripe_webhook_secret and s.stripe_webhook_secret.get_secret_value()),
            "plans": [{"id": p.id, "name": p.name, "price_usd_month": f"{p.price_cents / 100:.2f}", "stripe_price_id": p.stripe_price_id,
                       "active": p.active} for p in plans],
            "subscriptions": [{"user": email, "plan": sub.plan_id, "status": sub.status,
                               "current_period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
                               "updated_at": sub.updated_at.isoformat()} for sub, email in subs],
            "mrr_usd": mrr}


@router.get("/ai-usage")
async def ai_usage_admin(auth: Auth = Depends(admin), days: int = Query(30, ge=1, le=365),
                         session: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    total = (await session.execute(select(func.coalesce(func.sum(m.AiUsage.cost_usd), 0)).where(m.AiUsage.ts >= since))).scalar_one()
    return {"days": days, "cost_usd": float(total)}
