"""
SQL vs PYTHON: the gaps-and-islands query (app/repositories/stats_repository.py)
must give exactly the answers of the readable reference (app/domain/streaks.py).

PROPERTY-BASED TESTING (Hypothesis)
-----------------------------------
A normal test checks examples I thought of. Hypothesis GENERATES them: here,
hundreds of random habits (any schedule, start date, week start, target per
day) with random histories (done, partly done, skipped, undone, days before
the start, days "tomorrow"). For each one it runs both implementations and
compares every number.

When they differ, Hypothesis SHRINKS the example: it keeps simplifying the
calendar while the test still fails, and reports the smallest one, e.g.
"weekly target 1, week start 3, one skipped day on the start date". That
smallest failing calendar is usually the bug, explained.

Each example runs inside a transaction that is ROLLED BACK at the end, so
hundreds of examples leave the database untouched (and stay fast).

Kotlin: kotest's property testing (`checkAll(Arb.int(), ...)`), or jqwik.
"""

import uuid
from datetime import date, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.domain.streaks import EntryFact, HabitRules, compute_stats
from app.models import EntryStatus, Habit, HabitCategory, HabitEntry, ScheduleKind, User
from app.repositories.stats_repository import StatsQuery, StatsRepository
from tests.conftest import TestSessionLocal

# One entry as Hypothesis draws it: (days after start - 3, status, count, undone?)
entry_strategy = st.tuples(
    st.integers(min_value=0, max_value=90),
    st.sampled_from([EntryStatus.DONE, EntryStatus.SKIPPED]),
    st.integers(min_value=1, max_value=4),
    st.booleans(),
)


@st.composite
def habits_with_history(draw):
    kind = draw(st.sampled_from(list(ScheduleKind)))
    weekdays = tuple(sorted(draw(st.sets(st.integers(1, 7), min_size=1, max_size=7))))
    rules = HabitRules(
        kind=kind,
        weekdays=weekdays if kind == ScheduleKind.WEEKDAYS else (),
        weekly_target=draw(st.integers(1, 7)) if kind == ScheduleKind.WEEKLY_TARGET else None,
        target_per_day=draw(st.integers(1, 3)),
        start_date=date(2026, 1, 1) + timedelta(days=draw(st.integers(0, 600))),
    )
    # Today: from a few days BEFORE the start (nothing due yet) to ~80 days after.
    today = rules.start_date + timedelta(days=draw(st.integers(-5, 80)))
    week_start = draw(st.integers(1, 7))
    raw_entries = draw(st.lists(entry_strategy, max_size=40, unique_by=lambda item: item[0]))
    return rules, today, week_start, raw_entries


async def sql_stats(rules: HabitRules, today: date, week_start: int, raw_entries) -> tuple:
    """Insert the habit and its entries, run the stats query, ROLL BACK. Returns (stats, live entries)."""
    live: dict[date, EntryFact] = {}
    async with TestSessionLocal() as session:
        async with session.begin():
            user = User(email=f"{uuid.uuid4()}@example.com", full_name="H", hashed_password="x")
            session.add(user)
            await session.flush()
            habit = Habit(
                id=uuid.uuid4(),
                user_id=user.id,
                title="H",
                category=HabitCategory.HEALTH,
                schedule_kind=rules.kind,
                weekdays=list(rules.weekdays) if rules.kind == ScheduleKind.WEEKDAYS else None,
                weekly_target=rules.weekly_target,
                target_per_day=rules.target_per_day,
                start_date=rules.start_date,
            )
            session.add(habit)
            await session.flush()
            for offset, status, count, undone in raw_entries:
                day = rules.start_date + timedelta(days=offset - 3)
                stored_count = count if status == EntryStatus.DONE else 0
                session.add(
                    HabitEntry(
                        habit_id=habit.id,
                        local_date=day,
                        user_id=user.id,
                        status=status,
                        count=stored_count,
                        # An undone entry stays as a TOMBSTONE: both sides must ignore it.
                        deleted_at=date(2026, 1, 1) if undone else None,
                    )
                )
                if not undone:
                    live[day] = EntryFact(status, stored_count)
            await session.flush()

            query = StatsQuery(user_id=user.id, today=today, week_start=week_start)
            stats = (await StatsRepository(session).stats_for(query))[habit.id]
            await session.rollback()
    return stats, live


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(habits_with_history())
async def test_sql_and_python_agree_on_random_calendars(case):
    rules, today, week_start, raw_entries = case

    from_sql, live_entries = await sql_stats(rules, today, week_start, raw_entries)
    from_python = compute_stats(rules, live_entries, today, week_start)

    assert from_sql == from_python


async def test_many_habits_in_one_query():
    """The API asks for all habits at once: each must still get ITS OWN numbers."""
    first = HabitRules(ScheduleKind.DAILY, (), None, 1, date(2026, 11, 1))
    second = HabitRules(ScheduleKind.WEEKLY_TARGET, (), 2, 1, date(2026, 11, 1))
    async with TestSessionLocal() as session:
        async with session.begin():
            user = User(email="many@example.com", full_name="M", hashed_password="x")
            session.add(user)
            await session.flush()
            ids = []
            for rules in (first, second):
                habit = Habit(
                    id=uuid.uuid4(),
                    user_id=user.id,
                    title="H",
                    category=HabitCategory.HEALTH,
                    schedule_kind=rules.kind,
                    weekly_target=rules.weekly_target,
                    start_date=rules.start_date,
                )
                session.add(habit)
                ids.append(habit.id)
            await session.flush()
            for offset in range(5):
                session.add(
                    HabitEntry(
                        habit_id=ids[0],
                        local_date=date(2026, 11, 1) + timedelta(days=offset),
                        user_id=user.id,
                        status=EntryStatus.DONE,
                        count=1,
                    )
                )
            await session.flush()
            query = StatsQuery(user_id=user.id, today=date(2026, 11, 6), week_start=1)
            stats = await StatsRepository(session).stats_for(query)
            await session.rollback()

    assert stats[ids[0]].current == 5
    assert stats[ids[1]].current == 0
    assert (stats[ids[1]].week_done, stats[ids[1]].week_target) == (0, 2)
