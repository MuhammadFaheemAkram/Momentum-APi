"""
THE CONVERGENCE HARNESS (Phase 5): two simulated phones, random offline
histories, random sync orders. They must always end IDENTICAL, and no
promise of the merge rules may be broken on the way.

WHAT ONE EXAMPLE LOOKS LIKE
---------------------------
Setup (online): 2 habits, a routine with 3 items, a manual goal. Phone A
and phone B both download everything (GET /sync/changes?since=0).

Then Hypothesis draws 4 to 30 steps, for example:

    A renames habit 0 to "Run"              (offline: A's copy + A's queue)
    B checks in habit 0 on 30 Nov, SKIPPED
    B syncs, but the ANSWER IS LOST          (applied on the server; B doesn't know)
    A checks in habit 0 on 30 Nov, DONE, 2
    B adds 3 to the goal
    A syncs
    B moves item 2 to the top
    B syncs                                  (its first push is sent again: a replay)

Finally both sync until nothing is left, and a THIRD phone downloads
everything from scratch.

WHAT MUST HOLD, FOR EVERY HISTORY
---------------------------------
  1. CONVERGENCE: phone A == phone B == the fresh phone, record by record
     (versions and timestamps included).
  2. A FIELD ONLY ONE PHONE CHANGED keeps that phone's last value (field-level
     merge: the other phone's edits of OTHER fields never undo it).
  3. DELETES WIN: a habit either phone deleted is gone.
  4. COUNTERS: the goal's count is exactly the sum of every increment made on
     either phone: none lost, none counted twice (lost answers + replays).
  5. DONE BEATS A STALE SKIP: a day someone marked DONE stays DONE, unless a
     phone that had SEEN the done changed it to skipped, or undid it.

A simulated phone works like the real apps will: optimistic local edits, a
queue of pending mutations with base values, and "sync = push the queue,
apply the answers, then pull".

Two real bugs came out of this harness while Phase 5 was being written:
  - writing property 4 showed that two phones adding the same amount to a
    goal (2 -> 4 and 2 -> 4) lost one increment (app/domain/merge.py, "why
    who-changed-it comes first"); the harness fails if it's put back;
  - Hypothesis found this one by itself: phone B checked in on a habit phone A had deleted, then added a note to
    that check-in. The check-in was rightly dropped, but the note edit was
    then treated as a NEW check-in without a status and REJECTED. An edit
    of a row that doesn't exist is now CONFLICT / DELETED
    (app/services/push_service.py, _run).

HOW WE KNOW IT CATCHES BUGS: five bugs were planted on purpose, one at a
time (the equal-values shortcut, no exactly-once, edits resurrecting deleted
habits, answers describing the parent instead of the row, "keep theirs" for
check-ins). The first version of this harness (2 habits x 2 days, 60
examples) caught only ONE of them: the phones rarely touched the same row.
With one check-in day and 150 examples it catches all five.

More examples for a deep run:  SYNC_EXAMPLES=2000 pytest tests/test_convergence.py

Kotlin: the same idea as a model-based test with kotest's property testing:
random command sequences against a simulated client, invariants checked at
the end.
"""

import os
import uuid
from dataclasses import dataclass, field

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.core.security import create_access_token
from app.domain.ranks import rank_between
from app.models import User, UserSettings
from tests.conftest import TestSessionLocal, make_client

PUSH = "/api/v1/sync/push"
CHANGES = "/api/v1/sync/changes"
# Small on purpose: few rows = many collisions between the two phones, which is
# where the bugs live. (Spread over more days and habits, the first version of
# this harness missed 4 of 5 bugs planted on purpose.)
DAYS = ("2026-11-30",)
GOAL_WINDOW = "2026-11-01"


def store_key(entity: str, key: dict) -> tuple:
    return entity, tuple(sorted(key.items()))


@dataclass
class Phone:
    """A simulated offline-first app: a local copy of the rows, a cursor, and a queue."""

    name: str
    client: object
    store: dict = field(default_factory=dict)  # (entity, key) -> the record
    since: int = 0
    pending: list = field(default_factory=list)  # mutations not yet confirmed by the server

    # ---------------------------------------------------------------- sync

    def put_row(self, entity: str, key: dict, deleted: bool, record: dict | None) -> None:
        if deleted:
            self.store.pop(store_key(entity, key), None)
        else:
            self.store[store_key(entity, key)] = record

    async def pull(self) -> None:
        while True:
            response = await self.client.get(CHANGES, params={"since": self.since, "limit": 7})  # small pages on purpose
            assert response.status_code == 200, response.text
            page = response.json()
            for change in page["changes"]:
                self.put_row(change["entity"], change["key"], change["deleted"], change["record"])
            self.since = page["nextSince"]
            if not page["hasMore"]:
                return

    async def sync(self, lose_answer: bool = False) -> None:
        if self.pending:
            response = await self.client.post(PUSH, json={"mutations": self.pending})
            assert response.status_code == 200, response.text
            if lose_answer:
                return  # the server applied it all; the phone never heard back, keeps its queue
            for result in response.json()["results"]:
                assert result["status"] != "REJECTED", result  # every edit here is valid
                self.put_row(result["entity"], result["key"], result["deleted"], result["record"])
            self.pending = []
        elif lose_answer:
            return
        await self.pull()

    # --------------------------------------------------------- local edits

    def queue(self, entity: str, key: dict, fields: dict, base: dict | None, op: str = "UPSERT") -> dict:
        mutation = {
            "mutationId": str(uuid.uuid4()),
            "entity": entity,
            "op": op,
            "key": key,
            "base": base,
            "fields": fields,
        }
        self.pending.append(mutation)
        return mutation

    def row(self, entity: str, key: dict) -> dict | None:
        return self.store.get(store_key(entity, key))

    def edit(self, entity: str, key: dict, changes: dict) -> dict | None:
        """Change some fields of a row I have: base = my values before the edit."""
        record = self.row(entity, key)
        if record is None:
            return None
        base = {name: record[name] for name in changes}
        if base == changes:
            return None
        self.store[store_key(entity, key)] = record | changes
        return self.queue(entity, key, changes, base)


# ------------------------------------------------------------------ the world


@dataclass
class World:
    habits: list[str]
    items: list[str]
    goal: str
    phones: dict[str, Phone]
    log: list[tuple[str, dict]] = field(default_factory=list)  # (phone, mutation): every edit, once


async def make_world() -> World:
    async with TestSessionLocal() as session:
        user = User(email=f"{uuid.uuid4()}@example.com", full_name="Sync", hashed_password="x")
        session.add(user)
        await session.flush()
        session.add(UserSettings(user_id=user.id, time_zone="Asia/Karachi"))
        await session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(user.id)}"}

    setup = make_client(headers)
    habits = [str(uuid.uuid4()) for _ in range(2)]
    for number, habit_id in enumerate(habits):
        body = {"title": f"Habit {number}", "category": "HEALTH", "schedule": {"kind": "DAILY"},
                "startDate": "2026-11-01", "targetPerDay": 2}  # fmt: skip
        assert (await setup.put(f"/api/v1/habits/{habit_id}", json=body)).status_code == 201
    routine_id = str(uuid.uuid4())
    await setup.put(f"/api/v1/routines/{routine_id}", json={"title": "Morning", "period": "MORNING"})
    items = [str(uuid.uuid4()) for _ in range(3)]
    for number, item_id in enumerate(items):
        await setup.put(f"/api/v1/routines/{routine_id}/items/{item_id}", json={"title": f"Step {number}"})
    goal = str(uuid.uuid4())
    await setup.put(f"/api/v1/goals/{goal}", json={"title": "Books", "period": "MONTHLY", "targetCount": 10})
    await setup.aclose()

    phones = {name: Phone(name, make_client(headers)) for name in ("A", "B")}
    for phone in phones.values():
        await phone.pull()
    return World(habits, items, goal, phones)


async def run_step(world: World, step: tuple) -> None:
    kind, phone_name, *args = step
    phone = world.phones[phone_name]
    mutation = None

    if kind == "sync":
        await phone.sync(lose_answer=args[0])
        return

    if kind == "rename":
        mutation = phone.edit("HABIT", {"id": world.habits[args[0]]}, {"title": args[1]})
    elif kind == "recolor":
        mutation = phone.edit("HABIT", {"id": world.habits[args[0]]}, {"color": args[1]})
    elif kind == "delete":
        key = {"id": world.habits[args[0]]}
        if phone.row("HABIT", key) is not None:
            phone.store.pop(store_key("HABIT", key))
            mutation = phone.queue("HABIT", key, {}, None, op="DELETE")
    elif kind in ("done", "skip"):
        habit, day, count = world.habits[args[0]], DAYS[args[1]], args[2]
        if phone.row("HABIT", {"id": habit}) is not None:
            key = {"habitId": habit, "localDate": day}
            values = {"status": "DONE", "count": count} if kind == "done" else {"status": "SKIPPED", "count": 0}
            existing = phone.row("HABIT_ENTRY", key)
            if existing is None:
                fields = values | {"note": ""}
                phone.store[store_key("HABIT_ENTRY", key)] = key | fields
                mutation = phone.queue("HABIT_ENTRY", key, fields, None)  # base null: a new day
            else:
                mutation = phone.edit("HABIT_ENTRY", key, values)
    elif kind == "note":
        key = {"habitId": world.habits[args[0]], "localDate": DAYS[args[1]]}
        mutation = phone.edit("HABIT_ENTRY", key, {"note": args[2]})
    elif kind == "undo":
        key = {"habitId": world.habits[args[0]], "localDate": DAYS[args[1]]}
        existing = phone.row("HABIT_ENTRY", key)
        if existing is not None:
            phone.store.pop(store_key("HABIT_ENTRY", key))
            base = {name: existing[name] for name in ("status", "count", "note")}
            mutation = phone.queue("HABIT_ENTRY", key, {}, base, op="DELETE")
    elif kind == "move":
        item, to_front = world.items[args[0]], args[1]
        others = sorted(
            (record["rank"], record["id"])
            for (entity, _), record in phone.store.items()
            if entity == "ROUTINE_ITEM" and record["id"] != item
        )
        if phone.row("ROUTINE_ITEM", {"id": item}) is not None and others:
            rank = rank_between(None, others[0][0]) if to_front else rank_between(others[-1][0], None)
            mutation = phone.edit("ROUTINE_ITEM", {"id": item}, {"rank": rank})
    elif kind == "progress":
        key = {"goalId": world.goal, "periodStart": GOAL_WINDOW}
        existing = phone.row("GOAL_PROGRESS", key)
        if existing is None:
            phone.store[store_key("GOAL_PROGRESS", key)] = key | {"count": args[0]}
            mutation = phone.queue("GOAL_PROGRESS", key, {"count": args[0]}, None)
        else:
            mutation = phone.edit("GOAL_PROGRESS", key, {"count": existing["count"] + args[0]})

    if mutation is not None:
        world.log.append((phone_name, mutation))


# ------------------------------------------------------------------ strategy

phones = st.sampled_from(["A", "B"])
habit_index = st.integers(0, 1)
day_index = st.just(0)
steps = st.one_of(
    st.tuples(st.just("rename"), phones, habit_index, st.sampled_from(["Run", "Swim", "Read"])),
    st.tuples(st.just("recolor"), phones, habit_index, st.sampled_from(["#FF5722", "#2196F3"])),
    st.tuples(st.just("done"), phones, habit_index, day_index, st.integers(1, 3)),
    st.tuples(st.just("skip"), phones, habit_index, day_index, st.just(0)),
    st.tuples(st.just("note"), phones, habit_index, day_index, st.sampled_from(["", "rain", "late"])),
    st.tuples(st.just("undo"), phones, habit_index, day_index),
    st.tuples(st.just("move"), phones, st.integers(0, 2), st.booleans()),
    st.tuples(st.just("progress"), phones, st.integers(1, 3)),
    st.tuples(st.just("sync"), phones, st.booleans()),
    st.tuples(st.just("sync"), phones, st.just(False)),
    st.tuples(st.just("delete"), phones, habit_index),
)


# ------------------------------------------------------------------ the test


@settings(
    max_examples=int(os.environ.get("SYNC_EXAMPLES", "150")),
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(st.lists(steps, min_size=4, max_size=30))
async def test_two_offline_phones_always_converge(client, history):
    # `client` only switches the app to the test database (conftest.py).
    world = await make_world()
    a, b = world.phones["A"], world.phones["B"]
    try:
        for step in history:
            await run_step(world, step)

        # Everyone syncs until nothing is left: A, B, then A again for B's changes.
        await a.sync()
        await b.sync()
        await a.sync()
        fresh = Phone("fresh", a.client)
        await fresh.pull()

        check_convergence(a, b, fresh)
        check_single_writer_fields(world, fresh)
        check_deletes_win(world, fresh)
        check_counter(world, fresh)
        check_done_beats_stale_skip(world, fresh)
    finally:
        for phone in world.phones.values():
            await phone.client.aclose()


# ------------------------------------------------------------------ properties


def check_convergence(a: Phone, b: Phone, fresh: Phone) -> None:
    assert a.pending == b.pending == []
    assert a.store == fresh.store
    assert b.store == fresh.store
    assert a.since == b.since == fresh.since


def check_single_writer_fields(world: World, fresh: Phone) -> None:
    """A habit field only ONE phone changed ends with that phone's last value."""
    for habit in world.habits:
        final = fresh.row("HABIT", {"id": habit})
        if final is None:
            continue  # deleted
        for name in ("title", "color"):
            writers = [(phone, m["fields"][name]) for phone, m in world.log if m["key"] == {"id": habit} and name in m["fields"]]
            if writers and len({phone for phone, _ in writers}) == 1:
                assert final[name] == writers[-1][1], (habit, name, writers)


def check_deletes_win(world: World, fresh: Phone) -> None:
    for phone, mutation in world.log:
        if mutation["entity"] == "HABIT" and mutation["op"] == "DELETE":
            assert fresh.row("HABIT", mutation["key"]) is None


def check_counter(world: World, fresh: Phone) -> None:
    """Every increment counted exactly once, whatever the order, conflicts or lost answers."""
    increments = [
        m["fields"]["count"] - (m["base"]["count"] if m["base"] else 0)
        for _, m in world.log
        if m["entity"] == "GOAL_PROGRESS"
    ]
    final = fresh.row("GOAL_PROGRESS", {"goalId": world.goal, "periodStart": GOAL_WINDOW})
    assert (final["count"] if final else 0) == sum(increments)


def check_done_beats_stale_skip(world: World, fresh: Phone) -> None:
    """
    A day marked DONE by anyone stays DONE, unless someone undid it, or
    changed it to SKIPPED after SEEING a done (base status DONE), or the
    habit was deleted.
    """
    deleted = {m["key"]["id"] for _, m in world.log if m["entity"] == "HABIT" and m["op"] == "DELETE"}
    for habit in world.habits:
        if habit in deleted:
            continue
        for day in DAYS:
            key = {"habitId": habit, "localDate": day}
            mutations = [m for _, m in world.log if m["entity"] == "HABIT_ENTRY" and m["key"] == key]
            someone_did_it = any(m["fields"].get("status") == "DONE" for m in mutations)
            undone_or_changed_on_purpose = any(
                m["op"] == "DELETE"
                or (m["fields"].get("status") == "SKIPPED" and (m["base"] or {}).get("status") == "DONE")
                for m in mutations
            )
            if someone_did_it and not undone_or_changed_on_purpose:
                assert fresh.row("HABIT_ENTRY", key)["status"] == "DONE", mutations
