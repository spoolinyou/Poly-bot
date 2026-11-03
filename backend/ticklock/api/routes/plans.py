"""Paid plans (built, switched off by default): plans, Stripe Checkout, billing portal, webhooks.

Card data never touches TickLock: Stripe hosts checkout and the portal. Webhooks are verified
with the signing secret and processed once each (stripe_events table).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events
from ticklock.api.deps import Auth, csrf, db, require_user
from ticklock.db import models as m
from ticklock.settings import get_settings
from ticklock.store import current_settings

router = APIRouter(tags=["plans"])


class CheckoutIn(BaseModel):
    plan: str


def stripe_client() -> Any:
    import stripe
    s = get_settings()
    key = s.stripe_secret_key.get_secret_value() if s.stripe_secret_key else ""
    if not key:
        raise HTTPException(400, "Payments aren't connected (Stripe keys missing).")
    return stripe.StripeClient(key, base_addresses={"api": s.stripe_api_base})


@router.get("/api/plans")
async def plans(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rt, _ = await current_settings(session)
    s = get_settings()
    rows = (await session.execute(select(m.Plan).where(m.Plan.active.is_(True)).order_by(m.Plan.position))).scalars().all()
    sub = (await session.execute(select(m.Subscription).where(m.Subscription.user_id == auth.user.id)
                                 .order_by(m.Subscription.updated_at.desc()).limit(1))).scalar_one_or_none()
    return {"enabled": rt.paid_plans_enabled, "stripe_ready": bool(s.stripe_secret_key and s.stripe_secret_key.get_secret_value()),
            "current": {"plan": auth.user.plan, "status": sub.status if sub else None,
                        "renews_at": sub.current_period_end.isoformat() if sub and sub.current_period_end else None},
            "plans": [{"id": p.id, "name": p.name, "price_usd_month": f"{p.price_cents / 100:.2f}", "features": p.features,
                       "delay_s": p.signal_delay_s} for p in rows]}


@router.post("/api/billing/checkout", dependencies=[Depends(csrf)])
async def checkout(body: CheckoutIn, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, str]:
    rt, _ = await current_settings(session)
    if not rt.paid_plans_enabled:
        raise HTTPException(400, "Paid plans are switched off.")
    plan = await session.get(m.Plan, body.plan)
    if plan is None or not plan.active or plan.price_cents <= 0 or not plan.stripe_price_id:
        raise HTTPException(400, "That plan isn't available for purchase.")
    client = stripe_client()
    base = get_settings().public_url.rstrip("/")
    params: dict[str, Any] = {
        "mode": "subscription", "line_items": [{"price": plan.stripe_price_id, "quantity": 1}],
        "success_url": f"{base}/plans?checkout=success", "cancel_url": f"{base}/plans?checkout=cancel",
        "client_reference_id": str(auth.user.id), "metadata": {"user_id": str(auth.user.id), "plan": plan.id},
        "subscription_data": {"metadata": {"user_id": str(auth.user.id), "plan": plan.id},
                              **({"trial_period_days": plan.trial_days} if plan.trial_days else {})},
        "allow_promotion_codes": True,
    }
    if auth.user.stripe_customer_id:
        params["customer"] = auth.user.stripe_customer_id
    else:
        params["customer_email"] = auth.user.email
    sess = await client.v1.checkout.sessions.create_async(params=params)
    return {"url": sess.url}


@router.post("/api/billing/portal", dependencies=[Depends(csrf)])
async def portal(auth: Auth = Depends(require_user)) -> dict[str, str]:
    if not auth.user.stripe_customer_id:
        raise HTTPException(400, "No billing account yet.")
    client = stripe_client()
    sess = await client.v1.billing_portal.sessions.create_async(params={
        "customer": auth.user.stripe_customer_id, "return_url": f"{get_settings().public_url.rstrip('/')}/plans"})
    return {"url": sess.url}


async def _apply_subscription(session: AsyncSession, obj: dict[str, Any], status: str | None = None) -> None:
    meta = obj.get("metadata") or {}
    uid = int(meta.get("user_id") or 0)
    user = await session.get(m.User, uid) if uid else (await session.execute(
        select(m.User).where(m.User.stripe_customer_id == obj.get("customer")))).scalar_one_or_none()
    if user is None:
        return
    plan_id = meta.get("plan") or "pro"
    sub = (await session.execute(select(m.Subscription).where(m.Subscription.stripe_subscription_id == obj["id"]))
           ).scalar_one_or_none()
    if sub is None:
        sub = m.Subscription(user_id=user.id, plan_id=plan_id, status=status or obj.get("status", "active"),
                             stripe_subscription_id=obj["id"])
        session.add(sub)
    sub.status = status or obj.get("status", sub.status)
    period_end = obj.get("current_period_end") or ((obj.get("items") or {}).get("data") or [{}])[0].get("current_period_end")
    sub.current_period_end = datetime.fromtimestamp(period_end, UTC) if period_end else None
    item = ((obj.get("items") or {}).get("data") or [{}])[0]
    sub.amount_cents = int(((item.get("price") or {}).get("unit_amount")) or sub.amount_cents or 0)
    user.stripe_customer_id = user.stripe_customer_id or obj.get("customer")
    user.plan = plan_id if sub.status in ("active", "trialing", "past_due") else "free"


@router.post("/api/billing/webhook")
async def webhook(request: Request, session: AsyncSession = Depends(db)) -> dict[str, bool]:
    s = get_settings()
    secret = s.stripe_webhook_secret.get_secret_value() if s.stripe_webhook_secret else ""
    if not secret:
        raise HTTPException(400, "Webhook secret not configured.")
    payload = await request.body()
    import stripe
    try:
        event = stripe.Webhook.construct_event(payload, request.headers.get("stripe-signature"), secret)
    except (ValueError, stripe.SignatureVerificationError) as exc:
        raise HTTPException(400, "Invalid Stripe signature.") from exc
    if await session.get(m.StripeEvent, event["id"]):
        return {"ok": True}                       # already processed (Stripe retries)
    session.add(m.StripeEvent(id=event["id"], type=event["type"]))
    obj = event["data"]["object"]
    etype = event["type"]
    if etype == "checkout.session.completed" and obj.get("subscription"):
        uid = int((obj.get("metadata") or {}).get("user_id") or obj.get("client_reference_id") or 0)
        user = await session.get(m.User, uid) if uid else None
        if user is not None:
            user.stripe_customer_id = obj.get("customer") or user.stripe_customer_id
            await _apply_subscription(session, {"id": obj["subscription"], "customer": obj.get("customer"),
                                                "metadata": obj.get("metadata") or {}, "status": "active"})
    elif etype in ("customer.subscription.created", "customer.subscription.updated"):
        await _apply_subscription(session, obj)
    elif etype == "customer.subscription.deleted":
        await _apply_subscription(session, obj, status="canceled")
    elif etype == "invoice.payment_failed":
        sub_id = obj.get("subscription")
        if sub_id:
            await _apply_subscription(session, {"id": sub_id, "customer": obj.get("customer"),
                                                "metadata": (obj.get("subscription_details") or {}).get("metadata") or {}},
                                      status="past_due")
    await events.emit("USER", "INFO", f"Stripe: {etype}", actor="system", fault=False, data={"stripe_event": event["id"]})
    return {"ok": True}
