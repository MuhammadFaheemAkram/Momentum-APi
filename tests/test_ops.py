"""
Phase 8: the operations endpoints (app/api/routes/health.py, app/core/metrics.py)
and the restore step (app/core/versions.py: start_new_sync_epoch).

Metrics live in ONE process-wide registry for the whole test run, so every
check compares a value BEFORE and AFTER, never an absolute number.
"""

import uuid
from datetime import timedelta

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import text
from redis.asyncio import Redis

from app.api.routes import health
from app.core import clock
from app.core.config import settings
from app.core.database import get_db
from app.core.versions import RESTORE_GAP, start_new_sync_epoch
from app.main import app
from app.models import Notification, NotificationKind, NotificationStatus
from tests.conftest import TestSessionLocal
from tests.test_entries import check_in, make_habit
from tests.test_sync import CHANGES, pull_everything


def sample(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ------------------------------------------------------------ /ready


async def test_ready_when_postgres_and_redis_answer(client):
    response = await client.get("/ready")
    assert (response.status_code, response.json()) == (200, {"status": "ready", "postgres": "ok", "redis": "ok"})


async def test_redis_down_is_degraded_not_unready(client, monkeypatch):
    """Everything that uses Redis fails open, so the instance must stay in the load balancer."""
    nowhere = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    monkeypatch.setattr(health, "get_redis", lambda: nowhere)
    response = await client.get("/ready")
    await nowhere.aclose()
    assert (response.status_code, response.json()["status"], response.json()["redis"]) == (200, "degraded", "unavailable")


async def test_postgres_down_is_503(client):
    class BrokenSession:
        async def execute(self, *args, **kwargs):
            raise ConnectionRefusedError("no database")

    async def broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = broken_db
    response = await client.get("/ready")
    assert (response.status_code, response.json()["status"], response.json()["postgres"]) == (503, "not_ready", "unavailable")
    assert (await client.get("/health")).status_code == 200  # liveness: don't restart the API for this


# ------------------------------------------------------------ /metrics


async def test_requests_are_counted_by_route_template_not_by_path(user_client):
    habit_route = "/api/v1/habits/{habit_id}"
    before = sample("momentum_http_requests_total", method="GET", route=habit_route, status="200")
    unmatched = sample("momentum_http_requests_total", method="GET", route="unmatched", status="404")
    habits = [await make_habit(user_client) for _ in range(3)]
    for habit in habits:
        await user_client.get(f"/api/v1/habits/{habit}")
    await user_client.get("/wp-login.php")  # a scanner

    body = (await user_client.get("/metrics")).text

    assert sample("momentum_http_requests_total", method="GET", route=habit_route, status="200") == before + 3
    assert sample("momentum_http_requests_total", method="GET", route="unmatched", status="404") == unmatched + 1
    assert all(habit not in body for habit in habits)  # ONE series for all habits, no ids
    assert "momentum_http_request_duration_seconds_bucket" in body


async def test_push_sizes_and_results_are_measured(user_client):
    habit = await make_habit(user_client)
    pushes = sample("momentum_sync_push_mutations_count")
    applied = sample("momentum_sync_push_results_total", status="APPLIED", replayed="false")
    replayed = sample("momentum_sync_push_results_total", status="APPLIED", replayed="true")
    mutations = [
        {"mutationId": str(uuid.uuid4()), "entity": "HABIT_ENTRY", "op": "UPSERT",
         "key": {"habitId": habit, "localDate": day}, "base": None, "fields": {"status": "DONE", "count": 1, "note": ""}}
        for day in ("2026-11-29", "2026-11-30")
    ]  # fmt: skip

    await user_client.post("/api/v1/sync/push", json={"mutations": mutations})
    await user_client.post("/api/v1/sync/push", json={"mutations": mutations})  # a retry: replayed

    assert sample("momentum_sync_push_mutations_count") == pushes + 2
    assert sample("momentum_sync_push_results_total", status="APPLIED", replayed="false") == applied + 2
    assert sample("momentum_sync_push_results_total", status="APPLIED", replayed="true") == replayed + 2


async def test_live_gauges_show_the_backlog(user_client, db):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-30")  # unlocks a badge: one PENDING push
    me = (await user_client.get("/api/v1/auth/me")).json()["id"]
    late = Notification(
        user_id=uuid.UUID(me), kind=NotificationKind.DAILY_SUMMARY, dedupe_key="late", payload={},
        status=NotificationStatus.PENDING, available_at=clock.utc_now() - timedelta(minutes=10),
    )  # fmt: skip
    db.add(late)
    await db.commit()
    await user_client.post("/api/v1/me/exports")

    body = (await user_client.get("/metrics")).text

    lines = dict(line.rsplit(" ", 1) for line in body.splitlines() if line and not line.startswith("#"))
    assert float(lines["momentum_notifications_due"]) == 2
    # now() in SQL is the REAL clock, the test's frozen clock is 30 Nov 2026 12:00: just "it grows".
    assert float(lines["momentum_notifications_lag_seconds"]) > 0
    assert float(lines['momentum_exports{status="PENDING"}']) == 1
    assert "momentum_queue_jobs" in lines


async def test_metrics_can_require_a_token(client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", "scrape-secret")
    assert (await client.get("/metrics")).status_code == 401
    assert (await client.get("/metrics", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})).status_code == 200


# ------------------------------------------------------------ after a restore


@pytest.fixture
async def restored(user_client):
    """Sara's data, a phone that synced, then: the database is restored and scripts/after_restore.py runs."""
    habit = await make_habit(user_client)
    for day in ("2026-11-27", "2026-11-28", "2026-11-29"):
        await check_in(user_client, habit, day)
    _, phone_since = await pull_everything(user_client)
    async with TestSessionLocal() as session:
        await start_new_sync_epoch(session)
        await session.commit()
    return habit, phone_since


async def test_after_a_restore_every_old_cursor_is_refused(user_client, restored):
    _, phone_since = restored
    for since in (1, phone_since, phone_since + 50):  # older, equal, AHEAD (changes the restore lost)
        response = await user_client.get(CHANGES, params={"since": since})
        assert (response.status_code, response.json()["code"]) == (409, "SYNC_RESET_REQUIRED"), since


async def test_after_a_restore_a_fresh_download_works_and_new_versions_are_never_reused(user_client, restored):
    habit, phone_since = restored
    changes, since = await pull_everything(user_client, limit=2)  # paged: bootstrap=true on pages 2+
    assert len([c for c in changes if c["entity"] == "HABIT_ENTRY"]) == 3
    assert since > RESTORE_GAP

    await check_in(user_client, habit, "2026-11-30")
    new, _ = await pull_everything(user_client, since=since)
    assert [(c["entity"], c["version"] > RESTORE_GAP + phone_since) for c in new] == [("HABIT_ENTRY", True)]
    assert (await user_client.get("/api/v1/dashboard")).json()["today"]["done"] == 1  # cache keys moved on too


async def test_without_the_new_epoch_a_restore_silently_loses_changes(user_client):
    """
    WHY scripts/after_restore.py exists. Simulate restoring a backup taken just
    before the last check-in: that row and its version number disappear. The
    phone already saw that version, so the server's NEXT write reuses the number,
    and the phone asks for "after it": the new change is skipped, forever.
    """
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-29")
    await check_in(user_client, habit, "2026-11-30")  # made after the backup
    _, phone_since = await pull_everything(user_client)
    async with TestSessionLocal() as session:  # "restore": the last check-in and its version are gone
        await session.execute(text("DELETE FROM habit_entries WHERE local_date = '2026-11-30'"))
        await session.execute(text("UPDATE user_change_counters SET last_version = last_version - 1"))
        await session.commit()

    await check_in(user_client, habit, "2026-11-28")  # a new change: it REUSES the lost version number
    missed, _ = await pull_everything(user_client, since=phone_since)
    assert missed == []  # 200 OK and nothing: the phone never learns about 28 Nov (nor that 30 Nov is gone)

    async with TestSessionLocal() as session:
        await start_new_sync_epoch(session)
        await session.commit()
    stale = await user_client.get(CHANGES, params={"since": phone_since})
    assert stale.status_code == 409  # with the step: the phone is told to download everything again
