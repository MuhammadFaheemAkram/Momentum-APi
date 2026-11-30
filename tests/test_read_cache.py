"""
Phase 6: the Redis read cache with VERSION KEYS (app/services/read_cache.py).

The key contains the user's change-counter version and their local date, so
no write path has to remember to invalidate anything. These tests count how
often the real computation runs (a "spy" around the service method).
"""

import logging
import uuid

import pytest

from app.core import redis as redis_module
from app.core.config import settings
from app.core.redis import get_redis
from app.services.analytics_service import AnalyticsService
from tests.conftest import flush_test_redis
from tests.test_entries import check_in, make_habit


@pytest.fixture(autouse=True)
async def empty_cache():
    """These tests count keys: start each one with an empty Redis (database 15, the tests' own)."""
    await flush_test_redis()


@pytest.fixture
def computations(monkeypatch) -> list[str]:
    """Records every time the dashboard is really COMPUTED (not served from Redis)."""
    calls: list[str] = []
    original = AnalyticsService.dashboard

    async def spy(self):
        calls.append("dashboard")
        return await original(self)

    monkeypatch.setattr(AnalyticsService, "dashboard", spy)
    return calls


async def read_dashboard(client) -> dict:
    response = await client.get("/api/v1/dashboard")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_second_read_comes_from_redis(user_client, computations):
    await make_habit(user_client)

    first = await read_dashboard(user_client)
    second = await read_dashboard(user_client)

    assert first == second
    assert computations == ["dashboard"]  # computed once
    keys = [key.decode() async for key in get_redis().scan_iter("momentum:read:*:dashboard:*")]
    assert len(keys) == 1 and keys[0].endswith(":2026-11-30")


async def test_a_check_in_makes_the_old_entry_unreachable(user_client, computations):
    """No DELETE anywhere: the write moved the counter, so the next read uses a new key."""
    habit = await make_habit(user_client)
    before = await read_dashboard(user_client)

    await check_in(user_client, habit, "2026-11-30")
    after = await read_dashboard(user_client)

    assert (before["today"]["done"], after["today"]["done"]) == (0, 1)  # never stale
    assert computations == ["dashboard", "dashboard"]


async def test_writes_from_a_sync_push_count_too(user_client, computations):
    habit = await make_habit(user_client)
    await read_dashboard(user_client)

    await user_client.post("/api/v1/sync/push", json={"mutations": [{
        "mutationId": str(uuid.uuid4()), "entity": "HABIT_ENTRY", "op": "UPSERT",
        "key": {"habitId": habit, "localDate": "2026-11-30"}, "fields": {"status": "DONE", "count": 1},
    }]})  # fmt: skip

    assert (await read_dashboard(user_client))["today"]["done"] == 1


async def test_midnight_changes_the_key_without_any_write(user_client, frozen_clock, computations):
    await make_habit(user_client)
    await read_dashboard(user_client)

    frozen_clock.set("2026-11-30T20:00:00Z")  # 01:00 on 1 Dec in Karachi

    assert (await read_dashboard(user_client))["date"] == "2026-12-01"
    assert len(computations) == 2


async def test_a_settings_change_counts_as_a_write(user_client):
    await read_dashboard(user_client)
    await user_client.patch("/api/v1/settings", json={"timeZone": "Asia/Tokyo"})

    assert (await read_dashboard(user_client))["timeZone"] == "Asia/Tokyo"


async def test_each_user_has_their_own_entries(user_client, other_client):
    await make_habit(user_client)

    assert (await read_dashboard(user_client))["activeHabits"] == 1
    assert (await read_dashboard(other_client))["activeHabits"] == 0


async def test_the_calendar_is_not_cached(user_client):
    """Measured: computing it (~0.9 ms) is about as cheap as a cache lookup, so it isn't worth a key."""
    habit = await make_habit(user_client)

    assert (await user_client.get(f"/api/v1/habits/{habit}/calendar")).status_code == 200
    assert [key async for key in get_redis().scan_iter("momentum:read:*:calendar:*")] == []


async def test_without_redis_every_read_is_computed(user_client, computations, monkeypatch, caplog):
    """Fail open: a dead Redis makes reads slower, never wrong or failing."""
    await redis_module.close_redis()
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:1/0")  # nothing listens there
    try:
        with caplog.at_level(logging.WARNING):
            first = await read_dashboard(user_client)
            second = await read_dashboard(user_client)
    finally:
        await redis_module.close_redis()  # the next test reconnects to the real one

    assert first == second
    assert computations == ["dashboard", "dashboard"]
    assert "Read cache unavailable" in caplog.text


async def test_the_cache_can_be_switched_off(user_client, computations, monkeypatch):
    monkeypatch.setattr(settings, "read_cache_enabled", False)

    await read_dashboard(user_client)
    await read_dashboard(user_client)

    assert computations == ["dashboard", "dashboard"]
