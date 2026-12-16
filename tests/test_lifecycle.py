"""
Phase 7: the data lifecycle (app/services/me_service.py, app/jobs/lifecycle.py).

    export            POST /me/exports -> build_export job -> download
    account deletion  POST /me/delete-account -> closed at once -> delete_account job
    reset progress    POST /me/reset-progress (synced as tombstones)
    purge             nightly: old tombstones (with the sync horizon), old mutations,
                      old notifications, expired exports
"""

import json
import uuid
from datetime import timedelta

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text, update

from app.core.exports import export_path
from app.jobs.lifecycle import build_export, delete_account, purge, requeue_stale_requests
from app.models import DataExport, HabitEntry, SyncMutation, User, UserChangeCounter
from app.main import app
from tests.conftest import TEST_PASSWORD, TestSessionLocal
from tests.test_entries import check_in, make_habit
from tests.test_goals import make_goal
from tests.test_routines import ROUTINES, make_routine
from tests.test_sync import pull_everything

PASSWORD = {"password": TEST_PASSWORD}


async def sara_id(client) -> uuid.UUID:
    return uuid.UUID((await client.get("/api/v1/auth/me")).json()["id"])


# ------------------------------------------------------------ export


async def test_an_export_from_request_to_download(user_client, job_ctx):
    habit = await make_habit(user_client, title="Read")
    for day in ("2026-11-28", "2026-11-29", "2026-11-30"):
        await check_in(user_client, habit, day, note=f"day {day[-2:]}")
    await make_goal(user_client)

    requested = await user_client.post("/api/v1/me/exports")
    export_id = requested.json()["id"]
    assert (requested.status_code, requested.json()["status"], requested.json()["downloadPath"]) == (202, "PENDING", None)

    assert await build_export(job_ctx, export_id) == "ready"

    status = (await user_client.get(f"/api/v1/me/exports/{export_id}")).json()
    assert status["status"] == "READY" and status["sizeBytes"] > 0
    download = await user_client.get(status["downloadPath"])
    assert download.headers["content-type"] == "application/json"
    data = json.loads(download.content)
    assert data["format"] == "momentum-export/1"
    assert data["user"]["email"] == "sara@example.com"
    assert data["settings"]["timeZone"] == "Asia/Karachi"
    assert [h["title"] for h in data["habits"]] == ["Read"]
    assert [e["note"] for e in data["habitEntries"]] == ["day 28", "day 29", "day 30"]
    assert [g["title"] for g in data["goals"]] == ["Read 12 books"]
    assert [b["code"] for b in data["achievements"]] == ["first_completion"]
    assert len(download.content) == status["sizeBytes"]


async def test_the_download_path_keeps_the_path_prefix(user_client, job_ctx):
    """Behind https://<domain>/momentum/ (uvicorn --root-path /momentum) the file URL includes the prefix."""
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]
    assert await build_export(job_ctx, export_id) == "ready"

    transport = ASGITransport(app=app, raise_app_exceptions=False, root_path="/momentum")
    async with AsyncClient(transport=transport, base_url="http://test", headers=user_client.headers) as behind_nginx:
        status = (await behind_nginx.get(f"/api/v1/me/exports/{export_id}")).json()
        assert status["downloadPath"] == f"/momentum/api/v1/me/exports/{export_id}/file"
        download = await behind_nginx.get(status["downloadPath"])
    assert download.status_code == 200 and json.loads(download.content)["format"] == "momentum-export/1"


async def test_one_export_at_a_time(user_client):
    first = (await user_client.post("/api/v1/me/exports")).json()
    second = (await user_client.post("/api/v1/me/exports")).json()

    assert first["id"] == second["id"]


async def test_an_export_is_mine_and_has_no_file_until_ready(user_client, other_client):
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]

    assert (await other_client.get(f"/api/v1/me/exports/{export_id}")).status_code == 404
    assert (await user_client.get(f"/api/v1/me/exports/{export_id}/file")).status_code == 404  # still PENDING
    assert (await user_client.get(f"/api/v1/me/exports/{uuid.uuid4()}")).status_code == 404


async def test_deleted_rows_are_not_exported(user_client, job_ctx):
    kept = await make_habit(user_client, title="Kept")
    gone = await make_habit(user_client, title="Gone")
    await user_client.delete(f"/api/v1/habits/{gone}")
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]

    await build_export(job_ctx, export_id)

    data = json.loads(export_path(uuid.UUID(export_id)).read_text())
    assert [h["id"] for h in data["habits"]] == [kept]


async def test_a_lost_enqueue_is_picked_up_by_the_dispatcher(user_client, frozen_clock, job_ctx):
    """Redis was down when the export was requested: a minute later the dispatcher enqueues it."""
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]

    await requeue_stale_requests(job_ctx)
    assert job_ctx["redis"].jobs == []  # too fresh: its own enqueue may still be on its way

    frozen_clock.set("2026-11-30T12:01:01Z")
    await requeue_stale_requests(job_ctx)
    assert job_ctx["redis"].jobs == [("build_export", (export_id,), f"export:{export_id}")]


# ------------------------------------------------------------ account deletion


async def test_deleting_the_account(user_client, other_client, job_ctx):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-30")
    routine_id, (item,) = await make_routine(user_client, "Stretch")
    await user_client.put(f"{ROUTINES}/{routine_id}/items/{item}/checks/2026-11-30")
    await make_goal(user_client)
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]
    await build_export(job_ctx, export_id)
    await make_habit(other_client, title="Omar's")
    sara = await sara_id(user_client)

    assert (await user_client.post("/api/v1/me/delete-account", json={"password": "wrong"})).status_code == 403
    response = await user_client.post("/api/v1/me/delete-account", json=PASSWORD)

    assert (response.status_code, response.json()["status"]) == (202, "SCHEDULED")
    # Closed AT ONCE: every request with her token is refused (the existing rule for
    # disabled accounts: 403), and every session (refresh token) is revoked.
    assert (await user_client.get("/api/v1/habits")).status_code == 403
    async with TestSessionLocal() as session:
        open_sessions = await session.scalar(
            text("SELECT count(*) FROM refresh_tokens WHERE user_id = :u AND revoked_at IS NULL"), {"u": sara}
        )
    assert open_sessions == 0

    counts = await delete_account(job_ctx, str(sara))

    assert counts["habit_entries"] == 1 and counts["routine_checks"] == 1 and counts["goals"] == 1
    async with TestSessionLocal() as session:
        assert await session.get(User, sara) is None
        for table in ("habits", "habit_entries", "routines", "notifications", "user_settings", "refresh_tokens"):
            left = await session.scalar(text(f"SELECT count(*) FROM {table} WHERE user_id = :u"), {"u": sara})  # noqa: S608
            assert left == 0, table
    assert not export_path(uuid.UUID(export_id)).exists()
    assert len((await other_client.get("/api/v1/habits")).json()) == 1  # Omar untouched
    assert await delete_account(job_ctx, str(sara)) == {"deleted": "already"}  # safe to re-run


async def test_a_deletion_job_nobody_asked_for_is_refused(user_client, job_ctx):
    sara = await sara_id(user_client)

    assert await delete_account(job_ctx, str(sara)) == {"deleted": "refused"}
    assert (await user_client.get("/api/v1/habits")).status_code == 200


# ------------------------------------------------------------ reset progress


async def test_reset_progress_tombstones_everything_and_syncs_it(user_client):
    habit = await make_habit(user_client)
    for day in ("2026-11-28", "2026-11-29", "2026-11-30"):
        await check_in(user_client, habit, day)
    routine_id, (item,) = await make_routine(user_client, "Stretch")
    await user_client.put(f"{ROUTINES}/{routine_id}/items/{item}/checks/2026-11-30")
    goal = await make_goal(user_client)
    await user_client.put(f"/api/v1/goals/{goal['id']}/progress", json={"count": 4})
    _, since = await pull_everything(user_client)

    assert (await user_client.post("/api/v1/me/reset-progress", json={"password": "wrong"})).status_code == 403
    response = await user_client.post("/api/v1/me/reset-progress", json=PASSWORD)

    assert response.json() == {"habitEntries": 3, "routineChecks": 1, "goalProgress": 1, "achievements": 1}
    changes, _ = await pull_everything(user_client, since=since)
    assert sorted(c["entity"] for c in changes) == ["GOAL_PROGRESS", "HABIT_ENTRY", "HABIT_ENTRY", "HABIT_ENTRY", "ROUTINE_CHECK"]
    assert all(c["deleted"] for c in changes)
    versions = [c["version"] for c in changes]
    assert versions == sorted(versions) and len(set(versions)) == 5 and versions[0] > since
    assert len((await user_client.get("/api/v1/habits")).json()) == 1  # habits stay
    assert (await user_client.get(f"/api/v1/habits/{habit}")).json()["stats"]["longestStreak"] == 0
    assert (await user_client.get("/api/v1/dashboard")).json()["today"]["done"] == 0  # the read cache followed
    assert (await user_client.get(f"/api/v1/goals/{goal['id']}")).json()["progress"]["count"] == 0
    assert all(badge["unlockedAt"] is None for badge in (await user_client.get("/api/v1/achievements")).json())


async def test_new_writes_after_a_reset_get_higher_versions(user_client):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-29")
    await user_client.post("/api/v1/me/reset-progress", json=PASSWORD)
    _, after_reset = await pull_everything(user_client)

    await check_in(user_client, habit, "2026-11-30")
    changes, _ = await pull_everything(user_client, since=after_reset)

    assert [(c["entity"], c["key"]["localDate"]) for c in changes] == [("HABIT_ENTRY", "2026-11-30")]


# ------------------------------------------------------------ purge


# The services stamp deleted_at with the FROZEN clock (2026-11-30), so moving
# the clock 100 days ahead makes those tombstones 100 days old.
LATER = "2027-03-10T12:00:00Z"


async def test_purging_old_tombstones_sets_the_sync_horizon(user_client, frozen_clock, job_ctx):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-29")
    _, old_phone_since = await pull_everything(user_client)  # a phone that synced, then went quiet
    await user_client.delete(f"/api/v1/habits/{habit}/entries/2026-11-29")
    _, recent_phone_since = await pull_everything(user_client)
    frozen_clock.set(LATER)  # the undo is now 100 days old

    counts = await purge(job_ctx)

    assert counts["habit_entries"] == 1
    async with TestSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(HabitEntry)) == 0
        counter = await session.get(UserChangeCounter, await sara_id(user_client))
    assert counter.purged_version == recent_phone_since
    stale = await user_client.get("/api/v1/sync/changes", params={"since": old_phone_since})
    assert (stale.status_code, stale.json()["code"]) == (409, "SYNC_RESET_REQUIRED")  # it missed the deletion
    assert (await user_client.get("/api/v1/sync/changes", params={"since": recent_phone_since})).status_code == 200
    assert (await user_client.get("/api/v1/sync/changes", params={"since": 0})).status_code == 200


async def test_a_new_device_can_page_its_first_download_after_a_purge(user_client, frozen_clock, job_ctx):
    """
    Phase 8 fix. The purged tombstone has a HIGHER version than the live rows,
    so a new device's cursor after page 1 is below the horizon. Without
    bootstrap=true, page 2 answered 409 and the device restarted at 0 forever.
    """
    habit = await make_habit(user_client)
    for day in ("2026-11-26", "2026-11-27", "2026-11-28"):
        await check_in(user_client, habit, day)
    await check_in(user_client, habit, "2026-11-29")
    await user_client.delete(f"/api/v1/habits/{habit}/entries/2026-11-29")  # the newest version: a tombstone
    frozen_clock.set(LATER)
    await purge(job_ctx)

    first = (await user_client.get("/api/v1/sync/changes", params={"since": 0, "limit": 2})).json()
    assert first["hasMore"]
    as_before = await user_client.get("/api/v1/sync/changes", params={"since": first["nextSince"], "limit": 2})
    assert as_before.status_code == 409  # the bug: an endless loop for the device

    changes, since = await pull_everything(user_client, limit=2)  # bootstrap=true on pages 2+
    entries = sorted(c["key"]["localDate"] for c in changes if c["entity"] == "HABIT_ENTRY" and not c["deleted"])
    assert entries == ["2026-11-26", "2026-11-27", "2026-11-28"]  # everything live, nothing lost
    assert (await user_client.get("/api/v1/sync/changes", params={"since": since})).status_code == 200  # in sync from now on


async def test_young_tombstones_and_referenced_parents_stay(user_client, frozen_clock, job_ctx):
    """A deleted habit whose check-in still exists is kept: purging it would change the check-in behind the phones' back."""
    parent = await make_habit(user_client)
    young = await make_habit(user_client)
    await check_in(user_client, parent, "2026-11-30")
    await user_client.delete(f"/api/v1/habits/{parent}")  # 100 days old by the purge
    frozen_clock.set(LATER)
    await user_client.delete(f"/api/v1/habits/{young}")  # deleted today

    counts = await purge(job_ctx)

    assert counts["habits"] == 0  # `young` isn't old enough; `parent` still has its check-in
    async with TestSessionLocal() as session:
        assert await session.scalar(text("SELECT count(*) FROM habits")) == 2


async def test_purging_mutations_notifications_and_expired_exports(user_client, frozen_clock, job_ctx):
    await user_client.post("/api/v1/sync/push", json={"mutations": [{
        "mutationId": str(uuid.uuid4()), "entity": "SETTINGS", "op": "UPSERT", "key": {}, "fields": {"weekStart": 7},
        "base": {"weekStart": 1},
    }]})  # fmt: skip
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]
    await build_export(job_ctx, export_id)
    async with TestSessionLocal() as session:
        await session.execute(update(SyncMutation).values(created_at=func.now() - timedelta(days=31)))
        await session.commit()
    frozen_clock.set("2026-12-02T12:00:00Z")  # after the export's 24 h

    counts = await purge(job_ctx)

    assert (counts["sync_mutations"], counts["data_exports"]) == (1, 1)
    assert not export_path(uuid.UUID(export_id)).exists()
    async with TestSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(DataExport)) == 0
