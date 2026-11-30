"""
Habits with CLIENT-generated ids: PUT = create or replace, PATCH, tombstones,
the schedule as a sealed type, and the races a retrying phone causes.
"""

import asyncio
import uuid
from datetime import date

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Habit, HabitCategory, ScheduleKind
from app.repositories import HabitRepository
from tests.conftest import TestSessionLocal

HABITS = "/api/v1/habits"


def habit_body(**changes) -> dict:
    body = {
        "title": "Drink water",
        "category": "HEALTH",
        "schedule": {"kind": "DAILY"},
        "targetPerDay": 8,
        "color": "#2196F3",
        "icon": "water_drop",
        "startDate": "2026-11-01",
    }
    body.update(changes)
    return body


async def put(client, habit_id, **changes):
    return await client.put(f"{HABITS}/{habit_id}", json=habit_body(**changes))


# ------------------------------------------------------------ create / replace


async def test_put_creates_with_the_clients_id(user_client):
    habit_id = uuid.uuid4()

    response = await put(user_client, habit_id)

    assert response.status_code == 201
    assert response.headers["Location"] == f"{HABITS}/{habit_id}"
    body = response.json()
    assert body["id"] == str(habit_id)  # the PHONE's id, kept as is
    assert body["schedule"] == {"kind": "DAILY"}
    # Phase 4: versions come from the user's change counter, shared by all
    # their rows. The settings row (created at sign-up) took 1, so this is 2.
    assert body["version"] == 2
    assert (body["reminderEnabled"], body["reminderTime"], body["isArchived"]) == (False, None, False)
    assert "currentStreak" not in body  # derived values arrive in Phase 2, never stored


async def test_the_same_put_twice_changes_nothing(user_client):
    """Idempotent: a retry after a timeout is harmless, and doesn't even bump the version."""
    habit_id = uuid.uuid4()
    first = await put(user_client, habit_id)

    second = await put(user_client, habit_id)

    assert second.status_code == 200
    assert second.json()["version"] == first.json()["version"]
    assert second.json()["updatedAt"] == first.json()["updatedAt"]


async def test_a_real_change_bumps_the_version(user_client):
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id)).json()

    response = await put(user_client, habit_id, title="Drink 2 litres")

    assert response.status_code == 200
    assert response.json()["title"] == "Drink 2 litres"
    assert response.json()["version"] == created["version"] + 1


async def test_put_replaces_the_whole_habit(user_client):
    """Fields left out of a PUT go back to their defaults (that's what "replace" means)."""
    habit_id = uuid.uuid4()
    await put(user_client, habit_id, description="With lemon")

    body = (await put(user_client, habit_id)).json()

    assert body["description"] == ""


async def test_values_are_normalized(user_client):
    """One spelling per value, so a phone re-sending "the same" habit isn't seen as an edit."""
    body = (
        await put(
            user_client,
            uuid.uuid4(),
            title="  Read  ",
            color="#4caf50",
            schedule={"kind": "WEEKDAYS", "weekdays": [5, 1, 3, 1]},
        )
    ).json()

    assert body["title"] == "Read"
    assert body["color"] == "#4CAF50"
    assert body["schedule"] == {"kind": "WEEKDAYS", "weekdays": [1, 3, 5]}


async def test_two_identical_puts_at_the_same_moment(user_client, monkeypatch):
    """
    A phone retries a PUT whose answer got lost; both copies arrive at once.
    Both SELECTs find nothing, then both INSERT. ON CONFLICT DO NOTHING makes
    the loser wait for the winner and continue as a replace: 201 + 200, one
    row, version 1 (app/repositories/habit_repository.py).

    FORCING THE RACE (Evently's lesson): a 0.2 s pause after the first SELECT
    makes both requests read "nothing" before either inserts. Without
    ON CONFLICT, this test gets a 409 instead of the 200.
    """
    original = HabitRepository.get_for_update
    calls = 0

    async def slow_first_read(self, habit_id):
        nonlocal calls
        calls += 1
        habit = await original(self, habit_id)
        if habit is None and calls <= 2:
            await asyncio.sleep(0.2)
        return habit

    monkeypatch.setattr(HabitRepository, "get_for_update", slow_first_read)
    habit_id = uuid.uuid4()

    responses = await asyncio.gather(put(user_client, habit_id), put(user_client, habit_id))

    assert sorted(r.status_code for r in responses) == [200, 201]
    assert len({r.json()["version"] for r in responses}) == 1  # the replace changed nothing


async def test_writes_to_one_habit_take_turns(user_client):
    """Two different edits at once: the row lock orders them, so no version is used twice."""
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id)).json()

    responses = await asyncio.gather(put(user_client, habit_id, title="A"), put(user_client, habit_id, title="B"))

    first = created["version"]
    assert sorted(r.json()["version"] for r in responses) == [first + 1, first + 2]


async def test_without_if_match_the_last_write_wins(user_client):
    """
    Phase 1's "lost update": the tablet replaces the habit with its OLD title
    and the phone's rename disappears, without any error, because nothing in
    the request says which version the tablet saw.

    Still true for a client that sends NO If-Match (Swagger, simple clients).
    Phase 4's fix is opt-in: with If-Match the same PUT gets 412
    (tests/test_conditional.py::test_the_lost_update_is_now_refused).
    Phase 5's sync merges the two edits field by field.
    """
    habit_id = uuid.uuid4()
    await put(user_client, habit_id, title="Walk")  # both devices now have version 1

    await put(user_client, habit_id, title="Run")  # the phone renames it
    tablet = await put(user_client, habit_id, title="Walk", color="#FF5722")  # the tablet recolours its copy

    assert tablet.status_code == 200
    assert tablet.json()["title"] == "Walk"  # "Run" is silently gone


# ------------------------------------------------------------ the schedule


@pytest.mark.parametrize(
    "schedule",
    [
        {"kind": "DAILY"},
        {"kind": "WEEKDAYS", "weekdays": [1, 3, 5]},
        {"kind": "WEEKDAYS", "weekdays": [6, 7]},
        {"kind": "WEEKLY_TARGET", "timesPerWeek": 3},
    ],
)
async def test_valid_schedules(user_client, schedule):
    response = await put(user_client, uuid.uuid4(), schedule=schedule)

    assert response.status_code == 201
    assert response.json()["schedule"] == schedule


@pytest.mark.parametrize(
    ("schedule", "field"),
    [
        ({"kind": "WEEKDAYS", "weekdays": []}, "schedule.WEEKDAYS.weekdays"),
        ({"kind": "WEEKDAYS"}, "schedule.WEEKDAYS.weekdays"),
        ({"kind": "WEEKDAYS", "weekdays": [0, 1]}, "schedule.WEEKDAYS.weekdays.0"),  # ISO: no day 0
        ({"kind": "WEEKDAYS", "weekdays": [8]}, "schedule.WEEKDAYS.weekdays.0"),
        ({"kind": "WEEKLY_TARGET", "timesPerWeek": 0}, "schedule.WEEKLY_TARGET.timesPerWeek"),
        ({"kind": "WEEKLY_TARGET", "timesPerWeek": 8}, "schedule.WEEKLY_TARGET.timesPerWeek"),
        ({"kind": "DAILY", "weekdays": [1]}, "schedule.DAILY.weekdays"),  # another variant's field
        ({"kind": "MONTHLY"}, "schedule"),
        ({"weekdays": [1]}, "schedule"),
    ],
)
async def test_invalid_schedules_name_the_exact_field(user_client, schedule, field):
    """
    The discriminator ("kind") picks ONE variant, so the error points at the
    real problem instead of listing three failed attempts.
    """
    response = await put(user_client, uuid.uuid4(), schedule=schedule)

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert len(errors) == 1
    assert errors[0]["field"] == field


async def test_the_database_refuses_an_impossible_schedule(db, user_client):
    """Defence in depth: even code that skips the API can't store "WEEKDAYS with no days"."""
    user_id = (await user_client.get("/api/v1/auth/me")).json()["id"]
    db.add(
        Habit(
            id=uuid.uuid4(),
            user_id=uuid.UUID(user_id),
            title="Broken",
            category=HabitCategory.HEALTH,
            schedule_kind=ScheduleKind.WEEKDAYS,
            weekdays=None,
            start_date=date(2026, 11, 1),
        )
    )

    with pytest.raises(IntegrityError, match="ck_habits_schedule_shape"):
        await db.commit()


# ------------------------------------------------------------ other fields


async def test_a_reminder_needs_a_time(user_client):
    response = await put(user_client, uuid.uuid4(), reminderEnabled=True)

    assert response.status_code == 422
    assert "reminderTime is required" in response.json()["errors"][0]["message"]

    ok = await put(user_client, uuid.uuid4(), reminderEnabled=True, reminderTime="07:30")
    assert ok.json()["reminderTime"] == "07:30"


async def test_field_validation(user_client):
    async def status(**changes):
        return (await put(user_client, uuid.uuid4(), **changes)).status_code

    assert await status(title="   ") == 422
    assert await status(category="SLEEP") == 422
    assert await status(color="green") == 422
    assert await status(targetPerDay=0) == 422
    assert await status(icon="has spaces") == 422
    assert await status(reminderTime="07:30:15") == 422
    assert await status(startDate="2026-11-31") == 422  # not a real date
    assert await status(id=str(uuid.uuid4())) == 422  # the id belongs in the URL only
    assert (await user_client.put(f"{HABITS}/not-a-uuid", json=habit_body())).status_code == 422


async def test_start_date_limit_uses_the_users_today(user_client, other_client, frozen_clock):
    """
    20:00 UTC on 30 Nov = 01:00 on 1 Dec in Karachi. "At most 365 days
    ahead" is counted from EACH USER'S today: Sara (Karachi) may start on
    1 Dec 2027, Omar (UTC) may not yet.
    """
    frozen_clock.set("2026-11-30T20:00:00Z")

    sara = await put(user_client, uuid.uuid4(), startDate="2027-12-01")
    omar = await put(other_client, uuid.uuid4(), startDate="2027-12-01")

    assert sara.status_code == 201
    assert omar.status_code == 422
    assert omar.json()["code"] == "BUSINESS_RULE"
    assert (await put(other_client, uuid.uuid4(), startDate="1999-12-31")).status_code == 422


# ------------------------------------------------------------ ownership


async def test_another_users_id_is_refused(user_client, other_client):
    habit_id = uuid.uuid4()
    await put(user_client, habit_id, title="Sara's habit")

    taken = await put(other_client, habit_id, title="Omar's habit")
    seen = await other_client.get(f"{HABITS}/{habit_id}")
    patched = await other_client.patch(f"{HABITS}/{habit_id}", json={"title": "Mine now"})
    deleted = await other_client.delete(f"{HABITS}/{habit_id}")

    assert taken.status_code == 409
    assert taken.json()["code"] == "ID_TAKEN"
    assert (seen.status_code, patched.status_code, deleted.status_code) == (404, 404, 404)
    assert (await user_client.get(f"{HABITS}/{habit_id}")).json()["title"] == "Sara's habit"
    assert await other_client.get(HABITS) is not None and (await other_client.get(HABITS)).json() == []


# ------------------------------------------------------------ PATCH


async def test_patch_changes_only_the_sent_fields(user_client):
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id, description="With lemon")).json()

    response = await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "Water"})

    body = response.json()
    assert (body["title"], body["description"]) == ("Water", "With lemon")
    assert body["version"] > created["version"]


async def test_patch_validates_the_result_not_just_the_patch(user_client):
    """{"reminderEnabled": true} is fine on its own, but this habit has no reminder time."""
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id)).json()

    response = await user_client.patch(f"{HABITS}/{habit_id}", json={"reminderEnabled": True})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert "reminderTime is required" in response.json()["errors"][0]["message"]
    assert (await user_client.get(f"{HABITS}/{habit_id}")).json()["version"] == created["version"]  # nothing saved


async def test_patch_replaces_the_schedule_as_a_whole(user_client):
    habit_id = uuid.uuid4()
    await put(user_client, habit_id)

    weekly = await user_client.patch(
        f"{HABITS}/{habit_id}", json={"schedule": {"kind": "WEEKLY_TARGET", "timesPerWeek": 3}}
    )
    incomplete = await user_client.patch(f"{HABITS}/{habit_id}", json={"schedule": {"kind": "WEEKDAYS"}})

    assert weekly.json()["schedule"] == {"kind": "WEEKLY_TARGET", "timesPerWeek": 3}
    assert incomplete.status_code == 422


async def test_patch_null_clears_the_reminder_time_only_when_allowed(user_client):
    habit_id = uuid.uuid4()
    await put(user_client, habit_id, reminderEnabled=True, reminderTime="07:30")

    refused = await user_client.patch(f"{HABITS}/{habit_id}", json={"reminderTime": None})
    allowed = await user_client.patch(f"{HABITS}/{habit_id}", json={"reminderEnabled": False, "reminderTime": None})

    assert refused.status_code == 422
    assert (allowed.json()["reminderEnabled"], allowed.json()["reminderTime"]) == (False, None)


async def test_a_patch_that_changes_nothing_keeps_the_version(user_client):
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id)).json()

    response = await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "Drink water", "category": "HEALTH"})

    assert response.json()["version"] == created["version"]


# ------------------------------------------------------------ archive


async def test_archive_hides_the_habit_from_the_active_list(user_client):
    active_id, archived_id = uuid.uuid4(), uuid.uuid4()
    await put(user_client, active_id, title="Active")
    await put(user_client, archived_id, title="Old")

    archived = await user_client.patch(f"{HABITS}/{archived_id}", json={"isArchived": True})

    assert archived.json()["isArchived"] is True
    assert archived.json()["archivedAt"] is not None
    assert [h["title"] for h in (await user_client.get(HABITS)).json()] == ["Active"]
    assert [h["title"] for h in (await user_client.get(f"{HABITS}?archived=true")).json()] == ["Old"]

    restored = await user_client.patch(f"{HABITS}/{archived_id}", json={"isArchived": False})
    assert (restored.json()["isArchived"], restored.json()["archivedAt"]) == (False, None)


async def test_staying_archived_keeps_the_original_time(user_client):
    habit_id = uuid.uuid4()
    first = await put(user_client, habit_id, isArchived=True)

    again = await put(user_client, habit_id, isArchived=True)

    assert again.json()["archivedAt"] == first.json()["archivedAt"]
    assert again.json()["version"] == first.json()["version"]


# ------------------------------------------------------------ delete (tombstones)


async def test_delete_leaves_a_tombstone(user_client):
    habit_id = uuid.uuid4()
    created = (await put(user_client, habit_id)).json()

    response = await user_client.delete(f"{HABITS}/{habit_id}")

    assert response.status_code == 204
    assert (await user_client.get(HABITS)).json() == []
    gone = await user_client.get(f"{HABITS}/{habit_id}")
    assert (gone.status_code, gone.json()["code"]) == (410, "DELETED")

    # The row is still there, marked: that's how other devices will learn about it (Phase 4).
    async with TestSessionLocal() as session:
        row = await session.get(Habit, habit_id)
    assert row.deleted_at is not None
    assert row.version > created["version"]  # the delete is a change: it gets a new version


async def test_delete_twice_is_fine(user_client):
    habit_id = uuid.uuid4()
    await put(user_client, habit_id)
    await user_client.delete(f"{HABITS}/{habit_id}")
    async with TestSessionLocal() as session:
        after_first_delete = (await session.get(Habit, habit_id)).version

    again = await user_client.delete(f"{HABITS}/{habit_id}")

    assert again.status_code == 204
    async with TestSessionLocal() as session:
        assert (await session.get(Habit, habit_id)).version == after_first_delete  # no new version for a no-op


async def test_a_deleted_habit_cant_be_brought_back(user_client):
    """An old phone that missed the delete must not resurrect the habit with a PUT or PATCH."""
    habit_id = uuid.uuid4()
    await put(user_client, habit_id)
    await user_client.delete(f"{HABITS}/{habit_id}")

    assert (await put(user_client, habit_id)).status_code == 410
    assert (await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "x"})).status_code == 410


async def test_unknown_ids(user_client):
    unknown = uuid.uuid4()

    assert (await user_client.get(f"{HABITS}/{unknown}")).status_code == 404
    assert (await user_client.patch(f"{HABITS}/{unknown}", json={"title": "x"})).status_code == 404
    assert (await user_client.delete(f"{HABITS}/{unknown}")).status_code == 404


async def test_needs_login(client):
    assert (await client.get(HABITS)).status_code == 401
    assert (await put(client, uuid.uuid4())).status_code == 401
