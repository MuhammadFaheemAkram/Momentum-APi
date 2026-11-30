"""
Phase 5: POST /sync/push (app/services/push_service.py).

Two "devices" of the same user: the TABLET changes things through the
normal online endpoints (it's online); the PHONE was offline and now pushes
its queued mutations. Default clock: 30 Nov 2026, Sara in Karachi.
"""

import asyncio
import uuid

from app.domain.ranks import rank_between
from app.services.push_service import PushService
from tests.test_entries import check_in, make_habit
from tests.test_goals import make_goal
from tests.test_routines import ROUTINES, make_routine
from tests.test_sync import pull_everything

PUSH = "/api/v1/sync/push"
HABITS = "/api/v1/habits"


def mutation(entity: str, key: dict, fields: dict | None = None, base: dict | None = None, op: str = "UPSERT") -> dict:
    return {
        "mutationId": str(uuid.uuid4()),
        "entity": entity,
        "op": op,
        "key": key,
        "base": base,
        "fields": fields or {},
    }


def new_habit(title="Walk", **changes) -> dict:
    return {"title": title, "category": "HEALTH", "schedule": {"kind": "DAILY"}, "startDate": "2026-11-01"} | changes


async def push(client, *mutations) -> list[dict]:
    response = await client.post(PUSH, json={"mutations": list(mutations)})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def entry_key(habit_id: str, day: str = "2026-11-30") -> dict:
    return {"habitId": habit_id, "localDate": day}


# ------------------------------------------------------------ the basics


async def test_a_new_habit_and_its_check_in_in_one_push(user_client):
    habit_id = str(uuid.uuid4())

    created, checked = await push(
        user_client,
        mutation("HABIT", {"id": habit_id}, new_habit()),
        mutation("HABIT_ENTRY", entry_key(habit_id), {"status": "DONE", "count": 1, "note": "offline"}),
    )

    assert (created["status"], created["deleted"], created["record"]["title"]) == ("APPLIED", False, "Walk")
    assert created["version"] == created["record"]["version"]
    assert (checked["status"], checked["record"]["note"]) == ("APPLIED", "offline")
    assert checked["key"] == entry_key(habit_id)
    stats = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]
    assert stats["completedToday"] is True  # the same services as online: stats, streaks...


async def test_different_fields_from_two_devices_both_survive(user_client):
    habit_id = await make_habit(user_client, title="Walk")
    await user_client.patch(f"{HABITS}/{habit_id}", json={"color": "#FF5722"})  # tablet

    (result,) = await push(  # phone, which never saw the colour
        user_client, mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"})
    )

    assert result["status"] == "APPLIED"
    assert (result["record"]["title"], result["record"]["color"]) == ("Run", "#FF5722")


async def test_the_same_field_from_two_devices_keeps_the_first_to_sync(user_client):
    habit_id = await make_habit(user_client, title="Walk")
    await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "Jog"})  # tablet, first

    (result,) = await push(user_client, mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"}))

    assert (result["status"], result["reason"], result["conflicts"]) == ("CONFLICT", "FIELDS", ["title"])
    assert result["record"]["title"] == "Jog"  # the phone replaces its copy with this


async def test_two_offline_edits_of_one_field_apply_in_order(user_client):
    habit_id = await make_habit(user_client, title="Walk")

    first, second = await push(
        user_client,
        mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"}),
        mutation("HABIT", {"id": habit_id}, {"title": "Sprint"}, base={"title": "Run"}),
    )

    assert (first["status"], second["status"]) == ("APPLIED", "APPLIED")
    assert second["record"]["title"] == "Sprint"


async def test_the_server_decides_versions_and_times(user_client):
    """No mutation may carry a version or a timestamp: phone clocks never decide anything."""
    habit_id = await make_habit(user_client)

    results = await push(
        user_client,
        mutation("HABIT", {"id": habit_id}, {"version": 999}, base={"version": 1}),
        mutation("HABIT", {"id": habit_id}, {"updatedAt": "2030-01-01T00:00:00Z"}, base={}),
    )

    assert [(r["status"], r["error"]["code"]) for r in results] == [("REJECTED", "VALIDATION_ERROR")] * 2
    assert results[0]["record"]["version"] < 999  # the row, unchanged, so the phone can reset its copy


# ------------------------------------------------------------ exactly once


async def test_a_retried_push_applies_nothing_twice(user_client):
    """The answer was lost in a tunnel; the phone sends the SAME mutation again."""
    goal = await make_goal(user_client)
    key = {"goalId": goal["id"], "periodStart": "2026-11-01"}
    increment = mutation("GOAL_PROGRESS", key, {"count": 2}, base=None)
    (first,) = await push(user_client, increment)
    _, since = await pull_everything(user_client)

    (retry,) = await push(user_client, increment)
    changes, _ = await pull_everything(user_client, since=since)

    assert retry["replayed"] is True
    assert {**retry, "replayed": False} == first  # the stored answer, word for word
    assert changes == []  # nothing was written: no new version
    assert (await user_client.get(f"/api/v1/goals/{goal['id']}")).json()["progress"]["count"] == 2  # not 4


async def test_a_retry_racing_the_original_still_applies_once(user_client):
    """
    The phone gave up waiting and resent while the first push was STILL
    running. The second push's claim (INSERT of the same user + mutationId)
    waits on the primary key until the first commits, then finds the row:
    the stored answer, nothing applied twice.
    """
    goal = await make_goal(user_client)
    increment = mutation("GOAL_PROGRESS", {"goalId": goal["id"], "periodStart": "2026-11-01"}, {"count": 3})

    first, second = await asyncio.gather(push(user_client, increment), push(user_client, increment))

    assert sorted([first[0]["replayed"], second[0]["replayed"]]) == [False, True]
    assert (await user_client.get(f"/api/v1/goals/{goal['id']}")).json()["progress"]["count"] == 3


async def test_two_pushes_in_opposite_orders_take_turns(user_client, monkeypatch):
    """
    Why every push locks the user's change counter FIRST. Without it: push 1
    claims m1, push 2 claims m2, push 1 applies m1 (takes the counter), push
    2 waits for the counter, push 1 waits for m2's claim: each waits for the
    other, a DEADLOCK, and PostgreSQL kills one of them (a 500). With the
    lock taken first, the second push simply waits for the whole first one.
    """
    goal = await make_goal(user_client)
    key = {"goalId": goal["id"], "periodStart": "2026-11-01"}
    m1 = mutation("GOAL_PROGRESS", key, {"count": 1}, base={"count": 0})
    m2 = mutation("HABIT", {"id": str(uuid.uuid4())}, new_habit())

    # Force the bad interleaving: pause after each claim, so both pushes hold
    # their first claim before either applies anything.
    original_apply = PushService._apply

    async def slow_apply(self, one_mutation):
        await asyncio.sleep(0.2)
        return await original_apply(self, one_mutation)

    monkeypatch.setattr(PushService, "_apply", slow_apply)
    first, second = await asyncio.gather(push(user_client, m1, m2), push(user_client, m2, m1))

    assert sorted(r["replayed"] for r in first + second) == [False, False, True, True]


async def test_the_same_mutation_twice_in_one_push(user_client):
    habit_id = str(uuid.uuid4())
    create = mutation("HABIT", {"id": habit_id}, new_habit())

    first, second = await push(user_client, create, create)

    assert (first["replayed"], second["replayed"]) == (False, True)
    assert second["status"] == "APPLIED"


async def test_mutation_ids_are_per_user(user_client, other_client):
    """Omar happens to use the same UUID: it's HIS mutation, not a replay of Sara's answer."""
    shared = str(uuid.uuid4())
    sara = mutation("HABIT", {"id": str(uuid.uuid4())}, new_habit("Sara's")) | {"mutationId": shared}
    omar = mutation("HABIT", {"id": str(uuid.uuid4())}, new_habit("Omar's")) | {"mutationId": shared}

    (for_sara,) = await push(user_client, sara)
    (for_omar,) = await push(other_client, omar)

    assert (for_omar["replayed"], for_omar["record"]["title"]) == (False, "Omar's")
    assert for_sara["record"]["title"] == "Sara's"


async def test_a_rejected_mutation_does_not_undo_the_others(user_client):
    """Each mutation runs in its own SAVEPOINT."""
    habit_id = str(uuid.uuid4())

    results = await push(
        user_client,
        mutation("HABIT", {"id": habit_id}, new_habit()),
        mutation("HABIT_ENTRY", entry_key(habit_id, "2027-06-01"), {"status": "DONE"}),  # hasn't started anywhere
        mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"}),
    )

    assert [r["status"] for r in results] == ["APPLIED", "REJECTED", "APPLIED"]
    assert results[1]["error"]["code"] == "BUSINESS_RULE"
    assert (results[1]["deleted"], results[1]["record"]) == (True, None)  # the phone drops its local copy
    assert (await user_client.get(f"{HABITS}/{habit_id}")).json()["title"] == "Run"


# ------------------------------------------------------------ deletes


async def test_an_offline_edit_of_a_deleted_habit_is_dropped(user_client):
    habit_id = await make_habit(user_client, title="Walk")
    await user_client.delete(f"{HABITS}/{habit_id}")  # tablet

    (result,) = await push(user_client, mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"}))

    assert (result["status"], result["reason"], result["deleted"], result["record"]) == (
        "CONFLICT", "DELETED", True, None
    )
    assert (await user_client.get(f"{HABITS}/{habit_id}")).status_code == 410  # deletes win


async def test_a_delete_wins_over_edits_the_phone_never_saw(user_client):
    habit_id = await make_habit(user_client)
    await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "Renamed on the tablet"})

    (result,) = await push(user_client, mutation("HABIT", {"id": habit_id}, op="DELETE"))

    assert (result["status"], result["deleted"]) == ("APPLIED", True)


async def test_deleting_something_already_gone_or_never_synced_is_fine(user_client):
    habit_id = await make_habit(user_client)
    await user_client.delete(f"{HABITS}/{habit_id}")

    again, unknown = await push(
        user_client,
        mutation("HABIT", {"id": habit_id}, op="DELETE"),
        mutation("HABIT", {"id": str(uuid.uuid4())}, op="DELETE"),  # created and deleted offline
    )

    assert (again["status"], unknown["status"]) == ("APPLIED", "APPLIED")
    assert unknown["version"] is None


async def test_an_entry_of_a_deleted_habit_stays_as_it_is(user_client):
    """
    The answer always describes the row AT THE MUTATION'S KEY: here the entry,
    which still exists, not its deleted habit. (Answering "deleted" would make
    the phone drop an entry every other device still has.)
    """
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30")
    await user_client.delete(f"{HABITS}/{habit_id}")

    (result,) = await push(
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), {"note": "late note"}, base={"note": ""})
    )

    assert (result["status"], result["reason"]) == ("CONFLICT", "DELETED")
    assert (result["deleted"], result["record"]["note"]) == (False, "")


async def test_an_edit_of_a_check_in_whose_creation_was_dropped(user_client):
    """
    Found by the convergence harness: the phone checked in on a habit the
    tablet had deleted, then added a note. The check-in is dropped (deleted
    habit), so the note edit has nothing to edit: CONFLICT, not REJECTED.
    """
    habit_id = await make_habit(user_client)
    await user_client.delete(f"{HABITS}/{habit_id}")
    done = {"status": "DONE", "count": 1, "note": ""}

    check_in_result, note_result = await push(
        user_client,
        mutation("HABIT_ENTRY", entry_key(habit_id), done),
        mutation("HABIT_ENTRY", entry_key(habit_id), {"note": "rain"}, base={"note": ""}),
    )

    assert (check_in_result["status"], check_in_result["reason"]) == ("CONFLICT", "DELETED")
    assert (note_result["status"], note_result["reason"], note_result["deleted"]) == ("CONFLICT", "DELETED", True)


# ------------------------------------------------------------ check-ins


async def test_done_beats_a_stale_skip(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30", count=1)  # tablet: DONE

    (result,) = await push(  # phone, offline, never saw it: SKIPPED
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), {"status": "SKIPPED", "count": 0, "note": ""})
    )

    assert (result["status"], result["conflicts"]) == ("CONFLICT", ["count", "status"])
    assert result["record"]["status"] == "DONE"


async def test_a_done_from_the_phone_beats_the_tablets_skip(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30", status="SKIPPED")

    (result,) = await push(
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), {"status": "DONE", "count": 1, "note": ""})
    )

    assert (result["status"], result["record"]["status"], result["record"]["count"]) == ("APPLIED", "DONE", 1)


async def test_a_stale_undo_does_not_erase_a_newer_check_in(user_client):
    habit_id = await make_habit(user_client, targetPerDay=3)
    await check_in(user_client, habit_id, "2026-11-30", count=1)
    seen = {"status": "DONE", "count": 1, "note": ""}  # what the phone synced
    await check_in(user_client, habit_id, "2026-11-30", count=3)  # tablet: 3 glasses now

    stale, = await push(user_client, mutation("HABIT_ENTRY", entry_key(habit_id), op="DELETE", base=seen))
    fresh, = await push(
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), op="DELETE", base=seen | {"count": 3})
    )

    assert (stale["status"], stale["reason"], stale["record"]["count"]) == ("CONFLICT", "CHANGED_SINCE", 3)
    assert (fresh["status"], fresh["deleted"]) == ("APPLIED", True)


async def test_a_new_check_in_on_an_undone_day_records_it_again(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30")
    await user_client.delete(f"{HABITS}/{habit_id}/entries/2026-11-30")

    (result,) = await push(  # base null: "I had no entry for that day"
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), {"status": "DONE", "count": 1, "note": "again"})
    )

    assert (result["status"], result["deleted"], result["record"]["note"]) == ("APPLIED", False, "again")


async def test_an_edit_of_an_undone_check_in_is_dropped(user_client):
    """base present = "edit the entry I saw"; it was undone meanwhile: the undo wins."""
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30")
    await user_client.delete(f"{HABITS}/{habit_id}/entries/2026-11-30")

    (result,) = await push(
        user_client, mutation("HABIT_ENTRY", entry_key(habit_id), {"note": "x"}, base={"note": ""})
    )

    assert (result["status"], result["reason"], result["deleted"]) == ("CONFLICT", "DELETED", True)


# ------------------------------------------------------------ the other kinds


async def test_goal_counts_from_two_devices_add_up(user_client):
    goal = await make_goal(user_client)
    await user_client.put(f"/api/v1/goals/{goal['id']}/progress", json={"count": 2})  # both devices synced 2
    key = {"goalId": goal["id"], "periodStart": "2026-11-01"}

    (tablet,) = await push(user_client, mutation("GOAL_PROGRESS", key, {"count": 4}, base={"count": 2}))  # +2
    (phone,) = await push(user_client, mutation("GOAL_PROGRESS", key, {"count": 3}, base={"count": 2}))  # +1

    assert (tablet["status"], phone["status"]) == ("APPLIED", "MERGED")
    assert phone["record"]["count"] == 5  # 2 + 2 + 1: no increment lost


async def test_a_goal_count_needs_the_start_of_its_window(user_client):
    goal = await make_goal(user_client)

    (result,) = await push(
        user_client, mutation("GOAL_PROGRESS", {"goalId": goal["id"], "periodStart": "2026-11-15"}, {"count": 1})
    )

    assert result["status"] == "REJECTED"
    assert "2026-11-01" in result["error"]["message"]


async def test_moving_different_items_on_two_devices_keeps_both_moves(user_client):
    """Phase 3's fractional ranks pay off: each move is ONE row's rank, so the moves merge."""
    routine_id, (a, b, c) = await make_routine(user_client, "A", "B", "C")
    ranks = {item["id"]: item["rank"] for item in (await user_client.get(f"{ROUTINES}/{routine_id}")).json()["items"]}

    # Phone: C to the top. Tablet (from the same starting order): A to the bottom.
    c_first = rank_between(None, ranks[a])
    a_last = rank_between(ranks[c], None)
    phone, tablet = await push(
        user_client,
        mutation("ROUTINE_ITEM", {"id": c}, {"rank": c_first}, base={"rank": ranks[c]}),
        mutation("ROUTINE_ITEM", {"id": a}, {"rank": a_last}, base={"rank": ranks[a]}),
    )

    assert (phone["status"], tablet["status"]) == ("APPLIED", "APPLIED")
    items = (await user_client.get(f"{ROUTINES}/{routine_id}")).json()["items"]
    assert [item["title"] for item in items] == ["C", "B", "A"]


async def test_new_items_and_ticks(user_client):
    routine_id, _ = await make_routine(user_client)
    item_id = str(uuid.uuid4())
    tick = {"itemId": item_id, "localDate": "2026-11-30"}

    created, missing_routine, ticked, unticked = await push(
        user_client,
        mutation("ROUTINE_ITEM", {"id": item_id}, {"routineId": routine_id, "title": "Stretch"}),
        mutation("ROUTINE_ITEM", {"id": str(uuid.uuid4())}, {"title": "Orphan"}),
        mutation("ROUTINE_CHECK", tick),
        mutation("ROUTINE_CHECK", tick, op="DELETE"),
    )

    assert created["status"] == "APPLIED" and created["record"]["routineId"] == routine_id
    assert (missing_routine["status"], missing_routine["error"]["code"]) == ("REJECTED", "BUSINESS_RULE")
    assert (ticked["status"], ticked["deleted"]) == ("APPLIED", False)
    assert (unticked["status"], unticked["deleted"]) == ("APPLIED", True)


async def test_settings_merge_field_by_field(user_client):
    await user_client.patch("/api/v1/settings", json={"weekStart": 7})  # tablet

    (result,) = await push(
        user_client,
        mutation("SETTINGS", {}, {"timeZone": "Asia/Tokyo"}, base={"timeZone": "Asia/Karachi"}),
    )
    (delete,) = await push(user_client, mutation("SETTINGS", {}, op="DELETE"))

    assert result["status"] == "APPLIED"
    assert (result["record"]["timeZone"], result["record"]["weekStart"]) == ("Asia/Tokyo", 7)
    assert delete["status"] == "REJECTED"


async def test_someone_elses_id_is_rejected_without_showing_their_row(user_client, other_client):
    omars = await make_habit(other_client, title="Omar's secret")

    (result,) = await push(user_client, mutation("HABIT", {"id": omars}, new_habit("Mine")))

    assert (result["status"], result["error"]["code"]) == ("REJECTED", "ID_TAKEN")
    assert (result["record"], result["version"]) == (None, None)


async def test_bad_keys_and_envelopes(client, user_client):
    (bad_key,) = await push(user_client, mutation("HABIT_ENTRY", {"habitId": "x", "localDate": "soon"}, {}))
    assert (bad_key["status"], bad_key["error"]["code"]) == ("REJECTED", "VALIDATION_ERROR")

    assert (await user_client.post(PUSH, json={"mutations": []})).status_code == 422
    too_many = [mutation("SETTINGS", {}, {}) for _ in range(201)]
    assert (await user_client.post(PUSH, json={"mutations": too_many})).status_code == 422
    unknown_entity = mutation("HABITS", {"id": str(uuid.uuid4())})
    assert (await user_client.post(PUSH, json={"mutations": [unknown_entity]})).status_code == 422
    assert (await client.post(PUSH, json={"mutations": [mutation("SETTINGS", {}, {})]})).status_code == 401


async def test_the_pull_after_a_push_brings_the_merged_rows(user_client):
    """A sync = push, then pull. The pull includes the phone's own (merged) changes."""
    habit_id = await make_habit(user_client, title="Walk")
    _, since = await pull_everything(user_client)
    await user_client.patch(f"{HABITS}/{habit_id}", json={"color": "#FF5722"})  # tablet

    await push(user_client, mutation("HABIT", {"id": habit_id}, {"title": "Run"}, base={"title": "Walk"}))
    changes, _ = await pull_everything(user_client, since=since)

    final = changes[-1]["record"]
    assert (final["title"], final["color"]) == ("Run", "#FF5722")
