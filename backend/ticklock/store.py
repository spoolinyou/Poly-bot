"""Database helpers shared by the Engine and the API."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.config_schema import RuntimeSettings, default_settings, parse_settings
from ticklock.db import models as m
from ticklock.events import EventRecord
from ticklock.timeutil import from_ms
from ticklock.venue.models import UpDownMarket
from ticklock.venue.rules import RuleSpec

# ---------------------------------------------------------------- settings


async def current_settings(session: AsyncSession) -> tuple[RuntimeSettings, int]:
    row = (await session.execute(select(m.SettingsVersion).order_by(desc(m.SettingsVersion.version)).limit(1))
           ).scalar_one_or_none()
    if row is None:
        s = default_settings()
        session.add(m.SettingsVersion(version=1, created_by="system", reason="defaults",
                                      data=s.model_dump(mode="json"), config_hash=s.config_hash()))
        await session.flush()
        return s, 1
    return parse_settings(row.data), row.version


async def save_settings(session: AsyncSession, new: RuntimeSettings, actor: str, reason: str,
                        reverted_from: int | None = None) -> int:
    _, ver = await current_settings(session)
    session.add(m.SettingsVersion(version=ver + 1, created_by=actor, reason=reason,
                                  data=new.model_dump(mode="json"), config_hash=new.config_hash(),
                                  reverted_from=reverted_from))
    await session.flush()
    return ver + 1


async def settings_history(session: AsyncSession, limit: int = 50) -> list[m.SettingsVersion]:
    rows = await session.execute(select(m.SettingsVersion).order_by(desc(m.SettingsVersion.version)).limit(limit))
    return list(rows.scalars())


# ---------------------------------------------------------------- control state


async def get_control(session: AsyncSession, key: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
    row = await session.get(m.ControlState, key)
    return dict(row.value) if row else dict(default or {})


async def set_control(session: AsyncSession, key: str, value: dict[str, Any], actor: str) -> None:
    stmt = pg_insert(m.ControlState).values(key=key, value=value, updated_by=actor)
    stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_by": actor,
                                                                     "updated_at": datetime.now(UTC)})
    await session.execute(stmt)


# ---------------------------------------------------------------- markets


async def upsert_market(session: AsyncSession, mk: UpDownMarket, spec: RuleSpec,
                        convention_check: str | None = None) -> None:
    values: dict[str, Any] = dict(
        slug=mk.slug, market_id=mk.market_id, asset=mk.asset, horizon=mk.horizon, index_symbol=mk.index_symbol,
        window_start=from_ms(mk.window_start_ms), window_end=from_ms(mk.window_end_ms),
        price_to_beat=mk.price_to_beat, settlement_price=mk.settlement_price, price_decimals=mk.price_decimals,
        fee_coefficient=mk.fee_coefficient, tick_size=mk.tick_size, min_qty=mk.min_qty,
        rule_status=spec.status.value, rule_template_id=spec.template_id, rule_reason=spec.reason,
        rules_text=mk.rules_text, status=mk.status, outcome=mk.outcome(),
    )
    if convention_check:
        values["convention_check"] = convention_check
    update = {k: v for k, v in values.items() if k not in ("slug", "first_seen")}
    update["updated_at"] = datetime.now(UTC)
    stmt = pg_insert(m.Market).values(**values).on_conflict_do_update(index_elements=["slug"], set_=update)
    await session.execute(stmt)


# ---------------------------------------------------------------- events


async def insert_event(session: AsyncSession, rec: EventRecord) -> None:
    session.add(m.Event(**rec.to_row()))


def event_row_dict(e: m.Event) -> dict[str, Any]:
    return {
        "id": e.id, "ts": e.ts.isoformat(), "category": e.category, "severity": e.severity, "label": e.label,
        "actor": e.actor, "summary": e.summary, "reason": e.reason, "code_location": e.code_location,
        "commit": e.commit, "trace_id": e.trace_id, "data": e.data, "fix": e.fix,
        "next_actions": e.next_actions, "ai_analysis": e.ai_analysis,
    }


# ---------------------------------------------------------------- numbers


def money(x: Decimal | float | None) -> str | None:
    if x is None:
        return None
    return f"{Decimal(str(x)):.2f}"
