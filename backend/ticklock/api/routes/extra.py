"""Feature route groups beyond auth/live/health."""

from __future__ import annotations

import importlib

from fastapi import FastAPI

MODULES = ["bot", "strategies", "settings_routes", "performance", "chat", "admin", "logs", "ai", "plans", "markets", "calls",
           "backtests", "squawk",
           "notifications", "prefs", "site"]


def register(app: FastAPI) -> None:
    for name in MODULES:
        try:
            mod = importlib.import_module(f"ticklock.api.routes.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"ticklock.api.routes.{name}":
                continue      # not built yet
            raise
        app.include_router(mod.router)
