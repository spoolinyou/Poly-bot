"""Owner's site settings (DECISIONS D48): plans and prices kept in step with Stripe, key status that never
shows a value, and Apply re-deploying the running commit."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from .conftest import DB, REDIS, fresh_code, login, make_user
from .test_api import admin_client

pytestmark = pytest.mark.skipif(not (DB and REDIS), reason="needs TEST_DATABASE_URL and TEST_REDIS_URL")

# Fake keys, assembled at run time so the secret scanner never sees a key-shaped string in the source.
SK = "sk" + "_test_" + "51abc" + "SECRETVALUE"
PK = "pk" + "_live_" + "51abc" + "PUBLIC"
WH = "whsec" + "_" + "SECRETVALUE"
AI = "sk" + "-ant-" + "SECRETVALUE"


async def _reset_rl() -> None:
    from ticklock.api.state import redis
    async for k in redis().scan_iter("ticklock:rl:*"):
        await redis().delete(k)


def _settings(**over: Any) -> Any:
    from ticklock.settings import Settings
    return Settings(VENUE_MODE="fixtures", TICKLOCK_GIT_COMMIT="abc1234def5678abc1234def5678abc1234def56", **over)


class FakeStripe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        n = {"i": 0}

        async def retrieve(pid: str) -> Any:
            self.calls.append(("retrieve", pid))
            return SimpleNamespace(id=pid, product="prod_1")

        async def create(params: dict[str, Any]) -> Any:
            n["i"] += 1
            self.calls.append(("create_price", params))
            return SimpleNamespace(id=f"price_new{n['i']}")

        async def update(pid: str, params: dict[str, Any]) -> Any:
            self.calls.append(("archive", pid))
            return SimpleNamespace(id=pid)

        async def product(params: dict[str, Any]) -> Any:
            self.calls.append(("create_product", params))
            return SimpleNamespace(id="prod_new")
        self.v1 = SimpleNamespace(prices=SimpleNamespace(retrieve_async=retrieve, create_async=create, update_async=update),
                                  products=SimpleNamespace(create_async=product))


async def test_members_cannot_see_or_change_site_settings(client: Any) -> None:
    await _reset_rl()
    await make_user("member-site@example.com")
    await login(client, "member-site@example.com")
    assert (await client.get("/api/admin/site")).status_code == 403


async def test_key_status_never_shows_a_value_and_flags_mismatched_modes(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from ticklock.api.routes import site
    monkeypatch.setattr(site, "get_settings", lambda: _settings(STRIPE_SECRET_KEY=SK, STRIPE_PUBLISHABLE_KEY=PK, ANTHROPIC_API_KEY=AI))
    await _reset_rl()
    await admin_client(client, "owner-keys@example.com")
    r = await client.get("/api/admin/site")
    assert r.status_code == 200, r.text
    body = r.text
    for secret in (SK, PK, WH, AI, "SECRETVALUE", "51abc"):
        assert secret not in body                                  # not even part of a value
    keys = {k["name"]: k for k in r.json()["keys"]}
    assert keys["STRIPE_SECRET_KEY"]["set"] and keys["STRIPE_SECRET_KEY"]["mode"] == "test"
    assert keys["STRIPE_PUBLISHABLE_KEY"]["mode"] == "live" and not keys["STRIPE_WEBHOOK_SECRET"]["set"]
    assert keys["ANTHROPIC_API_KEY"]["set"] and keys["ANTHROPIC_API_KEY"]["mode"] is None
    assert "POLYMARKET_SECRET_KEY" not in keys                         # trading keys are never managed here
    assert keys["STRIPE_SECRET_KEY"]["edit_url"].endswith("/settings/secrets/actions/STRIPE_SECRET_KEY")
    w = " ".join(r.json()["warnings"])
    assert "different modes" in w and "webhook secret is missing" in w


async def test_a_price_change_makes_a_new_stripe_price_and_archives_the_old(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from ticklock.api.routes import plans
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    fake = FakeStripe()
    monkeypatch.setattr(plans, "stripe_client", lambda: fake)
    async with session_scope() as s:
        if await s.get(m.Plan, "pro_t") is None:
            s.add(m.Plan(id="pro_t", name="Pro", price_cents=1500, interval="month", stripe_price_id="price_old", features=[]))
    await _reset_rl()
    uid, secret = await admin_client(client, "owner-plans@example.com")
    edit = {"name": "Pro", "price_cents": 1900, "interval": "month", "trial_days": 7, "features": ["Real-time calls", " "],
            "signal_delay_s": 0, "active": True, "position": 1, "reason": "new price"}
    assert (await client.put("/api/admin/site/plans/pro_t", json={**edit, "code": "000000"})).status_code == 403
    r = await client.put("/api/admin/site/plans/pro_t", json={**edit, "code": await fresh_code(uid, secret)})
    assert r.status_code == 200, r.text
    assert r.json()["plan"]["stripe_price_id"] == "price_new1" and r.json()["plan"]["features"] == ["Real-time calls"]
    kinds = [c[0] for c in fake.calls]
    assert kinds == ["retrieve", "create_price", "archive"]
    assert fake.calls[1][1]["product"] == "prod_1" and fake.calls[1][1]["unit_amount"] == 1900
    # a change that doesn't touch the price leaves Stripe alone
    fake.calls.clear()
    r = await client.put("/api/admin/site/plans/pro_t", json={**edit, "trial_days": 14, "code": await fresh_code(uid, secret)})
    assert r.status_code == 200 and fake.calls == [] and r.json()["plan"]["trial_days"] == 14
    # the free plan stays free; a duplicate id is refused; bad values are refused
    async with session_scope() as s:
        if await s.get(m.Plan, "free") is None:
            s.add(m.Plan(id="free", name="Free", price_cents=0, features=[]))
    bad = await client.put("/api/admin/site/plans/free", json={**edit, "code": await fresh_code(uid, secret)})
    assert bad.status_code == 400
    dup = await client.post("/api/admin/site/plans", json={**edit, "id": "pro_t", "code": await fresh_code(uid, secret)})
    assert dup.status_code == 409
    neg = await client.put("/api/admin/site/plans/pro_t", json={**edit, "price_cents": -5, "code": await fresh_code(uid, secret)})
    assert neg.status_code == 422


async def test_without_stripe_a_changed_price_cannot_be_bought_at_the_old_price(client: Any) -> None:
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    async with session_scope() as s:
        if await s.get(m.Plan, "plus_t") is None:
            s.add(m.Plan(id="plus_t", name="Plus", price_cents=900, stripe_price_id="price_old_plus", features=[]))
    await _reset_rl()
    uid, secret = await admin_client(client, "owner-nostripe@example.com")
    r = await client.put("/api/admin/site/plans/plus_t", json={
        "name": "Plus", "price_cents": 1200, "interval": "month", "trial_days": 0, "features": [], "signal_delay_s": 30,
        "active": True, "position": 2, "code": await fresh_code(uid, secret)})
    assert r.status_code == 200, r.text
    assert r.json()["plan"]["stripe_price_id"] is None and "can't be bought" in r.json()["note"]


async def test_apply_redeploys_the_running_commit(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from ticklock.api.routes import site
    sent: list[tuple[str, Any]] = []

    class FakeGh:
        async def post(self, url: str, json: Any) -> Any:
            sent.append((url, json))
            return SimpleNamespace(status_code=204)

        async def aclose(self) -> None:
            return None
    monkeypatch.setattr(site, "get_settings", lambda: _settings())
    await _reset_rl()
    uid, secret = await admin_client(client, "owner-apply@example.com")
    monkeypatch.setattr(site, "_gh", lambda: None)
    r = await client.post("/api/admin/site/apply-keys", json={"code": await fresh_code(uid, secret)})
    assert r.status_code == 400 and "TICKLOCK_GH_TOKEN" in r.json()["detail"]
    monkeypatch.setattr(site, "_gh", lambda: FakeGh())
    r = await client.post("/api/admin/site/apply-keys", json={"code": await fresh_code(uid, secret)})
    assert r.status_code == 200, r.text
    url, payload = sent[0]
    assert url.endswith("/actions/workflows/2-deploy-backend.yml/dispatches")
    assert payload["inputs"]["ref"] == "abc1234def5678abc1234def5678abc1234def56"     # the running commit, not main's head
