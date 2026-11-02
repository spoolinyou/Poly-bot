"""What each member sees. Paid plans are off by default: everyone gets live signals.
With paid plans on, Free members see the grid as it was `member_signal_delay_s` ago."""

from __future__ import annotations

from typing import Any

from ticklock.api import security as sec
from ticklock.api.deps import Auth
from ticklock.db.session import session_scope
from ticklock.store import current_settings

_cache: dict[str, Any] = {"ts": 0.0, "paid": False, "delay": 300}


async def paid_settings() -> tuple[bool, int]:
    import time
    if time.time() - _cache["ts"] > 15:
        async with session_scope() as s:
            st, _ = await current_settings(s)
        _cache.update(ts=time.time(), paid=st.paid_plans_enabled, delay=st.member_signal_delay_s)
    return bool(_cache["paid"]), int(_cache["delay"])


def is_live_viewer(auth: Auth, paid: bool) -> bool:
    return (not paid) or auth.user.plan != "free" or sec.role_at_least(auth.user.role, "moderator")


async def delay_grid(auth: Auth, data: dict[str, Any]) -> dict[str, Any]:
    paid, delay = await paid_settings()
    if is_live_viewer(auth, paid):
        return {**data, "delayed_s": 0}
    from ticklock.api.ws import hub
    old = hub.delayed_grid(delay)
    return {**(old or {"markets": [], "ts": None}), "delayed_s": delay}
