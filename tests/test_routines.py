"""
Routines over HTTP (Phase 3): ordered items with fractional ranks, moves that
touch one row, the COLLATE "C" trap, and per-day checks.
Default clock: 2026-11-30 12:00 UTC (Monday 30 Nov in Sara's Karachi).
"""

import uuid

from tests.test_entries import make_habit

ROUTINES = "/api/v1/routines"


async def make_routine(client, *titles) -> tuple[str, list[str]]:
    """A routine with items added in order (each appended at the end). Returns (routine id, item ids)."""
    routine_id = str(uuid.uuid4())
    body = {"title": "Morning Routine", "period": "MORNING"}
    assert (await client.put(f"{ROUTINES}/{routine_id}", json=body)).status_code == 201
    item_ids = []
    for title in titles:
        item_id = str(uuid.uuid4())
        response = await client.put(f"{ROUTINES}/{routine_id}/items/{item_id}", json={"title": title})
        assert response.status_code == 201, response.text
        item_ids.append(item_id)
    return routine_id, item_ids


def titles(routine: dict) -> list[str]:
    return [item["title"] for item in routine["items"]]


def versions(routine: dict) -> dict[str, int]:
    return {item["title"]: item["version"] for item in routine["items"]}


# ------------------------------------------------------------ order


async def test_new_items_go_to_the_end(user_client):
    routine_id, _ = await make_routine(user_client, "Make the bed", "Drink water", "Stretch")

    routine = (await user_client.get(f"{ROUTINES}/{routine_id}")).json()

    assert titles(routine) == ["Make the bed", "Drink water", "Stretch"]
    assert [item["rank"] for item in routine["items"]] == ["V", "l", "t"]
    assert routine["period"] == "MORNING"


async def test_a_move_changes_only_the_moved_item(user_client):
    routine_id, (bed, water, stretch, plan) = await make_routine(user_client, "Bed", "Water", "Stretch", "Plan")
    before = versions((await user_client.get(f"{ROUTINES}/{routine_id}")).json())

    moved = (
        await user_client.post(f"{ROUTINES}/{routine_id}/items/{plan}/move", json={"afterItemId": None})
    ).json()

    assert titles(moved) == ["Plan", "Bed", "Water", "Stretch"]
    after = versions(moved)
    assert after["Plan"] == before["Plan"] + 1
    assert {k: v for k, v in after.items() if k != "Plan"} == {k: v for k, v in before.items() if k != "Plan"}


async def test_move_after_another_item(user_client):
    routine_id, (bed, water, stretch) = await make_routine(user_client, "Bed", "Water", "Stretch")

    moved = (await user_client.post(f"{ROUTINES}/{routine_id}/items/{bed}/move", json={"afterItemId": water})).json()

    assert titles(moved) == ["Water", "Bed", "Stretch"]


async def test_two_offline_moves_both_survive(user_client):
    """
    The phone moves "Plan" to the top, the tablet moves "Bed" to the bottom,
    each computing a rank OFFLINE from the same old list. Each move is one
    row, so applying both keeps both. (With integer positions, both devices
    would renumber the same rows and one move would be partly undone.)
    """
    routine_id, (bed, water, plan) = await make_routine(user_client, "Bed", "Water", "Plan")  # V, l, t
    phone_rank = "G"  # rank_between(None, "V"): before Bed
    tablet_rank = "x"  # rank_between("t", None): after Plan

    await user_client.put(f"{ROUTINES}/{routine_id}/items/{plan}", json={"title": "Plan", "rank": phone_rank})
    final = (await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}", json={"title": "Bed", "rank": tablet_rank})).json()

    assert titles(final) == ["Plan", "Water", "Bed"]


async def test_ranks_sort_by_bytes_not_by_dictionary(user_client):
    """
    "Z" (ASCII 90) must sort before "a" (ASCII 97). The database's default
    collation (en_US) puts "a" first. Without COLLATE "C" on the rank column
    this test fails.
    """
    routine_id, _ = await make_routine(user_client)
    await user_client.put(f"{ROUTINES}/{routine_id}/items/{uuid.uuid4()}", json={"title": "lower", "rank": "a"})
    routine = (
        await user_client.put(f"{ROUTINES}/{routine_id}/items/{uuid.uuid4()}", json={"title": "upper", "rank": "Z"})
    ).json()

    assert titles(routine) == ["upper", "lower"]


async def test_equal_ranks_are_ordered_by_id_and_moves_step_over_them(user_client):
    """Two offline phones can compute the SAME rank. The order stays stable, and a move still works."""
    routine_id, _ = await make_routine(user_client)
    ids = sorted([str(uuid.uuid4()) for _ in range(3)])
    for item_id, (title, rank) in zip(ids, [("A", "V"), ("B", "V"), ("C", "l")]):
        await user_client.put(f"{ROUTINES}/{routine_id}/items/{item_id}", json={"title": title, "rank": rank})

    moved = (await user_client.post(f"{ROUTINES}/{routine_id}/items/{ids[2]}/move", json={"afterItemId": ids[0]})).json()

    # A and B tie on "V" (A first: its id is smaller). Nothing fits "between V
    # and V", so "after A" steps over the tie and C lands after B.
    assert titles(moved) == ["A", "B", "C"]
    assert [item["rank"] for item in moved["items"]] == ["V", "V", "l"]


async def test_invalid_ranks_are_refused(user_client):
    routine_id, _ = await make_routine(user_client)
    url = f"{ROUTINES}/{routine_id}/items/{uuid.uuid4()}"

    for rank in ("", "V0", "V-1", "Ä"):
        assert (await user_client.put(url, json={"title": "x", "rank": rank})).status_code == 422, rank


async def test_a_put_without_rank_keeps_the_place(user_client):
    routine_id, (bed, water) = await make_routine(user_client, "Bed", "Water")

    renamed = (await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}", json={"title": "Make the bed"})).json()

    assert titles(renamed) == ["Make the bed", "Water"]


# ------------------------------------------------------------ checks


async def test_ticking_items_for_today(user_client):
    routine_id, (bed, water) = await make_routine(user_client, "Bed", "Water")
    url = f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-11-30"

    first = await user_client.put(url)
    again = await user_client.put(url)

    assert (first.status_code, again.status_code) == (201, 200)
    routine = again.json()
    assert routine["today"] == {"date": "2026-11-30", "checked": 1, "total": 2}
    assert [item["checkedToday"] for item in routine["items"]] == [True, False]


async def test_untick_and_tick_again(user_client):
    routine_id, (bed,) = await make_routine(user_client, "Bed")
    url = f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-11-30"
    await user_client.put(url)

    assert (await user_client.delete(url)).status_code == 204
    assert (await user_client.delete(url)).status_code == 204  # repeat-safe
    assert (await user_client.get(f"{ROUTINES}/{routine_id}")).json()["today"]["checked"] == 0
    assert (await user_client.put(url)).status_code == 201  # the same row, revived


async def test_checks_reset_by_themselves_the_next_day(user_client, frozen_clock):
    routine_id, (bed,) = await make_routine(user_client, "Bed")
    await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-11-30")

    frozen_clock.set("2026-12-01T03:00:00Z")  # 08:00 on 1 Dec in Karachi

    assert (await user_client.get(f"{ROUTINES}/{routine_id}")).json()["today"] == {
        "date": "2026-12-01",
        "checked": 0,
        "total": 1,
    }


async def test_a_day_that_has_not_begun_anywhere_is_refused(user_client):
    routine_id, (bed,) = await make_routine(user_client, "Bed")

    response = await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-12-05")

    assert response.status_code == 422


# ------------------------------------------------------------ links, ownership, deletes


async def test_a_linked_habit_must_be_mine(user_client, other_client):
    mine = await make_habit(user_client)
    theirs = await make_habit(other_client)
    routine_id, _ = await make_routine(user_client)
    url = f"{ROUTINES}/{routine_id}/items/{uuid.uuid4()}"

    ok = await user_client.put(url, json={"title": "Water", "linkedHabitId": mine})
    refused = await user_client.put(f"{ROUTINES}/{routine_id}/items/{uuid.uuid4()}", json={"title": "x", "linkedHabitId": theirs})

    assert ok.json()["items"][0]["linkedHabitId"] == mine
    assert refused.status_code == 422


async def test_other_users_and_other_routines(user_client, other_client):
    routine_id, (bed,) = await make_routine(user_client, "Bed")
    other_routine, _ = await make_routine(user_client)

    assert (await other_client.get(f"{ROUTINES}/{routine_id}")).status_code == 404
    taken = await other_client.put(f"{ROUTINES}/{routine_id}", json={"title": "x", "period": "CUSTOM"})
    assert taken.json()["code"] == "ID_TAKEN"
    # An item id that lives in another routine:
    assert (await user_client.put(f"{ROUTINES}/{other_routine}/items/{bed}", json={"title": "x"})).status_code == 409
    assert (await user_client.post(f"{ROUTINES}/{other_routine}/items/{bed}/move", json={"afterItemId": None})).status_code == 404


async def test_deleting_a_routine(user_client):
    routine_id, (bed,) = await make_routine(user_client, "Bed")

    assert (await user_client.delete(f"{ROUTINES}/{routine_id}")).status_code == 204
    assert (await user_client.get(f"{ROUTINES}/{routine_id}")).status_code == 410
    assert (await user_client.get(ROUTINES)).json() == []
    assert (await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}/checks/2026-11-30")).status_code == 410


async def test_deleting_an_item(user_client):
    routine_id, (bed, water) = await make_routine(user_client, "Bed", "Water")

    assert (await user_client.delete(f"{ROUTINES}/{routine_id}/items/{bed}")).status_code == 204
    assert titles((await user_client.get(f"{ROUTINES}/{routine_id}")).json()) == ["Water"]
    assert (await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}", json={"title": "Bed"})).status_code == 410
