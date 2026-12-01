"""
Phase 4: versions from the per-user counter, and GET /sync/changes.
Default clock: 30 Nov 2026 in Sara's Karachi.
"""

import asyncio

from tests.test_entries import check_in, make_habit
from tests.test_goals import make_goal
from tests.test_routines import ROUTINES, make_routine

CHANGES = "/api/v1/sync/changes"


async def pull(client, since=0, limit=500, bootstrap=False) -> dict:
    params = {"since": since, "limit": limit} | ({"bootstrap": "true"} if bootstrap else {})
    response = await client.get(CHANGES, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def pull_everything(client, since=0, limit=500) -> tuple[list[dict], int]:
    """
    Page until hasMore is false, like the apps will. Returns (all changes, the final nextSince).
    A download that started at 0 sends bootstrap=true on its next pages (Phase 8).
    """
    changes = []
    bootstrap = since == 0
    first = True
    while True:
        page = await pull(client, since, limit, bootstrap=bootstrap and not first)
        first = False
        changes.extend(page["changes"])
        since = page["nextSince"]
        if not page["hasMore"]:
            return changes, since


# ------------------------------------------------------------ versions


async def test_versions_are_unique_and_increasing_across_all_my_tables(user_client):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-30")
    await make_routine(user_client, "Bed")
    await make_goal(user_client)

    changes, _ = await pull_everything(user_client)

    versions = [change["version"] for change in changes]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))  # never two rows with one version
    assert [change["entity"] for change in changes] == [
        "SETTINGS",  # created at sign-up: version 1
        "HABIT",
        "HABIT_ENTRY",
        "ROUTINE",
        "ROUTINE_ITEM",
        "GOAL",
    ]


async def test_a_write_that_changes_nothing_uses_no_version(user_client):
    habit = await make_habit(user_client)
    _, before = await pull_everything(user_client)

    await user_client.patch("/api/v1/settings", json={"timeZone": "Asia/Karachi"})  # the same zone
    await user_client.put(f"/api/v1/habits/{habit}", json={  # the same habit
        "title": "Drink water", "category": "HEALTH", "schedule": {"kind": "DAILY"}, "startDate": "2026-11-01"
    })

    changes, after = await pull_everything(user_client, since=before)
    assert (changes, after) == ([], before)


async def test_each_user_has_their_own_counter(user_client, other_client):
    await make_habit(user_client)
    await make_habit(user_client)
    await make_habit(other_client)

    sara, _ = await pull_everything(user_client)
    omar, _ = await pull_everything(other_client)

    assert [c["version"] for c in sara] == [1, 2, 3]
    assert [c["version"] for c in omar] == [1, 2]  # settings + habit: no gaps from Sara's writes
    assert {c["record"]["title"] for c in omar if c["entity"] == "HABIT"} == {"Drink water"}


# ------------------------------------------------------------ the feed


async def test_bootstrap_gives_every_kind_with_its_record(user_client):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-30", note="with lemon")
    routine_id, (bed,) = await make_routine(user_client, "Bed")
    await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-11-30")
    goal = await make_goal(user_client)
    await user_client.put(f"/api/v1/goals/{goal['id']}/progress", json={"count": 3})

    changes, _ = await pull_everything(user_client)
    by_entity = {change["entity"]: change for change in changes}

    assert set(by_entity) == {
        "SETTINGS", "HABIT", "HABIT_ENTRY", "ROUTINE", "ROUTINE_ITEM", "ROUTINE_CHECK", "GOAL", "GOAL_PROGRESS"
    }
    entry = by_entity["HABIT_ENTRY"]
    assert entry["key"] == {"habitId": habit, "localDate": "2026-11-30"}
    assert entry["record"]["note"] == "with lemon"
    assert by_entity["HABIT"]["record"]["schedule"] == {"kind": "DAILY"}
    assert "stats" not in by_entity["HABIT"]["record"]  # stored facts only, nothing derived
    assert by_entity["GOAL_PROGRESS"]["key"] == {"goalId": goal["id"], "periodStart": "2026-11-01"}
    assert by_entity["ROUTINE_CHECK"]["key"] == {"itemId": bed, "localDate": "2026-11-30"}
    assert by_entity["SETTINGS"]["key"] == {}


async def test_incremental_sync_sends_only_what_changed_including_deletions(user_client):
    kept = await make_habit(user_client, title="Kept")
    removed = await make_habit(user_client, title="Removed")
    _, since = await pull_everything(user_client)

    await user_client.patch(f"/api/v1/habits/{kept}", json={"title": "Kept, renamed"})
    await user_client.delete(f"/api/v1/habits/{removed}")
    changes, _ = await pull_everything(user_client, since=since)

    assert [(c["entity"], c["key"]["id"], c["deleted"]) for c in changes] == [
        ("HABIT", kept, False),
        ("HABIT", removed, True),
    ]
    assert changes[0]["record"]["title"] == "Kept, renamed"
    assert changes[1]["record"] is None  # a tombstone: only the key


async def test_a_new_device_never_hears_about_old_deletions(user_client):
    removed = await make_habit(user_client)
    await user_client.delete(f"/api/v1/habits/{removed}")

    changes, next_since = await pull_everything(user_client)

    assert [c["entity"] for c in changes] == ["SETTINGS"]
    # ...but its nextSince is past the tombstone, so it won't get it later either.
    assert next_since == 3


async def test_paging_delivers_every_change_exactly_once_in_order(user_client):
    """Small pages across several tables: no change is skipped or repeated at the page borders."""
    for number in range(4):
        habit = await make_habit(user_client, title=f"H{number}")
        await check_in(user_client, habit, "2026-11-30")
    await make_routine(user_client, "A", "B", "C")

    all_at_once, final = await pull_everything(user_client, limit=1000)
    paged, final_paged = await pull_everything(user_client, limit=3)

    assert paged == all_at_once
    assert final_paged == final
    assert len(paged) == 1 + 8 + 4  # settings, 4 habits + 4 entries, a routine + 3 items


async def test_has_more_and_next_since(user_client):
    for number in range(3):
        await make_habit(user_client, title=f"H{number}")

    first = await pull(user_client, limit=2)
    second = await pull(user_client, since=first["nextSince"], limit=2)
    nothing_new = await pull(user_client, since=second["nextSince"])

    assert (len(first["changes"]), first["hasMore"], first["nextSince"]) == (2, True, 2)
    assert (len(second["changes"]), second["hasMore"], second["nextSince"]) == (2, False, 4)
    assert (nothing_new["changes"], nothing_new["hasMore"], nothing_new["nextSince"]) == ([], False, 4)


async def test_a_since_from_the_future_asks_for_a_reset(user_client):
    """A phone that remembers more than this server ever gave out (e.g. after a restore from backup)."""
    response = await user_client.get(CHANGES, params={"since": 999})

    assert (response.status_code, response.json()["code"]) == (409, "SYNC_RESET_REQUIRED")


async def test_only_my_changes(user_client, other_client):
    await make_habit(other_client, title="Omar's")

    changes, _ = await pull_everything(user_client)

    assert [c["entity"] for c in changes] == ["SETTINGS"]


async def test_validation_and_login(client, user_client):
    assert (await user_client.get(CHANGES, params={"since": -1})).status_code == 422
    assert (await user_client.get(CHANGES, params={"limit": 0})).status_code == 422
    assert (await user_client.get(CHANGES, params={"limit": 1001})).status_code == 422
    assert (await client.get(CHANGES)).status_code == 401


async def test_a_sync_during_writes_never_misses_anything(user_client):
    """
    The phone pulls WHILE other requests write (6 check-ins at a time). A
    smoke test of the whole path: whatever it saw, pulling on from its
    nextSince must end with exactly what a fresh full pull gives. (The
    precise race is proved in tests/test_commit_order_gap.py.)
    """
    habits = [await make_habit(user_client, title=f"H{i}") for i in range(6)]

    async def write_a_lot():
        for day in ("2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28"):
            await asyncio.gather(*(check_in(user_client, habit, day) for habit in habits))

    seen: dict[tuple, int] = {}
    since = 0
    writer = asyncio.create_task(write_a_lot())
    while not writer.done():
        page = await pull(user_client, since)
        for change in page["changes"]:
            seen[(change["entity"], tuple(sorted(change["key"].items())))] = change["version"]
        since = page["nextSince"]
        await asyncio.sleep(0.01)
    await writer
    final, _ = await pull_everything(user_client, since)
    for change in final:
        seen[(change["entity"], tuple(sorted(change["key"].items())))] = change["version"]

    truth, _ = await pull_everything(user_client)
    assert len(seen) == len(truth) == 1 + 6 + 6 * 4
    assert seen == {(c["entity"], tuple(sorted(c["key"].items()))): c["version"] for c in truth}
