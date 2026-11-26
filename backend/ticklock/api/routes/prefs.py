"""Per-account UI preferences. Only whitelisted keys, each with a strict schema and size cap."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, csrf, db, require_user
from ticklock.db import models as m

router = APIRouter(prefix="/api/me/prefs", tags=["prefs"])


class BoardTile(BaseModel):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    asset: str = Field(min_length=1, max_length=12, pattern=r"^[a-z0-9]+$")
    horizon: str = Field(min_length=1, max_length=6, pattern=r"^[0-9]+[mhd]$")
    w: int = Field(ge=1, le=6)
    h: int = Field(ge=1, le=8)
    # graphs the member added to this tile, in order (D47): what each shows is fixed in the dashboard
    graphs: list[Literal["price", "pup", "sides", "algos"]] = Field(default_factory=list, max_length=4)


class BoardLayout(BaseModel):
    cols: int = Field(ge=1, le=6)
    rows: int = Field(ge=1, le=8)
    tiles: list[BoardTile] = Field(max_length=48)


SCHEMAS: dict[str, type[BaseModel]] = {"board": BoardLayout}


def _schema(key: str) -> type[BaseModel]:
    if key not in SCHEMAS:
        raise HTTPException(404, "Unknown preference.")
    return SCHEMAS[key]


@router.get("/{key}")
async def get_pref(key: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    _schema(key)
    row = await session.get(m.UserPref, (auth.user.id, key))
    return {"key": key, "value": row.value if row else None,
            "updated_at": row.updated_at.isoformat() if row and row.updated_at else None}


@router.put("/{key}", dependencies=[Depends(csrf)])
async def put_pref(key: str, body: dict[str, Any], auth: Auth = Depends(require_user),
                   session: AsyncSession = Depends(db)) -> dict[str, Any]:
    try:
        value = _schema(key).model_validate(body).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, f"Invalid {key} layout: {exc.error_count()} problem(s).") from None
    stmt = pg_insert(m.UserPref).values(user_id=auth.user.id, key=key, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["user_id", "key"],
                                                     set_={"value": value, "updated_at": func.now()}))
    return {"key": key, "value": value}


@router.delete("/{key}", dependencies=[Depends(csrf)])
async def delete_pref(key: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    _schema(key)
    row = await session.get(m.UserPref, (auth.user.id, key))
    if row:
        await session.delete(row)
    return {"deleted": row is not None}


