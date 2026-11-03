"""The live WebSocket: connects for a signed-in user, relays pub/sub messages by topic,
and refuses anonymous or cross-site connections."""

from __future__ import annotations

import json
import os
import time

import pytest

from .conftest import DB, ORIGIN_HEADERS, REDIS, TEST_PASSWORD

pytestmark = pytest.mark.skipif(not (DB and REDIS), reason="needs TEST_DATABASE_URL and TEST_REDIS_URL")


def _fresh_globals() -> None:
    from ticklock.api import state
    from ticklock.db import session as dbs
    state._redis = None
    dbs._engine, dbs._factory = None, None


def test_websocket_connects_subscribes_and_relays() -> None:
    import asyncio

    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from ticklock.api.app import create_app

    from .conftest import make_user

    _fresh_globals()
    asyncio.run(make_user("ws-member@example.com"))
    _fresh_globals()
    app = create_app()
    with TestClient(app, base_url="http://testserver", headers=ORIGIN_HEADERS) as c:
        with pytest.raises(WebSocketDisconnect):          # not signed in → refused
            with c.websocket_connect("/ws") as ws:
                ws.receive_text()
        r = c.post("/api/auth/login", json={"email": "ws-member@example.com", "password": TEST_PASSWORD})
        assert r.status_code == 200, r.text
        with c.websocket_connect("/ws") as ws:
            hello = json.loads(ws.receive_text())
            assert hello["type"] == "hello" and hello["data"]["role"] == "member"
            ws.send_text(json.dumps({"subscribe": ["grid", "bot"]}))      # bot is admin-only: ignored
            time.sleep(0.3)
            import redis as sync_redis

            from ticklock.engine.live import CHANNEL
            rc = sync_redis.from_url(os.environ["REDIS_URL"])
            rc.publish(CHANNEL, json.dumps({"type": "bot", "data": {"secret": "admin only"}}))
            rc.publish(CHANNEL, json.dumps({"type": "grid", "data": {"ts": 1, "markets": []}}))
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "grid"                                   # the admin-only message never arrived
            rc.close()
    _fresh_globals()
