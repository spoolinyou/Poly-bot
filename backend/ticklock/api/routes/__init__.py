"""Route registration."""

from __future__ import annotations

from fastapi import FastAPI


def register(app: FastAPI) -> None:
    from ticklock.api import ws
    from ticklock.api.routes import auth, health, live

    for r in (health.router, auth.router, live.router, ws.router):
        app.include_router(r)
    from ticklock.api.routes import extra
    extra.register(app)
