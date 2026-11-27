"""Owner's site settings (DECISIONS D48): plans and prices (kept in step with Stripe), and the status of
every key the site needs, with an Apply button that loads changed keys onto the server.

Secret keys never pass through here (CLAUDE.md hard rule): the owner changes them in the repository's
GitHub secrets, and Apply re-deploys the running commit, which copies them to the server's protected
store (infra/scripts/sync_secrets.sh). This page only says whether each key is set and which Stripe mode
it is in, never any part of a value.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events
from ticklock.api.deps import Auth, csrf, db, require_role
from ticklock.api.guards import Confirmed, require_fresh_code
from ticklock.api.routes.admin import _gh
from ticklock.db import models as m
from ticklock.settings import get_settings

log = logging.getLogger("ticklock.api")
router = APIRouter(prefix="/api/admin/site", tags=["site"])
owner = require_role("admin")

# Every key the site uses that the owner may need to change, where to get it, and what it unlocks.
# Trading (Polymarket) keys are deliberately not listed: they are never managed from the website.
KEYS = [
    ("STRIPE_SECRET_KEY", "Stripe secret key", "Charges members (checkout and billing portal).",
     "https://dashboard.stripe.com/apikeys"),
    ("STRIPE_PUBLISHABLE_KEY", "Stripe publishable key", "Shown to the browser at checkout (not secret, kept with the others).",
     "https://dashboard.stripe.com/apikeys"),
    ("STRIPE_WEBHOOK_SECRET", "Stripe webhook signing secret", "Lets PolyCracker trust Stripe's subscription updates.",
     "https://dashboard.stripe.com/webhooks"),
    ("ANTHROPIC_API_KEY", "AI API key (Anthropic)", "The AI helpers (explain, troubleshoot).",
     "https://console.anthropic.com/settings/keys"),
    ("TICKLOCK_GH_TOKEN", "GitHub token for buttons", "Lets this dashboard press the deploy buttons (needed for Apply).",
     "https://github.com/settings/personal-access-tokens"),
]


def _value(name: str) -> str:
    s = get_settings()
    v = {"STRIPE_SECRET_KEY": s.stripe_secret_key, "STRIPE_PUBLISHABLE_KEY": s.stripe_publishable_key,
         "STRIPE_WEBHOOK_SECRET": s.stripe_webhook_secret, "ANTHROPIC_API_KEY": s.anthropic_api_key,
         "TICKLOCK_GH_TOKEN": s.github_token}.get(name)
    if v is None:
        return ""
    return v if isinstance(v, str) else v.get_secret_value()


def _mode(name: str, v: str) -> str | None:
    """Stripe's own prefix says test or live; nothing else about the value is ever reported."""
    if not v or not name.startswith("STRIPE_") or name == "STRIPE_WEBHOOK_SECRET":
        return None
    return "test" if "_test_" in v[:8] else "live" if "_live_" in v[:8] else "unknown"


def key_status() -> dict[str, Any]:
    repo = get_settings().github_repo
    keys = []
    for name, label, what, get_it in KEYS:
        v = _value(name)
        keys.append({"name": name, "label": label, "what": what, "set": bool(v), "mode": _mode(name, v),
                     "get_it": get_it, "edit_url": f"https://github.com/{repo}/settings/secrets/actions/{name}",
                     "new_url": f"https://github.com/{repo}/settings/secrets/actions/new"})
    modes = {k["mode"] for k in keys if k["mode"] in ("test", "live")}
    warnings = []
    if len(modes) > 1:
        warnings.append("The Stripe secret and publishable keys are from different modes (one test, one live). Checkout will fail.")
    sk = next(k for k in keys if k["name"] == "STRIPE_SECRET_KEY")
    wh = next(k for k in keys if k["name"] == "STRIPE_WEBHOOK_SECRET")
    if sk["set"] and not wh["set"]:
        warnings.append("Stripe is connected but the webhook secret is missing: subscriptions won't update after payment.")
    return {"keys": keys, "warnings": warnings}


class PlanIn(Confirmed):
    name: str = Field(min_length=1, max_length=40)
    price_cents: int = Field(ge=0, le=100_000)
    interval: str = Field("month", pattern="^(month|year)$")
    trial_days: int = Field(0, ge=0, le=90)
    features: list[str] = Field(default_factory=list, max_length=12)
    signal_delay_s: int = Field(0, ge=0, le=3600)
    active: bool = True
    position: int = Field(0, ge=0, le=100)

    @field_validator("features")
    @classmethod
    def _features(cls, v: list[str]) -> list[str]:
        out = [f.strip() for f in v if f.strip()]
        if any(len(f) > 120 for f in out):
            raise ValueError("each feature is at most 120 characters")
        return out


class NewPlanIn(PlanIn):
    id: str = Field(pattern=r"^[a-z0-9_-]{2,16}$")


def _plan_dict(p: m.Plan) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "price_cents": p.price_cents, "interval": p.interval, "trial_days": p.trial_days,
            "features": p.features or [], "signal_delay_s": p.signal_delay_s, "stripe_price_id": p.stripe_price_id,
            "active": p.active, "position": p.position}


async def sync_stripe_price(plan: m.Plan, old_price_id: str | None) -> tuple[str | None, str]:
    """Stripe prices can't be edited: a new price is made (on the same product) and the old one archived.
    Members already subscribed keep the price they signed up at. Returns (new price id or None, note)."""
    if plan.price_cents <= 0:
        return None, "free plan: no Stripe price"
    from ticklock.api.routes.plans import stripe_client
    try:
        client = stripe_client()
    except HTTPException:
        return None, "Stripe isn't connected: this plan can't be bought until it is and the price is saved again"
    product = None
    if old_price_id:
        try:
            old = await client.v1.prices.retrieve_async(old_price_id)
            product = old.product if isinstance(old.product, str) else getattr(old.product, "id", None)
        except Exception:
            product = None
    if product is None:
        prod = await client.v1.products.create_async(params={"name": f"{get_settings().app_name} {plan.name}", "metadata": {"plan": plan.id}})
        product = prod.id
    params: dict[str, Any] = {"product": product, "unit_amount": plan.price_cents, "currency": "usd",
                              "recurring": {"interval": plan.interval}, "metadata": {"plan": plan.id}}
    price = await client.v1.prices.create_async(params=params)
    if old_price_id and old_price_id != price.id:
        try:
            await client.v1.prices.update_async(old_price_id, params={"active": False})
        except Exception as exc:      # it can't be chosen anyway: checkout uses the new id
            log.warning("old Stripe price %s not archived: %s", old_price_id, type(exc).__name__)
    return price.id, "new Stripe price created; members already subscribed keep their old price"


@router.get("")
async def site(auth: Auth = Depends(owner), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    plans = (await session.execute(select(m.Plan).order_by(m.Plan.position, m.Plan.id))).scalars().all()
    s = get_settings()
    return {"plans": [_plan_dict(p) for p in plans], **key_status(), "repo": s.github_repo,
            "deployed_commit": s.git_commit, "can_apply": _gh() is not None and len(s.git_commit) >= 7,
            "rule": "Keys are changed in GitHub secrets and loaded by Apply; they never pass through this site."}


async def _save_plan(session: AsyncSession, plan: m.Plan, body: PlanIn, auth: Auth, created: bool) -> dict[str, Any]:
    old_price, old_interval, old_id = plan.price_cents, plan.interval, plan.stripe_price_id
    plan.name, plan.price_cents, plan.interval, plan.trial_days = body.name, body.price_cents, body.interval, body.trial_days
    plan.features, plan.signal_delay_s, plan.active, plan.position = body.features, body.signal_delay_s, body.active, body.position
    note = "saved"
    if created or plan.price_cents != old_price or plan.interval != old_interval or (plan.price_cents > 0 and not old_id):
        new_id, note = await sync_stripe_price(plan, old_id)
        plan.stripe_price_id = new_id
    await session.commit()
    await events.emit("ADMIN", "INFO", f"Plan {plan.id} {'created' if created else 'updated'}: "
                      f"${plan.price_cents / 100:.2f}/{plan.interval}{'' if plan.active else ' (hidden)'}",
                      actor=auth.actor, reason=body.reason, fault=False,
                      data={"plan": plan.id, "price_cents": plan.price_cents, "was_cents": old_price, "note": note})
    return {"plan": _plan_dict(plan), "note": note}


@router.put("/plans/{plan_id}", dependencies=[Depends(csrf)])
async def update_plan(plan_id: str, body: PlanIn, auth: Auth = Depends(owner),
                      session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    plan = await session.get(m.Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "No such plan.")
    if plan_id == "free" and body.price_cents != 0:
        raise HTTPException(400, "The free plan stays free; make a new plan for a paid tier.")
    return await _save_plan(session, plan, body, auth, created=False)


@router.post("/plans", dependencies=[Depends(csrf)])
async def create_plan(body: NewPlanIn, auth: Auth = Depends(owner), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    if await session.get(m.Plan, body.id) is not None:
        raise HTTPException(409, "A plan with that id already exists.")
    plan = m.Plan(id=body.id)
    session.add(plan)
    return await _save_plan(session, plan, body, auth, created=True)


@router.post("/apply-keys", dependencies=[Depends(csrf)])
async def apply_keys(body: Confirmed, auth: Auth = Depends(owner)) -> dict[str, str]:
    """Re-deploy the commit that is running now: the deploy copies the GitHub secrets to the server and
    restarts the services, so changed keys take effect. The code doesn't change."""
    await require_fresh_code(auth, body.code)
    s = get_settings()
    if len(s.git_commit) < 7 or s.git_commit == "unknown":
        raise HTTPException(400, "The server doesn't know which commit it runs; press 2 · Deploy backend in GitHub Actions.")
    gh = _gh()
    if gh is None:
        raise HTTPException(400, "Add the TICKLOCK_GH_TOKEN secret (Actions: read and write) so Apply can run, "
                                 "or press 2 · Deploy backend in GitHub Actions yourself.")
    ref = os.environ.get("TICKLOCK_DEPLOY_REF", "main")
    try:
        r = await gh.post(f"/repos/{s.github_repo}/actions/workflows/2-deploy-backend.yml/dispatches",
                          json={"ref": ref, "inputs": {"ref": s.git_commit}})
    finally:
        await gh.aclose()
    if r.status_code not in (201, 204):
        raise HTTPException(502, f"GitHub refused to start the deploy (HTTP {r.status_code}). Check the token's permissions.")
    await events.emit("DEPLOY", "INFO", "Keys applied from Site settings: re-deploying the running commit",
                      actor=auth.actor, reason=body.reason, fault=False, data={"commit": s.git_commit[:12]})
    return {"url": f"https://github.com/{s.github_repo}/actions/workflows/2-deploy-backend.yml",
            "commit": s.git_commit[:12]}
