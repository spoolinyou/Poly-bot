"""TickLock API: REST + WebSocket for the dashboard.

Reached only through Cloudflare Worker → CloudFront → this server (DECISIONS D6).
Requests must carry both origin secrets (CloudFront's and the Worker's); only
GET /api/health answers without them (it reveals nothing).
"""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from ticklock import __version__, events
from ticklock.api.state import db_event_sink
from ticklock.db.session import dispose, get_engine
from ticklock.settings import get_settings

log = logging.getLogger("ticklock.api")

OPEN_PATHS = {"/api/health"}


def _secret_ok(provided: str | None, expected: str | None) -> bool:
    if not expected:
        return True          # not configured (local dev / tests)
    return provided is not None and hmac.compare_digest(provided.encode(), expected.encode())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    events.configure_logging()
    s = get_settings()
    for secret in (s.polymarket_key_id, s.polymarket_secret_key, s.anthropic_api_key, s.session_secret,
                   s.origin_secret_cloudfront, s.origin_secret_worker, s.stripe_secret_key, s.smtp_password,
                   s.github_token, s.stripe_webhook_secret):
        if secret is not None:
            events.register_secret_values(secret.get_secret_value())
    events.register_sink(db_event_sink)
    get_engine()
    from ticklock.api.bootstrap import ensure_bootstrap
    await ensure_bootstrap()
    from ticklock.api.ws import hub
    await hub.start()
    import asyncio

    from ticklock.api import watch
    from ticklock.api.routes.performance import signal_accuracy_warmer
    dog = asyncio.create_task(watch.watchdog())
    warmer = asyncio.create_task(signal_accuracy_warmer()) if s.is_prod else None   # not in tests: shared cache
    yield
    dog.cancel()
    if warmer is not None:
        warmer.cancel()
    await hub.stop()
    await dispose()
    events.clear_sinks()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title=f"{s.app_name} API", version=__version__, lifespan=lifespan,
                  docs_url=None if s.is_prod else "/api/docs", redoc_url=None, openapi_url=None if s.is_prod else "/api/openapi.json")

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if path not in OPEN_PATHS:
            cf_ok = _secret_ok(request.headers.get("x-ticklock-origin"),
                               s.origin_secret_cloudfront.get_secret_value() if s.origin_secret_cloudfront else None)
            edge_ok = _secret_ok(request.headers.get("x-ticklock-edge"),
                                 s.origin_secret_worker.get_secret_value() if s.origin_secret_worker else None)
            if not (cf_ok and edge_ok):
                return JSONResponse({"detail": "not found"}, status_code=404)
        started = time.perf_counter()
        from ticklock.api import watch
        key = id(request)
        watch.started(key, f"{request.method} {path}")
        try:
            response = await call_next(request)
        finally:
            await watch.finished(key)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
        return response

    from ticklock.api.routes import register
    register(app)
    return app


app = create_app()
