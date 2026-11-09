"""VENUE_MODE=fixtures: the offline venue serves recorded public responses and nothing else."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from ticklock.settings import Settings
from ticklock.venue.client import VenueError, make_client
from ticklock.venue.fixtures import DEFAULT_DIR, FixtureVenue

SETTLED = json.loads((DEFAULT_DIR / "market_settlement.json").read_text())["slug"]


@pytest.fixture
def client():  # type: ignore[no-untyped-def]
    return make_client(Settings(VENUE_MODE="fixtures"))


async def test_discovery_and_market_data_come_from_the_recordings(client) -> None:  # type: ignore[no-untyped-def]
    open_mk = await client.list_updown_markets()
    closed_mk = await client.list_updown_markets(closed=True)
    assert open_mk and closed_mk
    assert {m.asset for m in open_mk} <= {"btc", "eth", "sol", "xrp"}
    book = await client.get_book(open_mk[0].slug)
    assert book.bids and book.asks
    assert await client.get_market(open_mk[0].slug) is not None
    hist = await client.index_history(["btc"], 0)
    assert hist["series"]


async def test_settlement_is_only_the_recorded_one(client) -> None:  # type: ignore[no-untyped-def]
    assert await client.get_settlement(SETTLED) == Decimal(1)
    assert await client.get_settlement("some-other-market") is None


async def test_signed_host_and_writes_are_refused() -> None:
    fx = FixtureVenue()
    async with httpx.AsyncClient(transport=fx.transport()) as h:
        assert (await h.get("https://api.polymarket.us/v1/account/balances")).status_code == 403
        assert (await h.post("https://gateway.polymarket.us/v1/markets")).status_code == 405
        assert (await h.get("https://gateway.polymarket.us.evil.example/v1/markets")).status_code == 403


async def test_unknown_path_is_a_venue_error(client) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(VenueError):
        await client._request("GET", "/v1/nothing-here")


def test_missing_fixture_dir_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FixtureVenue(tmp_path)


def test_unknown_venue_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(VENUE_MODE="replay")


async def test_each_market_gets_its_own_book(client) -> None:  # type: ignore[no-untyped-def]
    a, b = (await client.list_updown_markets())[:2]
    assert (await client.get_book(a.slug)).slug == a.slug
    assert (await client.get_book(b.slug)).slug == b.slug
    await client.close()


def test_fixtures_mode_is_refused_in_production() -> None:
    """Fixtures mode drops the signer: on a live server the kill switch couldn't cancel real orders."""
    with pytest.raises(ValueError, match="refused"):
        Settings(VENUE_MODE="fixtures", TICKLOCK_ENV="prod")
    assert Settings(VENUE_MODE="fixtures", TICKLOCK_ENV="test").venue_mode == "fixtures"
